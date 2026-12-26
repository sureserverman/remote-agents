# Acceptance: a held message is typed within seconds of the turn's end (2026-12-26)

Backlog-sweep Sub-plan 1, Task 1.4 — BL-185. Measured with the real Pi 1.11.0 in a throwaway
home on the stand-in model (127.0.0.1, offline, no account) on a private tmux socket
(`tests/live/test_held_message_wait.py`, `REMOTE_AGENTS_LIVE_ACCEPTANCE=1`).

The turn is `TAKE_YOUR_TIME` (ten seconds). While it runs, a message is submitted and held in
`ui.sqlite3`. The observed turn's end is when Pi's `Stop` hook removes its turn marker; the
typing is when the waiting message leaves the queue after the relay sends it to the real pane.

Result: pass — typed 2.93 s after the turn ended (recorded in the table below; the test's bound is 6 s).

| Run | Commit | Sent (UTC) | Turn ended (UTC) | Typed (UTC) | After the turn ended |
|---|---|---|---|---|---|
| Before the wake (30 s poll only) | `f8e4664b` | 16:38:54 | 16:39:04 | 16:39:24 | 20.37 s |
| After the wake | `602fa70e` (+ test) | 16:38:07 | 16:38:16 | 16:38:19 | 2.93 s |

The "before" row is the same test with its deadline raised to let the 30 s activity pass run: at
the 6 s bound it had not typed the message (6.01 s, still queued). With the fast check waking
the activity pass for this session's own spool file, the same message is typed a couple of
seconds after the turn ends. A second run after the change measured the same shape; the test
asserts the 6 s bound, that the message reached Pi, and that nothing else was left behind.

Not measured: a Claude turn paused for background work (covered by the integration hold tests,
`tests/integration/test_paused_turn_hold.py`).
