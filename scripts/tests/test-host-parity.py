#!/usr/bin/env python3
"""Fixture tests for scripts/check-host-parity.py.

The parity sweep is what turns a stale package, a dropped skill, an empty probe or a
missing CI step into a failing check. A sweep that only ever passes proves nothing, so
each case below plants one failure in a throwaway copy of the tree and asserts that the
sweep refuses it for that reason:

  * the clean working tree passes, and a committed copy passes --committed;
  * a removed host declaration fails;
  * a stale built tree fails;
  * a template whose version placeholder was replaced by a literal fails;
  * a lost skill in a build fails;
  * a changed matrix file fails;
  * a vacuous probe (a file with no checks) fails;
  * a missing evidence note on a new host cell fails;
  * a CI file with no --committed parity command fails.

Fixture copies use a throwaway git repository so build.py can list tracked sources.
No host binary is required: fixture runs put /usr/bin:/bin on PATH, so qualify
--check-built is honestly reported as not checked there; the clean-tree case runs with
the caller's PATH and exercises it when agy/pi are installed.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = HERE.parents[2]
SCRIPT = REPO / "scripts" / "check-host-parity.py"
IGNORE = shutil.ignore_patterns(".git", ".claude", "evidence", "proof",
                                "__pycache__", "node_modules")
FAILS = []
BASE = None
WORK = None


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                   env=env)


def make_base():
    global BASE, WORK
    WORK = tempfile.TemporaryDirectory(prefix="host-parity-test-")
    BASE = Path(WORK.name) / "base"
    shutil.copytree(REPO, BASE, ignore=IGNORE, symlinks=True)
    git(BASE, "init", "-q", "--template=")
    git(BASE, "config", "core.hooksPath", "/dev/null")
    git(BASE, "add", "-A")
    git(BASE, "commit", "-qm", "fixture base")


def fixture_case():
    d = tempfile.TemporaryDirectory(prefix="host-parity-case-")
    root = Path(d.name) / "repo"
    shutil.copytree(BASE, root, symlinks=True)
    return d, root


def minimal_path():
    git_dir = os.path.dirname(shutil.which("git") or "/usr/bin/git")
    return ":".join(dict.fromkeys([git_dir, "/usr/bin", "/bin"]))


def run_parity(root, *args, minimal=True):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    if minimal:
        env["PATH"] = minimal_path()
    return subprocess.run(
        [sys.executable, "-B", str(root / "scripts" / "check-host-parity.py"), *args],
        cwd=str(root), env=env, capture_output=True, text=True, timeout=180)


def expect_exit(r, code, *needles):
    assert r.returncode == code, (
        f"exit {r.returncode}, want {code}\nstdout:\n{r.stdout}\nstderr:\n{r.stderr}")
    text = r.stdout + r.stderr
    for needle in needles:
        assert needle.lower() in text.lower(), f"{needle!r} not in output:\n{text}"


def mutate_and_expect(mutator, *needles):
    d, root = fixture_case()
    try:
        mutator(root)
        r = run_parity(root)
        expect_exit(r, 1, *needles)
    finally:
        d.cleanup()


def clean_working_tree():
    check("the parity script exists", SCRIPT.is_file(), str(SCRIPT))
    if not SCRIPT.is_file():
        return
    r = run_parity(REPO, minimal=False)
    expect_exit(r, 0, "78 feature cells", "26 new")
    check("clean working tree passes the full sweep", "0 problem(s)" in r.stdout,
          r.stdout + r.stderr)


def clean_committed_fixture():
    if not SCRIPT.is_file():
        check("--committed on a clean committed tree passes", False, "script missing")
        return
    d, root = fixture_case()
    try:
        r = run_parity(root, "--committed")
        expect_exit(r, 0, "0 problem(s)")
        check("--committed on a clean committed fixture passes", True)
    finally:
        d.cleanup()


def removed_host():
    def mutate(root):
        (root / "hosts" / "antigravity" / "host.yaml").unlink()
    mutate_and_expect(mutate, "missing host", "antigravity")
    if SCRIPT.is_file():
        check("a removed host declaration fails", True)


def stale_tree():
    def mutate(root):
        p = root / "plugins" / "antigravity" / "planning" / "skills" / "backlog" / "SKILL.md"
        p.write_text(p.read_text(encoding="utf-8") + "\nstale local edit\n", encoding="utf-8")
    mutate_and_expect(mutate, "stale")
    if SCRIPT.is_file():
        check("a stale built tree fails", True)


def mismatched_template():
    def mutate(root):
        p = root / "hosts" / "pi" / "add" / "package.json.tmpl"
        version = (root / "VERSION").read_text(encoding="utf-8").strip()
        p.write_text(p.read_text(encoding="utf-8").replace("{{VERSION}}", version),
                     encoding="utf-8")
    mutate_and_expect(mutate, "TEMPLATE")
    if SCRIPT.is_file():
        check("a template with a literal version instead of {{VERSION}} fails", True)


def lost_skill():
    def mutate(root):
        p = root / "packages" / "pi" / "skills" / "honest-gates" / "SKILL.md"
        p.unlink()
    mutate_and_expect(mutate, "missing skill", "honest-gates")
    if SCRIPT.is_file():
        check("a lost skill in a built tree fails", True)


def changed_matrix():
    def mutate(root):
        p = root / "docs" / "host-matrix.md"
        p.write_text(p.read_text(encoding="utf-8") + "\n<!-- hand edit -->\n",
                     encoding="utf-8")
    mutate_and_expect(mutate, "host-matrix", "stale")
    if SCRIPT.is_file():
        check("a changed matrix fails", True)


def vacuous_probe():
    def mutate(root):
        empty = root / "hosts" / "pi" / "tests" / "test-vacuous.py"
        empty.write_text("print('nothing checked')\n", encoding="utf-8")
        hy = root / "hosts" / "pi" / "host.yaml"
        text = hy.read_text(encoding="utf-8")
        text = text.replace("probe: test-view.py — /plan-view opens the plan-view overlay",
                            "probe: test-vacuous.py — /plan-view opens the plan-view overlay")
        hy.write_text(text, encoding="utf-8")
    mutate_and_expect(mutate, "vacuous probe")
    if SCRIPT.is_file():
        check("a vacuous probe fails", True)


def missing_evidence():
    def mutate(root):
        hy = root / "hosts" / "pi" / "host.yaml"
        text = hy.read_text(encoding="utf-8")
        needle = "    note: 'probe: test-view.py — /plan-view opens"
        start = text.index(needle)
        end = text.index("\n", start)
        hy.write_text(text[:start] + text[end + 1:], encoding="utf-8")
    mutate_and_expect(mutate, "missing evidence", "pi/commands")
    if SCRIPT.is_file():
        check("a new cell with no evidence note fails", True)


def unwired_ci_command():
    def mutate(root):
        ci = root / ".github" / "workflows" / "ci.yml"
        text = ci.read_text(encoding="utf-8")
        line = "run: python3 scripts/check-host-parity.py --committed"
        assert line in text, text
        ci.write_text(text.replace(line, "run: python3 -c 'pass'"), encoding="utf-8")
    mutate_and_expect(mutate, "ci.yml", "check-host-parity.py --committed")
    if SCRIPT.is_file():
        check("a CI file with no --committed parity command fails", True)


def main():
    make_base()
    try:
        clean_working_tree()
        clean_committed_fixture()
        for fn, label in (
                (removed_host, "removed host"),
                (stale_tree, "stale tree"),
                (mismatched_template, "mismatched template"),
                (lost_skill, "lost skill"),
                (changed_matrix, "changed matrix"),
                (vacuous_probe, "vacuous probe"),
                (missing_evidence, "missing evidence"),
                (unwired_ci_command, "unwired CI command")):
            if not SCRIPT.is_file():
                check(label, False, "parity script missing")
                continue
            fn()
    finally:
        if WORK is not None:
            WORK.cleanup()
    print()
    if FAILS:
        print(f"FAIL: {len(FAILS)} case(s) failed:", file=sys.stderr)
        for f in FAILS:
            print(f"  - {f}", file=sys.stderr)
        return 1
    print("OK — all host parity cases passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
