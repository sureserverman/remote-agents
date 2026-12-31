#!/usr/bin/env python3
"""Fixture tests for scripts/probes/opencode-bar-probe.py's verdict.

Synthetic recordings of a three-task run, one sample a second, judged with --replay (no
OpenCode, no model). A run where each task is ticked before the next one's commit, the
bar counts with the plan and the label names each next task passes. Three ways of showing
the bar late fail, each for its own reason: several tasks ticked in one edit, a label that
never moves, a bar that shows an old count for more than 5 seconds. The screen parser is
checked on a pane captured from OpenCode 2.5.1, the bar wrapped across three lines. Every
sample here is invented. Stdlib only.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "probes", "opencode-bar-probe.py")
TASKS = ["1.1", "1.2", "1.3"]
FAILURES = []


def check(cond, msg, detail=""):
    print(f"  {'ok' if cond else 'FAIL'}: {msg}")
    if not cond:
        FAILURES.append(msg)
        if detail:
            print(f"        | {str(detail)[:600]}")


def sample(t, ticked, commits, label, shown=None, state=True):
    """One sample: the plan's ticked tasks, the task commits so far, the run state's task,
    and the bar on screen (by default it counts what the plan has)."""
    done = len(ticked) if shown is None else shown
    return {
        "t": float(t),
        "bar": {"done": done, "total": len(TASKS), "task": label} if done is not False else None,
        "ticked": list(ticked),
        "state": {"phase": "task", "task": label, "disposition": "working"} if state else None,
        "commits": list(commits),
    }


def good_run():
    """Each task: work, tick, commit, then the label moves to the next task."""
    s = [sample(0, [], [], None, shown=False, state=False), sample(1, [], [], "1.1")]
    s += [sample(t, [], [], "1.1") for t in range(2, 6)]
    s += [sample(6, ["1.1"], [], "1.1"), sample(7, ["1.1"], ["1.1"], "1.1")]
    s += [sample(t, ["1.1"], ["1.1"], "1.2") for t in range(8, 13)]
    s += [sample(13, ["1.1", "1.2"], ["1.1"], "1.2"), sample(14, ["1.1", "1.2"], ["1.1", "1.2"], "1.2")]
    s += [sample(t, ["1.1", "1.2"], ["1.1", "1.2"], "1.3") for t in range(15, 20)]
    s += [sample(t, TASKS, ["1.1", "1.2"], "1.3") for t in (20,)]
    s += [sample(t, TASKS, TASKS, "1.3") for t in range(21, 32)]
    return s


def batched_run():
    """All three committed first, then ticked together in one edit (the 2026-12-14 run)."""
    s = [sample(0, [], [], "1.1"), sample(4, [], ["1.1"], "1.2"), sample(8, [], ["1.1", "1.2"], "1.3"),
         sample(12, [], TASKS, "1.3")]
    s += [sample(t, TASKS, TASKS, "1.3") for t in range(13, 25)]
    return s


def frozen_label_run():
    """Ticked and committed on time, but no transition: the label stays on 1.1."""
    return [dict(x, bar=dict(x["bar"], task="1.1") if x["bar"] else None,
                 state=dict(x["state"], task="1.1") if x["state"] else None) for x in good_run()]


def stale_bar_run():
    """The plan is ticked on time, but the screen keeps showing 1/3 for 7 seconds."""
    s = good_run()
    for x in s:
        if 13 <= x["t"] <= 20:
            x["bar"] = dict(x["bar"], done=1)
    return s


def no_run(samples):
    """The same screen and plan, but no run state ever existed: the model never ran
    `plan-state.py init`, so the bar draws the discovered plan's count and no label."""
    return [dict(x, state=None, bar=dict(x["bar"], task=None) if x["bar"] else None) for x in samples]


def load():
    spec = importlib.util.spec_from_file_location("opencode_bar_probe", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def replay(tmp, name, samples, case=None, root=None):
    path = os.path.join(tmp, name + ".json")
    rec = {"case": case or name, "tasks": TASKS, "samples": samples}
    if root is not None:
        rec["root"] = root
    with open(path, "w") as fh:
        json.dump(rec, fh)
    return subprocess.run([sys.executable, SCRIPT, "--replay", path], capture_output=True, text=True)


PANE = """\
                                                ┃  Ask anything… "Fix a TODO in the codebase"
                                                ┃  Build · Big Pickle OpenCode
                                                ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀
                                                  ⚙ 2026-12-15-bar                        shift+tab agents  ctrl+p commands
                                                  ▐██████████░░░░░░░░░░▌ 1/2 (50%) · S1/
                                                  1 ▶ T1.2 Second
                                                                                                                  2.5.1
"""


def main():
    if not os.path.isfile(SCRIPT):
        print(f"FAIL: no probe at {SCRIPT}")
        return 1
    mod = load()
    with tempfile.TemporaryDirectory() as tmp:
        print("each task ticked before the next one's commit")
        r = replay(tmp, "good", good_run())
        check(r.returncode == 0, "passes (exit 0)", r.stdout + r.stderr)

        print("several tasks ticked in one edit")
        r = replay(tmp, "batched", batched_run())
        check(r.returncode == 1, "fails (exit 1)", r.stdout + r.stderr)
        check("one edit" in r.stdout, "names the batched edit", r.stdout)

        print("a label that never moves")
        r = replay(tmp, "frozen", frozen_label_run())
        check(r.returncode == 1, "fails (exit 1)", r.stdout + r.stderr)
        check("label never named Task 1.2" in r.stdout, "names the task the label skipped", r.stdout)

        print("a bar that shows an old count for over 5 seconds")
        r = replay(tmp, "stale", stale_bar_run())
        check(r.returncode == 1, "fails (exit 1)", r.stdout + r.stderr)
        check("old count" in r.stdout, "names the stale count", r.stdout)

        print("an old count for 5 seconds or less is the renderer's 2 s redraw, not a lag")
        s = good_run()
        for x in s:
            if 13 <= x["t"] <= 17:
                x["bar"] = dict(x["bar"], done=1)
        r = replay(tmp, "brief", s)
        check(r.returncode == 0, "passes (exit 0)", r.stdout + r.stderr)

        print("a run that never finished")
        r = replay(tmp, "short", good_run()[:12])
        check(r.returncode == 1 and "did not finish" in r.stdout, "fails as unfinished", r.stdout)

        print("a run the model never started (OD-2)")
        r = replay(tmp, "norun", no_run(good_run()))
        check(r.returncode == 3, "exits 3 when that is the only finding", r.stdout + r.stderr)
        check("no run started" in r.stdout and "label never" not in r.stdout,
              "names it, and not as a label fault", r.stdout)
        r = replay(tmp, "norun-batched", no_run(batched_run()))
        check(r.returncode == 1 and "one edit" in r.stdout,
              "still fails (exit 1) when the ticking was batched too", r.stdout + r.stderr)

        print("a worktree case judged from its recording alone, as --replay does")
        r = replay(tmp, "wt-stayed", good_run(), case="worktree", root="$SCRATCH/ws")
        check(r.returncode == 1 and "never moved into a worktree" in r.stdout,
              "a session that stayed in the checkout fails on replay too", r.stdout + r.stderr)
        r = replay(tmp, "wt-moved", good_run(), case="worktree", root="$SCRATCH/ws/.claude/worktrees/bar-run")
        check(r.returncode == 0, "a session that moved passes", r.stdout + r.stderr)

        print("a task ticked long after its own commit")
        s = good_run()
        for x in s:
            if 20 <= x["t"] <= 30:
                x["ticked"] = ["1.1", "1.2"]
                x["bar"] = dict(x["bar"], done=2)
        s.append(sample(31, TASKS, TASKS, "1.3"))
        s += [sample(t, TASKS, TASKS, "1.3") for t in range(32, 42)]
        r = replay(tmp, "late-tick", s)
        check(r.returncode == 1 and "after its own commit" in r.stdout, "fails, naming the late tick", r.stdout)

        print("one sample that misread the plan is not a batched edit")
        s = good_run()
        for x in s:
            if x["t"] == 16:
                x["ticked"] = []
        r = replay(tmp, "misread", s)
        check(r.returncode == 0, "passes (exit 0)", r.stdout + r.stderr)

        print("SIGTERM still runs the cleanup")
        driver = (
            "import importlib.util, os, signal, sys\n"
            f"spec = importlib.util.spec_from_file_location('p', {SCRIPT!r})\n"
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
            "m.exit_on_signals()\n"
            "try:\n"
            "    os.kill(os.getpid(), signal.SIGTERM)\n"
            "    signal.pause()\n"
            "finally:\n"
            "    print('cleanup ran', flush=True)\n")
        r = subprocess.run([sys.executable, "-c", driver], capture_output=True, text=True, timeout=20)
        check("cleanup ran" in r.stdout and r.returncode == 143, "the finally ran and the exit is 143",
              (r.returncode, r.stdout, r.stderr))

        print("an unreadable recording")
        bad = os.path.join(tmp, "bad.json")
        with open(bad, "w") as fh:
            fh.write("{not json")
        r = subprocess.run([sys.executable, SCRIPT, "--replay", bad], capture_output=True, text=True)
        check(r.returncode == 2, "is a harness error (exit 2)", r.stdout + r.stderr)

    print("the screen parser, on a pane OpenCode 2.5.1 drew")
    check(mod.parse_bar(PANE) == {"done": 1, "total": 2, "task": "1.2"}, "reads 1/2 and T1.2 across the wrap",
          mod.parse_bar(PANE))
    check(mod.parse_bar("nothing here\n") is None, "no bar on screen reads as None")
    below = PANE.replace("                                                                                                                  2.5.1\n",
                         "     ⚙ bash  ls -la\n")
    check(mod.parse_bar(below) == {"done": 1, "total": 2, "task": "1.2"},
          "a later ⚙ row with no count does not hide the bar", mod.parse_bar(below))

    print("the plan parser")
    plan = "### Task 1.1: A\n- **Status:** [x]\n### Task 1.2: B\n- **Status:** [ ]\n### Task 1.3: C\n- **Status:** [x]\n"
    check(mod.plan_tasks(plan) == (["1.1", "1.2", "1.3"], ["1.1", "1.3"]), "lists tasks and the ticked ones",
          mod.plan_tasks(plan))

    print(f"\n{len(FAILURES)} failure(s)")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
