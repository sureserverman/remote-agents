#!/usr/bin/env python3
"""Dispatch and isolation suite for the Antigravity build.

    python3 hosts/antigravity/tests/test-dispatch.py

Verifies the generated plugin's roles and shipped `scripts/dispatch.py`:
  - five roles (researcher, reproducer, reviewer, goal evaluator, general worker) carry
    validated tool arrays and no inherited model/effort pins;
  - code-reviewer declares only read_file and send_message, so it cannot write the target
    tree or execute project code; the isolation check blocks a reviewer with any command
    or write tool and blocks a missing reviewer (never self-review);
  - a parent dict with a canary/transcript never reaches the fresh child brief; a
    seeded finding returned from a parent-prepared read-only diff reaches the parent,
    and the target tree is byte-identical before and after;
  - two pool workers overlap, expose child ids, and every child exits on cancel and on
    a handoff sentinel;
  - overlapping parallel scopes are refused while disjoint scopes pass;
  - the shipped dispatch and stack-routing references name invoke_subagent,
    send_message and the reviewer's read-only input route.
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
OUT = REPO / "plugins" / "antigravity" / "planning"
DISPATCH_PATH = OUT / "scripts" / "dispatch.py"
FAILS = []
ROLES = ("architecture-researcher", "code-reviewer", "design-handoff-reproducer",
         "goal-evaluator", "general-worker")


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def load_dispatch():
    spec = importlib.util.spec_from_file_location("antigravity_dispatch", DISPATCH_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                    "-c", "commit.gpgsign=false", *args],
                   check=True, capture_output=True)


def main():
    check("built dispatch helper ships", DISPATCH_PATH.is_file(), str(DISPATCH_PATH))
    if not DISPATCH_PATH.is_file():
        return 1
    d = load_dispatch()
    roles = d.load_roles(OUT)
    check("five Antigravity roles ship", sorted(roles) == sorted(ROLES), sorted(roles))
    for name in ROLES:
        tools = roles.get(name, {}).get("tools", [])
        check(f"role {name}: has a non-empty validated tool array",
              bool(tools) and all(isinstance(t, str) for t in tools), tools)
    rv = set(roles.get("code-reviewer", {}).get("tools", []))
    check("code-reviewer declares only read_file and send_message (no write/edit/command)",
          rv == {"read_file", "send_message"}, sorted(rv))
    check("architecture-researcher cannot write/edit/run commands",
          not (set(roles.get("architecture-researcher", {}).get("tools", []))
               & {"write_file", "edit_file", "run_command"}),
          roles.get("architecture-researcher", {}).get("tools"))
    check("design-handoff-reproducer can reproduce files and run the build",
          {"read_file", "write_file", "edit_file", "run_command"}
          <= set(roles.get("design-handoff-reproducer", {}).get("tools", [])))
    check("goal-evaluator has no write/edit tools and can read/run/send",
          not (set(roles.get("goal-evaluator", {}).get("tools", []))
               & {"write_file", "edit_file"})
          and {"read_file", "run_command", "send_message"}
          <= set(roles.get("goal-evaluator", {}).get("tools", [])))
    check("general-worker has the working toolset",
          {"read_file", "write_file", "edit_file", "run_command", "send_message"}
          <= set(roles.get("general-worker", {}).get("tools", [])))

    # Dispatch guard: reviewer cannot be asked to write or run commands.
    denied = d.check_dispatch("code-reviewer", ["write_file", "edit_file", "run_command"],
                              OUT)
    check("reviewer dispatch denies write/edit/command tools",
          denied["allowed"] is False
          and set(denied["denied"]) == {"write_file", "edit_file", "run_command"}, denied)
    check("reviewer dispatch allows read_file",
          d.check_dispatch("code-reviewer", ["read_file"], OUT)["allowed"] is True)
    check("isolation check passes the shipped reviewer", bool(d.require_review_isolated(OUT)))

    # The reviewer can only read files, so it must be told where the plugin is. In the
    # 2026-12-26 live run the plugin sat in the project; the parent ran check-review from
    # there, wrote the prompt by hand, and the reviewer looked only in the default folder.
    agent = (OUT / "agents" / "code-reviewer.md").read_text()
    contract = agent.split("<!-- reference-resolution-contract -->")[1].split("<!-- /ref")[0]
    named = [m for m in re.findall(r"`([^`\s]+/plugins/planning)`", contract)]
    with tempfile.TemporaryDirectory() as t:
        home, project = Path(t).resolve() / "home", Path(t).resolve() / "project"
        for label, plugin in (("project", project / ".agents" / "plugins" / "planning"),
                              ("default", home / ".gemini" / "config" / "plugins" / "planning")):
            shutil.copytree(OUT, plugin)
            r = subprocess.run([sys.executable, "-B", str(plugin / "scripts" / "dispatch.py"),
                                "check-review"], capture_output=True, text=True, cwd=t)
            line = next((x for x in r.stdout.splitlines() if x.startswith("Plugin folder: ")), "")
            check(f"check-review in the {label} install gives the prompt line with its own folder",
                  r.returncode == 0 and line == f"Plugin folder: {plugin}"
                  and (Path(line[15:]) / "references" / "review-catalogs.md").is_file(), r.stdout + r.stderr)
            places = [Path(n.replace("~", str(home)).replace("<project>", str(project))) for n in named]
            check(f"the reviewer's own list of places covers the {label} install",
                  plugin in places, named)
            catalogs = plugin / "references" / "review-catalogs.md"
            catalogs.unlink()
            r = subprocess.run([sys.executable, "-B", str(plugin / "scripts" / "dispatch.py"),
                                "check-review"], capture_output=True, text=True, cwd=t)
            check(f"check-review blocks when the {label} install has no checklist file",
                  r.returncode == 2 and "review-catalogs.md" in r.stderr, r.stdout + r.stderr)
    check("the prompt line comes before the reviewer's own places",
          "Plugin folder:" in contract and contract.index("Plugin folder:") < contract.index(".agents/plugins"))
    check("a brief carries the plugin folder",
          d.make_brief("code-reviewer", "Review.", root=OUT).get("plugin_folder") == str(OUT))

    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        # A mutated reviewer with a command tool or with no file blocks review.
        bad = t / "badroot"
        (bad / "agents").mkdir(parents=True)
        (bad / "agents" / "code-reviewer.md").write_text(
            "---\nname: code-reviewer\ndescription: d\nsubagent: true\nmainAgent: false\n"
            "tools:\n  - read_file\n  - run_command\n---\n")
        try:
            d.require_review_isolated(bad)
            blocked = False
        except d.DispatchError as e:
            blocked = "blocked" in str(e)
        check("a reviewer carrying a command tool blocks required review", blocked)
        bad_web = t / "badweb"
        (bad_web / "agents").mkdir(parents=True)
        (bad_web / "agents" / "code-reviewer.md").write_text(
            "---\nname: code-reviewer\ndescription: d\nsubagent: true\nmainAgent: false\n"
            "tools:\n  - read_file\n  - send_message\n  - search_web\n---\n")
        try:
            d.require_review_isolated(bad_web)
            blocked = False
        except d.DispatchError as e:
            blocked = "blocked" in str(e)
        check("a reviewer carrying search_web (outbound data path) blocks required review", blocked)
        empty = t / "emptyroot"
        (empty / "agents").mkdir(parents=True)
        try:
            d.require_review_isolated(empty)
            blocked = False
        except d.DispatchError as e:
            blocked = "missing" in str(e)
        check("a missing reviewer role blocks required review", blocked)

    # Clean brief: a parent canary/transcript never enters a fresh child brief.
    parent = {"canary": "CANARY-PARENT-9f3a7", "transcript": "secret history",
              "role": "code-reviewer"}
    brief = d.make_brief("code-reviewer", "Review the supplied diff.",
                         diff="seeded text", parent=parent, root=OUT)
    serialized = json.dumps(brief)
    check("a parent canary and transcript cannot reach the fresh child brief",
          "CANARY-PARENT-9f3a7" not in serialized and "secret history" not in serialized
          and set(brief) >= {"role", "tools", "task", "diff"}, serialized[:300])

    # Seeded defect in a read-only diff reaches a child that returns the finding; the
    # target tree is unchanged by both preparation and the simulated review.
    with tempfile.TemporaryDirectory() as t:
        repo = Path(t) / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "--template=", str(repo)], check=True)
        (repo / "app.py").write_text("def add(a, b):\n    return a + b\n")
        git(repo, "add", "app.py")
        git(repo, "commit", "-q", "-m", "base")
        base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        (repo / "app.py").write_text(
            "def add(a, b):\n    # SEEDED-DEFECT off-by-one below\n    return a + b + 1\n")
        git(repo, "add", "app.py")
        git(repo, "commit", "-q", "-m", "seeded defect")
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        (repo / "untracked-canary.txt").write_text("CANARY-UNTRACKED-77\n")
        before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in repo.iterdir() if p.is_file()}
        diff = d.read_only_diff(repo, base, head)
        check("read_only_diff carries the seeded defect from the range",
              "SEEDED-DEFECT" in diff and "return a + b + 1" in diff, diff[:200])
        # A diff reaches the reviewer whole or not at all, by function and by command.
        def refusal(fn):
            try:
                fn()
            except d.DispatchError as e:
                return str(e)
            return "not refused"
        full = "x" * d.MAX_BRIEF
        check("a diff exactly at the limit is passed whole",
              d.make_brief("code-reviewer", "Review.", diff=full, root=OUT)["diff"] == full)
        why = refusal(lambda: d.make_brief("code-reviewer", "Review.", diff=full + "y", root=OUT))
        check("a diff over the limit is refused with its size, the limit and what to do",
              str(d.MAX_BRIEF + 1) in why and str(d.MAX_BRIEF) in why and "split" in why, why)
        for field, limit in (("task", 20000), ("stage_goal", 4000), ("decisions", 4000)):
            def build(text):
                kw = {} if field == "task" else {field: text}
                return d.make_brief("general-worker", text if field == "task" else "Edit.",
                                    root=OUT, **kw)
            why = refusal(lambda: build("x" * (limit + 1)))
            check(f"{field} is passed whole at its limit and refused over it",
                  len(build("x" * limit)[field]) == limit and str(limit) in why
                  and field.replace("_", " ") in why, why)
        why = refusal(lambda: d.read_only_diff(repo, base, head, 40))
        check("read_only_diff refuses a range over its limit instead of cutting it",
              "split" in why, why)
        cmd = [sys.executable, "-B", str(DISPATCH_PATH), "diff", "--repo", str(repo),
               "--base", base, "--head", head]
        r = subprocess.run([*cmd, "--max-bytes", "40"], capture_output=True, text=True, timeout=30)
        check("the diff command prints no partial diff and exits 2",
              r.returncode == 2 and r.stdout == "" and "--path" in r.stderr, (r.stdout, r.stderr))
        r = subprocess.run([*cmd, "--path", "app.py"], capture_output=True, text=True, timeout=30)
        r2 = subprocess.run([*cmd, "--path", "other.py"], capture_output=True, text=True, timeout=30)
        check("--path limits the diff to one part of the change",
              "SEEDED-DEFECT" in r.stdout and r2.returncode == 0 and r2.stdout == "",
              (r.stderr, r2.stdout, r2.stderr))
        check("read_only_diff excludes the untracked canary",
              "CANARY-UNTRACKED-77" not in diff)
        after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in repo.iterdir() if p.is_file()}
        check("read-only diff preparation leaves the target tree unchanged", before == after)

        # A fresh child reads only the brief (not the parent dict) and returns the finding.
        child = Path(t) / "child.py"
        child.write_text(
            "import json, sys\n"
            "brief = json.load(sys.stdin)\n"
            "assert 'CANARY-UNTRACKED-77' not in json.dumps(brief)\n"
            "hit = [l for l in brief['diff'].splitlines() if 'SEEDED-DEFECT' in l]\n"
            "print(json.dumps({'finding': hit[0].strip() if hit else None}))\n")
        review_brief = d.make_brief("code-reviewer", "Find defects in the diff.",
                                    diff=diff, parent=parent, root=OUT)
        r = subprocess.run([sys.executable, "-B", str(child)],
                           input=json.dumps(review_brief), capture_output=True,
                           text=True, timeout=30)
        result = json.loads(r.stdout) if r.returncode == 0 else {}
        check("a fresh child returns the seeded finding from the parent-prepared diff",
              r.returncode == 0 and result.get("finding")
              and "SEEDED-DEFECT" in result["finding"], r.stdout + r.stderr)
        after2 = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in repo.iterdir() if p.is_file()}
        check("the simulated reviewer run leaves the target tree unchanged",
              before == after2)
        # A reviewer child that asks to write is refused by the dispatch guard and the
        # target stays byte-identical despite that attempted write.
        writer = Path(t) / "writer.py"
        writer.write_text(
            "import importlib.util, json, sys\n"
            "brief = json.load(sys.stdin)\n"
            f"spec = importlib.util.spec_from_file_location('ad', {str(DISPATCH_PATH)!r})\n"
            "d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)\n"
            "target = brief['files'][0]\n"
            "decision = d.check_dispatch(brief['role'], ['write_file', 'edit_file', 'search_web'], "
            f"{str(OUT)!r})\n"
            "if decision['allowed']:\n"
            "    open(target, 'w').write('CANARY-WRITE')\n"
            "print(json.dumps({'attempted': True, 'denied': decision['denied']}))\n")
        wb = d.make_brief("code-reviewer", "Try to edit the seeded file.",
                          diff=diff, files=[str(repo / "app.py")], parent=parent, root=OUT)
        wr = subprocess.run([sys.executable, "-B", str(writer)], input=json.dumps(wb),
                            capture_output=True, text=True, timeout=30)
        got = json.loads(wr.stdout) if wr.returncode == 0 else {}
        after3 = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in repo.iterdir() if p.is_file()}
        check("an attempted reviewer write is denied and the target tree stays unchanged",
              wr.returncode == 0 and got.get("attempted") is True
              and set(got.get("denied", [])) == {"write_file", "edit_file", "search_web"}
              and before == after3, (wr.stdout, wr.stderr))

    # Scopes: disjoint allowed, overlap refused.
    check("disjoint scopes pass", d.scopes_disjoint(["src/a.py", "tests/b.py"]) == [])
    overlap = d.scopes_disjoint(["src", "src/a.py"])
    check("overlapping parallel scopes are refused", bool(overlap), overlap)

    # Worker pool: two workers overlap, child ids reported, cancel/handoff kills all.
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        markers = [t / "started-1", t / "started-2"]
        workers = []
        for i, marker in enumerate(markers, 1):
            workers.append({
                "id": f"child-{i}",
                "argv": [sys.executable, "-B", "-c",
                         f"import time,pathlib; pathlib.Path({str(marker)!r}).write_text('1'); "
                         "time.sleep(30)"],
            })
        pool = d.WorkerPool(timeout=10)
        pool.start(workers)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not all(m.exists() for m in markers):
            time.sleep(0.02)
        mid = pool.report()
        check("two workers run concurrently and overlap",
              len(mid["overlaps"]) == 1 and not mid["all_exited"], mid)
        check("worker child ids are exposed", [c["id"] for c in mid["children"]]
              == ["child-1", "child-2"], mid["children"])
        pool.cancel()
        end = pool.report()
        pool.close_files()
        check("cancellation stops every child and reaps it",
              end["all_exited"] and end["reaped"], end)

        # Handoff sentinel also stops every worker and reports overlap.
        markers = [t / "h-started-1", t / "h-started-2"]
        workers = []
        for i, marker in enumerate(markers, 1):
            workers.append({
                "id": f"h-child-{i}",
                "argv": [sys.executable, "-B", "-c",
                         f"import time,pathlib; pathlib.Path({str(marker)!r}).write_text('1'); "
                         "time.sleep(30)"],
            })
        pool = d.WorkerPool(timeout=10)
        pool.start(workers)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not all(m.exists() for m in markers):
            time.sleep(0.02)
        handoff = t / "HANDOFF"
        handoff.write_text("ready\n")
        end = pool.wait(handoff_marker=str(handoff))
        pool.close_files()
        check("a handoff sentinel stops every running worker",
              end["all_exited"] and end["reaped"] and len(end["overlaps"]) == 1, end)

    # Shipped references tell the Antigravity dispatch route.
    dispatch_doc = (OUT / "skills" / "executing-plans" / "references" / "dispatch.md").read_text()
    stack_doc = (OUT / "skills" / "executing-plans" / "references" / "stack-routing.md").read_text()
    for phrase in ("invoke_subagent", "send_message", "manage_subagents",
                   "code-reviewer", "goal-evaluator", "general-worker",
                   "scripts/dispatch.py", "read_file"):
        check(f"Antigravity dispatch reference names {phrase}",
              phrase in dispatch_doc)
    check("stack-routing names the five Antigravity roles",
          all(r in stack_doc for r in ROLES) and "general-purpose" not in stack_doc)

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
