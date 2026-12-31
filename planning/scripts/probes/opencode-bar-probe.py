#!/usr/bin/env python3
"""Measures whether the plan bar in OpenCode 2's TUI moves after each task or in batches.

  --live      A three-task light plan runs in the real OpenCode TUI, in tmux, in a
              throwaway HOME whose opencode.json has one `plugins` entry naming this repo's
              packages/opencode. One prompt asks the model to execute the plan with the
              executing-plans skill. Every second the probe samples four things: the bar
              on screen (count and label), the plan's `Status` lines, the run state
              (.claude/plan-progress.json) and the task commits. When every task is
              ticked and committed it samples 10 s more, then judges the recording.
                checkout  the run stays in the scratch repository
                worktree  the prompt first asks the model to make a git worktree under
                          .claude/worktrees/ and move the session into it; the probe
                          follows the newest worktree it finds
  --replay F  Judges a saved recording (the JSON --live writes), with no OpenCode and no
              model.

The verdict. A run passes when all of these hold:
  - every task is ticked and committed by the end
  - the bar was on screen
  - no two tasks are ticked in one edit (between two samples)
  - each task is ticked no later than the first sample showing the next task's commit,
    and no more than 5 s after the first sample showing its own commit
  - the label names each task after the first, in order
  - the bar's count differs from the plan's ticked count for at most 5 s at a time (the
    renderer redraws every 2 s); while a run is in flight a missing bar counts as differing
  - in the worktree case, the session moved: the recording's root is not the checkout
A commit belongs to the first task whose `Task N.M` its subject names. A tick, once seen,
counts as seen: a sample that misreads the plan cannot make it fresh again.
A run in which no run state ever appeared is `no run started`: the model never ran
`plan-state.py init`, so the bar can only draw the discovered plan's count. The label
rule is moot there; every other rule still applies (OD-2 of the plan that added it).

Isolation. Everything lives under one mktemp folder named opencode-bar.* in $TMPDIR (mode
700): the HOME, the scratch repository and its worktrees. OpenCode runs under env -i
with PATH, HOME and TERM only, and --standalone, so it starts a server of its own rather
than reaching the owner's background service. The login: the throwaway store is created
by OpenCode, then only the model's provider's `credential` rows are copied in from the
owner's store (read-only, no value printed). The store files are shredded when a case
ends, and the folder is removed (--keep leaves it, without the store). tmux runs on a
private socket.

Usage:
  opencode-bar-probe.py --live --model <provider/model> [--case checkout] [--case worktree]
                        [--evidence <dir>] [--timeout <s>] [--keep]
  opencode-bar-probe.py --replay <recording.json>
      --case      default: both, checkout first
      --evidence  where each case's recording.json, pane.txt and verdict.txt go
      --timeout   seconds a case may take before it is judged as it stands (default 1200)

Exit: 0 every case passed, 1 a case failed its verdict, 2 usage or harness error, 3 no
case failed but one's only finding is `no run started`.
"""
import argparse
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse

STALE_S = 5.0
EVERY_S = 1.0
GRACE_S = 10.0
CASES = ("checkout", "worktree")
TASK_RE = re.compile(r"\bTask (\d+\.\d+)\b")
HEAD_RE = re.compile(r"^###\s+Task\s+(\d+\.\d+)\b")
STATUS_RE = re.compile(r"^\s*-\s+\*\*Status:\*\*\s*\[(.)\]")
COUNT_RE = re.compile(r"(\d+)/(\d+) ?\(\d+%\)")
LABEL_RE = re.compile(r"▶ ?T(\d+\.\d+)")
COLUMN_GAP_RE = re.compile(r"\s{3,}")
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLAN_NAME = "docs/plans/2026-12-15-bar-light-plan.md"
PLAN = """\
# Light Plan: Bar probe — three notes
Date: 2026-12-15

**Context:** a scratch repository for a progress-bar probe. Each task writes one note file.
Review scope: none — three one-line text files, no code. The run ends at the Stage 1 Gate.

## Stage 1: Three notes

**Goal:** three note files exist.

### Task 1.1: Write note one
`notes/one.txt` holds the single line `one`.
- **Status:** [ ]
- **Depends on:** none
- **Test:** `test "$(cat notes/one.txt)" = one`
- **Red-Green max cycles:** 2

### Task 1.2: Write note two
`notes/two.txt` holds the single line `two`.
- **Status:** [ ]
- **Depends on:** Task 1.1
- **Test:** `test "$(cat notes/two.txt)" = two`
- **Red-Green max cycles:** 2

### Task 1.3: Write note three
`notes/three.txt` holds the single line `three`.
- **Status:** [ ]
- **Depends on:** Task 1.2
- **Test:** `test "$(cat notes/three.txt)" = three`
- **Red-Green max cycles:** 2

### Stage 1 Gate
- [ ] `cat notes/one.txt notes/two.txt notes/three.txt` prints one, two, three
"""
RUN = (f"Use the executing-plans skill to execute {PLAN_NAME} in this repository. "
       "The plan is the approval: run it straight through without asking me anything.")
PROMPTS = {
    "checkout": RUN,
    "worktree": ("First make a git worktree for this run at .claude/worktrees/bar-run on a new "
                 "branch bar-run, and move this session into it with the session move tool. "
                 "Then, in that worktree: " + RUN),
}


class Harness(Exception):
    pass


# --- reading what a sample holds -------------------------------------------------------

def plan_tasks(text):
    """(every task id in order, the ticked ones) from a plan's text."""
    tasks, ticked, current = [], [], None
    for line in text.splitlines():
        m = HEAD_RE.match(line)
        if m:
            current = m.group(1)
            tasks.append(current)
            continue
        m = STATUS_RE.match(line)
        if m and current:
            if m.group(1).lower() == "x":
                ticked.append(current)
            current = None
    return tasks, ticked


def parse_bar(pane):
    """{done, total, task} from the last bar on a captured screen, or None.

    The bar is the text after the last `⚙ `. OpenCode wraps it across lines in the prompt
    column, and draws other columns (key hints, a sidebar) on the same rows, so each line
    is read from the `⚙` column up to the first run of 3+ spaces, and the pieces joined.
    """
    lines = pane.splitlines()
    # OpenCode marks other rows with `⚙` too (tool calls), so the last row that reads
    # as a bar is the bar.
    for first in reversed([i for i, l in enumerate(lines) if "⚙ " in l]):
        col = lines[first].index("⚙ ")
        pieces = []
        for line in lines[first:first + 4]:
            piece = COLUMN_GAP_RE.split(line[col:].strip(), maxsplit=1)[0] if len(line) > col else ""
            if not piece:
                break
            pieces.append(piece)
        text = "".join(pieces)
        m = COUNT_RE.search(text)
        if m:
            label = LABEL_RE.search(text[m.end():])
            return {"done": int(m.group(1)), "total": int(m.group(2)),
                    "task": label.group(1) if label else None}
    return None


def commit_tasks(subjects):
    """Task ids in the order their first commit landed (subjects oldest first)."""
    seen = []
    for s in subjects:
        m = TASK_RE.search(s)
        if m and m.group(1) not in seen:
            seen.append(m.group(1))
    return seen


# --- the verdict -----------------------------------------------------------------------

NO_RUN = "no run started: no run state appeared, so the bar could draw the count but no task"


def judge(tasks, samples, case=None, root=None):
    """(passed, reasons): the rules in this file's docstring, over one recording.

    A run with no run state passes no label rule; its reasons end with NO_RUN.
    """
    reasons = []
    if not tasks or not samples:
        return False, ["the recording holds no tasks or no samples"]
    started = any(s.get("state") for s in samples)
    last = samples[-1]
    ticked_end, committed_end = set(last["ticked"]), set(last["commits"])
    if not set(tasks) <= ticked_end or not set(tasks) <= committed_end:
        reasons.append(f"the run did not finish: {len(ticked_end & set(tasks))} of {len(tasks)} ticked, "
                       f"{len(committed_end & set(tasks))} of {len(tasks)} committed by t={last['t']:.0f}s")
    if not any(s.get("bar") for s in samples):
        reasons.append("the bar was never on screen")

    ticked_at, committed_at, label_at = {}, {}, {}
    previous = set()
    for s in samples:
        now = set(s["ticked"])
        fresh = sorted(now - previous)
        if len(fresh) >= 2:
            reasons.append(f"Tasks {', '.join(fresh)} were ticked in one edit (by t={s['t']:.0f}s)")
        for t in fresh:
            ticked_at.setdefault(t, s["t"])
        previous |= now
        for t in s["commits"]:
            committed_at.setdefault(t, s["t"])
        bar = s.get("bar")
        if bar and bar.get("task"):
            label_at.setdefault(bar["task"], s["t"])

    for a, b in zip(tasks, tasks[1:]):
        if b in committed_at and (a not in ticked_at or ticked_at[a] > committed_at[b]):
            when = f"at t={ticked_at[a]:.0f}s" if a in ticked_at else "never"
            reasons.append(f"Task {a} was ticked {when}, after Task {b}'s commit at t={committed_at[b]:.0f}s")
    for t in tasks:
        if t in committed_at and t in ticked_at and ticked_at[t] - committed_at[t] > STALE_S:
            reasons.append(f"Task {t} was ticked at t={ticked_at[t]:.0f}s, "
                           f"{ticked_at[t] - committed_at[t]:.0f}s after its own commit")

    order = -1.0
    for t in (tasks[1:] if started else []):
        if t not in label_at:
            reasons.append(f"the label never named Task {t}")
        elif label_at[t] < order:
            reasons.append(f"the label named Task {t} before the task ahead of it")
        else:
            order = label_at[t]

    start = None
    worst = None
    for s in samples:
        bar, state = s.get("bar"), s.get("state")
        running = bool(state) and state.get("disposition") != "complete"
        off = (bar is not None and bar["done"] != len(s["ticked"])) or (running and bar is None)
        if off and start is None:
            start = s
        elif not off and start is not None:
            worst = max(worst or (0, start), (s["t"] - start["t"], start), key=lambda x: x[0])
            start = None
    if start is not None:
        worst = max(worst or (0, start), (last["t"] - start["t"], start), key=lambda x: x[0])
    if worst and worst[0] > STALE_S:
        s = worst[1]
        shown = s["bar"]["done"] if s.get("bar") else "nothing"
        reasons.append(f"the bar showed an old count for {worst[0]:.0f}s from t={s['t']:.0f}s "
                       f"(it showed {shown} while the plan had {len(s['ticked'])} ticked)")
    if case == "worktree" and isinstance(root, str) and "/.claude/worktrees/" not in root.replace("\\", "/") + "/":
        reasons.append("the session never moved into a worktree")
    if not started:
        reasons.append(NO_RUN)
    return not reasons, reasons


def outcome(passed, reasons):
    """0 passed, 3 the only finding is NO_RUN, 1 anything else."""
    if passed:
        return 0
    return 3 if reasons == [NO_RUN] else 1


def report(case, passed, reasons):
    head = {0: "PASS — the bar moved after every task", 3: "NO RUN STARTED — a residual, not a bar fault",
            1: "FAIL"}[outcome(passed, reasons)]
    lines = [f"{case}: {head}"] + [f"  - {r}" for r in reasons]
    return "\n".join(lines)


# --- live ------------------------------------------------------------------------------

def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def git(root, *args):
    return run(["git", "-C", root, "-c", "core.hooksPath=/dev/null", *args])


def make_workspace(ws):
    if git(os.path.dirname(ws), "init", "-q", "--template=", "-b", "run", ws).returncode:
        raise Harness("git init failed")
    os.makedirs(os.path.join(ws, "docs", "plans"))
    with open(os.path.join(ws, PLAN_NAME), "w") as fh:
        fh.write(PLAN)
    with open(os.path.join(ws, ".gitignore"), "w") as fh:
        fh.write(".claude/\n")
    if git(ws, "add", "-A").returncode or git(ws, "-c", "user.name=probe", "-c", "user.email=probe@invalid",
                                             "commit", "-q", "-m", "Bar probe plan").returncode:
        raise Harness("the scratch commit failed")
    git(ws, "config", "user.name", "probe")
    git(ws, "config", "user.email", "probe@invalid")


def host_env(home):
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home, "TERM": "xterm-256color"}


def store_files(home):
    db = os.path.join(home, ".local", "share", "opencode", "opencode.db")
    return [db, db + "-wal", db + "-shm"]


def copy_login(home, provider):
    """OpenCode creates the throwaway store; then the provider's credential rows, no others."""
    src = os.path.expanduser("~/.local/share/opencode/opencode.db")
    if not os.access(src, os.R_OK):
        raise Harness(f"no OpenCode store at {src}")
    old = os.umask(0o077)
    try:
        run(["opencode", "session", "list", "--standalone"], cwd=home, env=host_env(home), timeout=120)
    finally:
        os.umask(old)
    dst = store_files(home)[0]
    if not os.path.isfile(dst):
        raise Harness("OpenCode did not create the throwaway store")
    s = sqlite3.connect("file:" + urllib.parse.quote(os.path.abspath(src)) + "?mode=ro", uri=True)
    try:
        cols = [r[1] for r in s.execute("pragma table_info(credential)")]
        rows = s.execute("select * from credential where integration_id = ?", (provider,)).fetchall() if cols else []
    finally:
        s.close()
    if not rows:
        raise Harness(f"no login for {provider} in the owner's OpenCode store")
    d = sqlite3.connect(dst)
    try:
        have = {r[1] for r in d.execute("pragma table_info(credential)")}
        for r in rows:
            keep = [(c, v) for c, v in zip(cols, r) if c in have]
            d.execute("insert or replace into credential (%s) values (%s)" % (
                ", ".join(c for c, _ in keep), ", ".join("?" * len(keep))), [v for _, v in keep])
        d.commit()
    finally:
        d.close()


def wait_gone(home, seconds=10):
    """Wait until no process whose environment holds HOME=<home> is left (OpenCode and
    the server it started), so nothing writes into the folder as it is removed."""
    mark = f"HOME={home}".encode() + b"\0"
    end = time.time() + seconds
    while time.time() < end:
        alive = False
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open(f"/proc/{pid}/environ", "rb") as fh:
                    if mark in fh.read() + b"\0":
                        alive = True
                        break
            except OSError:
                continue
        if not alive:
            return
        time.sleep(0.2)


def exit_on_signals():
    """SIGTERM and SIGHUP raise SystemExit, so every `finally` runs: the login store is
    shredded and tmux stopped when a caller's timeout or a cancel ends the probe."""
    def handler(signum, _frame):
        raise SystemExit(128 + signum)
    for s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, handler)


def drop_login(home):
    for f in store_files(home):
        if os.path.exists(f):
            run(["shred", "-u", f])
            if os.path.exists(f):
                os.remove(f)


class Tmux:
    def __init__(self, name):
        self.base = ["tmux", "-L", name]

    def __call__(self, *args):
        return run(self.base + list(args))

    def pane(self):
        r = self("capture-pane", "-p", "-t", "run")
        return r.stdout if r.returncode == 0 else ""

    def wait_for(self, text, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if text in self.pane():
                return True
            time.sleep(0.5)
        return False

    def kill(self):
        self("kill-server")


def run_root(ws):
    """The newest worktree other than ws (by when it was made), or ws."""
    r = git(ws, "worktree", "list", "--porcelain")
    roots = [l[len("worktree "):] for l in r.stdout.splitlines() if l.startswith("worktree ")]
    others = [p for p in roots if os.path.realpath(p) != os.path.realpath(ws) and os.path.isdir(p)]
    return max(others, key=lambda p: os.stat(p).st_ctime) if others else ws


def take_sample(t, root, pane):
    try:
        with open(os.path.join(root, PLAN_NAME), encoding="utf-8") as fh:
            _, ticked = plan_tasks(fh.read())
    except OSError:
        ticked = []
    state = None
    try:
        with open(os.path.join(root, ".claude", "plan-progress.json"), encoding="utf-8") as fh:
            raw = json.load(fh)
        state = {k: raw.get(k) for k in ("phase", "task", "disposition")}
    except (OSError, ValueError):
        pass
    subjects = git(root, "log", "--reverse", "--format=%s").stdout.splitlines()
    return {"t": round(t, 1), "bar": parse_bar(pane), "ticked": ticked, "state": state,
            "commits": commit_tasks(subjects)}


def live_case(case, model, evidence, timeout, keep):
    scratch = tempfile.mkdtemp(prefix="opencode-bar.", dir=os.environ.get("TMPDIR") or None)
    os.chmod(scratch, 0o700)
    home, ws = os.path.join(scratch, "home"), os.path.join(scratch, "ws")
    tmux = Tmux(f"opencode-bar-{os.getpid()}-{case}")
    out = os.path.join(evidence, case)
    os.makedirs(out, exist_ok=True)
    mask = lambda s: s.replace(scratch, "$SCRATCH")
    try:
        os.makedirs(os.path.join(home, ".config", "opencode"))
        make_workspace(ws)
        with open(os.path.join(home, ".config", "opencode", "opencode.json"), "w") as fh:
            json.dump({"$schema": "https://opencode.ai/config.json",
                       "plugins": [os.path.join(REPO, "packages", "opencode")], "model": model}, fh)
        copy_login(home, model.split("/", 1)[0])
        env = " ".join(f"{k}='{v}'" for k, v in host_env(home).items())
        if tmux("new-session", "-d", "-s", "run", "-x", "200", "-y", "50", "-c", ws,
                f"env -i {env} opencode --standalone").returncode:
            raise Harness("tmux could not start OpenCode")
        if not tmux.wait_for("Ask anything", 60):
            raise Harness("the OpenCode prompt did not appear within 60 s")
        tmux("send-keys", "-t", "run", "-l", PROMPTS[case])
        time.sleep(0.5)
        tmux("send-keys", "-t", "run", "Enter")
        tasks, _ = plan_tasks(PLAN)
        samples, begun, done_at, pane, root = [], time.time(), None, "", ws
        while True:
            t = time.time() - begun
            root = run_root(ws)
            pane = tmux.pane()
            s = take_sample(t, root, pane)
            samples.append(s)
            if done_at is None and set(tasks) <= set(s["ticked"]) and set(tasks) <= set(s["commits"]):
                done_at = t
            if (done_at is not None and t - done_at >= GRACE_S) or t >= timeout:
                break
            time.sleep(max(0.0, EVERY_S - (time.time() - begun - t)))
        passed, reasons = judge(tasks, samples, case, mask(root))
        with open(os.path.join(out, "recording.json"), "w") as fh:
            json.dump({"case": case, "model": model, "root": mask(root), "tasks": tasks, "samples": samples},
                      fh, indent=1)
        with open(os.path.join(out, "pane.txt"), "w") as fh:
            fh.write(mask(pane))
        text = report(case, passed, reasons)
        with open(os.path.join(out, "verdict.txt"), "w") as fh:
            fh.write(text + "\n")
        print(text)
        return outcome(passed, reasons)
    finally:
        tmux.kill()
        wait_gone(home)
        drop_login(home)
        if keep:
            print(f"{case}: kept {scratch} (the login store removed)")
        else:
            shutil.rmtree(scratch, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description="the OpenCode bar probe (see the file's docstring)")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--replay")
    ap.add_argument("--case", action="append", choices=CASES)
    ap.add_argument("--model")
    ap.add_argument("--evidence")
    ap.add_argument("--timeout", type=float, default=1200.0)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)
    if bool(a.live) == bool(a.replay):
        ap.error("give exactly one of --live and --replay")
    if a.replay:
        try:
            with open(a.replay, encoding="utf-8") as fh:
                rec = json.load(fh)
            tasks, samples = rec["tasks"], rec["samples"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"opencode-bar-probe: cannot read {a.replay}: {e}", file=sys.stderr)
            return 2
        passed, reasons = judge(tasks, samples, rec.get("case"), rec.get("root"))
        print(report(rec.get("case", "replay"), passed, reasons))
        return outcome(passed, reasons)
    if not a.model or "/" not in a.model:
        ap.error("--live needs --model <provider/model>")
    for tool in ("opencode", "tmux", "git", "shred"):
        if not shutil.which(tool):
            print(f"opencode-bar-probe: {tool} is required", file=sys.stderr)
            return 2
    evidence = a.evidence or tempfile.mkdtemp(prefix="bar-evidence.")
    print(f"opencode-bar-probe {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} "
          f"{run(['opencode', '--version']).stdout.strip()} model={a.model} evidence={evidence}")
    exit_on_signals()
    results = []
    try:
        for case in a.case or list(CASES):
            results.append(live_case(case, a.model, evidence, a.timeout, a.keep))
    except Harness as e:
        print(f"opencode-bar-probe: {e}", file=sys.stderr)
        return 2
    return 1 if 1 in results else 3 if 3 in results else 0


if __name__ == "__main__":
    sys.exit(main())
