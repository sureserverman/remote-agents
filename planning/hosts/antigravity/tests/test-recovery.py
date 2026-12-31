#!/usr/bin/env python3
"""Recovery and handoff suite for the Antigravity host.

    python3 hosts/antigravity/tests/test-recovery.py

Checks the built plugin's PreInvocation recovery adapter and the shipped handoff tools:
  - root hooks.json registers the relative PreInvocation run-card adapter;
  - a reliable explicit compaction/summary boundary in a bound top-level session
    injects the run card once on the first PreInvocation request (correct next task and
    script calls, card from core run-card.py), records the boundary and returns no card
    on a duplicate request; a new boundary injects once again;
  - no boundary / startup-only / malformed / unsafe transcript path never invents a
    compaction card; manual fallback `run-card.py --root` prints the correct card with no
    supervisor;
  - a held run (awaiting owner decision), foreign conversation/run/project, disabled
    or stale binding and a mismatched rootConversationId see no card;
  - supervisor ID, checkpoint RESUME HERE block, verify, same-root one-shot accept and
    a second different-session acceptance refusal work without copying state pointers.
"""
import datetime
import json
import os
import shlex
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
HOOK = OUT / "scripts" / "run-card-hook.py"
FIXTURE = HERE.parent / "fixtures" / "agy-1.6.4-hooks.json"
CAPTURE = OUT / "scripts" / "usage-capture.py"
PLAN_STATE = OUT / "skills" / "executing-plans" / "scripts" / "plan-state.py"
RUN_CARD = OUT / "skills" / "executing-plans" / "scripts" / "run-card.py"
ENVELOPE = OUT / "skills" / "executing-plans" / "scripts" / "handoff-envelope.py"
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


def plan_state(repo, op, rev, opid, payload, env=None):
    r = subprocess.run([sys.executable, "-B", str(PLAN_STATE), op, "--repo", str(repo),
                        "--expected-revision", str(rev), "--operation-id", opid],
                       input=json.dumps(payload), capture_output=True, text=True,
                       timeout=60, env={**os.environ, **(env or {})})
    return r


def make_repo(root):
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(root)], check=True)
    git(root, "commit", "-q", "--allow-empty", "-m", "base")
    (root / "plan.md").write_text(
        "# Project Plan: Recovery test\nDate: 2026-12-26\n\n"
        "## Stage 1: Work\n**Goal:** do work.\n**Outcomes:** works.\n"
        "**Depends on:** none\n**Blocks:** none\n**Risk:** LOW\n**Rollback:** revert.\n\n"
        "### Task 1.1: First\n- **Status:** [x]\n- **Depends on:** none\n"
        "- **Blocks:** Task 1.2\n- **Dispatch:** NO\n- **Test:** `true`\n\n"
        "### Task 1.2: Second\n- **Status:** [ ]\n- **Depends on:** Task 1.1\n"
        "- **Blocks:** none\n- **Dispatch:** NO\n- **Test:** `true`\n"
        "- **Red-Green max cycles:** 3\n")
    assert plan_state(root, "init", 0, "init-1",
                      {"plan": "plan.md", "source": "test", "scope": "plan"}).returncode == 0
    assert plan_state(root, "transition", 1, "tr-1",
                      {"phase": "task", "stage": 1, "task": "1.2",
                       "task_desc": "Second"}).returncode == 0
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


def bind(repo, conversation="conv-1"):
    payload = {
        "conversationId": conversation, "rootConversationId": conversation,
        "cwd": str(repo), "workspace": {"current_dir": str(repo), "repo_root": str(repo)},
        "model": {"id": "gemini-test"},
        "context_window": {"context_window_size": 1000, "context_tokens": 100},
        "current_usage": {"context_tokens": 100},
    }
    r = subprocess.run([sys.executable, "-B", str(CAPTURE), "--write"], cwd=repo,
                       input=json.dumps(payload), capture_output=True, text=True, timeout=30)
    if r.returncode != 0 or not json.loads(r.stdout).get("written"):
        raise RuntimeError(f"bind failed: {r.stdout}{r.stderr}")


def transcript(repo, lines):
    path = repo / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    return path


def pre_payload(repo, tp, conversation="conv-1", invocation=0, **extra):
    p = {"conversationId": conversation, "rootConversationId": conversation,
         "cwd": str(repo), "hookEventName": "PreInvocation", "invocationNum": invocation,
         "initialNumSteps": 3, "transcriptPath": str(tp)}
    p.update(extra)
    return p


def run_hook(payload, cwd, env=None, raw=None, timeout=30):
    e = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    e.update(env or {})
    data = raw if raw is not None else json.dumps(payload)
    r = subprocess.run([sys.executable, "-B", str(HOOK)], input=data, cwd=cwd,
                       capture_output=True, text=True, env=e, timeout=timeout)
    try:
        out = json.loads(r.stdout) if r.stdout.strip() else {}
    except ValueError:
        out = {}
    return r.returncode, out, r.stderr


def card_in(out):
    try:
        steps = out.get("injectSteps") or []
        return steps[0]["systemMessage"]["systemMessage"] if steps else ""
    except (KeyError, TypeError, IndexError):
        return ""


def successor_checks():
    """A session that resumes a held run gets the card before its first transition: the real
    plan-state.py, status-line sample and hooks, with the step list agy 1.6.4 wrote."""
    hold = {"prevented_operation": "Task 1.2", "evidence": "e", "dependency": "a new session",
            "remaining_work": ["Task 1.2"]}
    after = json.loads(FIXTURE.read_text())[
        "transcript_after_compaction"]
    with tempfile.TemporaryDirectory() as t:
        repo = Path(t).resolve() / "repo"
        make_repo(repo)
        r = plan_state(repo, "set-blocker", 2, "hold", {
            **hold, "disposition": "handoff", "reason": "context",
            "handoff_id": "h-a7ee187d1342b57b2eb8"})
        check("the predecessor puts the run on hold", r.returncode == 0, r.stdout + r.stderr)
        command = (f"echo '{json.dumps({**hold, 'disposition': 'working'})}' | "
                   f"python3 -B {shlex.quote(str(PLAN_STATE))} set-blocker --repo \"$PWD\" "
                   '--expected-revision 3 --operation-id resume; echo "exit $?"')
        r = subprocess.run(["bash", "-c", command], cwd=repo, capture_output=True, text=True, timeout=60)
        check("the successor resumes the run", "exit 0" in r.stdout, r.stdout + r.stderr)
        bind(repo, "successor")  # the status line's sample
        tp = transcript(repo, after)
        rc, out, _ = run_hook(pre_payload(repo, tp, "successor"), repo)
        check("a session the hook has not linked gets no card", rc == 0 and not card_in(out), out)
        subprocess.run([sys.executable, "-B", str(BIND)], timeout=30, text=True, capture_output=True,
                       input=json.dumps({
                           "conversationId": "successor", "rootConversationId": "successor",
                           "cwd": str(repo), "hookEventName": "PostToolUse", "toolCall": {
                               "id": "t1", "name": "run_command", "args": {"CommandLine": command}}}))
        rc, out, _ = run_hook(pre_payload(repo, tp, "successor"), repo)
        check("the successor gets the card before its first transition",
              rc == 0 and "Task 1.2" in card_in(out), out)
        rc, out, _ = run_hook(pre_payload(repo, tp, "successor", invocation=1), repo)
        check("the successor gets the card once", rc == 0 and not card_in(out), out)


def main():
    successor_checks()
    check("recovery adapter ships and is executable",
          HOOK.is_file() and os.access(HOOK, os.X_OK), str(HOOK))
    try:
        hooks = json.loads(HOOKS.read_text())
    except Exception:
        hooks = {}
    check("hooks.json registers run-card PreInvocation with a relative adapter path",
          isinstance(hooks, dict) and "run-card" in hooks
          and hooks["run-card"].get("PreInvocation") == [
              {"type": "command", "command": "./scripts/run-card-hook.py", "timeout": 10}],
          hooks.get("run-card"))

    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        # The transcript agy 1.6.4 really wrote around a /compact turn.
        real = json.loads(FIXTURE.read_text())
        live = t / "live"
        make_repo(live)
        bind(live)

        def host_payload(lines):
            return {**real["pre_invocation"], "conversationId": "conv-1",
                    "rootConversationId": "conv-1", "cwd": str(live),
                    "workspacePaths": [str(live)], "transcriptPath": str(transcript(live, lines))}
        before, after = real["transcript_before_compaction"], real["transcript_after_compaction"]
        rc, out, err = run_hook(host_payload(before), OUT / "scripts")
        check("the real transcript before the compaction gets no card", out == {}, (out, err))
        rc, out, err = run_hook(host_payload(after), OUT / "scripts")
        check("the real CHECKPOINT step injects the run card",
              card_in(out).startswith("PLAN RUN IN FLIGHT"), (out, err))
        rc, out, _ = run_hook(host_payload(after + before[-1:]), OUT / "scripts")
        check("later steps after the same CHECKPOINT inject no second card", out == {}, out)
        again = [s for s in after if s["type"] == "CHECKPOINT"]
        rc, out, _ = run_hook(host_payload(after + again), OUT / "scripts")
        check("a second CHECKPOINT injects the card once more",
              card_in(out).startswith("PLAN RUN IN FLIGHT"), out)

        repo = t / "repo"
        state = make_repo(repo)
        bind(repo)
        comp1 = transcript(repo, [
            {"type": "user", "text": "go"},
            {"type": "compaction", "summary": "first summary"},
        ])
        p = pre_payload(repo, comp1)
        rc, out, err = run_hook(p, OUT / "scripts")
        card = card_in(out)
        check("first PreInvocation after a compaction boundary injects the run card",
              rc == 0 and out.get("terminationBehavior") == ""
              and card.startswith("PLAN RUN IN FLIGHT"), (out, err))
        check("the card identifies the correct next task and calls",
              "Task 1.2 (Second)" in card and "plan-state.py transition" in card
              and "--expected-revision" in card and "context-usage.py" in card, card[:600])
        rec_path = repo / ".claude" / "plan-recovery.json"
        rec = json.loads(rec_path.read_text())
        check("the injected boundary is recorded privately (0600)",
              stat.S_IMODE(rec_path.stat().st_mode) == 0o600
              and "conv-1" in rec.get("injections", {}), rec)
        rc, out, _ = run_hook(p, OUT / "scripts")
        check("the same boundary on a later request does not inject again",
              out == {}, out)
        # New boundary injects once again.
        comp2 = transcript(repo, [
            {"type": "user", "text": "go"},
            {"type": "compaction", "summary": "first summary"},
            {"type": "user", "text": "continue"},
            {"type": "context_summary", "summary": "second summary"},
        ])
        rc, out, _ = run_hook(pre_payload(repo, comp2, invocation=2), OUT / "scripts")
        check("a new compaction boundary injects the card once more",
              card_in(out).startswith("PLAN RUN IN FLIGHT"), out)
        rc, out, _ = run_hook(pre_payload(repo, comp2, invocation=3), OUT / "scripts")
        check("the new boundary also injects only once", out == {}, out)

        # A boole-only boundary flag has no locator and does not pretend to prove a new
        # boundary; the manual fallback covers that host shape.
        plain = transcript(repo, [{"type": "user", "text": "go"}])
        p_bool = pre_payload(repo, plain, invocation=4)
        p_bool["summaryBoundary"] = True
        rc, out, _ = run_hook(p_bool, OUT / "scripts")
        check("a bare boolean boundary flag without a locator injects nothing", out == {}, out)

        # A non-boolean locator is a reliable boundary; each locator injects once.
        loc_repo = t / "locator"
        make_repo(loc_repo)
        bind(loc_repo)
        plain_loc = transcript(loc_repo, [{"type": "user", "text": "go"}])
        p_loc = pre_payload(loc_repo, plain_loc, invocation=5)
        p_loc["summaryBoundary"] = "summary-42"
        rc, out, _ = run_hook(p_loc, OUT / "scripts")
        check("a non-boolean boundary locator injects the card once",
              card_in(out).startswith("PLAN RUN IN FLIGHT"), out)
        rc, out, _ = run_hook(p_loc, OUT / "scripts")
        check("the same locator on a later request does not inject again", out == {}, out)
        p_loc2 = pre_payload(loc_repo, plain_loc, invocation=6)
        p_loc2["summaryBoundary"] = "summary-43"
        rc, out, _ = run_hook(p_loc2, OUT / "scripts")
        check("a new locator injects once more",
              card_in(out).startswith("PLAN RUN IN FLIGHT"), out)

        # Identical transcript boundary lines at different offsets are distinct boundaries.
        same_repo = t / "same-line"
        make_repo(same_repo)
        bind(same_repo)
        boundary = {"type": "compaction", "summary": "same text"}
        same = transcript(same_repo, [boundary])
        p_same = pre_payload(same_repo, same, invocation=7)
        rc, out, _ = run_hook(p_same, OUT / "scripts")
        check("identical-line boundary fixture injects once",
              card_in(out).startswith("PLAN RUN IN FLIGHT"), out)
        with same.open("a") as fh:
            fh.write(json.dumps(boundary) + "\n")
        p_same2 = pre_payload(same_repo, same, invocation=8)
        rc, out, _ = run_hook(p_same2, OUT / "scripts")
        check("an identical boundary line appended later counts as a new boundary",
              card_in(out).startswith("PLAN RUN IN FLIGHT"), out)

        # Manual fallback works with no supervisor and prints the correct card.
        e = {k: v for k, v in os.environ.items() if k != "PLANNING_SUPERVISOR_ID_CMD"}
        r = subprocess.run([sys.executable, "-B", str(RUN_CARD), "--root", str(repo)],
                           capture_output=True, text=True, env=e, cwd=t, timeout=60)
        check("manual run-card fallback prints the correct task and calls without a supervisor",
              r.returncode == 0 and "PLAN RUN IN FLIGHT" in r.stdout
              and "Task 1.2 (Second)" in r.stdout and "plan-state.py transition" in r.stdout,
              r.stdout[:400] + r.stderr)

        # No boundary / startup only never produces a card.
        startup = transcript(repo, [{"type": "user", "text": "hello"},
                                    {"role": "assistant", "content": "hi"}])
        rc, out, _ = run_hook(pre_payload(repo, startup, invocation=0), OUT / "scripts")
        check("startup or ordinary transcript without a summary boundary gets no card",
              out == {}, out)
        # Malformed payload/transcript, missing file, unsafe symlink transcript.
        rc, out, _ = run_hook(None, OUT / "scripts", raw="{bad")
        check("malformed PreInvocation input returns empty object", rc == 0 and out == {}, out)
        rc, out, _ = run_hook(pre_payload(repo, t / "missing.jsonl"), OUT / "scripts")
        check("missing transcript path returns no card", out == {}, out)
        target = t / "real-transcript.jsonl"
        target.write_text(comp1.read_text())
        link = repo / "link-transcript.jsonl"
        link.symlink_to(target)
        rc, out, _ = run_hook(pre_payload(repo, link), OUT / "scripts")
        check("a symlinked transcript is refused (no card from a shared path)", out == {}, out)

        # Held run sees no card.
        held_repo = t / "held"
        make_repo(held_repo)
        bind(held_repo)
        r = plan_state(held_repo, "set-blocker", 2, "bl-1", {
            "disposition": "awaiting_owner_decision",
            "prevented_operation": "next task", "evidence": "needs the owner",
            "dependency": "owner answer", "remaining_work": ["Task 1.2"]})
        check("fixture held-run state is valid", r.returncode == 0, r.stderr)
        tp_held = transcript(held_repo, [{"type": "compaction", "summary": "s"}])
        rc, out, _ = run_hook(pre_payload(held_repo, tp_held), OUT / "scripts")
        check("a held run gets no recovery card", out == {}, out)

        # Foreign / disabled / stale / mismatched binding sees no card.
        for label, mutate, extra in [
            ("foreign conversation", None,
             {"conversationId": "conv-other", "rootConversationId": "conv-other"}),
            ("mismatched rootConversationId", None, {"rootConversationId": "parent-9"}),
            ("disabled session", "disabled", {}),
            ("stale session", "stale", {}),
            ("foreign run id", "run", {}),
        ]:
            r = t / ("rec-" + label.replace(" ", "-"))
            make_repo(r)
            bind(r)
            if mutate == "disabled":
                sp = r / ".claude" / "plan-context.json"
                doc = json.loads(sp.read_text())
                doc["sessions"]["conv-1"]["enabled"] = False
                sp.write_text(json.dumps(doc))
            elif mutate == "stale":
                sp = r / ".claude" / "plan-context.json"
                doc = json.loads(sp.read_text())
                old = (datetime.datetime.now(datetime.timezone.utc)
                       - datetime.timedelta(hours=13)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                doc["sessions"]["conv-1"]["updated"] = old
                sp.write_text(json.dumps(doc))
            elif mutate == "run":
                sp = r / ".claude" / "plan-context.json"
                doc = json.loads(sp.read_text())
                doc["sessions"]["conv-1"]["run_id"] = "other-run"
                sp.write_text(json.dumps(doc))
            tp = transcript(r, [{"type": "compaction", "summary": "s"}])
            p = pre_payload(r, tp)
            p.update(extra)
            rc, out, _ = run_hook(p, OUT / "scripts")
            check(f"no recovery card for {label}", out == {}, out)

    # Supervisor ID, checkpoint, verify and same-root one-shot accept / duplicate refusal.
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        repo = t / "handoff-repo"
        make_repo(repo)
        sup1 = "echo sup-1"
        sup2 = "echo sup-2"
        env1 = {"PLANNING_SUPERVISOR_ID_CMD": sup1}
        r = subprocess.run([sys.executable, "-B", str(ENVELOPE), "new-id", "--root", str(repo)],
                           capture_output=True, text=True, timeout=60)
        hid = r.stdout.strip()
        check("supervisor protocol mints a handoff id", r.returncode == 0
              and hid.startswith("h-") and len(hid) == 22, (hid, r.stderr))
        proc = subprocess.run(
            [sys.executable, "-B", str(ENVELOPE), "checkpoint", "--root", str(repo),
             "--handoff-id", hid, "--plan", str(repo / "plan.md"), "--next", "Task 1.2",
             "--title", "Second", "--reason", "rule context: test", "--notes", "-"],
            input="waiting on the bounded test\n", capture_output=True, text=True,
            env={**os.environ, **env1}, timeout=60)
        check("checkpoint writes a RESUME HERE block with the handoff fields",
              proc.returncode == 0 and "RESUME HERE" in (repo / "plan.md").read_text()
              and f"handoff_id: {hid}" in (repo / "plan.md").read_text(), proc.stderr)
        proc = subprocess.run(
            [sys.executable, "-B", str(ENVELOPE), "ready", "--root", str(repo),
             "--handoff-id", hid, "--plan", str(repo / "plan.md")],
            capture_output=True, text=True, env={**os.environ, **env1}, timeout=60)
        check("ready publishes the handoff envelope under the supervisor id",
              proc.returncode == 0 and "ready.json" in proc.stdout, proc.stdout + proc.stderr)
        proc = subprocess.run(
            [sys.executable, "-B", str(ENVELOPE), "verify", "--root", str(repo),
             "--handoff-id", hid, "--plan", str(repo / "plan.md")],
            capture_output=True, text=True, timeout=60)
        check("verify accepts the checkpoint and ready envelope", proc.returncode == 0,
              proc.stdout + proc.stderr)
        # Hold the run with the measured handoff, then accept once and refuse a second session.
        block = plan_state(repo, "set-blocker", 2, "handoff-block", {
            "disposition": "handoff", "prevented_operation": "Task 1.2",
            "evidence": "measured context", "dependency": "fresh session",
            "remaining_work": ["Task 1.2"], "reason": "rule context: test",
            "handoff_id": hid})
        check("the source run records the held handoff blocker", block.returncode == 0,
              block.stderr)
        acc1 = subprocess.run(
            [sys.executable, "-B", str(ENVELOPE), "accept", "--root", str(repo),
             "--handoff-id", hid, "--plan", str(repo / "plan.md")],
            capture_output=True, text=True, env={**os.environ, **env1}, timeout=60)
        accepted = repo / ".claude" / "handoffs" / f"{hid}.accepted.json"
        check("same-root first accept succeeds and publishes one accepted outcome",
              acc1.returncode == 0 and accepted.is_file(), acc1.stdout + acc1.stderr)
        acc2 = subprocess.run(
            [sys.executable, "-B", str(ENVELOPE), "accept", "--root", str(repo),
             "--handoff-id", hid, "--plan", str(repo / "plan.md")],
            capture_output=True, text=True, env={**os.environ, "PLANNING_SUPERVISOR_ID_CMD": sup2}, timeout=60)
        check("a second acceptance by another session is refused (one-shot outcome)",
              acc2.returncode == 1 and "already accepted or failed" in acc2.stderr,
              acc2.stdout + acc2.stderr)
        check("no state pointer was copied into the handoff outcome",
              accepted.is_file() and not (accepted.parent / "plan-progress.json").exists())

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
