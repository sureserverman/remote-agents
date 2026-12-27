# Plan continuation — opt-in `agent_before_settle` adapter

Pi has no native Stop hook. The package extension answers Pi's final actionable
boundary, `agent_before_settle` (after automatic retries and follow-ups), and requests
one bounded extension-authored continuation only for an eligible owned run. `agent_end`
and `agent_settled` are not used to drive work.

## Enabling it

Opt in with `PI_PLAN_CONTINUE=1` in the environment. `PI_PLAN_CONTINUE_MAX` (default 3)
bounds forced continuations per execution position; an unparseable value adopts the
default and `0` disables continuations. `PI_PLAN_CONTINUE_HOOK_TIMEOUT` (default 4 s)
bounds the classifier and `PI_PLAN_CONTINUE_HOOK_TIMEOUT=0`-like values fail open.

The adapter is disabled with an explicit diagnostic when the installed Pi version is
below 1.11.0 or its version cannot be determined; `/planning-diagnose` and a
`session_start` notice report the reason.

## When it continues

The decision comes from the shared classifier (`hooks/plan_continue_classify.py`),
through its `--inputs` contract and classifier CLI. A turn continues only when:

1. `PI_PLAN_CONTINUE=1`, the boundary outcome is completed (not aborted or errored),
   no pending messages/approval or pending owner question exists, and the last assistant
   text does not carry an `ACTION NEEDED:` block;
2. `--inputs` finds a valid owned run state and the exact active top-level session has
   a positive session-to-run binding recorded by its own successful `plan-state.py
   transition`, resume of a held run or accepted handoff (see `session-handoff.md`); repository proximity never binds a session;
3. the run state is fresh (`updated` within 12 h), not in the future, and the classifier
   returns `block` for the durable counter's current count under the cap.

`working` and `repairing` runs, and a finished sub-plan whose master still lacks its
closing line (owed master close-out), are eligible. Blocked, held, handoff, finished
and terminal states allow the stop.

## Bounded, durable and sanitized

- The durable counter is `<root>/.claude/plan-continue-count.json`, `0600` atomic and
  no symlink/FIFO, keyed by the classifier's execution key and `run_id` (a new run
  resets it). Replaying the exact boundary signature allows without incrementing.
- At the cap the classifier answers `allow`; every malformed state, stale state,
  missing/ambiguous binding, aborted outcome, `ACTION NEEDED`, pending approval,
  disabled/incompatible version, timeout, unreadable counter or counter-write failure
  allows the stop. A malformed or symlinked counter is refused rather than replaced.
- A continuation is one `custom_message` entry with extension custom type
  `plan-continue`, `display: false`; earlier extension proposals in `event.entries`
  are preserved and the entry is never an ordinary user answer. The classifier reason
  is sanitized (control/bidi/zero-width characters removed, whitespace bounded, at most
  2,048 UTF-8 bytes).

## Not a stop to rely on

The run-to-completion rule in `../SKILL.md` § Run to completion remains the primary
control. This adapter is a backstop, fails open, and never overrides a documented stop
condition or asks the owner to continue.
