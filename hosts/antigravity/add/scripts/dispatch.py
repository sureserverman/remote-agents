#!/usr/bin/env python3
"""Antigravity dispatch helpers: clean briefs, read-only reviewer input, isolation checks.

The native path is `invoke_subagent` with a shipped role name and a clean prompt built
by this script; `send_message` returns a child's report and `manage_subagents` cancels
child ids. These helpers keep the offline rules testable and give the parent one place
to prepare reviewer input without leaking its transcript:

  dispatch.py brief --role ROLE --task TEXT [--diff FILE] [--scopes A,B] [--parent-json FILE]
  dispatch.py diff --repo DIR --base REV --head REV [--path PATH ...] [--max-bytes N]
  dispatch.py check-review [--root PLUGIN]
  dispatch.py scopes A B [C ...]

`brief` builds a fresh child payload from allowlisted fields only; any extra parent
field (including a canary or transcript) is dropped. `diff` runs read-only git diff in
the parent. A diff over the limit is refused (exit 2) by both, never cut: a reviewer
that saw part of a diff can approve the defect in the rest. `check-review` exits 2 when the shipped reviewer role
is missing or declares any write, edit or command tool (required review is blocked,
never replaced by self-review) or the checklist file is missing; otherwise it prints the
`Plugin folder:` line the review prompt must carry. `scopes` exits 1 on overlapping scopes. The WorkerPool
class starts every command in its own process group, reports overlap, and stops every
child on cancel or the handoff sentinel.
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parents[1]
BRIEF_KEYS = ("role", "tools", "task", "diff", "scopes", "files", "stage_goal",
              "decisions", "stack_skill", "plugin_folder")
READ_TOOLS = {"read_file", "send_message"}
WRITE_TOOLS = {"write_file", "edit_file", "run_command"}
MAX_BRIEF = 60000


class DispatchError(Exception):
    pass


def load_roles(root):
    """{name: {name, tools, description, path}} from the installed plugin's agents/."""
    out = {}
    agents = Path(root) / "agents"
    if not agents.is_dir():
        return out
    for p in sorted(agents.glob("*.md")):
        if p.name == "README.md":
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        if not text.startswith("---\n"):
            continue
        end = text.find("\n---", 4)
        if end < 0:
            continue
        fm = text[4:end].splitlines()
        name, desc, tools, in_tools = p.stem, "", [], False
        for line in fm:
            if line.startswith("name:"):
                name = line.split(":", 1)[1].strip().strip("'\"") or p.stem
            elif line.startswith("description:"):
                desc = line.split(":", 1)[1].strip()
            elif line.startswith("tools:"):
                rest = line.split(":", 1)[1].strip()
                in_tools = True
                if rest.startswith("["):
                    tools += [x.strip().strip("'\"") for x in rest.strip("[]").split(",") if x.strip()]
                    in_tools = False
            elif in_tools and line.strip().startswith("- "):
                tools.append(line.strip()[2:].strip().strip("'\""))
            elif in_tools and line and not line[0].isspace():
                in_tools = False
        out[name] = {"name": name, "description": desc, "tools": tools, "path": str(p)}
    return out


def role_tools(role, root=DEFAULT_ROOT):
    roles = load_roles(root)
    if role not in roles:
        raise DispatchError(f"unknown role {role!r}; installed: {', '.join(sorted(roles))}")
    return roles[role]["tools"]


def check_dispatch(role, requested_tools, root=DEFAULT_ROOT):
    """{allowed, denied}: whether a child may call each requested tool."""
    allowed = set(role_tools(role, root))
    denied = sorted(t for t in requested_tools if t not in allowed)
    return {"allowed": not denied, "denied": denied, "role": role}


def require_review_isolated(root=DEFAULT_ROOT):
    """The reviewer role must exist and declare only read_file/send_message (no command,
    write or edit tool). Anything else blocks required review."""
    roles = load_roles(root)
    role = roles.get("code-reviewer")
    if role is None:
        raise DispatchError("required review blocked: reviewer role missing")
    tools = set(role["tools"])
    unsafe = sorted(tools & WRITE_TOOLS)
    missing = sorted({"read_file", "send_message"} - tools)
    extra = sorted(tools - READ_TOOLS)
    if unsafe or missing or extra:
        raise DispatchError(
            "required review blocked: code-reviewer is not isolated "
            f"(unsafe={unsafe}, missing={missing}, extra={extra})")
    return role


def review_folder(root=DEFAULT_ROOT):
    """The plugin folder a reviewer must be told: it can only read files, so it cannot
    search for the checklists the review works from."""
    root = Path(root).resolve()
    catalogs = root / "references" / "review-catalogs.md"
    if not catalogs.is_file():
        raise DispatchError(f"required review blocked: {catalogs} is missing; reinstall the plugin")
    return root


def require_whole_diff(size, limit, unit):
    if size > limit:
        raise DispatchError(
            f"the diff is {size} {unit}, over the {limit} limit, and is never cut: split it "
            "with `diff --path PATH ...` and send one review request per part")


def whole(field, value, limit):
    """The text, or DispatchError: a cut task or decision is one the worker cannot follow."""
    text = str(value)
    if len(text) > limit:
        raise DispatchError(
            f"the {field} is {len(text)} characters, over the {limit} limit, and is never cut: "
            "shorten it, or name a file for the worker to read")
    return text


def make_brief(role, task, *, diff="", scopes=None, files=None, stage_goal="",
               decisions="", stack_skill="", parent=None, root=DEFAULT_ROOT):
    """A fresh child brief; only allowlisted fields are copied, never parent extras."""
    tools = role_tools(role, root)
    diff = str(diff)
    require_whole_diff(len(diff), MAX_BRIEF, "characters")
    clean = {
        "role": role,
        "tools": list(tools),
        "task": whole("task", task, 20000),
        "diff": diff,
        "scopes": list(scopes or []),
        "files": list(files or []),
        "stage_goal": whole("stage goal", stage_goal, 4000),
        "decisions": whole("decisions", decisions, 4000),
        "stack_skill": str(stack_skill)[:200],
        "plugin_folder": str(Path(root).resolve()),
    }
    # A parent mapping is deliberately not merged: a canary, transcript or old history
    # passed there cannot reach the fresh child.
    # A parent dict is accepted only to make the boundary explicit; nothing from it is
    # copied into the brief (a canary, transcript or prior review cannot leak through).
    if parent is not None and not isinstance(parent, dict):
        raise DispatchError("parent context must be a JSON object when given")
    return clean


def read_only_diff(repo, base, head, max_bytes=60000, paths=()):
    """The whole `git diff base head [-- paths]`, or DispatchError; read-only, no shell."""
    for ref in (base, head):
        if not isinstance(ref, str) or not ref or ref.startswith("-") or "\x00" in ref:
            raise DispatchError(f"bad revision {ref!r}")
    r = subprocess.run(
        ["git", "-C", str(repo), "diff", "--no-ext-diff", "--no-color", "--unified=3",
         base, head, "--", *paths],
        capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise DispatchError(f"git diff {base} {head} exited {r.returncode}: {r.stderr.strip()[:200]}")
    require_whole_diff(len(r.stdout.encode("utf-8")), max_bytes, "bytes")
    return r.stdout


def scopes_disjoint(scopes):
    """List of overlapping scope pairs; paths are normalized and prefix-aware."""
    norm = []
    for s in scopes:
        n = os.path.normpath(str(s)).rstrip("/")
        norm.append(n)
    conflicts = []
    for i in range(len(norm)):
        for j in range(i + 1, len(norm)):
            a, b = norm[i], norm[j]
            if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
                conflicts.append((a, b))
    return conflicts


class WorkerPool:
    """Owned child processes: start all, measure overlap, cancel or stop all on handoff."""

    def __init__(self, timeout=60):
        self.timeout = timeout
        self.children = []
        self._files = []

    def start(self, workers):
        for w in workers:
            out = open(w.get("log") or os.devnull, "wb")
            self._files.append(out)
            env = dict(os.environ)
            env.update(w.get("env") or {})
            p = subprocess.Popen(w["argv"], cwd=w.get("cwd"), env=env, stdout=out,
                                 stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 start_new_session=True)
            self.children.append({"id": w.get("id", str(p.pid)), "proc": p,
                                  "pgid": os.getpgid(p.pid), "start": time.monotonic(),
                                  "end": None, "cancelled": False})

    def _signal(self, sig):
        for c in self.children:
            if c["proc"].poll() is None:
                try:
                    os.killpg(c["pgid"], sig)
                except OSError:
                    pass

    def reap(self):
        now = time.monotonic()
        for c in self.children:
            if c["end"] is None and c["proc"].poll() is not None:
                c["end"] = now
        return all(c["end"] is not None for c in self.children)

    def wait(self, cancel_marker=None, handoff_marker=None):
        deadline = time.monotonic() + self.timeout
        while True:
            self.reap()
            if handoff_marker and os.path.exists(handoff_marker):
                self.cancel()
                break
            if cancel_marker and os.path.exists(cancel_marker):
                self.cancel()
                break
            if all(c["end"] is not None for c in self.children):
                break
            if time.monotonic() >= deadline:
                self.cancel()
                break
            time.sleep(0.02)
        self.reap()
        return self.report()

    def cancel(self):
        """Stop every still-running child's process group; report all exited."""
        for c in self.children:
            if c["proc"].poll() is None:
                c["cancelled"] = True
        self._signal(signal.SIGTERM)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not self.reap():
            time.sleep(0.02)
        self._signal(signal.SIGKILL)
        for c in self.children:
            try:
                c["proc"].wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        self.reap()

    def close_files(self):
        for f in self._files:
            try:
                f.close()
            except OSError:
                pass

    def report(self):
        overlaps = []
        for i in range(len(self.children)):
            for j in range(i + 1, len(self.children)):
                a, b = self.children[i], self.children[j]
                a_end = a["end"] if a["end"] is not None else time.monotonic()
                b_end = b["end"] if b["end"] is not None else time.monotonic()
                if a["start"] < b_end and b["start"] < a_end:
                    overlaps.append((a["id"], b["id"]))
        children = []
        for c in self.children:
            alive = c["proc"].poll() is None
            children.append({"id": c["id"], "pid": c["proc"].pid, "returncode": c["proc"].poll(),
                             "cancelled": c["cancelled"], "alive": alive,
                             "start": round(c["start"], 4),
                             "end": None if c["end"] is None else round(c["end"], 4)})
        return {"children": children, "overlaps": overlaps,
                "all_exited": all(not c["alive"] for c in children),
                "reaped": all(c["proc"].poll() is not None for c in self.children)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("brief")
    b.add_argument("--role", required=True)
    b.add_argument("--task", required=True)
    b.add_argument("--diff", default="")
    b.add_argument("--diff-file")
    b.add_argument("--scopes", default="")
    b.add_argument("--parent-json")
    b.add_argument("--root", default=str(DEFAULT_ROOT))
    d = sub.add_parser("diff")
    d.add_argument("--repo", required=True)
    d.add_argument("--base", required=True)
    d.add_argument("--head", required=True)
    d.add_argument("--path", action="append", default=[])
    d.add_argument("--max-bytes", type=int, default=60000)
    c = sub.add_parser("check-review")
    c.add_argument("--root", default=str(DEFAULT_ROOT))
    s = sub.add_parser("scopes")
    s.add_argument("scopes", nargs="+")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "brief":
            diff = a.diff
            if a.diff_file:
                diff = Path(a.diff_file).read_text(encoding="utf-8", errors="replace")
            parent = json.loads(Path(a.parent_json).read_text()) if a.parent_json else None
            brief = make_brief(a.role, a.task, diff=diff, scopes=[x for x in a.scopes.split(",") if x],
                               parent=parent, root=a.root)
            print(json.dumps(brief, indent=2))
            return 0
        if a.cmd == "diff":
            sys.stdout.write(read_only_diff(a.repo, a.base, a.head, a.max_bytes, a.path))
            return 0
        if a.cmd == "check-review":
            require_review_isolated(a.root)
            folder = review_folder(a.root)
            print("review-isolated")
            print("Copy this line into the review prompt:")
            print(f"Plugin folder: {folder}")
            return 0
        if a.cmd == "scopes":
            conflicts = scopes_disjoint(a.scopes)
            if conflicts:
                print("overlapping scopes: " + ", ".join(f"{x} & {y}" for x, y in conflicts),
                      file=sys.stderr)
                return 1
            print("disjoint")
            return 0
    except DispatchError as e:
        print(f"dispatch: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
