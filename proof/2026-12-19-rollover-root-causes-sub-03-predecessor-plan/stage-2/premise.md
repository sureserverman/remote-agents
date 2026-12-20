# Stage 2 premises — 2026-12-19-rollover-root-causes-sub-03-predecessor-plan

Goal: a successor that accepted always sees its predecessor gone, and an owner's stop never races an open rollover.
Risk: MEDIUM — the service answers a dialog it did not answer before.

Outcomes:
- Works: the old session exits after its successor accepts, also when it left a background task running.
- The owner presses Stop or Fresh on a session whose rollover is open and has no successor started yet → the rollover is cancelled first, named as cancelled by the owner, and the stop then runs; once a successor has started, the rollover finishes over the stopped session, or fails `predecessor-gone` naming the owner's stop if its successor still waits on its folder-trust question. *(amended at the Stage 2 gate; owner, 2026-12-19: "Amend the promise (Recommended)"; was: "The owner presses Stop or Fresh on a session whose rollover is open → the rollover is cancelled first, named as cancelled by the owner, and the stop then runs.")*

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: Claude Code (installed 2.1.353) answers `/exit` with background work running by showing a dialog whose first choice is "Exit and stop tasks", and that choice ends both the program and its background work.
Checked: a throwaway `claude` on a private tmux socket (`tmux -S <scratch>/tmux.sock`, folder `<scratch>/r9/work`, trusted). `! sleep 1800`, Ctrl+B twice to background it, `/exit` Enter, capture, then Enter on the first choice. No model call.
Result: the dialog read "Background work is running / The following will stop when you exit: / shell · sleep 1800 / ❯ 1. Exit and stop tasks / 2. Move to background and exit / 3. Stay / enter to confirm · esc to cancel". After Enter the tmux server was gone (`no server running`) and `pgrep -fc 'sleep 1800'` printed 0.
Verdict: holds

## Premise 2
Assumption: an owner stop really did race an open rollover (R10) and ended it as `predecessor-gone`.
Checked: `sqlite3 -readonly sessions.sqlite3 "select ... from rollovers where failure_code='predecessor-gone'"` and that predecessor's `session_events` 12:20-12:30.
Result: one row, 1be24bcc…, requested 2026-11-27T12:23:45, failed 12:24:20 `predecessor-gone`. Predecessor a8d220df: `graceful_stop_requested` 12:24:08 (23 s after the request; the master records 19 s from a later rollover event), `pane_exited` 12:24:10.
Verdict: holds

## Premise 3
Assumption: the live supervisor holds a predecessor whose last rollover FAILED, and silently drops each later `ready` from it after 5 minutes (relevant to Stage 3, R11; observed while adopting this stage).
Checked: read the installed 0.85.1 `rollover_store.py` (`_HOLDING`, `open_for_ready`) and `rollover.py` (`_pick_up_ready`); `sqlite3 -readonly sessions.sqlite3` for this session's rollover rows; `ls .claude/handoffs/` after the `ready` for h-195813cd5053c42535d9.
Result: `rollover_store.py:40` `_HOLDING = (FAILED, STOP_FAILED, WORKFLOW_FINISHED)`, and `open_for_ready` returns None when `_held`; `_pick_up_ready` discards a `ready` older than READY_FRESHNESS. This session's last rollover, h-a2d24e946cfd1514be97, failed `destination-unregistered` at 14:46. Its `ready` h-195813cd5053c42535d9 (20:20:47) was gone by 20:27, with no rollover row.
Verdict: holds
