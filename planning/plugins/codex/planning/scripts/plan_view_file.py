#!/usr/bin/env python3
"""plan_view_file — the whole plan as a Markdown file, for Codex's sidebar.

Codex gives a plugin no pane, but its sidebar shows a Markdown file beside the chat and
redraws it when the file changes. So the plan is laid out here as Markdown and kept in the
user's cache folder. statusline-provider.py writes it on every status read and when the
`plan_view` tool is called. Run as a script it writes the file once and prints its path:

  python3 plan_view_file.py --cwd <project folder>

Everything comes from the document plan-progress.py --json prints; no plan file is parsed.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

RENDERER = Path(__file__).resolve().parent.parent / "skills" / "executing-plans" / "scripts" / "plan-progress.py"
# plan-progress.py waits up to 3 s for a slow records home before drawing without it
# (CHILD_DEADLINE_S); 4 s leaves it that and start-up, inside Codex's 5 s per read.
RENDER_TIMEOUT = 4.0
GIT_TIMEOUT = 1.0
MARK = {"done": "✔", "partial": "◐", "open": "○"}
NO_PLAN = "No plan in flight."
FOLLOWS = ("This view follows the run while **Plan progress** is the status line (pick it in `/statusline`). "
           "Otherwise it shows the plan as it was when you last asked for it.")


def document_for(cwd):
    """What plan-progress.py --json prints for `cwd`, or None when the call fails."""
    try:
        r = subprocess.run([sys.executable, str(RENDERER), "--json"], input=json.dumps({"cwd": cwd}),
                           capture_output=True, text=True, timeout=RENDER_TIMEOUT, cwd=cwd)
        doc = json.loads(r.stdout or "{}") if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return doc if isinstance(doc, dict) else None


def plain(s):
    """`s` on one line, with no control, format or surrogate character."""
    return "".join(c for c in str(s or "") if unicodedata.category(c) not in ("Cc", "Cf", "Cs"))


def literal(s):
    """`s` as Markdown that draws as `s`."""
    return "".join("\\" + c if c in "\\`*_[]<>&~|$#" else c for c in plain(s)).strip()


def register_lines(subplans):
    done = sum(1 for s in subplans if s.get("status") == "done")
    out = ["", f"## Sub-plans {done}/{len(subplans)} done", ""]
    for s in subplans:
        count = f"{s.get('done') or 0}/{s['total']}" if isinstance(s.get("total"), int) else "plan not found"
        name = literal(s.get("title") or s.get("name"))
        out.append(f"- {MARK.get(s.get('status'), '·')} {s.get('number') or '?'} {name} · {count}")
    return out


def stage_lines(stages, current):
    out = []
    for stage in stages:
        name = literal(stage.get("name"))
        head = f"Stage {stage['number']}" + (f" — {name}" if name else "") if stage.get("number") is not None else "Tasks"
        if stage.get("gate_total"):
            head += f" · gate {stage.get('gate_checked') or 0}/{stage['gate_total']}"
        out += ["", "## " + head, ""]
        for t in stage.get("tasks") or []:
            text = f"{MARK.get(t.get('status'), '·')} {literal(t.get('id'))} {literal(t.get('title'))}".strip()
            out.append(f"- **▶ {text}**" if current is not None and t.get("id") == current else f"- {text}")
    return out


def view_markdown(doc):
    """The `--json` document as Markdown: every row in flight, then one plan's stages and tasks."""
    groups = doc.get("groups") or []
    if not groups:
        return f"{NO_PLAN}\n\n{FOLLOWS}\n"
    details = doc.get("details") or {}

    def detail(g):
        return details.get(g.get("id")) or {}

    # The plan being executed; between runs the first with stages, since a master has none.
    shown = (next((g for g in groups if g.get("role") == "pinned"), None)
             or next((g for g in groups if detail(g).get("stages")), groups[0]))
    # A sub-plan's master is the nearest top-level row above it.
    owner = next((g for g in reversed(groups[:groups.index(shown) + 1]) if not g.get("depth")), shown)
    current = shown.get("task") if shown.get("role") == "pinned" and shown.get("phase") == "task" else None

    out = ["```text"]
    out += [plain("".join(s.get("text") or "" for s in g.get("line_spans") or [])) or plain(g.get("name")) for g in groups]
    out.append("```")
    if detail(owner).get("subplans"):
        out += register_lines(detail(owner)["subplans"])
    if detail(shown):
        out += stage_lines(detail(shown).get("stages") or [], current)
    else:
        out += ["", "Its stages and tasks could not be read."]
    return "\n".join(out + ["", FOLLOWS]) + "\n"


def view_path(cwd):
    """Where the view of the project holding `cwd` is kept."""
    r = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, timeout=GIT_TIMEOUT)
    root = os.fsdecode(r.stdout).rstrip("\n") if r.returncode == 0 else ""
    key = hashlib.sha256(os.fsencode(os.path.realpath(root or cwd))).hexdigest()[:16]
    cache = os.environ.get("XDG_CACHE_HOME") or ""
    cache = Path(cache) if os.path.isabs(cache) else Path(os.path.expanduser("~")) / ".cache"
    return cache / "staged-planning" / "plan-view" / key / "plan-view.md"


def write_view(cwd, doc):
    """Lay `doc` out in the project's view file, touching it only when the text changed.

    Returns the path, or None when it could not be written."""
    tmp = None
    try:
        path, text = view_path(cwd), view_markdown(doc).encode()
        if not path.is_symlink() and path.is_file() and path.read_bytes() == text:
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".plan-view.")
        with os.fdopen(fd, "wb") as f:
            f.write(text)
        os.replace(tmp, path)
        return path
    except (OSError, subprocess.TimeoutExpired):
        if tmp:
            Path(tmp).unlink(missing_ok=True)
        return None


def main():
    ap = argparse.ArgumentParser(description="Write the plan view of a project and print the file's path.")
    ap.add_argument("--cwd", default=os.getcwd(), help="the project's folder")
    cwd = os.path.abspath(ap.parse_args().cwd)
    doc = document_for(cwd)
    path = doc and write_view(cwd, doc)
    if not path:
        print("plan_view_file: " + ("the view file could not be written" if doc else f"no plan could be read for {cwd}"),
              file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
