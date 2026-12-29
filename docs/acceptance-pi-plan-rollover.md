# Acceptance: plan rollover on Pi (2026-12-29)

Backlog-sweep Sub-plan 7, Task 1.1 — BL-183's plan half. Master OD-26 allows real Pi turns
for this measurement; the recorded real successor turn is below, the rest ran on a
stand-in model at no cost.

Reap: `python3 scripts/dev/reap_drill_leftovers.py --check` printed `nothing to reap`.

Verdict: adopts
Adoption text: /skill:executing-plans --adopt-handoff {handoff_id}

## What ran

- **Pi 1.12.0**, in throwaway `HOME` and Pi agent folders, a throwaway git repository on
  branch `rollover-fixture` holding a two-stage plan of its own, and a private tmux server
  opened by `scripts/dev/drill_tmux.sh` with a throwaway `TMUX_TMPDIR`. Nothing ran in a
  folder holding one of the owner's plans.
- **staged-planning 6.1.0**, the installed Pi package. The stand-in model was a local
  HTTP server on 127.0.0.1, scripted to make the two tool calls the skill prescribes; it
  cost nothing and used no login. The real turn copied only the static `opencode-go` API
  key entry from the owner's Pi `auth.json` into a throwaway agent folder (mode 600),
  removed it afterwards, and ran `opencode-go/deepseek-v4.1-flash`. The owner's
  `~/.pi/agent/auth.json` was checked before and after: sha256
  `a6a3c864fe9da868d575084cf01c3e5c005dc69cd158137d95ba1ff902572731`, inode 16157220,
  size 300, mtime 1798382498647141949 — all unchanged (no refreshable login was copied).
- **The managed-session environment** the service adds to a Pi pane:
  `REMOTE_AGENTS_SESSION_ID`, `PLANNING_SUPERVISOR_ID_CMD` pointing at `remote-agents
  session-id`, and `PLANNING_HANDOFF_VERSIONS=1,2`. No remote-agents service ran.

## 1. The envelope at Pi's handoff gate

The stand-in Pi session expanded `/skill:executing-plans docs/plans/rollover-fixture-plan.md`
and, when scripted to run the skill's handoff step, called the plugin's
`handoff-envelope.py` from Pi's bash tool. The writer wrote a version-1 ready envelope at
the git top level, `<root>/.claude/handoffs/<handoff id>.ready.json`:

```json
{"protocol":"planning-handoff","version":1,"event":"HANDOFF_READY",
 "handoff_id":"h-f2688c57207373237119","managed_session_id":"pi-pred-measure",
 "timestamp":"2026-12-29T00:32:42Z","plan":"<abs>/docs/plans/rollover-fixture-plan.md"}
```

The `checkpoint` call wrote the `RESUME HERE` block into the plan (handoff id, reason,
cwd, branch, plan, next `Task 2.1`), `plan-state.py set-blocker` put the run in
`phase: handoff` at revision 2, and `ready` printed the envelope's absolute path.

**The session id the writer recorded** was `pi-pred-measure`, the service session id in
`REMOTE_AGENTS_SESSION_ID`, obtained by asking `$PLANNING_SUPERVISOR_ID_CMD`
(`remote-agents session-id`) rather than reading a variable. Pi's own `PI_SESSION_ID` is
a separate UUID and is not what the envelope carries: the writer recorded the managed
session's identity, as the other agents do.

## 2. The successor's first turn

A fresh Pi session in the same repository, with a different managed session id
(`pi-succ-measure`), was typed the adoption text in its composer:

```text
/skill:executing-plans --adopt-handoff h-f2688c57207373237119
```

Pi expanded the `executing-plans` skill and appended `--adopt-handoff <id>` to the skill
message; it did not treat the line as plain chat. On the stand-in turn the scripted tool
sequence read the plan with `handoff-envelope.py plan`, passed `verify`, resumed the held
run with `plan-state.py set-blocker` (`working`, revision 2 → 3), and wrote
`<root>/.claude/handoffs/<id>.accepted.json` with `managed_session_id: pi-succ-measure`.
The Pi widget changed from `⏸ HANDOFF` to the next task.

**The real turn** (one turn, `deepseek-v4.1-flash`, 40.6 s) did the same on the same
`/skill:executing-plans --adopt-handoff h-bf2c80b4f1280ee12b93` text: it read the skill,
checked the plan, ran `verify`, resumed the held run (`revision 3`, disposition
`working`), wrote the accepted envelope (`managed_session_id: pi-real-succ`), and began
`Task 2.1`. The screen reported about $0.010 for the turn. The pane was stopped once the
accepted envelope was on disk.

## 3. What the successor does with the adoption

- It accepts only after `handoff-envelope.py plan` and `verify` succeed; the ready and
  accepted envelopes are both version 1 in `.claude/handoffs/`.
- It writes the accepted envelope with the successor's managed session id, not the
  predecessor's.
- It resumes the held run before accepting, so `plan-state.py` moves from `phase: handoff`
  to `phase: task`, disposition `working`.
- It then follows the plan's `RESUME HERE` block and starts the named task (`Task 2.1`).

## Not measured

Not measured: a handoff launched or typed by the remote-agents service or bot (no service
ran; the pane environment was supplied by hand); any Pi version other than 1.12.0 or
staged-planning version other than 6.1.0; a real-model predecessor writing the envelope
(the writer call was scripted on the stand-in model; only the successor's real turn was
spent); a complete real Pi plan run to its finish; a successor that refuses or times out.
