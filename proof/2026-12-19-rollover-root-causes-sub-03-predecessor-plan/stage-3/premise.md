# Stage 3 premises — 2026-12-19-rollover-root-causes-sub-03-predecessor-plan

Goal: when a rollover failed before any successor wrote an outcome, the owner runs it again from the same handoff on one press, on either surface.
Risk: MEDIUM — a FAILED row stops discarding an unspent envelope.

Outcomes:
- Works: a rollover failed for a reason the service raised shows "Retry rollover"; one press launches a fresh successor for the same handoff id.
- The successor had already written `accepted` or `failed` for that id → the action is not offered; the session's row says the handoff is spent and names its code.

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: the 2026-12-13 17:32 rollover failed before any successor existed, so no successor wrote `accepted` or `failed` for its id.
Checked: `sqlite3 -readonly ~/.local/state/remote-agents/sessions.sqlite3` on `rollovers` for 2026-12-13 17:*, and that row's `rollover_events`; `journalctl --user -u remote-agents.service` 17:25-18:05.
Result: one row, 903dcb98…, handoff h-849fe15429624fdea313: handoff_ready 17:32:03, failed 17:42:06 `predecessor-not-idle`, `successor_session_id` empty. The journal holds no entries for that window, so the 17:59:11 re-publish deletion rests on the master's record; the code path that deletes it is ours (`open_for_ready` returns the failed row, `_finish` discards).
Verdict: holds

## Premise 2
Assumption: the planning writer lets a second successor adopt an id no successor answered: only an existing outcome (`accepted`, `failed`, or a claim holding one) spends an id.
Checked: read the staged-planning worktree build's `handoff-envelope.py` (lines 58-67, `OUTCOME_EXISTS`, `write_handoff_file` with `claim`).
Result: `accept` and `fail` claim the id by linking `.<id>.claim`; a claim holding an outcome refuses with "an outcome for this id already exists". With no outcome and no claim, the id is free, and `plan` reads a valid `ready`.
Verdict: holds

## Premise 3
Assumption: a running predecessor held by its last failed rollover loses each later `ready` after 5 minutes (the case this session hit).
Checked: Stage 2 premise 3 (installed 0.85.1 and this session's h-195813cd5053c42535d9).
Result: as recorded there: `open_for_ready` returns None for a held predecessor, and `_pick_up_ready` discards the `ready` once it is older than READY_FRESHNESS.
Verdict: holds 
