"""The bed the plan-pane probes share: a scratch repo with a run in flight, and a tmux screen.

Used by opencode-panel-probe.py, pi-probe.py --case pane and codex-sidebar-probe.py. The
plan has two tasks, the first done and the run on the second, so a pane that works shows
`Stage 1`, `✔` beside First and `○` beside Second, and a tick turns the second mark over.
"""
import json
import os
import re
import subprocess
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PLAN_NAME = "docs/plans/2026-12-28-pane-probe-plan.md"
PLAN = """\
# Project Plan: Pane probe

## Stage 1: Draw the pane

**Goal:** draw the pane.

### Task 1.1: First thing
- **Status:** [x]
- **Depends on:** none
- **Blocks:** Task 1.2
- **Dispatch:** NO
- **Test:** `true`

### Task 1.2: Second thing
- **Status:** [ ]
- **Depends on:** Task 1.1
- **Blocks:** none
- **Dispatch:** NO
- **Test:** `true`

### Stage 1 Gate
- [ ] `true`
"""
# A second stage longer than any screen here, for the cases that scroll.
LONG = "\n## Stage 2: Scroll\n" + "".join(
    f"\n### Task 2.{n}: Far thing {n:02d}\n- **Status:** [ ]\n- **Test:** `true`\n" for n in range(1, 61))


class BedError(Exception):
    """The bed itself could not be made; never a finding about the host."""


def repo(where, plan=True, more="", name=PLAN_NAME):
    """A git repo at `where`; with `plan`, a run on Task 1.2 started by plan-state.py. `more` ends the plan
    and `name` is its path."""
    where = Path(where)
    where.mkdir(parents=True)

    def git(*args):
        r = subprocess.run(["git", "-C", str(where), "-c", "core.hooksPath=/dev/null", "-c", "user.name=probe",
                            "-c", "user.email=probe@invalid", *args], capture_output=True, text=True)
        if r.returncode:
            raise BedError(f"git {args[0]} failed: {r.stderr.strip()[-200:]}")

    git("init", "-q", "--template=", "-b", "run")
    (where / ".gitignore").write_text(".claude/\n")
    if plan:
        (where / name).parent.mkdir(parents=True)
        (where / name).write_text(PLAN + more)
    git("add", "-A")
    git("commit", "-q", "-m", "probe")
    if plan:
        state = REPO / "core/skills/executing-plans/scripts/plan-state.py"
        for rev, (op, payload) in enumerate([
                ("init", {"plan": name, "source": "pane probe", "scope": "plan"}),
                ("transition", {"phase": "task", "stage": 1, "task": "1.2", "task_desc": "Second thing"})]):
            r = subprocess.run(["python3", str(state), op, "--repo", str(where), "--expected-revision", str(rev),
                                "--operation-id", f"probe-{rev}"], input=json.dumps(payload),
                               capture_output=True, text=True)
            if r.returncode:
                raise BedError(f"plan-state.py {op} failed: {(r.stderr or r.stdout).strip()[-200:]}")
    return where


def tick(where):
    """Marks Task 1.2 done in the scratch plan, as an executor does."""
    p = Path(where) / PLAN_NAME
    p.write_text(p.read_text().replace("- **Status:** [ ]", "- **Status:** [x]", 1))


class Screen:
    """One program in tmux on a private socket, `cols` wide."""

    def __init__(self, name, argv, cwd, env, cols=170, rows=45):
        self.base = ["tmux", "-L", f"{name}-{os.getpid()}", "-f", "/dev/null"]
        pairs = [f"{k}={v}" for k, v in env.items()]
        r = subprocess.run([*self.base, "new-session", "-d", "-s", "run", "-x", str(cols), "-y", str(rows),
                            "-c", str(cwd), "env", "-i", *pairs, *map(str, argv)], capture_output=True, text=True)
        if r.returncode:
            raise BedError(f"tmux: {r.stderr.strip()}")

    def _tmux(self, *args):
        return subprocess.run([*self.base, *args], capture_output=True, text=True)

    def text(self):
        return self._tmux("capture-pane", "-p", "-t", "run").stdout

    def keys(self, *names):
        for n in names:
            self._tmux("send-keys", "-t", "run", n)
            time.sleep(0.2)

    def type(self, text):
        self._tmux("send-keys", "-t", "run", "-l", text)
        time.sleep(0.4)

    def erase(self, count):
        self._tmux("send-keys", "-t", "run", "-N", str(count), "BSpace")
        time.sleep(0.3)

    def slash(self, command):
        """Types `/command`, lets the host's completion list settle, and runs it."""
        self.type("/" + command)
        time.sleep(0.8)
        self.keys("Enter")

    def click(self, text):
        """A left click in the middle of the first `text` on the screen; False when it is not there.

        The bytes are what a terminal sends a program that asked for the mouse (SGR, 1-based)."""
        for row, line in enumerate(self.text().splitlines(), 1):
            if text in line:
                at = f"{line.index(text) + len(text) // 2 + 1};{row}"
                for end in "Mm":
                    self._tmux("send-keys", "-t", "run", "-H", *(f"{ord(c):02x}" for c in f"\x1b[<0;{at}{end}"))
                    time.sleep(0.1)
                return True
        return False

    def until(self, test, seconds):
        """The first screen `test` accepts within `seconds`, or None. `test` is text or a function."""
        want = test if callable(test) else (lambda s: test in s)
        end = time.time() + seconds
        while True:
            s = self.text()
            if want(s):
                return s
            if time.time() > end:
                return None
            time.sleep(0.25)

    def close(self):
        self._tmux("kill-server")


def column(screen, text):
    """The column `text` first starts on, or -1."""
    for line in screen.splitlines():
        if text in line:
            return line.index(text)
    return -1


def mark(screen, title):
    """The mark (`✔`, `◐`, `○`) on the pane's row for the task called `title`, or None."""
    m = re.search(r"([✔◐○]) \S+ " + re.escape(title), screen)
    return m.group(1) if m else None


class Checks:
    """Prints each check as it is made, with the screen under one that fails."""

    def __init__(self):
        self.failed = 0

    def __call__(self, ok, what, screen=None):
        print(("ok   " if ok else "FAIL ") + what, flush=True)
        if not ok:
            self.failed += 1
            if screen is not None:
                print("--- screen ---\n" + "\n".join(l.rstrip() for l in screen.splitlines() if l.strip())
                      + "\n--- end ---", flush=True)
        return bool(ok)
