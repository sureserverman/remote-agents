# Acceptance: a Codex note rollover counts only its own thread's turn (2026-12-26)

Backlog-sweep Sub-plan 2, Task 2.3 — closes BL-169. Master OD-16 allows one real Codex note
rollover.

Verdict: note is followed
Evidence: one real Codex note rollover through `tests/live/test_note_rollover_live.py`, with the
composition's thread binder wired (`_bind_threads_periodically`, roster from
`sessions.announce_sessions`), and the unit/integration cases below.

## The real Codex rollover

`tests/live/test_note_rollover_live.py::test_rollover_with_a_note_on_a_real_codex`, Codex
0.180.0 in a throwaway `CODEX_HOME` with the owner's login bound read-only and the drill hooks
installed. Owner press → note requested → note written → successor launched and typed
`NOTE_FIRST_MESSAGE` → successor's own finished turn → adopted → predecessor stopped.

| Moment | Recorded |
|---|---|
| `requested` → `note requested` | 22:19:19, note written 22:19:51 |
| `first message typed` | 22:20:24.118 |
| Successor's first turn finished (`agent_activity.observed_at`, `exact = 1`) | 22:20:30.947 |
| `successor finished its first turn` → `successor_accepted` | 22:20:55.190 |
| `predecessor_stopping` → `completed` | 22:20:55.206 → 22:20:55.555 |
| Final states | predecessor `ended`, successor `running`, rollover `completed` |

While the rollover was in `adopting` the test asserted the predecessor was still `running`; it
was stopped only after the successor's own finished turn was adopted. All four completed Codex
turns recorded in the run (two for the predecessor, two for the successor) were stored with
`exact = 1` (a payload thread bound to the session, not the folder-and-time fallback). Cost of
the run: one real Codex note rollover, four real Codex turns (two for the predecessor: the told
fact and the note request; two for the successor: the adopting turn and the code-word answer),
in a throwaway home with the owner's login bound read-only.

## Whole live file

Command (documented disposable-home opt-ins):

```
REMOTE_AGENTS_LIVE_ACCEPTANCE=1 REMOTE_AGENTS_LIVE_CLAUDE_FIRST_RUN=owner-approved \
  REMOTE_AGENTS_LIVE_HOOK_TRUST=owner-approved uv run --locked pytest -q \
  tests/live/test_note_rollover_live.py
```

Result: 9 passed in 581.12 s. The Grok, OpenCode and fixture cases in the file passed with the
same code.

The first run of the file was 1 failed, 8 passed: the Codex rollover itself completed, but the
new live assertion treated the predecessor's `stop_requested` (the stop already in flight after
adoption) as a stop before adoption. The assertion was corrected once to check only while the
rollover is `adopting`, then the file was run again and passed.

## What this run does not show

- A late turn of the predecessor filed under the successor by the folder-and-time fallback:
  replayed against the real store in
  `tests/integration/test_rollover_incidents.py::test_R13_a_codex_successor_adopts_only_its_own_thread_turn`
  (the fallback-filed turn is `exact = 0` and does not adopt; the bound thread's turn does), and
  with a bound successor whose only finished turn is not exact
  `tests/unit/application/test_note_rollover.py::test_a_codex_successor_whose_only_finished_turn_is_not_exact_times_out`
  (`adoption-timeout`, predecessor kept running).
- A Codex successor that never binds, on a real Codex: covered by
  `tests/unit/application/test_note_rollover.py::test_a_codex_successor_whose_thread_never_binds_fails_binding_failed`
  (production's readiness gate refuses it as `binding-failed` in about 80 s, the predecessor
  kept running and never typed the note).
- Any Codex version other than 0.180.0.
