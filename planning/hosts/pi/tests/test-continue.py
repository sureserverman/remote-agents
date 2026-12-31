#!/usr/bin/env python3
"""Continuation suite for the Pi `agent_before_settle` adapter.

    python3 hosts/pi/tests/test-continue.py

Checks the built extension's continuation helpers and boundary wiring:
  - an eligible early stop on a bound working run under PI_PLAN_CONTINUE=1 produces
    exactly one extension-authored custom_message continuation with a sanitized reason;
  - replaying the exact boundary allows and never doubles the durable count; the cap
    stops a loop; repairing and owed master close-out continue;
  - opt-out, abort/error/outcome, pending messages/approval/question, ACTION NEEDED,
    blocked/held/handoff/finished states, stale/malformed/foreign binding or state,
    timeout, malformed/symlink/FIFO/oversized counter and counter-write failure all
    allow the stop;
  - compatibility and explicit diagnostics, sanitized text bounds and earlier
    extension proposals preserved.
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
OUT = REPO / "packages" / "pi"
CONTINUE = OUT / "src" / "continue.ts"
PLAN_STATE = OUT / "skills" / "executing-plans" / "scripts" / "plan-state.py"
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


def bind_session(repo, session="sess-1", run_id=None, revision=None, branch="run", updated=None):
    state = json.loads((repo / ".claude" / "plan-progress.json").read_text())
    run_id = run_id or state["run_id"]
    revision = state["revision"] if revision is None else revision
    branch = branch or state["owner"]["branch"]
    stamp = updated or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    doc = {
        "schema": "pi-session-bindings.v1",
        "bindings": {
            session: {
                "session_id": session, "run_id": run_id, "revision": revision,
                "project_root": str(repo.resolve()), "branch": branch, "updated": stamp,
            }
        },
    }
    (repo / ".claude" / "plan-session-bindings.json").write_text(json.dumps(doc))


def make_repo(root, session="sess-1", bind=True):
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
    if bind:
        bind_session(root, session=session)
    return json.loads((root / ".claude" / "plan-progress.json").read_text())


NODE_SCRIPT = r"""
import { pathToFileURL } from "node:url";
const mod = await import(pathToFileURL(process.env.CONTINUE_MODULE).href);
const mode = process.env.CONTINUE_MODE || "evaluate";
const payload = JSON.parse(process.env.CONTINUE_INPUT || "{}");
if (mode === "support") {
  console.log(JSON.stringify(mod.continuationSupport(payload.version)));
} else if (mode === "detect") {
  console.log(JSON.stringify({ version: mod.detectPiVersion(payload.argv1, process.env) }));
} else if (mode === "sanitize") {
  console.log(JSON.stringify({ reason: mod.sanitizeReason(payload.text, payload.limit) }));
} else if (mode === "merge") {
  console.log(JSON.stringify(mod.mergeBoundaryResult(payload.event, payload.decision) ?? null));
} else {
  payload.env = process.env;
  const decision = mod.evaluateBeforeSettle(payload);
  console.log(JSON.stringify(decision));
}
"""


def node_call(mode, payload, env=None, timeout=30):
    e = dict(os.environ)
    for k in list(e):
        if k.startswith("PI_PLAN_CONTINUE") or k in ("PI_MODEL", "PI_PROVIDER_MODEL"):
            e.pop(k, None)
    e.update(env or {})
    e["CONTINUE_MODULE"] = str(CONTINUE.resolve())
    e["CONTINUE_MODE"] = mode
    e["CONTINUE_INPUT"] = json.dumps(payload)
    r = subprocess.run(["node", "--input-type=module", "-"], input=NODE_SCRIPT,
                       capture_output=True, text=True, timeout=timeout, env=e)
    if r.returncode != 0:
        return None, r.stderr
    try:
        return json.loads(r.stdout.strip().splitlines()[-1]), r.stderr
    except (ValueError, IndexError):
        return None, r.stdout + r.stderr


def evaluate(repo, session="sess-1", last_text="Next is Task 1.2", env=None, **extra):
    payload = {
        "packageRoot": str(OUT.resolve()),
        "cwd": str(repo),
        "sessionId": session,
        "lastText": last_text,
        "outcome": "completed",
        "aborted": False,
        "pendingMessages": 0,
        "hasPendingMessages": False,
        "pendingQuestion": False,
        "entries": [],
        "version": "1.11.0",
    }
    payload.update(extra)
    return node_call("evaluate", payload, env=env)


def main():
    check("built Pi continuation helper exists", OUT.is_dir() and CONTINUE.is_file(), str(CONTINUE))
    if not OUT.is_dir() or not CONTINUE.is_file():
        return 1
    index_text = (OUT / "src" / "index.ts").read_text()
    check("extension wires agent_before_settle and not agent_end/agent_settled for continuation",
          'pi.on("agent_before_settle"' in index_text
          and 'pi.on("agent_end"' not in index_text
          and 'pi.on("agent_settled"' not in index_text)

    # Compatibility diagnostics.
    for version, expect_enabled, phrase in [
        ("1.10.0", False, "incompatible"),
        ("1.11.0", True, None),
        ("2.0.0", True, None),
        (None, False, "cannot determine"),
    ]:
        out, err = node_call("support", {"version": version})
        ok = out is not None and out.get("enabled") is expect_enabled
        if not expect_enabled:
            ok = ok and phrase in (out.get("diagnostic") or "")
        check(f"continuation compatibility for {version!r}", ok, (out, err))
    pi_bin = shutil.which("pi")
    if pi_bin:
        real = str(Path(pi_bin).resolve())
        out, err = node_call("detect", {"argv1": real})
        check("installed Pi version is detected for compatibility",
              out and isinstance(out.get("version"), str)
              and re.fullmatch(r"\d+\.\d+\.\d+", out["version"]) is not None, (out, err))

    # Sanitizer and merge.
    dirty = "bad\u202etext\x00\x07\n\n\n\n" + "x" * 3000
    out, _ = node_call("sanitize", {"text": dirty, "limit": 2048})
    reason = out["reason"] if out else ""
    check("sanitized continuation text strips control and bidi characters and bounds bytes",
          "\u202e" not in reason and "\x00" not in reason and "\x07" not in reason
          and len(reason.encode("utf-8")) <= 2048 and "\n\n\n" not in reason, reason[:120])
    out, _ = node_call("sanitize", {"text": "   ", "limit": 2048})
    check("empty continuation reason has a safe fallback", bool(out and out["reason"].strip()), out)
    earlier = {"type": "custom", "customType": "earlier", "data": 1}
    entry = {"type": "custom_message", "customType": "plan-continue", "content": "go", "display": False}
    merged, err = node_call("merge", {"event": {"entries": [earlier]},
                                      "decision": {"action": "continue", "entry": entry}})
    check("continuation preserves earlier extension proposals and appends its own entry",
          merged and merged.get("continue") is True
          and merged.get("entries") == [earlier, entry], (merged, err))
    merged2, _ = node_call("merge", {"event": {"entries": [earlier, entry]},
                                     "decision": {"action": "continue", "entry": entry}})
    check("an existing continuation entry is not duplicated",
          merged2 and merged2.get("entries") == [earlier, entry], merged2)
    merged3, _ = node_call("merge", {"event": {"entries": [earlier]},
                                     "decision": {"action": "allow", "reason": "no"}})
    check("an allowed stop leaves earlier boundary proposals untouched", merged3 is None, merged3)

    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        # 1. Eligible continuation, durable counter, replay and cap.
        repo = t / "repo"
        state = make_repo(repo)
        env_on = {"PI_PLAN_CONTINUE": "1", "PI_PLAN_CONTINUE_MAX": "2"}
        rc, err = evaluate(repo, env=env_on)
        check("an eligible early stop produces one extension-authored custom_message continue",
              rc and rc.get("action") == "continue"
              and isinstance(rc.get("entry"), dict)
              and rc["entry"].get("type") == "custom_message"
              and rc["entry"].get("customType") == "plan-continue"
              and rc["entry"].get("display") is False
              and isinstance(rc["entry"].get("content"), str)
              and 0 < len(rc["entry"]["content"].encode()) <= 2048
              and rc.get("count") == 1, (rc, err))
        cpath = repo / ".claude" / "plan-continue-count.json"
        c1 = json.loads(cpath.read_text())
        key = next(iter(c1["counts"]))
        check("durable counter is private, per-run and stores the event signature",
              stat.S_IMODE(cpath.stat().st_mode) == 0o600
              and c1.get("schema") == "pi-plan-continue-count.v1"
              and c1.get("run_id") == state["run_id"]
              and c1["counts"][key]["count"] == 1
              and isinstance(c1["counts"][key]["last_event"], str), c1)
        replay, _ = evaluate(repo, env=env_on)
        c2 = json.loads(cpath.read_text())
        check("replaying the exact boundary allows without doubling the count",
              replay and replay.get("action") == "allow"
              and c2["counts"][key]["count"] == 1, (replay, c2))
        second, _ = evaluate(repo, last_text="Next is Task 1.3", env=env_on)
        c3 = json.loads(cpath.read_text())
        check("a new eligible boundary advances the count under the cap",
              second and second.get("action") == "continue"
              and c3["counts"][key]["count"] == 2, (second, c3))
        capped, _ = evaluate(repo, last_text="Next is Task 1.4", env=env_on)
        c4 = json.loads(cpath.read_text())
        check("the no-progress cap allows the stop and never exceeds the cap",
              capped and capped.get("action") == "allow"
              and c4["counts"][key]["count"] == 2, (capped, c4))
        for n in range(5, 8):
            capped, _ = evaluate(repo, last_text=f"Next is Task 1.{n}", env=env_on)
            if capped and capped.get("action") != "allow":
                break
        check("further boundaries past the cap never recurse", capped.get("action") == "allow")

        # 2. Opt-out and legitimate stops.
        def fresh(name, bind=True):
            r = t / name
            s = make_repo(r, bind=bind)
            return r, s

        r, _ = fresh("optout")
        out, _ = evaluate(r, env={})
        check("continuation is opt-in and creates no counter",
              out.get("action") == "allow"
              and not (r / ".claude" / "plan-continue-count.json").exists(), out)
        out, _ = evaluate(r, env={"PI_PLAN_CONTINUE": "0"})
        check("PI_PLAN_CONTINUE=0 allows", out.get("action") == "allow", out)
        out, _ = evaluate(r, env={"PI_PLAN_CONTINUE": "1", "PI_PLAN_CONTINUE_MAX": "0"})
        check("max 0 allows without a counter",
              out.get("action") == "allow"
              and not (r / ".claude" / "plan-continue-count.json").exists(), out)

        for label, kwargs, env in [
            ("aborted outcome", {"outcome": "aborted"}, env_on),
            ("error outcome", {"outcome": "error"}, env_on),
            ("aborted signal", {"aborted": True}, env_on),
            ("pending messages", {"pendingMessages": 1}, env_on),
            ("pending approvals", {"hasPendingMessages": True}, env_on),
            ("pending owner question", {"pendingQuestion": True}, env_on),
            ("ACTION NEEDED text", {"last_text": "ACTION NEEDED: decide this"}, env_on),
            ("incompatible version", {"version": "1.10.0"}, env_on),
        ]:
            r, _ = fresh("legit-" + re.sub(r"\W+", "-", label))
            out, _ = evaluate(r, env=env, **kwargs)
            check(f"legitimate stop allows: {label}",
                  out and out.get("action") == "allow"
                  and not (r / ".claude" / "plan-continue-count.json").exists(), out)

        # 3. Deliberate state stops and eligible state dispositions.
        for label, blocker in [
            ("blocked awaiting owner", {
                "disposition": "awaiting_owner_decision", "prevented_operation": "next task",
                "evidence": "owner must decide", "dependency": "owner answer",
                "remaining_work": ["Task 1.2"]}),
            ("held waiting external", {
                "disposition": "waiting_external", "prevented_operation": "dependency",
                "evidence": "external service", "dependency": "service",
                "remaining_work": ["Task 1.2"]}),
            ("measured handoff", {
                "disposition": "handoff", "prevented_operation": "next task",
                "evidence": "measured context", "dependency": "fresh session",
                "remaining_work": ["Task 1.2"], "reason": "rule context: limit",
                "handoff_id": "h-0123456789abcdef0123"}),
        ]:
            r, state = fresh("state-" + re.sub(r"\W+", "-", label))
            plan_state(r, "set-blocker", 2, "bl-1", blocker)
            out, _ = evaluate(r, env=env_on)
            check(f"legitimate stop allows: {label}", out and out.get("action") == "allow", out)

        r, _ = fresh("repairing")
        plan_state(r, "transition", 2, "gate-1", {
            "phase": "gate", "stage": 1,
            "gate": {"id": "stage-1", "repair_revision": "abc1234", "checks": ["check one"]}})
        plan_state(r, "begin-round", 3, "round-1", {"gate_id": "stage-1"})
        out, _ = evaluate(r, env=env_on)
        check("a repairing disposition continues the open fix round",
              out and out.get("action") == "continue", out)

        # A finished run with no owed close-out allows; owed master close-out continues.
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
        plan_state(r, "finish", 2, "fin-1", {"evidence": "closed out"})
        out, _ = evaluate(r, env=env_on)
        check("a finished run with no owed close-out allows the stop",
              out and out.get("action") == "allow", out)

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
        plan_state(r, "finish", 2, "fin-1", {"evidence": "closed out"})
        out, _ = evaluate(r, last_text="All done.", env=env_on)
        check("a finished sub-plan with an owed master close-out continues",
              out and out.get("action") == "continue"
              and "master close-out owed" in (out.get("reason") or ""), out)

        # 4. Binding, staleness and malformed input failures.
        for label in ["missing binding", "stale binding", "malformed binding",
                      "foreign session", "branch mismatch", "foreign run",
                      "ambiguous binding", "missing state", "malformed state",
                      "stale state"]:
            r, state = fresh("bind-" + re.sub(r"\W+", "-", label))
            bpath = r / ".claude" / "plan-session-bindings.json"
            if label == "missing binding":
                bpath.unlink()
            elif label == "stale binding":
                old = (datetime.datetime.now(datetime.timezone.utc)
                       - datetime.timedelta(hours=13)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                doc = json.loads(bpath.read_text())
                doc["bindings"]["sess-1"]["updated"] = old
                bpath.write_text(json.dumps(doc))
            elif label == "malformed binding":
                bpath.write_text("{bad")
            elif label == "foreign session":
                do_eval_kwargs = {"session": "sess-other"}
            elif label == "branch mismatch":
                doc = json.loads(bpath.read_text())
                doc["bindings"]["sess-1"]["branch"] = "other"
                bpath.write_text(json.dumps(doc))
            elif label == "foreign run":
                doc = json.loads(bpath.read_text())
                doc["bindings"]["sess-1"]["run_id"] = "other-run"
                bpath.write_text(json.dumps(doc))
            elif label == "ambiguous binding":
                doc = json.loads(bpath.read_text())
                doc["bindings"]["sess-2"] = dict(doc["bindings"]["sess-1"], session_id="sess-2")
                bpath.write_text(json.dumps(doc))
            elif label == "missing state":
                (r / ".claude" / "plan-progress.json").unlink()
            elif label == "malformed state":
                (r / ".claude" / "plan-progress.json").write_text("{bad")
            elif label == "stale state":
                sp = r / ".claude" / "plan-progress.json"
                doc = json.loads(sp.read_text())
                doc["updated"] = (datetime.datetime.now(datetime.timezone.utc)
                                  - datetime.timedelta(hours=13)).strftime(
                                      "%Y-%m-%dT%H:%M:%S.%fZ")
                sp.write_text(json.dumps(doc))
            kwargs = do_eval_kwargs if label == "foreign session" else {}
            out, _ = evaluate(r, env=env_on, **kwargs)
            check(f"foreign/stale/malformed input allows: {label}",
                  out and out.get("action") == "allow", out)

        # Counter safety and failure paths.
        r, _ = fresh("counter-malformed")
        (r / ".claude" / "plan-continue-count.json").write_text("{bad")
        out, _ = evaluate(r, env=env_on)
        check("a malformed counter allows fail-open", out.get("action") == "allow", out)

        r, _ = fresh("counter-symlink")
        outside = t / "outside-counter.json"
        outside.write_text("{}")
        cp = r / ".claude" / "plan-continue-count.json"
        cp.symlink_to(outside)
        out, _ = evaluate(r, env=env_on)
        check("a symlinked counter allows and is not written through",
              out.get("action") == "allow"
              and cp.is_symlink() and outside.read_text() == "{}", out)

        r, _ = fresh("counter-fifo")
        cp = r / ".claude" / "plan-continue-count.json"
        os.mkfifo(cp)
        start = datetime.datetime.now()
        out, _ = evaluate(r, env=env_on, timeout=10)
        check("a FIFO counter allows without blocking",
              out.get("action") == "allow"
              and (datetime.datetime.now() - start).total_seconds() < 3, out)

        r, _ = fresh("counter-oversize")
        cp = r / ".claude" / "plan-continue-count.json"
        cp.write_bytes(b"{" + b" " * (64 * 1024 + 10) + b"}")
        out, _ = evaluate(r, env=env_on)
        check("an oversized counter allows", out.get("action") == "allow", out)

        r, _ = fresh("counter-write-fail")
        (r / ".claude").chmod(0o555)
        try:
            out, _ = evaluate(r, env=env_on)
            check("a counter-write failure allows fail-open",
                  out.get("action") == "allow"
                  and not (r / ".claude" / "plan-continue-count.json").exists(), out)
        finally:
            (r / ".claude").chmod(0o755)

        r, _ = fresh("timeout")
        out, _ = evaluate(r, env={**env_on, "PI_PLAN_CONTINUE_HOOK_TIMEOUT": "0.0001"})
        check("a classifier timeout allows fail-open without a counter",
              out.get("action") == "allow"
              and not (r / ".claude" / "plan-continue-count.json").exists(), out)

        r, _ = fresh("cwd-outside")
        out, _ = evaluate(r, cwd="/tmp", env=env_on)
        check("the payload cwd, not a repository guess, must locate the run",
              out.get("action") == "allow", out)

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
