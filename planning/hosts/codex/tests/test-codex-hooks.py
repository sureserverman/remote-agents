#!/usr/bin/env python3
"""The Codex hook forks, run as Codex runs them: a JSON payload on stdin.

Each case copies the hook and its shared module from the Codex build into a scratch dir,
makes a throwaway repo with a legacy plan state file, and reads what the hook prints.

  plan-continue.sh (Stop), in a session opted in with CODEX_PLAN_CONTINUE=1
    opt-in      unset, the hook says nothing, so another session in the repo is left alone
    continues   a final message while a plan is in flight is blocked with a reason: a
                plain wait, no message, and an `ACTION NEEDED:` block with no recorded
                blocker (on a legacy file and on an owned v2 run alike)
    stops       a recorded stop: phase blocked, closeout or handoff on a legacy file, a
                set-blocker on an owned run; a RESUME HERE block with its `reason:`
                line; stale state; no state file
    master      a finished run whose master has no sub-plan left and no closing line is
                sent on, unless the message asks the owner
    sends back  a RESUME HERE block with no `reason:` line, to run context-usage.py
    loop guard  after CODEX_PLAN_CONTINUE_MAX continuations at one key it lets the turn
                end, naming the Codex switches
    fails open  a payload that is not JSON, or a missing classifier module, ends the turn
  run-card.sh (SessionStart, matcher `compact`), by the command hooks.json gives Codex
    card        with a run in flight in the payload's folder it prints the run card; with
                none, or a payload that is not JSON, it prints nothing; it always exits 0
    whose run   the rollout's plan-state.py receipts name the run, in Codex's escaped rows
"""
import atexit
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile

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


tmp = tempfile.mkdtemp(prefix="codex-hooks-test-")
try:
    out = os.path.join(tmp, "out")
    subprocess.run([sys.executable, os.path.join(REPO, "build", "build.py"), "--host", "codex",
                    "--no-lock-check", "--out", out], cwd=REPO, check=True, capture_output=True)
    hooks = os.path.join(out, "hooks")
    repo = os.path.join(tmp, "repo")
    os.makedirs(os.path.join(repo, ".claude"))
    os.makedirs(os.path.join(repo, "sub"))
    subprocess.run(["git", "init", "-q", "--template=", repo], check=True)
    state_path = os.path.join(repo, ".claude", "plan-progress.json")

    def state(phase="task", age_h=0.0, task="2.1"):
        ts = (datetime.datetime.now(datetime.timezone.utc)
              - datetime.timedelta(hours=age_h)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(state_path, "w") as fh:
            json.dump({"plan": "docs/plans/p-plan.md", "phase": phase, "stage": 2,
                       "task": task, "updated": ts}, fh)

    def stop(message, env=None, session="s1"):
        payload = {"hook_event_name": "Stop", "cwd": os.path.join(repo, "sub"),
                   "session_id": session, "stop_hook_active": False}
        if message is not None:
            payload["last_assistant_message"] = message
        e = {k: v for k, v in os.environ.items() if not k.startswith("CODEX_PLAN_CONTINUE")}
        e["CODEX_PLAN_CONTINUE"] = "1"
        e.update(env or {})
        e = {k: v for k, v in e.items() if v is not None}
        r = subprocess.run(["bash", os.path.join(hooks, "plan-continue.sh")],
                           input=json.dumps(payload), capture_output=True, text=True, env=e)
        doc = json.loads(r.stdout) if r.stdout.strip() else {}
        return r.returncode, doc

    state()
    rc, d = stop("Waiting on the reviewer agents.", session="a")
    check(rc == 0 and d.get("decision") == "block" and "wait_agent" in d.get("reason", ""),
          "a final wait while in flight continues, telling the run to wait inside the turn")
    rc, d = stop(None, session="b")
    check(d.get("decision") == "block", "a stop with no last message continues")
    rc, d = stop("Report.\n\nACTION NEEDED: pick option 1 or 2.", session="c")
    check(d.get("decision") == "block" and "set-blocker" in d.get("reason", ""),
          "ACTION NEEDED with no recorded blocker continues, naming set-blocker")
    rc, d = stop("**RESUME HERE**\nreason: rule context: 61% > 50%\n", session="d")
    check(d.get("decision") != "block", "a RESUME HERE with its reason: line lets it end")
    rc, d = stop("**RESUME HERE**\nnext: Task 3.1\n", session="e")
    check(d.get("decision") == "block" and "context-usage.py" in d.get("reason", ""),
          "a RESUME HERE without reason: is sent back to run context-usage.py")
    rc, d = stop("Next is Task 2.2.", env={"CODEX_PLAN_CONTINUE": None}, session="f")
    check(rc == 0 and d == {}, "a session not opted in is left alone")
    for ph in ("blocked", "closeout", "handoff"):
        state(phase=ph)
        rc, d = stop("Next is Task 2.2.", session="g" + ph)
        check(d.get("decision") != "block", f"phase {ph} lets the turn end")
    state(age_h=13)
    rc, d = stop("Next is Task 2.2.", session="h")
    check(d.get("decision") != "block", "stale state lets the turn end")
    os.remove(state_path)
    rc, d = stop("Next is Task 2.2.", session="i")
    check(rc == 0 and d == {}, "no plan in flight: the hook says nothing")
    state(task="2.9")
    decisions = [stop("Next is Task 2.9.", env={"CODEX_PLAN_CONTINUE_MAX": "2"},
                      session="loop")[1] for _ in range(3)]
    check([x.get("decision") for x in decisions[:2]] == ["block", "block"]
          and decisions[2].get("decision") != "block"
          and "CODEX_PLAN_CONTINUE_MAX" in decisions[2].get("systemMessage", ""),
          "the loop guard ends the loop at the cap and names the Codex switches")

    # Fail open: a payload that is not JSON, and a hook whose shared module is missing.
    state()
    e = dict(os.environ, CODEX_PLAN_CONTINUE="1")
    r = subprocess.run(["bash", os.path.join(hooks, "plan-continue.sh")], input="{not json",
                       capture_output=True, text=True, env=e)
    check(r.returncode == 0 and r.stdout == "", "a payload that is not JSON lets the turn end")
    bare = os.path.join(tmp, "bare-hooks")
    os.makedirs(bare)
    shutil.copy(os.path.join(hooks, "plan-continue.sh"), bare)
    r = subprocess.run(["bash", os.path.join(bare, "plan-continue.sh")], env=e,
                       input=json.dumps({"hook_event_name": "Stop", "cwd": repo,
                                         "last_assistant_message": "Next is Task 2.2."}),
                       capture_output=True, text=True)
    check(r.returncode == 0 and r.stdout == "", "a missing classifier module lets the turn end")

    # An owned (v2) run, made by the plugin's own plan-state.py.
    v2 = os.path.join(tmp, "v2")
    os.makedirs(v2)
    subprocess.run(["git", "init", "-q", "--template=", v2], check=True)
    subprocess.run(["git", "-C", v2, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "--allow-empty", "-qm", "base"], check=True)
    ps = os.path.join(out, "skills", "executing-plans", "scripts", "plan-state.py")

    def owned(op, payload, rev, opid, where=None):
        r = subprocess.run([sys.executable, ps, op, "--repo", where or v2, "--expected-revision",
                            str(rev), "--operation-id", opid], input=json.dumps(payload),
                           capture_output=True, text=True)
        doc = json.loads(r.stdout)
        assert doc.get("status") == "ok", (op, doc, r.stderr)
        return doc["revision"]

    rev = owned("init", {"plan": "fixture-plan.md", "scope": "fixture",
                         "source": "owner: execute the fixture plan"}, 0, "op-1")
    with open(os.path.join(hooks, "hooks.json")) as fh:
        wired = json.load(fh)["hooks"]
    entries = [m for m in wired.get("SessionStart") or [] if "run-card.sh" in json.dumps(m)]
    check(len(entries) == 1 and entries[0].get("matcher") == "compact" and len(entries[0]["hooks"]) == 1
          and "PostCompact" not in wired,
          f"the run card has one SessionStart entry, for `compact` ({entries or sorted(wired)})")
    command = entries[0]["hooks"][0]["command"] if entries else "true"

    def card(cwd, transcript=None, raw=None):
        payload = {"hook_event_name": "SessionStart", "source": "compact", "session_id": "s1",
                   "model": "gpt-9-sol", "cwd": cwd, "transcript_path": transcript}
        r = subprocess.run(["bash", "-c", command], input=raw or json.dumps(payload), capture_output=True,
                           text=True, cwd=tmp, env=dict(os.environ, PLUGIN_ROOT=out))
        return r.returncode, r.stdout
    rc, o = card(v2)
    check(rc == 0 and "fixture-plan.md" in o and "plan-state.py" in o, f"a compaction in a run brings its card ({rc} {o[:200]!r})")
    empty = os.path.join(tmp, "no-run")
    subprocess.run(["git", "init", "-q", "--template=", empty], check=True)
    check(card(empty) == (0, "") and card(v2, raw="{not json") == (0, ""),
          "with no run, or a payload that is not JSON, it prints nothing and exits 0")

    # Two runs in two worktrees: the session's rollout says which one it drives.
    pair = {}
    for name in ("one", "two"):
        path = pair[name] = os.path.join(tmp, "card-" + name)
        subprocess.run(["git", "-C", v2, "worktree", "add", "-q", "-b", "card-" + name, path], check=True)
        r = subprocess.run([sys.executable, ps, "init", "--repo", path, "--expected-revision", "0",
                            "--operation-id", "op-" + name], capture_output=True, text=True,
                           input=json.dumps({"plan": f"plan-{name}.md", "scope": "fixture", "source": "owner: run it"}))
        pair[name + "-receipt"] = r.stdout
    rollout = os.path.join(tmp, "rollout-card.jsonl")
    with open(rollout, "w") as fh:
        fh.write(json.dumps({"timestamp": "2026-01-01T00:00:00Z", "type": "session_meta", "payload": {}}) + "\n")
        for name in ("one", "two"):
            text = json.dumps({"exit_code": 0, "output": pair[name + "-receipt"]})
            fh.write(json.dumps({"type": "response_item", "payload": {
                "type": "custom_tool_call_output", "call_id": name, "output": text}}) + "\n")
    rc, o = card(pair["one"], rollout)
    check(rc == 0 and "plan-two.md" in o and "plan-one.md" not in o,
          f"the card is of the run the session wrote last, not of the folder's ({o[:200]!r})")
    repo_saved, repo = repo, v2
    rc, d = stop("Report.\n\nACTION NEEDED: pick option 1 or 2.", session="v2a")
    check(d.get("decision") == "block", "owned run: ACTION NEEDED alone continues")
    owned("set-blocker", {"disposition": "awaiting_owner_decision", "prevented_operation":
                          "next stage", "evidence": "a decision only the owner can make",
                          "dependency": "owner instruction", "remaining_work": []}, rev, "op-2")
    rc, d = stop("Report.\n\nACTION NEEDED: pick option 1 or 2.", session="v2b")
    check(d.get("decision") != "block", "owned run: a recorded blocker lets the turn end")

    # A finished run whose master has no sub-plan left.
    done = os.path.join(tmp, "done")
    subprocess.run(["git", "init", "-q", "--template=", done], check=True)
    with open(os.path.join(done, "one-plan.md"), "w") as fh:
        fh.write("# Project Plan: one\nMaster: ./m-master-plan.md\n## Stage 1: W\n### Task 1.1: W\n- **Status:** [x]\n"
                 "**Completed:** 2026-10-31 — done\n")
    def master(line):
        with open(os.path.join(done, "m-master-plan.md"), "w") as fh:
            fh.write("# Master Plan: m\n## Sub-plans\n### Sub-plan 1: A\n- **Status:** [x]\n- **Plan:** ./one-plan.md\n"
                     "- **Depends on:** none\n**Gate:**\n- [x] done\n\n" + line)
    master("")
    os.makedirs(os.path.join(done, "sub"))
    rev = owned("init", {"plan": "one-plan.md", "scope": "fixture", "source": "owner: run it"}, 0, "op-d1", done)
    owned("finish", {"evidence": "closed out"}, rev, "op-d2", done)
    repo = done
    rc, d = stop("All done.", session="v2c")
    check(d.get("decision") == "block" and d["reason"].startswith("master close-out owed: master-plans.md step 5"),
          f"finished run: the master's close-out is owed ({d})")
    rc, d = stop("ACTION NEEDED: which tag?", session="v2d")
    check(d.get("decision") != "block", "finished run: a turn that asks the owner ends")
    master("**Completed:** 2026-10-31 — sub-plans: 1\n")
    rc, d = stop("All done.", session="v2e")
    check(d.get("decision") != "block", "finished run: a closed master lets the turn end")
    repo = repo_saved

finally:
    shutil.rmtree(tmp)

print(f"\n{'FAIL' if FAILS else 'OK'}: {len(FAILS)} failure(s)")
sys.exit(1 if FAILS else 0)
