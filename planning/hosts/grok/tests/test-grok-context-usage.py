#!/usr/bin/env python3
"""The Grok build's context reading: the status row writes it, context-usage.py reads it.

Payloads have the shape grok-probe.sh recorded from a Grok 2.0.15 status-line command row
(session_id, cwd, workspace, context_window.context_tokens / .context_window_size). They go
through the BUILT statusline-chain.sh, as Grok runs the row, so the wiring is under test too.

  synthetic   a session read at 100k, a `Stage 1 green` HEAD seen at 150k, then 160k of
              256k: now=160000, window=256000, last stage cost 50000, verdict handoff
              (62.5% > 50%); with --window 1000000 the same reading continues
  limit       the window unless --limit sets it; percentages are of it, and a first stage
              above 80% of it hands off
  which       a second session open in the same worktree whose context does not move is
              not read in place of the one working; GROK_SESSION_ID names one outright
  compaction  a reading lower than the last resets the baseline, so the next stage's cost
              starts from it
  unknown     no store, a store whose readings are over 2 min old, and a run with no
              state (nothing is written) each give verdict unknown, exit 0
  no plan     the row writes nothing in a repo with no plan in flight, nor for a run
              that is finished
  timer       a timer run (trigger refresh_interval) replays old numbers: not recorded
  stale       a reading over 2 min old is unknown; on the daemon route the reason says so
  slow base   a base row that hangs leaves the run under Grok's 10 s limit, reading kept
  greens      a green followed by another commit before the next reading still counts,
              and an amended green is not counted twice; a master's `Sub-plan K Stage N
              green` counts, and a later sub-plan's Stage 1 counts again
  unredrawn   a gate commit the row has not redrawn on: counted from a shell-route
              reading, unknown from a daemon-route one
  owed        at a sub-plan boundary with no sub-plan left and the master open: continue,
              whatever the reading
"""
import atexit
import datetime
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

# What this suite makes, and what the programs it starts leave in the temporary folder,
# goes in one folder that is removed at exit.
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp()
atexit.register(shutil.rmtree, tempfile.tempdir, ignore_errors=True)

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
FAILS = []


def check(ok, msg):
    print(f"{'ok  ' if ok else 'FAIL'} {msg}")
    if not ok:
        FAILS.append(msg)


tmp = tempfile.mkdtemp(prefix="grok-context-test-")
gitenv = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
              GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
              GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
gitenv.pop("GROK_SESSION_ID", None)
try:
    out = os.path.join(tmp, "planning")
    subprocess.run([sys.executable, os.path.join(REPO, "build", "build.py"), "--host", "grok",
                    "--no-lock-check", "--out", out], cwd=REPO, check=True, capture_output=True)
    scripts = os.path.join(out, "skills", "executing-plans", "scripts")
    chain, cu = os.path.join(scripts, "statusline-chain.sh"), os.path.join(scripts, "context-usage.py")

    def repo_with_plan(name, plan=True, closed=False):
        r = os.path.join(tmp, name)
        os.makedirs(os.path.join(r, ".claude"))
        subprocess.run(["git", "init", "-q", "--template=", r], check=True, env=gitenv)
        subprocess.run(["git", "-C", r, "commit", "-q", "--allow-empty", "-m", "base"],
                       check=True, env=gitenv)
        if plan:
            p = os.path.join(r, "p-plan.md")
            with open(p, "w") as fh:
                fh.write("# Plan\n\n## Stage 1\n- **Scope:** a.py\n\n## Stage 2\n- **Scope:** a.py\n"
                         + ("\n**Completed:** 2026-12-16 — commits: abc1234\n" if closed else ""))
            ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            with open(os.path.join(r, ".claude", "plan-progress.json"), "w") as fh:
                json.dump({"plan": p, "phase": "task", "stage": 1, "task": "1.1",
                           "updated": ts}, fh)
        return r

    def row(r, sid, tokens, window=256000, trigger="state", transcript=True, base=None):
        payload = {"schema_version": 1, "cwd": r, "session_id": sid, "trigger": trigger,
                   "workspace": {"current_dir": r, "repo_root": r},
                   "model": {"id": "grok-4.7"}, "version": "2.0.15",
                   "context_window": {"context_window_size": window, "context_tokens": tokens,
                                      "used_percentage": tokens * 100 // window}}
        if transcript:
            payload["transcript_path"] = os.path.join(tmp, "updates.jsonl")
        e = dict(gitenv, PLAN_STATUSLINE_BASE=base or os.path.join(tmp, "no-base.sh"))
        return subprocess.run(["bash", chain], input=json.dumps(payload), capture_output=True,
                              text=True, env=e, cwd=r, check=True)

    def read(r, *extra, env=None):
        e = dict(gitenv)
        e.update(env or {})
        p = subprocess.run([sys.executable, cu, "--format", "json", *extra], capture_output=True,
                           text=True, env=e, cwd=r)
        return p.returncode, (json.loads(p.stdout) if p.stdout.strip() else {})

    def green(r, n, msg=None, amend=False):
        subprocess.run(["git", "-C", r, "commit", "-q", "--allow-empty", *(["--amend"] if amend else []),
                        "-m", msg or f"Stage {n} green"], check=True, env=gitenv)

    def age(r, sid, minutes):
        store = os.path.join(r, ".claude", "plan-context-grok.json")
        doc = json.load(open(store))
        doc["sessions"][sid]["updated"] = (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        json.dump(doc, open(store, "w"))

    # synthetic
    a = repo_with_plan("a")
    row(a, "s1", 100000)
    green(a, 1)
    row(a, "s1", 150000)
    row(a, "s1", 160000)
    rc, d = read(a)
    check(rc == 0 and d.get("now") == 160000 and d.get("window") == 256000,
          "the reading gives now=160000 of window=256000")
    check(d.get("last_stage_cost") == 50000 and [c.get("stage") for c in d.get("stage_costs", [])] == [1],
          "the Stage 1 green HEAD seen at 150k costs 50000 from the 100k start")
    check(d.get("verdict") == "handoff" and "62.5%" in d.get("reason", ""),
          "62.5% of the window is a handoff")
    rc, d = read(a, "--window", "1000000")
    check(d.get("verdict") == "continue" and d.get("window") == 1000000,
          "--window wins, and 16% continues")

    # limit
    rc, d = read(a)
    check(d.get("limit") == 256000 and d.get("limit_source") == "window"
          and d.get("verdict") == "handoff", "no --limit: limit is the window, verdict unchanged")
    rc, d = read(a, "--limit", "400000")
    check(d.get("pct") == 40.0 and d.get("limit_source") == "flag" and d.get("window") == 256000,
          f"--limit moves pct: 160000 of 400000 is 40% ({d.get('pct')}, {d.get('limit_source')})")
    check(d.get("projected_pct") == 52.5 and d.get("verdict") == "handoff",
          f"the projection is of the limit too: 40% + 50000 of 400000 is 52.5% "
          f"({d.get('projected_pct')}, {d.get('verdict')})")
    # The two numbers: HANDOFF_PCT rules the context now, FIT_PCT now plus the next stage.
    spec = importlib.util.spec_from_file_location("cu", cu)
    cu_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cu_mod)
    base = {"now": 40, "window": 100, "window_source": "w", "limit": 100, "limit_source": "flag",
            "pct": 40.0, "projected_pct": 70.0, "last_stage_cost": 30}
    cu_mod.HANDOFF_PCT, cu_mod.FIT_PCT = 50.0, 90.0
    fits = cu_mod.verdict(dict(base))[0]
    cu_mod.HANDOFF_PCT = 30.0
    over = cu_mod.verdict(dict(base))[0]
    check((fits, over) == ("continue", "handoff"),
          f"the projection is held to FIT_PCT, the context to HANDOFF_PCT ({fits}, {over})")
    fs = repo_with_plan("fs")
    row(fs, "s1", 85000)
    rc, d = read(fs, "--limit", "100000")
    check(d.get("verdict") == "handoff" and "rule first stage ceiling" in d.get("reason", ""),
          f"a first stage at 85% of the limit hands off ({d.get('verdict')}: {d.get('reason')})")
    rc, d = read(fs)
    check(d.get("verdict") == "continue", "and at 33.2% of the window it continues")

    # which session
    row(a, "idle", 30000)
    row(a, "s1", 161000)
    row(a, "idle", 30000)
    rc, d = read(a)
    check(d.get("session") == "s1" and d.get("now") == 161000,
          "an idle session redrawn later is not read in place of the working one")
    rc, d = read(a, env={"GROK_SESSION_ID": "idle"})
    check(d.get("session") == "idle" and d.get("now") == 30000,
          "GROK_SESSION_ID names the session outright")

    # compaction
    b = repo_with_plan("b")
    row(b, "s1", 200000)
    row(b, "s1", 40000)
    row(b, "s1", 70000)
    green(b, 1)
    row(b, "s1", 80000)
    rc, d = read(b)
    sc = d.get("stage_costs") or [{}]
    check(sc[-1].get("cost") == 40000 and sc[-1].get("from") == 40000
          and sc[-1].get("after_compaction") is True,
          "a lower reading resets the baseline: the stage cost starts after the compaction")

    # unknown
    c = repo_with_plan("c")
    rc, d = read(c)
    check(rc == 0 and d.get("verdict") == "unknown" and d.get("now") is None,
          "no store gives unknown, exit 0")
    row(c, "s1", 100000)
    store = os.path.join(c, ".claude", "plan-context-grok.json")
    doc = json.load(open(store))
    old = (datetime.datetime.now(datetime.timezone.utc)
           - datetime.timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    doc["sessions"]["s1"]["updated"] = old
    json.dump(doc, open(store, "w"))
    rc, d = read(c)
    check(rc == 0 and d.get("verdict") == "unknown", "readings 20 min old give unknown")

    # no plan in flight
    n = repo_with_plan("n", plan=False)
    row(n, "s1", 100000)
    check(not os.path.exists(os.path.join(n, ".claude", "plan-context-grok.json")),
          "the row writes nothing in a repo with no plan in flight")
    rc, d = read(n)
    check(rc == 0 and d.get("verdict") == "unknown", "and the reader there says unknown")
    f = repo_with_plan("f", closed=True)
    row(f, "s1", 100000)
    check(not os.path.exists(os.path.join(f, ".claude", "plan-context-grok.json")),
          "the row writes nothing for a finished run")

    # timer
    tm = repo_with_plan("tm")
    row(tm, "s1", 100000)
    row(tm, "s1", 300000, trigger="refresh_interval")
    rc, d = read(tm)
    check(d.get("now") == 100000, f"a timer run's replayed numbers are not recorded (now={d.get('now')})")

    # stale
    st = repo_with_plan("st")
    row(st, "s1", 100000)
    age(st, "s1", 3)
    rc, d = read(st)
    check(rc == 0 and d.get("verdict") == "unknown" and "daemon" not in d.get("reason", ""),
          "a 3 min old reading is unknown")
    row(st, "s2", 100000, transcript=False)
    age(st, "s2", 3)
    rc, d = read(st, env={"GROK_SESSION_ID": "s2"})
    check(d.get("verdict") == "unknown" and "daemon route" in d.get("reason", ""),
          f"a stale reading from the daemon route says so ({d.get('reason')!r})")

    # slow base
    sb = repo_with_plan("sb")
    slow = os.path.join(tmp, "slow-base.sh")
    with open(slow, "w") as fh:
        fh.write("#!/bin/bash\nsleep 30\n")
    t0 = time.monotonic()
    row(sb, "s1", 120000, base=slow)
    took = time.monotonic() - t0
    rc, d = read(sb)
    check(took < 10 and d.get("now") == 120000,
          f"a hanging base row: the run took {took:.1f} s (Grok's limit is 10), now={d.get('now')}")

    # greens
    g = repo_with_plan("g")
    row(g, "s1", 100000)
    green(g, 1)
    green(g, 0, msg="Stage 2 Task 2.1: next")
    row(g, "s1", 150000)
    rc, d = read(g)
    check([c.get("stage") for c in d.get("stage_costs", [])] == [1] and d.get("last_stage_cost") == 50000,
          f"a green followed by another commit still counts ({d.get('stage_costs')})")
    green(g, 2)
    row(g, "s1", 170000)
    green(g, 2, msg="Stage 2 green", amend=True)
    row(g, "s1", 175000)
    rc, d = read(g)
    check([c.get("stage") for c in d.get("stage_costs", [])] == [1, 2],
          f"an amended green is not counted twice ({d.get('stage_costs')})")
    green(g, 0, msg="Sub-plan 2 Stage 1 green")
    row(g, "s1", 190000)
    rc, d = read(g)
    sc = d.get("stage_costs", [])
    check([(c.get("sub_plan"), c.get("stage")) for c in sc] == [(None, 1), (None, 2), (2, 1)]
          and d.get("last_stage_cost") == 20000,
          f"a later sub-plan's Stage 1 counts again, its prefix read ({sc})")

    # unredrawn
    u = repo_with_plan("u")
    row(u, "s1", 100000)
    green(u, 1)
    rc, d = read(u)
    check(d.get("last_stage_cost") == 0 and d.get("verdict") == "continue"
          and (d.get("stage_costs") or [{}])[-1].get("unrecorded") is True,
          f"a shell-route gate commit not yet redrawn is counted from the reading ({d.get('stage_costs')}, {d.get('reason')})")
    ud = repo_with_plan("ud")
    row(ud, "s1", 100000, transcript=False)
    green(ud, 1)
    rc, d = read(ud)
    check(d.get("verdict") == "unknown" and "daemon route" in d.get("reason", ""),
          f"a daemon-route reading from before the gate commit is unknown ({d.get('reason')!r})")

    # owed
    o, plans = repo_with_plan("o"), os.path.join(tmp, "o-plans")
    os.makedirs(plans)
    row(o, "s1", 200000)
    def register(last):
        box = "x" if last else " "
        for name, text in (("m-master-plan.md", "# Master Plan: m\n## Sub-plans\n### Sub-plan 1: A\n- **Status:** [%s]\n"
                            "- **Plan:** ./one-plan.md\n- **Depends on:** none\n**Gate:**\n- [%s] done\n" % (box, box)),
                           ("one-plan.md", "# Project Plan: one\nMaster: ./m-master-plan.md\n## Stage 1: W\n### Task 1.1: W\n"
                            "- **Status:** [%s]\n%s" % (box, "**Completed:** 2026-10-31 — done\n" if last else ""))):
            with open(os.path.join(plans, name), "w") as fh:
                fh.write(text)
        return read(o, "--sub-plan-boundary", "--plan", os.path.join(plans, "one-plan.md"))[1]
    d = register(last=False)
    check(d.get("verdict") == "handoff", f"a sub-plan is left, over the floor -> handoff ({d.get('reason')!r})")
    d = register(last=True)
    check(d.get("verdict") == "continue" and "no sub-plan left; master close-out owed" in d.get("reason", ""),
          f"no sub-plan left, over the floor -> continue, the master is owed ({d.get('reason')!r})")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{'FAIL' if FAILS else 'OK'}: {len(FAILS)} failure(s)")
sys.exit(1 if FAILS else 0)
