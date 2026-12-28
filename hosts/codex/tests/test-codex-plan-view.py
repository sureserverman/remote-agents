#!/usr/bin/env python3
"""The plan as a Markdown file for Codex's sidebar: plugins/codex/planning/scripts/plan_view_file.py.

Driven on the built plugin, over what the renderer the build ships beside it prints for
scratch projects. The cache folder is a scratch one, named by XDG_CACHE_HOME.
"""
import atexit
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp()
atexit.register(shutil.rmtree, tempfile.tempdir, ignore_errors=True)
sys.dont_write_bytecode = True

HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "core").is_dir() and (d / "hosts").is_dir())
PLUGIN = REPO / "plugins" / "codex" / "planning"
SCRIPT = PLUGIN / "scripts" / "plan_view_file.py"
PLAN_STATE = PLUGIN / "skills" / "executing-plans" / "scripts" / "plan-state.py"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", "-c", "core.hooksPath=/dev/null"]
HOSTILE = "Read [x](http://a) and <b> *now* `code` &amp; a_b_c"
RAN, FAILURES = [], []


def check(name, ok, why):
    RAN.append(name)
    if not ok:
        FAILURES.append(f"{name}: {why}")


def task(tid, title, mark):
    return f"### Task {tid}: {title}\n- **Status:** [{mark}]\n- **Test:** `true`\n\n"


def plan(title, master=""):
    return (f"# Project Plan: {title}\n{master}\n## Stage 1: Draw\n\n**Goal:** draw.\n\n"
            + task("1.1", "First", "x") + task("1.2", "Second", "~") + task("1.3", HOSTILE, " ")
            + task("1.4", "Fourth", " ") + "### Stage 1 Gate\n- [x] `true`\n- [ ] `true`\n\n"
            "## Stage 2: Ship\n\n**Goal:** ship.\n\n" + task("2.1", "Last", " ")
            + "### Stage 2 Gate\n- [ ] `true`\n")


def project(where, files, run=None):
    """A git repo holding `files` as plans; with `run`, that plan is being executed on Task 1.4."""
    plans = where / "docs" / "plans"
    plans.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(where)], check=True)
    for name, body in files.items():
        (plans / name).write_text(body)
    subprocess.run(GIT + ["add", "-A"], cwd=where, check=True)
    subprocess.run(GIT + ["commit", "-q", "--allow-empty", "-m", "plans"], cwd=where, check=True)
    for rev, (op, payload) in enumerate([
            ("init", {"plan": f"docs/plans/{run}", "source": "test", "scope": "plan"}),
            ("transition", {"phase": "task", "stage": 1, "task": "1.4", "task_desc": "Fourth"})] if run else []):
        subprocess.run([sys.executable, str(PLAN_STATE), op, "--repo", str(where), "--expected-revision", str(rev),
                        "--operation-id", op], input=json.dumps(payload), capture_output=True, text=True, check=True)
    return where


def main():
    if not SCRIPT.is_file():
        print(f"FAIL: {SCRIPT} is missing; build the codex host first")
        return 1
    tmp = Path(tempfile.mkdtemp())
    # The owner's records resolver, if one is configured, must not move these plans.
    os.environ.pop("XDG_CONFIG_HOME", None)
    os.environ["HOME"] = str(tmp / "home")
    os.environ["XDG_CACHE_HOME"] = str(tmp / "cache")
    spec = importlib.util.spec_from_file_location("plan_view_file", SCRIPT)
    view = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(view)

    def cli(cwd, **env):
        return subprocess.run([sys.executable, str(SCRIPT), "--cwd", str(cwd)], capture_output=True, text=True,
                              cwd=tmp, env=dict(os.environ, **env))

    one = project(tmp / "one", {"2026-12-28-view-plan.md": plan("View")}, "2026-12-28-view-plan.md")
    r = cli(one)
    path = Path(r.stdout.rstrip("\n"))
    check("run as a script it writes the file, in a cache folder it creates, and prints its path",
          r.returncode == 0 and path.is_file() and path.name == "plan-view.md"
          and path.parent.parent == tmp / "cache" / "staged-planning" / "plan-view",
          f"exit {r.returncode}, stdout {r.stdout!r}, stderr {r.stderr!r}")
    if FAILURES:
        print("\n".join(FAILURES), file=sys.stderr)
        return 1
    text = path.read_text()
    lines = text.splitlines()
    check("the row of the plan in flight is in a code block, as the bar draws it",
          lines[0].startswith("```") and lines[1].startswith("⚙ ") and "1/5 (20%)" in lines[1] and lines[2] == "```", text)
    check("a heading per stage with its gate count",
          [l for l in lines if l.startswith("## ")] == ["## Stage 1 — Draw · gate 1/2", "## Stage 2 — Ship · gate 0/1"], text)
    check("a line per task with its mark; the run's task alone is bold with ▶",
          "- ✔ 1.1 First" in lines and "- ◐ 1.2 Second" in lines and "- **▶ ○ 1.4 Fourth**" in lines
          and "- ○ 2.1 Last" in lines and text.count("▶ ○") == 1
          and [l for l in lines if l.startswith("- **")] == ["- **▶ ○ 1.4 Fourth**"], text)
    hostile = next((l for l in lines if "1.3" in l and l.startswith("- ")), "")
    bare = [c for i, c in enumerate(hostile) if c in "[]<>*`&_" and hostile[i - 1] != "\\"]
    check("Markdown and HTML in a title are escaped, so they draw as that text",
          not bare and hostile.replace("\\", "") == "- ○ 1.3 " + HOSTILE, hostile)
    check("the last line says when the view follows the run, and names /statusline",
          "Plan progress" in lines[-1] and "/statusline" in lines[-1], lines[-1])

    doc = view.document_for(str(one))
    before = path.stat().st_mtime_ns
    os.utime(path, ns=(before - 10**9, before - 10**9))
    again = view.write_view(str(one), doc)
    check("the same document written again leaves the file alone",
          str(again) == str(path) and path.stat().st_mtime_ns == before - 10**9, f"{again}, mtime moved")
    p = one / "docs/plans/2026-12-28-view-plan.md"
    p.write_text(p.read_text().replace("Fourth\n- **Status:** [ ]", "Fourth\n- **Status:** [x]"))
    view.write_view(str(one / "docs"), view.document_for(str(one)))
    check("a tick shows, written from a subfolder to the same file", "✔ 1.4 Fourth" in path.read_text(), path.read_text())

    subs = ["2026-12-28-big-sub-01-first-plan.md", "2026-12-28-big-sub-02-second-plan.md"]
    master = "2026-12-28-big-master-plan.md"
    entries = "".join(f"### Sub-plan {n}: Part {n}\n- **Plan:** [{f}]({f})\n- **Status:** [ ]\n- **Depends on:** none\n"
                      f"- **Gate:** `true`\n\n" for n, f in enumerate(subs + ["2026-12-28-big-sub-03-gone-plan.md"], 1))
    files = {f: plan(f"Part {n}", f"\nMaster: [{master}]({master})\n") for n, f in enumerate(subs, 1)}
    files[master] = "# Master Plan: Big\n\n## Sub-plans\n\n" + entries
    for name, run in (("big", subs[1]), ("idle", None)):
        two = project(tmp / name, files, run)
        text = view.view_markdown(view.document_for(str(two)))
        rows = [l for l in text.splitlines() if " Part " in l and l.startswith("- ")]
        check(f"a master's file lists every register entry and a sub-plan's stages ({name})",
              "## Sub-plans 0/3 done" in text and len(rows) == 3 and "1/5" in rows[0]
              and "plan not found" in rows[2] and "## Stage 1 — Draw" in text, text)
    check("two projects get two paths", view.view_path(str(one)) != view.view_path(str(tmp / "big")), "one path for both")

    none = project(tmp / "none", {})
    text = view.view_markdown(view.document_for(str(none)))
    check("no plan in flight says so", text.splitlines()[0] == "No plan in flight.", text)
    bare_dir = tmp / "bare"
    bare_dir.mkdir()
    check("a folder outside git gets a path too", cli(bare_dir).returncode == 0, "no path")

    victim = tmp / "victim"
    victim.write_text("keep")
    path.unlink()
    path.symlink_to(victim)
    view.write_view(str(one), doc)
    check("a symlink at the file's path is replaced, never written through",
          victim.read_text() == "keep" and not path.is_symlink() and "Stage 1" in path.read_text(), "written through")
    victim.write_text(path.read_text())
    path.unlink()
    path.symlink_to(victim)
    view.write_view(str(one), doc)
    check("a symlink to a file with the same text is replaced as well", not path.is_symlink(), "still a symlink")
    check("nothing but the file is left in its folder", os.listdir(path.parent) == ["plan-view.md"], os.listdir(path.parent))

    r = cli(one, XDG_CACHE_HOME=str(victim))
    os.environ["XDG_CACHE_HOME"] = str(victim)
    got = view.write_view(str(one), doc)
    check("a cache folder that cannot be written gives None, and one line on stderr from the script",
          got is None and r.returncode == 1 and r.stdout == "" and len(r.stderr.splitlines()) == 1,
          f"{got!r}, exit {r.returncode}, stderr {r.stderr!r}")
    os.environ["XDG_CACHE_HOME"] = "relative"
    check("a relative XDG_CACHE_HOME is ignored",
          str(view.view_path(str(one))).startswith(str(tmp / "home" / ".cache" / "staged-planning")), view.view_path(str(one)))

    print(f"assertions run ({len(RAN)})")
    for n in RAN:
        print(f"  - {n}")
    if FAILURES:
        print("\nFAILURES:", file=sys.stderr)
        for f in FAILURES:
            print(f"  ✗ {f}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
