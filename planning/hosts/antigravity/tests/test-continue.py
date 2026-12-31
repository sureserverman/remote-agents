#!/usr/bin/env python3
"""Continuation suite for the Antigravity stop hook.

    python3 hosts/antigravity/tests/test-continue.py

Checks the built plugin's root hooks.json and scripts/plan-continue.py against real
plan-state files created by the shipped plan-state.py:
  - hooks.json is a native named-hook file with a relative Stop adapter path;
  - a bound top-level session on a working/repairing run, normal NO_TOOL_CALL stop and
    opt-in produces exactly one bounded `continue` with a sanitized reason;
  - replaying the exact event does not double the count; the no-progress cap stops a
    loop after the configured max and never recurses past it;
  - every legitimate stop allows: opt-out/missing opt-in, cancellation, host limits,
    errors, terminal reasons, pending approvals, blocked/held/handoff/finished states,
    subagent/foreign/stale/missing binding, ACTION NEEDED text, malformed
    payload/state/counter, timeout and counter-write failure;
  - a repairing disposition and an owed master close-out continue;
  - hook process cwd differs from payload cwd and only the payload cwd locates the run.
"""
import datetime
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
OUT = REPO / "plugins" / "antigravity" / "planning"
HOOKS = OUT / "hooks.json"
HOOK = OUT / "scripts" / "plan-continue.py"
FIXTURE = HERE.parent / "fixtures" / "agy-1.6.4-hooks.json"
CAPTURE = OUT / "scripts" / "usage-capture.py"
PLAN_STATE = OUT / "skills" / "executing-plans" / "scripts" / "plan-state.py"
BIND = OUT / "scripts" / "session-bind.py"
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def plan_state(repo, op, rev, opid, payload):
    r = subprocess.run([sys.executable, "-B", str(PLAN_STATE), op, "--repo", str(repo),
                        "--expected-revision", str(rev), "--operation-id", opid],
                       input=json.dumps(payload), capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"plan-state {op} failed: {r.stdout}{r.stderr}")
    return json.loads(r.stdout)


def make_repo(root):
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(root)], check=True)
    git(root, "commit", "-q", "--allow-empty", "-m", "base")
    (root / "plan.md").write_text(
        "# Project Plan: Continue test\nDate: 2026-12-26\n\n"
        "## Stage 1: Work\n**Goal:** do work.\n**Outcomes:** works.\n"
        "**Depends on:** none\n**Blocks:** none\n**Risk:** LOW\n**Rollback:** revert.\n\n"
        "### Task 1.1: First\n- **Status:** [ ]\n- **Depends on:** none\n- **Blocks:** none\n"
        "- **Dispatch:** NO\n- **Test:** `true`\n- **Red-Green max cycles:** 3\n")
    plan_state(root, "init", 0, "init-1",
               {"plan": "plan.md", "source": "test", "scope": "plan"})
    plan_state(root, "transition", 1, "tr-1",
               {"phase": "task", "stage": 1, "task": "1.1", "task_desc": "First"})
    bind_session(root)
    return json.loads((root / ".claude" / "plan-progress.json").read_text())


def bind_session(repo, conversation="conv-1"):
    command = (f"python3 -B plan-state.py transition --repo {shlex.quote(str(repo))} "
               f"--expected-revision 1 --operation-id tr-1")
    payload = {
        "conversationId": conversation, "rootConversationId": conversation,
        "cwd": str(repo), "hookEventName": "PostToolUse",
        "toolCall": {"id": "t1", "name": "run_command",
                     "args": {"CommandLine": command}},
    }
    subprocess.run([sys.executable, "-B", str(BIND)], input=json.dumps(payload),
                   capture_output=True, text=True, timeout=30,
                   env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})


def capture(repo, conversation="conv-1", tokens=100, window=1000):
    payload = {
        "conversationId": conversation, "rootConversationId": conversation,
        "cwd": str(repo), "workspace": {"current_dir": str(repo), "repo_root": str(repo)},
        "model": {"id": "gemini-test"},
        "context_window": {"context_window_size": window, "context_tokens": tokens},
        "current_usage": {"context_tokens": tokens},
    }
    r = subprocess.run([sys.executable, "-B", str(CAPTURE), "--write"], cwd=repo,
                       input=json.dumps(payload), capture_output=True, text=True,
                       timeout=30)
    if r.returncode != 0 or not json.loads(r.stdout).get("written"):
        raise RuntimeError(f"capture failed: {r.stdout}{r.stderr}")


def transcript(repo, text="Next is Task 1.2"):
    path = repo / "transcript.jsonl"
    path.write_text(json.dumps({"role": "assistant",
                                "content": [{"type": "text", "text": text}]}) + "\n")
    return path


def hook_payload(repo, conversation="conv-1", reason="NO_TOOL_CALL", exec_num=1,
                 text_path=None, **extra):
    p = {"conversationId": conversation, "rootConversationId": conversation,
         "cwd": str(repo), "hookEventName": "Stop", "executionNum": exec_num,
         "terminationReason": reason, "continuationActive": False, "fullyIdle": True,
         "transcriptPath": str(text_path or transcript(repo))}
    p.update(extra)
    return p


def host_payload(repo, name):
    """A Stop payload agy 1.6.4 really sent, with its own transcript, moved onto `repo`."""
    real = json.loads(FIXTURE.read_text())
    lines = real["transcript_background_running" if name == "stop_background_running"
                 else "transcript_after_compaction"]
    path = repo / "transcript_full.jsonl"
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return {**real[name], "conversationId": "conv-1", "rootConversationId": "conv-1",
            "cwd": str(repo), "workspacePaths": [str(repo)], "transcriptPath": str(path)}


def run_hook(payload, cwd, env=None, raw=None, timeout=30):
    e = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    for k in list(e):
        if k.startswith(("ANTIGRAVITY_PLAN_CONTINUE", "AGY_PLAN_CONTINUE")):
            e.pop(k, None)
    e.update(env or {})
    data = raw if raw is not None else json.dumps(payload)
    r = subprocess.run([sys.executable, "-B", str(HOOK)], input=data, cwd=cwd,
                       capture_output=True, text=True, env=e, timeout=timeout)
    try:
        out = json.loads(r.stdout) if r.stdout.strip() else {}
    except ValueError:
        out = {}
    return r.returncode, out, r.stderr


def main():
    check("native hooks.json ships at the plugin root", HOOKS.is_file(), str(HOOKS))
    check("Stop adapter ships and is executable",
          HOOK.is_file() and os.access(HOOK, os.X_OK), str(HOOK))
    if not HOOKS.is_file() or not HOOK.is_file():
        return 1
    try:
        hooks = json.loads(HOOKS.read_text())
    except ValueError as e:
        check("hooks.json is valid JSON", False, str(e))
        return 1
    check("hooks.json is a named grouped hook file with the plan-continue Stop group",
          isinstance(hooks, dict) and "plan-continue" in hooks
          and isinstance(hooks["plan-continue"].get("Stop"), list)
          and "run-card" in hooks, hooks)
    stop = hooks["plan-continue"]["Stop"]
    check("Stop uses the relative adapter path ./scripts/plan-continue.py with a timeout",
          len(stop) == 1 and stop[0].get("type") == "command"
          and stop[0].get("command") == "./scripts/plan-continue.py"
          and isinstance(stop[0].get("timeout"), int) and stop[0]["timeout"] <= 10, stop)
    post = (hooks.get("session-bind") or {}).get("PostToolUse") if isinstance(hooks, dict) else None
    check("session-bind registers PostToolUse run_command with ./scripts/session-bind.py",
          isinstance(post, list) and len(post) == 1
          and post[0].get("matcher") == "run_command"
          and isinstance(post[0].get("hooks"), list) and len(post[0]["hooks"]) == 1
          and post[0]["hooks"][0].get("type") == "command"
          and post[0]["hooks"][0].get("command") == "./scripts/session-bind.py"
          and isinstance(post[0]["hooks"][0].get("timeout"), int), post)

    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        # 0. Real agy stops: work still running stands, the later idle stop continues.
        live = t / "live"
        make_repo(live)
        capture(live)
        on = {"ANTIGRAVITY_PLAN_CONTINUE": "1"}
        rc, out, err = run_hook(host_payload(live, "stop_background_running"), OUT / "scripts", on)
        check("a real stop with background work still running is allowed and not counted",
              rc == 0 and out == {"decision": "allow"}
              and not (live / ".claude" / "plan-continue-count.json").exists(), (out, err))
        rc, out, err = run_hook(host_payload(live, "stop_idle"), OUT / "scripts", on)
        check("the real idle stop that follows continues", out.get("decision") == "continue",
              (out, err))

        # 1. Eligible early stop continues once; replay does not double; cap bounds loop.
        repo = t / "repo"
        make_repo(repo)
        capture(repo)
        tp = transcript(repo)
        hookdir = OUT / "scripts"
        env_on = {"ANTIGRAVITY_PLAN_CONTINUE": "1", "ANTIGRAVITY_PLAN_CONTINUE_MAX": "2"}
        p1 = hook_payload(repo, exec_num=1, text_path=tp)
        rc, out, err = run_hook(p1, hookdir, env_on)
        check("an eligible early stop answers decision continue with a bounded sanitized reason",
              rc == 0 and out.get("decision") == "continue"
              and isinstance(out.get("reason"), str) and 0 < len(out["reason"].encode()) <= 2048
              and "\x00" not in out["reason"]
              and not re.search(r"[\u202a-\u202e\u2066-\u2069]", out["reason"]),
              (out, err))
        cpath = repo / ".claude" / "plan-continue-count.json"
        c1 = json.loads(cpath.read_text())
        key = next(iter(c1["counts"]))
        check("the durable counter increments once and stores the last event signature",
              c1["counts"][key]["count"] == 1
              and isinstance(c1["counts"][key]["last_event"], str)
              and stat.S_IMODE(cpath.stat().st_mode) == 0o600, c1)
        rc, out, _ = run_hook(p1, hookdir, env_on)
        c2 = json.loads(cpath.read_text())
        check("replaying the same Stop event allows without a doubled continuation or count",
              out.get("decision") == "allow" and c2["counts"][key]["count"] == 1,
              (out, c2))
        rc, out, _ = run_hook(hook_payload(repo, exec_num=2, text_path=tp), hookdir, env_on)
        c3 = json.loads(cpath.read_text())
        check("a second stop after continuationActive advances once under the cap",
              out.get("decision") == "continue" and c3["counts"][key]["count"] == 2,
              (out, c3))
        rc, out, _ = run_hook(hook_payload(repo, exec_num=3, text_path=tp), hookdir, env_on)
        c4 = json.loads(cpath.read_text())
        check("the no-progress cap allows the stop once reached (no loop)",
              out.get("decision") == "allow" and c4["counts"][key]["count"] == 2,
              (out, c4))
        for n in range(4, 8):
            rc, out, _ = run_hook(hook_payload(repo, exec_num=n, text_path=tp), hookdir, env_on)
            if out.get("decision") != "allow":
                break
        check("further stops past the cap never recurse", out.get("decision") == "allow")
        # continuationActive true on a new stop is a normal field, still bounded by cap.
        rc, out, _ = run_hook(hook_payload(repo, exec_num=8, continuationActive=True,
                                           text_path=tp), hookdir, env_on)
        check("continuationActive true is read and cannot bypass the cap",
              out.get("decision") == "allow")

        # 2. Legitimate stops and negative inputs.
        def fresh(name):
            r = t / name
            make_repo(r)
            capture(r)
            return r, transcript(r)

        r, tp = fresh("opt-out")
        rc, out, _ = run_hook(hook_payload(r, text_path=tp), hookdir, {})
        check("continuation is opt-in (unset env allows and writes no counter)",
              out.get("decision") == "allow"
              and not (r / ".claude" / "plan-continue-count.json").exists(), out)
        rc, out, _ = run_hook(hook_payload(r, text_path=tp), hookdir,
                              {"ANTIGRAVITY_PLAN_CONTINUE": "0"})
        check("opt-out value 0 allows", out.get("decision") == "allow", out)
        rc, out, _ = run_hook(hook_payload(r, text_path=tp), hookdir,
                              {"AGY_PLAN_CONTINUE": "1"})
        check("AGY_PLAN_CONTINUE=1 alias opts in", out.get("decision") == "continue", out)
        r0, tp0 = fresh("max-zero")
        rc, out, _ = run_hook(hook_payload(r0, text_path=tp0), hookdir,
                              {"ANTIGRAVITY_PLAN_CONTINUE": "1",
                               "ANTIGRAVITY_PLAN_CONTINUE_MAX": "0"})
        check("MAX=0 means no continuation, not a default of three",
              out.get("decision") == "allow"
              and not (r0 / ".claude" / "plan-continue-count.json").exists(), out)

        for label, extra in [
            ("cancellation", {"terminationReason": "USER_CANCELED"}),
            ("error termination", {"terminationReason": "ERROR"}),
            ("host invocation limit", {"terminationReason": "MAX_INVOCATIONS"}),
            ("forced invocation limit", {"terminationReason": "MAX_FORCED_INVOCATIONS"}),
            ("token budget exceeded", {"terminationReason": "MAX_TOKEN_BUDGET_EXCEEDED"}),
            ("terminal custom hook", {"terminationReason": "TERMINAL_CUSTOM_HOOK"}),
            ("missing terminationReason", {"terminationReason": None}),
            ("payload error", {"error": "tool failed"}),
            ("pending approval", {"pendingApproval": True}),
            ("subagent conversation", {"rootConversationId": "parent-9"}),
        ]:
            r, tp = fresh("legit-" + re.sub(r"\W+", "-", label))
            p = hook_payload(r, text_path=tp)
            if extra.get("terminationReason") is None:
                p.pop("terminationReason", None)
            else:
                p.update(extra)
            rc, out, _ = run_hook(p, hookdir, env_on)
            check(f"legitimate stop allows: {label}", out.get("decision") == "allow", out)

        r, tp = fresh("action-needed")
        rc, out, _ = run_hook(hook_payload(r, text_path=transcript(r, "ACTION NEEDED: decide")),
                              hookdir, env_on)
        check("ACTION NEEDED text allows the stop", out.get("decision") == "allow", out)

        # Held / blocked / handoff outcomes are deliberate stops even with a trailing
        # promise-like message.
        for label, blocker in [
            ("blocked awaiting owner", {
                "disposition": "awaiting_owner_decision", "prevented_operation": "next task",
                "evidence": "owner must decide", "dependency": "owner answer",
                "remaining_work": ["Task 1.2"]}),
            ("held waiting external", {
                "disposition": "waiting_external", "prevented_operation": "dependency review",
                "evidence": "external service", "dependency": "service",
                "remaining_work": ["Task 1.2"]}),
            ("measured handoff", {
                "disposition": "handoff", "prevented_operation": "next task",
                "evidence": "measured context line", "dependency": "fresh session",
                "remaining_work": ["Task 1.2"], "reason": "rule context: token limit"}),
        ]:
            r, tp = fresh("state-" + re.sub(r"\W+", "-", label))
            plan_state(r, "set-blocker", 2, "bl-1", blocker)
            rc, out, _ = run_hook(hook_payload(r, text_path=transcript(r, "Next is Task 1.2")),
                                  hookdir, env_on)
            check(f"legitimate stop allows: {label}", out.get("decision") == "allow", out)

        # A finished run with no master owes nothing and allows the stop.
        r = t / "finished"
        r.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(r)], check=True)
        git(r, "commit", "-q", "--allow-empty", "-m", "base")
        (r / "plan.md").write_text(
            "# Project Plan: Finished test\nDate: 2026-12-26\n\n## Stage 1: Work\n"
            "### Task 1.1: First\n- **Status:** [x]\n\n### Stage 1 Gate\n- [x] `true`\n\n"
            "**Completed:** 2026-12-26 — test\n")
        plan_state(r, "init", 0, "init-1", {"plan": "plan.md", "source": "test", "scope": "plan"})
        plan_state(r, "transition", 1, "tr-1",
                   {"phase": "task", "stage": 1, "task": "1.1", "task_desc": "First"})
        bind_session(r)
        capture(r)
        plan_state(r, "finish", 2, "fin-1", {"evidence": "closed out"})
        rc, out, _ = run_hook(hook_payload(r, text_path=transcript(r, "Next is Task 1.2")),
                              hookdir, env_on)
        check("legitimate stop allows: finished run", out.get("decision") == "allow", out)

        # A repairing run in an open fix round continues.
        r, tp = fresh("repairing")
        plan_state(r, "transition", 2, "gate-1", {
            "phase": "gate", "stage": 1,
            "gate": {"id": "stage-1", "repair_revision": "abc1234", "checks": ["check one"]}})
        plan_state(r, "begin-round", 3, "round-1", {"gate_id": "stage-1"})
        rc, out, _ = run_hook(hook_payload(r, text_path=tp), hookdir, env_on)
        check("a repairing disposition continues the open fix round",
              out.get("decision") == "continue", out)

        # A finished sub-plan whose open master still lacks its closing line continues to
        # the master close-out.
        r = t / "owed-master"
        r.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(r)], check=True)
        git(r, "commit", "-q", "--allow-empty", "-m", "base")
        (r / "x-plan.md").write_text(
            "# Project Plan: Sub\nMaster: ./m-master-plan.md\nDate: 2026-12-26\n\n"
            "## Stage 1: Work\n### Task 1.1: First\n- **Status:** [x]\n\n"
            "### Stage 1 Gate\n- [x] `true`\n\n**Completed:** 2026-12-26 — test\n")
        (r / "m-master-plan.md").write_text(
            "# Master Plan: m\n\n## Sub-plans\n\n### Sub-plan 1: x\n"
            "- **Status:** [ ]\n- **Plan:** ./x-plan.md\n- **Depends on:** none\n"
            "**Gate:**\n- [x] `true`\n")
        plan_state(r, "init", 0, "init-1", {"plan": "x-plan.md", "source": "test", "scope": "plan"})
        plan_state(r, "transition", 1, "tr-1",
                   {"phase": "task", "stage": 1, "task": "1.1", "task_desc": "First"})
        bind_session(r)
        capture(r)
        plan_state(r, "finish", 2, "fin-1", {"evidence": "closed out"})
        rc, out, _ = run_hook(hook_payload(r, text_path=transcript(r, "All done.")),
                              hookdir, env_on)
        check("a finished sub-plan with an owed master close-out continues",
              out.get("decision") == "continue"
              and "master close-out owed" in out.get("reason", ""), out)

        for label, mutate in [
            ("missing binding", lambda r, s: (r / ".claude" / "plan-context.json").unlink()),
            ("stale binding", None),
            ("disabled binding", None),
            ("foreign run binding", None),
            ("foreign conversation", None),
            ("branch mismatch", None),
        ]:
            r, tp = fresh("bind-" + re.sub(r"\W+", "-", label))
            sp = r / ".claude" / "plan-context.json"
            s = json.loads(sp.read_text())
            if label == "missing binding":
                mutate(r, s)
            elif label == "stale binding":
                old = (datetime.datetime.now(datetime.timezone.utc)
                       - datetime.timedelta(hours=13)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                s["sessions"]["conv-1"]["updated"] = old
                sp.write_text(json.dumps(s))
            elif label == "disabled binding":
                s["sessions"]["conv-1"]["enabled"] = False
                sp.write_text(json.dumps(s))
            elif label == "foreign run binding":
                s["sessions"]["conv-1"]["run_id"] = "another-run"
                sp.write_text(json.dumps(s))
            elif label == "branch mismatch":
                s["sessions"]["conv-1"]["branch"] = "other"
                sp.write_text(json.dumps(s))
            if label == "missing binding":
                pass
            p = hook_payload(r, text_path=tp)
            if label == "foreign conversation":
                p["conversationId"] = "conv-other"
                p["rootConversationId"] = "conv-other"
            rc, out, _ = run_hook(p, hookdir, env_on)
            check(f"legitimate stop allows: {label}", out.get("decision") == "allow", out)

        r, tp = fresh("malformed")
        rc, out, _ = run_hook(None, hookdir, env_on, raw="{not json")
        check("malformed stdin allows fail-open", rc == 0 and out.get("decision") == "allow", out)
        state_file = r / ".claude" / "plan-progress.json"
        good_state = state_file.read_text()
        state_file.write_text("{bad")
        rc, out, _ = run_hook(hook_payload(r, text_path=tp), hookdir, env_on)
        check("malformed state allows fail-open", out.get("decision") == "allow", out)
        state_file.write_text(good_state)
        counter = r / ".claude" / "plan-continue-count.json"
        counter.write_text("{bad")
        rc, out, _ = run_hook(hook_payload(r, text_path=tp), hookdir, env_on)
        check("malformed counter allows fail-open", out.get("decision") == "allow", out)
        counter.unlink()
        rc, out, _ = run_hook(hook_payload(r, text_path=tp), hookdir,
                              {**env_on, "ANTIGRAVITY_PLAN_CONTINUE_HOOK_TIMEOUT": "0.0001"})
        check("classifier timeout allows fail-open",
              out.get("decision") == "allow"
              and not (r / ".claude" / "plan-continue-count.json").exists(), out)

        # counter write failure: read-only .claude directory allows and leaves no count
        r, tp = fresh("counter-fail")
        (r / ".claude").chmod(0o555)
        try:
            rc, out, _ = run_hook(hook_payload(r, text_path=tp), hookdir, env_on)
        finally:
            (r / ".claude").chmod(0o755)
        check("counter-write failure allows fail-open",
              out.get("decision") == "allow"
              and not (r / ".claude" / "plan-continue-count.json").exists(), out)

        # 3. Hook process cwd is the plugin folder; payload cwd locates the repo.
        r, tp = fresh("cwd-diff")
        p = hook_payload(r, text_path=tp)
        rc, out, _ = run_hook(p, Path("/tmp"), env_on)
        check("payload cwd, not the hook process cwd, locates the run",
              out.get("decision") == "continue", out)
        p2 = hook_payload(r, text_path=tp)
        p2["cwd"] = "/tmp"
        rc, out, _ = run_hook(p2, r, env_on)
        check("a payload cwd outside the run does not bind by the hook's own folder",
              out.get("decision") == "allow", out)

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
