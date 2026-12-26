#!/usr/bin/env python3
"""A run any host's build started is drawn by every host's build.

Every build ships core's plan-state.py and plan-progress.py (the Codex and OpenCode forks
went in 3.0.0), and each writes the run to `.claude/plan-progress.json` in the project.
So a run started in one agent shows in any other opened on the same project. This test
holds that across every built copy, not the source: a host layer that forks either
script again, or moves the state file, fails here.

Each case works in a scratch repo whose plan has two tasks, one done; the bar must read
`1/2 (50%)`. Each build renders it from Claude Code's statusline stdin and from Grok's,
which carries the same `cwd` and adds `workspace.repo_root`.
"""
import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# What this suite makes, and what the programs it starts leave in the temporary folder,
# goes in one folder that is removed at exit.
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp()
atexit.register(shutil.rmtree, tempfile.tempdir, ignore_errors=True)

HERE = Path(__file__).resolve()
REPO = next((d for d in HERE.parents if (d / "core").is_dir() and (d / "hosts").is_dir()
             and (d / "build" / "build.py").is_file()), None)
BUILDS = {"claude": "plugins/claude/planning", "codex": "plugins/codex/planning",
          "grok": "plugins/grok/planning",
          "opencode": "packages/opencode",
          "antigravity": "plugins/antigravity/planning",
          "pi": "packages/pi"}
SCRIPTS = "skills/executing-plans/scripts"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
PLAN = """# Project Plan: Cross-host

## Stage 1: Bar

**Goal:** draw the bar.

### Task 1.1: First
- **Status:** [x]
- **Depends on:** none
- **Blocks:** Task 1.2
- **Dispatch:** NO
- **Test:** `true`

### Task 1.2: Second
- **Status:** [ ]
- **Depends on:** Task 1.1
- **Blocks:** none
- **Dispatch:** NO
- **Test:** `true`

### Stage 1 Gate
- [ ] `true`
"""
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", "-c", "core.hooksPath=/dev/null"]

RAN, FAILURES = [], []


def check(name, ok, why):
    RAN.append(name)
    if not ok:
        FAILURES.append(f"{name}: {why}")


def script(build, name):
    return REPO / BUILDS[build] / SCRIPTS / name


def git(*args, cwd):
    subprocess.run(GIT + list(args), cwd=cwd, check=True, capture_output=True)


def new_repo(root):
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(root)], check=True)
    (root / "docs" / "plans").mkdir(parents=True)
    (root / "docs" / "plans" / "2026-12-11-cross-plan.md").write_text(PLAN, encoding="utf-8")
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "plan", cwd=root)
    return root


def start_run(build, repo):
    """Start a run on task 1.2 with this build's plan-state.py."""
    ps = script(build, "plan-state.py")
    for rev, op, payload in (
            (0, "init", {"plan": "docs/plans/2026-12-11-cross-plan.md",
                         "source": "test", "scope": "plan"}),
            (1, "transition", {"phase": "task", "stage": 1, "task": "1.2",
                               "task_desc": "Second"})):
        r = subprocess.run([sys.executable, str(ps), op, "--repo", str(repo),
                            "--expected-revision", str(rev), "--operation-id", f"{build}-{op}"],
                           input=json.dumps(payload), capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"{build} plan-state.py {op}: {r.stdout}{r.stderr}")


def stdin_for(shape, folder):
    if shape == "claude":
        return {"cwd": str(folder), "workspace": {"current_dir": str(folder)},
                "session_id": "t"}
    return {"cwd": str(folder), "session_id": "t", "schema_version": 1, "version": "t",
            "workspace": {"current_dir": str(folder), "repo_root": str(folder)}}


def render(build, shape, folder, neutral):
    """The bar a build draws for `folder`, run from an unrelated directory."""
    r = subprocess.run([sys.executable, str(script(build, "plan-progress.py"))],
                       input=json.dumps(stdin_for(shape, folder)), capture_output=True,
                       text=True, cwd=neutral, timeout=30)
    return r.returncode, ANSI.sub("", r.stdout)


def drawn(out):
    return "1/2 (50%)" in out and "T1.2" in out


def main():
    if REPO is None:
        print("SKIP: not in the source repo; the four builds are not beside this file")
        return 0
    missing = [b for b in BUILDS if not script(b, "plan-progress.py").is_file()
               or not script(b, "plan-state.py").is_file()]
    if missing:
        print(f"FAIL: builds missing plan-progress.py or plan-state.py: {missing}")
        return 1
    tmp = Path(tempfile.mkdtemp(prefix="cross-host-"))
    neutral = tmp / "elsewhere"
    neutral.mkdir()
    try:
        # One repo per writing build; every build reads every one, in both stdin shapes.
        repos = {}
        for writer in BUILDS:
            repos[writer] = new_repo(tmp / f"run-{writer}")
            start_run(writer, repos[writer])
        misses = []
        for writer, repo in repos.items():
            for reader in BUILDS:
                for shape in ("claude", "grok"):
                    code, out = render(reader, shape, repo, neutral)
                    if code != 0 or not drawn(out):
                        misses.append(f"{writer} run, {reader} build, {shape} stdin: "
                                      f"exit {code}, {out.strip()!r}")
        code, out = render("claude", "claude", repos["codex"], neutral)
        check("a run started by codex is drawn by claude", code == 0 and drawn(out),
              f"the Claude build drew {out.strip()!r} (exit {code}) for a Codex-started run")
        check("every build draws every build's run", not misses,
              f"{len(misses)} of {len(BUILDS) ** 2 * 2} pairs missed: {misses[:4]}")

        # A run in a linked worktree shows from the main checkout.
        main_co = new_repo(tmp / "main-checkout")
        linked = tmp / "linked"
        git("worktree", "add", "-q", "-b", "side", str(linked), cwd=main_co)
        start_run("opencode", linked)
        wt_misses = []
        for reader in BUILDS:
            code, out = render(reader, "claude", main_co, neutral)
            if code != 0 or not drawn(out):
                wt_misses.append(f"{reader}: exit {code}, {out.strip()!r}")
        check("a run in a linked worktree is drawn from the main checkout", not wt_misses,
              f"from the main checkout: {wt_misses}")

        # No plan in flight: nothing at all on stdout, from every build and shape.
        empty = tmp / "empty"
        empty.mkdir()
        subprocess.run(["git", "init", "-q", "--template=", str(empty)], check=True)
        noisy = []
        for reader in BUILDS:
            for shape in ("claude", "grok"):
                code, out = render(reader, shape, empty, neutral)
                if code != 0 or out != "":
                    noisy.append(f"{reader}/{shape}: exit {code}, {out!r}")
        check("no plan in flight prints nothing", not noisy, f"printed: {noisy}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"assertions run ({len(RAN)})")
    for name in RAN:
        print(f"  - {name}")
    if FAILURES:
        print("\nFAILURES:", file=sys.stderr)
        for f in FAILURES:
            print(f"  ✗ {f}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
