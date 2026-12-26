#!/usr/bin/env python3
"""Recovery and handoff suite for the Pi host.

    python3 hosts/pi/tests/test-recovery.py

Checks the built extension's compaction recovery adapter and shipped handoff tools:
  - a successful session_compact arms a marker and the next context request includes
    the verified run-card.py card exactly once; retry, compaction failure, reload,
    branch change, shutdown and projection loss clear/suppress stale markers;
  - the card identifies the correct next task and calls, played against real state;
  - held, foreign, ambiguous, stale and unbound sessions/cards see none, while an
    owed master close-out gets its finished card;
  - manual run-card.py fallback works with no supervisor or env;
  - supervisor ID, checkpoint RESUME HERE, verify and one-shot accept work for fresh
    and same-root sessions without copying state pointers.
"""
import datetime
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
OUT = REPO / "packages" / "pi"
RECOVERY = OUT / "src" / "recovery.ts"
PLAN_STATE = OUT / "skills" / "executing-plans" / "scripts" / "plan-state.py"
RUN_CARD = OUT / "skills" / "executing-plans" / "scripts" / "run-card.py"
ENVELOPE = OUT / "skills" / "executing-plans" / "scripts" / "handoff-envelope.py"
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


def iso(offset_minutes=0):
    t = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=offset_minutes)
    return t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def write_binding(repo, session="sess-1", run_id=None, revision=None, branch="run",
                  updated=None, extra_sessions=()):
    state = json.loads((repo / ".claude" / "plan-progress.json").read_text())
    run_id = run_id or state["run_id"]
    revision = state["revision"] if revision is None else revision
    stamp = updated or iso()
    bindings = {}
    for sid in (session, *extra_sessions):
        bindings[sid] = {
            "session_id": sid, "run_id": run_id, "revision": revision,
            "project_root": str(repo.resolve()), "branch": branch, "updated": stamp,
        }
    (repo / ".claude" / "plan-session-bindings.json").write_text(json.dumps({
        "schema": "pi-session-bindings.v1", "bindings": bindings,
    }))


def make_repo(root, session="sess-1", bind=True, branch="run"):
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--template=", "-b", branch, str(root)], check=True)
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
    plan_state(root, "init", 0, "init-1",
               {"plan": "plan.md", "source": "test", "scope": "plan"})
    plan_state(root, "transition", 1, "tr-1",
               {"phase": "task", "stage": 1, "task": "1.2", "task_desc": "Second"})
    if bind:
        write_binding(root, session=session)
    return json.loads((root / ".claude" / "plan-progress.json").read_text())


NODE_SCRIPT = r"""
import { pathToFileURL } from "node:url";
const mod = await import(pathToFileURL(process.env.RECOVERY_MODULE).href);
const input = JSON.parse(process.env.RECOVERY_INPUT);
const ctrl = new mod.RecoveryController({ packageRoot: input.packageRoot, env: process.env });
const results = [];
function ctx(action) {
  const sid = action.sessionId || input.sessionId;
  const cid = action.compactionId || null;
  const branchHas = action.branchHas !== false;
  const projectionHas = action.projectionHas !== false;
  const branch = cid && branchHas ? [{ type: "compaction", id: cid }] : [];
  const projection = { entries: cid && projectionHas ? [{ sourceEntry: { id: cid, type: "compaction" } }] : [] };
  return {
    cwd: action.cwd || input.cwd,
    sessionManager: {
      getSessionId: () => sid,
      getBranch: () => branch,
      buildSessionProjection: () => projection,
      getSessionFile: () => action.sessionFile || undefined,
    },
  };
}
for (const action of input.actions) {
  if (action.type === "compact") {
    ctrl.onCompact({ compactionEntry: { id: action.compactionId, tokensBefore: 100 },
                     reason: action.reason || "threshold" }, ctx(action));
    results.push({ type: "compact", ok: true });
  } else if (action.type === "compact_failed") {
    ctrl.onCompactFailed({}, ctx(action));
    results.push({ type: "compact_failed" });
  } else if (action.type === "session_start") {
    ctrl.onSessionStart({ reason: action.reason || "reload" }, ctx(action));
    results.push({ type: "session_start" });
  } else if (action.type === "session_shutdown") {
    ctrl.onSessionShutdown({ reason: action.reason || "quit" }, ctx(action));
    results.push({ type: "session_shutdown" });
  } else if (action.type === "branch_change") {
    ctrl.onBranchChange({}, ctx(action));
    results.push({ type: "branch_change" });
  } else if (action.type === "before_tool") {
    ctrl.beforeTool({}, ctx(action));
    results.push({ type: "before_tool" });
  } else if (action.type === "context") {
    const messages = action.messages || [{ role: "user", content: "go" }];
    const out = ctrl.onContext({ messages }, ctx(action));
    const injected = out && Array.isArray(out.messages)
      ? out.messages.filter((m) => m && m.role === "custom")
      : [];
    results.push({ type: "context", injected, count: out ? out.messages.length : null });
  }
}
console.log(JSON.stringify(results));
"""


def run_actions(repo, actions, env=None, timeout=60):
    e = dict(os.environ)
    for k in list(e):
        if k.startswith("PLANNING_") or k.startswith("PI_RUN_CARD") or k.startswith("PI_PLAN"):
            e.pop(k, None)
    e.update(env or {})
    e["RECOVERY_MODULE"] = str(RECOVERY.resolve())
    e["RECOVERY_INPUT"] = json.dumps({
        "packageRoot": str(OUT.resolve()), "cwd": str(repo), "sessionId": "sess-1",
        "actions": actions,
    })
    r = subprocess.run(["node", "--input-type=module", "-"], input=NODE_SCRIPT,
                       capture_output=True, text=True, timeout=timeout, env=e)
    if r.returncode != 0:
        return None, r.stderr
    try:
        return json.loads(r.stdout.strip().splitlines()[-1]), r.stderr
    except (ValueError, IndexError):
        return None, r.stdout + r.stderr


def context_card(results):
    if not results:
        return ""
    last = results[-1]
    if last.get("type") != "context" or not last.get("injected"):
        return ""
    content = last["injected"][0].get("content", "")
    return content if isinstance(content, str) else ""


def run_hook(args, repo, env=None, input_text=None, timeout=60):
    e = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    e.update(env or {})
    return subprocess.run([sys.executable, "-B", *args], cwd=str(repo),
                          input=input_text, capture_output=True, text=True, timeout=timeout, env=e)


def main():
    check("built Pi recovery helper exists", OUT.is_dir() and RECOVERY.is_file(), str(RECOVERY))
    if not OUT.is_dir() or not RECOVERY.is_file():
        return 1
    index_text = (OUT / "src" / "index.ts").read_text()
    check("extension wires session_compact/context/tool_call recovery boundary handlers",
          'pi.on("session_compact"' in index_text and 'pi.on("context"' in index_text
          and 'pi.on("tool_call"' in index_text)

    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        repo = t / "repo"
        make_repo(repo)

        # 1. Successful compaction injects the run card once on the next request.
        act = [
            {"type": "compact", "compactionId": "c1"},
            {"type": "context", "compactionId": "c1"},
            {"type": "context", "compactionId": "c1"},
            {"type": "context", "compactionId": "c1"},
        ]
        results, err = run_actions(repo, act)
        card = context_card(results[:2])
        first = results[1] if results and len(results) > 1 else {}
        second = results[2] if results and len(results) > 2 else {}
        check("first context after compaction injects one run card",
              results and first.get("type") == "context" and len(first.get("injected", [])) == 1
              and first["injected"][0].get("role") == "custom"
              and first["injected"][0].get("customType") == "run-card"
              and first["injected"][0].get("display") is False
              and card.startswith("PLAN RUN IN FLIGHT"), (results, err))
        check("the card identifies the correct next task and calls",
              "Task 1.2 (Second)" in card and "plan-state.py transition" in card
              and "--expected-revision" in card and "context-usage.py" in card,
              card[:600])
        check("the same compaction injects only once",
              second.get("injected") == [], second)
        check("a later context request after delivery sees no card",
              results and results[-1].get("injected") == [], results)

        # A new compaction boundary injects once again.
        results, _ = run_actions(repo, [
            {"type": "compact", "compactionId": "c2"},
            {"type": "context", "compactionId": "c2"},
            {"type": "context", "compactionId": "c2"},
        ])
        check("a new compaction boundary injects once more",
              len(results[1].get("injected", [])) == 1
              and results[2].get("injected") == [], results)

        # 2. Retry, failure, reload, branch change, shutdown and projection checks.
        for label, actions in [
            ("compaction failure clears the marker", [
                {"type": "compact", "compactionId": "c1"},
                {"type": "compact_failed", "compactionId": "c1"},
                {"type": "context", "compactionId": "c1"}]),
            ("reload clears the marker", [
                {"type": "compact", "compactionId": "c1"},
                {"type": "session_start", "reason": "reload", "compactionId": "c1"},
                {"type": "context", "compactionId": "c1"}]),
            ("shutdown clears the marker", [
                {"type": "compact", "compactionId": "c1"},
                {"type": "session_shutdown", "compactionId": "c1"},
                {"type": "context", "compactionId": "c1"}]),
            ("branch change clears the marker", [
                {"type": "compact", "compactionId": "c1"},
                {"type": "branch_change", "compactionId": "c1"},
                {"type": "context", "compactionId": "c1"}]),
            ("projection loss before a tool action clears the marker", [
                {"type": "compact", "compactionId": "c1"},
                {"type": "before_tool", "compactionId": "c1", "projectionHas": False},
                {"type": "context", "compactionId": "c1"}]),
            ("compaction not on the current branch projects no card", [
                {"type": "compact", "compactionId": "c1"},
                {"type": "context", "compactionId": "c1", "branchHas": False}]),
            ("compaction not in the projection projects no card", [
                {"type": "compact", "compactionId": "c1"},
                {"type": "context", "compactionId": "c1", "projectionHas": False}]),
        ]:
            results, err = run_actions(repo, actions)
            check(label, results and results[-1].get("injected") == [], (results, err))
        results, _ = run_actions(repo, [
            {"type": "compact", "compactionId": "c1"},
            {"type": "compact", "compactionId": "c2"},
            {"type": "context", "compactionId": "c2"},
            {"type": "context", "compactionId": "c2"},
        ])
        check("a retried compaction overwrites the marker and injects once",
              results and len(results[2].get("injected", [])) == 1
              and results[3].get("injected") == [], results)

        # 3. Manual fallback works without a supervisor.
        env = {k: v for k, v in os.environ.items() if k != "PLANNING_SUPERVISOR_ID_CMD"}
        r = subprocess.run([sys.executable, "-B", str(RUN_CARD), "--root", str(repo)],
                           capture_output=True, text=True, env=env, cwd=str(t), timeout=60)
        check("manual run-card fallback prints the correct task and calls without a supervisor",
              r.returncode == 0 and r.stdout.startswith("PLAN RUN IN FLIGHT")
              and "Task 1.2 (Second)" in r.stdout and "plan-state.py transition" in r.stdout,
              r.stdout[:400] + r.stderr)

        # 4. Held and owed-master states.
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
                "remaining_work": ["Task 1.2"], "reason": "rule context: test",
                "handoff_id": "h-0123456789abcdef0123"}),
        ]:
            r = t / ("held-" + re.sub(r"\W+", "-", label))
            make_repo(r)
            plan_state(r, "set-blocker", 2, "bl-1", blocker)
            results, err = run_actions(r, [
                {"type": "compact", "compactionId": "c1"},
                {"type": "context", "compactionId": "c1"},
            ])
            check(f"held run gets no card: {label}",
                  results and results[-1].get("injected") == [], (results, err))

        owed = t / "owed-master"
        owed.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(owed)], check=True)
        git(owed, "commit", "-q", "--allow-empty", "-m", "base")
        (owed / "x-plan.md").write_text(
            "# Project Plan: Sub\nMaster: ./m-master-plan.md\nDate: 2026-12-26\n\n"
            "## Stage 1: Work\n### Task 1.1: First\n- **Status:** [x]\n\n"
            "### Stage 1 Gate\n- [x] `true`\n\n**Completed:** 2026-12-26 — test\n")
        (owed / "m-master-plan.md").write_text(
            "# Master Plan: m\n\n## Sub-plans\n\n### Sub-plan 1: x\n"
            "- **Status:** [ ]\n- **Plan:** ./x-plan.md\n- **Depends on:** none\n"
            "**Gate:**\n- [x] `true`\n")
        plan_state(owed, "init", 0, "init-1",
                   {"plan": "x-plan.md", "source": "test", "scope": "plan"})
        plan_state(owed, "transition", 1, "tr-1",
                   {"phase": "task", "stage": 1, "task": "1.1", "task_desc": "First"})
        write_binding(owed)
        plan_state(owed, "finish", 2, "fin-1", {"evidence": "closed out"})
        results, err = run_actions(owed, [
            {"type": "compact", "compactionId": "c1"},
            {"type": "context", "compactionId": "c1"},
        ])
        card = context_card(results)
        check("a finished sub-plan with an owed master close-out gets its finished card",
              results and len(results[-1].get("injected", [])) == 1
              and card.startswith("PLAN RUN FINISHED"), (results, err))

        # 5. Foreign, ambiguous, stale and missing bindings see no card.
        for label in ["missing binding", "stale binding", "malformed binding",
                      "foreign session", "branch mismatch", "foreign run",
                      "ambiguous binding", "missing state"]:
            r = t / ("bind-" + re.sub(r"\W+", "-", label))
            make_repo(r)
            bpath = r / ".claude" / "plan-session-bindings.json"
            sid = "sess-1"
            if label == "missing binding":
                bpath.unlink()
            elif label == "stale binding":
                doc = json.loads(bpath.read_text())
                doc["bindings"]["sess-1"]["updated"] = iso(-13 * 60)
                bpath.write_text(json.dumps(doc))
            elif label == "malformed binding":
                bpath.write_text("{bad")
            elif label == "foreign session":
                sid = "sess-other"
            elif label == "branch mismatch":
                write_binding(r, branch="other")
            elif label == "foreign run":
                write_binding(r, run_id="other-run")
            elif label == "ambiguous binding":
                write_binding(r, extra_sessions=("sess-2",))
            elif label == "missing state":
                (r / ".claude" / "plan-progress.json").unlink()
            results, err = run_actions(r, [
                {"type": "compact", "compactionId": "c1", "sessionId": sid},
                {"type": "context", "compactionId": "c1", "sessionId": sid},
            ])
            check(f"no card for {label}", results and results[-1].get("injected") == [],
                  (results, err))

        # A card selected for another worktree's run (foreign card) is suppressed.
        other = t / "other-worktree"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "side", str(other)],
                       check=True)
        (other / "plan.md").write_text(
            "# Project Plan: Other\nDate: 2026-12-26\n\n## Stage 1: Work\n"
            "### Task 1.1: Other task\n- **Status:** [ ]\n")
        plan_state(other, "init", 0, "init-other",
                   {"plan": "plan.md", "source": "test", "scope": "plan"})
        plan_state(other, "transition", 1, "tr-other",
                   {"phase": "task", "stage": 1, "task": "1.1", "task_desc": "Other task"})
        write_binding(repo)
        transcript = t / "session-foreign.jsonl"
        other_state = json.loads((other / ".claude" / "plan-progress.json").read_text())
        receipt_text = (f'{{"operation": "transition", "operation_id": "tr-other", '
                        f'"revision": {other_state["revision"]}, "run_id": "'
                        f'{other_state["run_id"]}", "status": "ok"}}\n')
        transcript.write_text(receipt_text)
        results, err = run_actions(repo, [
            {"type": "compact", "compactionId": "c1"},
            {"type": "context", "compactionId": "c1", "sessionFile": str(transcript)},
        ])
        check("a card from another worktree's run is suppressed",
              results and results[-1].get("injected") == [], (results, err))

        # 6. Supervisor ID, checkpoint, verify and one-shot accept (same root, fresh session).
        hr = t / "handoff-repo"
        make_repo(hr)
        sup1 = "sup-session_01"
        sup2 = "sup-session_02"
        id_cmd = lambda sid: shlex.join([sys.executable, "-c", f"print({sid!r})"])
        env1 = {"PLANNING_SUPERVISOR_ID_CMD": id_cmd(sup1)}
        r = run_hook([str(ENVELOPE), "new-id", "--root", str(hr)], hr, env=env1)
        hid = r.stdout.strip()
        check("supervisor protocol mints a handoff id", r.returncode == 0
              and hid.startswith("h-") and len(hid) == 22, (hid, r.stderr))
        r = run_hook(
            [str(ENVELOPE), "checkpoint", "--root", str(hr), "--handoff-id", hid,
             "--plan", str(hr / "plan.md"), "--next", "Task 1.2", "--title", "Second",
             "--reason", "rule context: test", "--notes", "-"],
            hr, env=env1, input_text="waiting on the bounded test\n")
        check("checkpoint writes a RESUME HERE block with the handoff fields",
              r.returncode == 0 and "RESUME HERE" in (hr / "plan.md").read_text()
              and f"handoff_id: {hid}" in (hr / "plan.md").read_text(), r.stderr)
        r = run_hook([str(ENVELOPE), "ready", "--root", str(hr), "--handoff-id", hid,
                      "--plan", str(hr / "plan.md")], hr, env=env1)
        check("ready publishes the handoff envelope under the supervisor id",
              r.returncode == 0 and "ready.json" in r.stdout, r.stdout + r.stderr)
        r = run_hook([str(ENVELOPE), "verify", "--root", str(hr), "--handoff-id", hid,
                      "--plan", str(hr / "plan.md")], hr)
        check("verify accepts the checkpoint and ready envelope", r.returncode == 0,
              r.stdout + r.stderr)
        plan_state(hr, "set-blocker", 2, "handoff-block", {
            "disposition": "handoff", "prevented_operation": "Task 1.2",
            "evidence": "measured context", "dependency": "fresh session",
            "remaining_work": ["Task 1.2"], "reason": "rule context: test",
            "handoff_id": hid})
        # A fresh supervisor session accepts the same-root destination once.
        env_fresh = {"PLANNING_SUPERVISOR_ID_CMD": id_cmd(sup2)}
        r = run_hook([str(ENVELOPE), "accept", "--root", str(hr), "--handoff-id", hid,
                      "--plan", str(hr / "plan.md")], hr, env=env_fresh)
        accepted = hr / ".claude" / "handoffs" / f"{hid}.accepted.json"
        check("fresh same-root destination accept succeeds and writes one outcome",
              r.returncode == 0 and accepted.is_file(), r.stdout + r.stderr)
        r = run_hook([str(ENVELOPE), "accept", "--root", str(hr), "--handoff-id", hid,
                      "--plan", str(hr / "plan.md")], hr, env=env1)
        check("a duplicate acceptance is refused (one-shot outcome)",
              r.returncode == 1 and "already accepted or failed" in r.stderr,
              r.stdout + r.stderr)
        check("no state pointer was copied into the handoff outcome",
              accepted.is_file() and not (accepted.parent / "plan-progress.json").exists())
        # Manual recovery works without any supervisor identity command.
        bare = {k: v for k, v in os.environ.items() if k != "PLANNING_SUPERVISOR_ID_CMD"}
        rr = t / "bare"
        make_repo(rr)
        r = subprocess.run([sys.executable, "-B", str(RUN_CARD), "--root", str(rr)],
                           capture_output=True, text=True, env=bare, timeout=60)
        check("manual recovery card works without a supervisor",
              r.returncode == 0 and r.stdout.startswith("PLAN RUN IN FLIGHT")
              and "Task 1.2 (Second)" in r.stdout, r.stdout[:300] + r.stderr)

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
