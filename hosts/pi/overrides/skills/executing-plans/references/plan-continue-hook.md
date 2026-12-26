# Plan continuation — Pi extension guard

The package's Pi extension watches the final actionable boundary, `agent_before_settle`,
and asks for one bounded continuation only when the owned run is eligible. It never
overrides an abort, a queued user answer or a legitimate stop.

## Eligibility

- **Opt-in:** `PI_PLAN_CONTINUE=1`; unset or 0 leaves every stop alone.
  `PI_PLAN_CONTINUE_MAX` caps continuations per phase/stage/task window (default 3).
- **Boundary:** only `agent_before_settle`, after Pi's automatic retries and follow-ups
  have run. `agent_end` and `agent_settled` are not continuation boundaries; an aborted
  run skips `agent_before_settle`.
- **Session bound to the exact run:** the top-level Pi session must be positively bound
  to the run id, worktree, branch and revision through a successful `plan-state.py`
  transition observed in that session (`.claude/plan-session-bindings.json`, bound by
  the extension's transition observer). Repository proximity is never enough; two
  sessions bound to one run are ambiguous and refused, and stale state (> 12 h) stops.
- **Decision logic:** the extension calls `hooks/plan_continue_classify.py` through its
  `--inputs` contract and classifier CLI, so owner decisions, `ACTION NEEDED`, blocked,
  held, handoff, finished runs, malformed state/payload and the phase/stage/task
  no-progress cap are core's rules. A finished run whose master close-out is owed is the
  one continuation the classifier keeps; an `ACTION NEEDED:` block or a blocked/held run
  always lets the turn end.
- **Durable counter and replay guard:** `.claude/plan-continue-count.json` (0600 atomic,
  no symlink/FIFO) records the per-run keyed count and the last event signature, so a
  replayed event produces exactly one continuation and never doubles the count. A
  counter-write failure, unreadable counter, classifier timeout or malformed input allows
  the stop.
- **Injected text:** one extension-authored `custom_message` entry and `continue: true`
  only for a new eligible boundary. Earlier extension proposals are preserved, aborts are
  honored, and an ordinary user answer is never injected as the continuation. The reason
  removes controls and bidi/invisible characters and is held to 2048 bytes.
