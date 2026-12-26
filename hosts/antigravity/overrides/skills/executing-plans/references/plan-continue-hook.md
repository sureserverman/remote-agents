# Plan continuation hook — Antigravity native Stop hook

Antigravity registers plugin lifecycle hooks in the plugin root's `hooks.json` (not
`hooks/hooks.json`). The optional continuation hook runs on the native `Stop` event and
answers `{"decision": "continue", "reason": "..."}` when an owned run still has work; any
other answer lets the turn end. The decision logic is the shared classifier
`../../../hooks/plan_continue_classify.py` (run with the current hook payload).

Rules the Antigravity adapter keeps:

- Continue only when the hook payload's session is positively bound to the owned run in
  the plan state, continuation is opted in, and this stop is a new eligible boundary.
  `continuationActive` is true on the next Stop after a continuation has been asked for;
  never continue a second time on the same boundary.
- Stop on pending owner approval, `ACTION NEEDED`, a recorded blocker, a held run, a
  finished run, malformed or unknown input, a timeout, or a counter-write failure.
- A cancellation (`USER_CANCELED`), a host limit (`MAX_INVOCATIONS`,
  `MAX_TOKEN_BUDGET_EXCEEDED`, ...), an error, a subagent, or an exhausted per-run cap
  always lets the run stop. A timeout or cancellation is never consent.
- Sanitize the injected reason: single line, bounded, no untrusted markdown or controls.

The state file is `<repo-root>/.claude/plan-progress.json`; see
`progress-state-file.md` for its fields.
