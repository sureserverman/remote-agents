# Plan continuation hook — Antigravity native Stop hook

The plugin ships a native root `hooks.json` with one named hook, `plan-continue`, whose
`Stop` handler runs the relative adapter `./scripts/plan-continue.py` (hooks run in the
plugin folder). The adapter reads the Stop payload on stdin and answers
`{"decision": "continue", "reason": "..."}` only for an eligible early normal stop;
every other case returns `{"decision": "allow"}`. It always exits 0 and fails open.

## Eligibility

- **Opt-in:** `ANTIGRAVITY_PLAN_CONTINUE=1` (or `AGY_PLAN_CONTINUE=1`); unset or 0 allows
  the stop. `ANTIGRAVITY_PLAN_CONTINUE_MAX` caps continuations at one phase/stage/task
  (default 3).
- **Normal termination only:** `terminationReason` must be `NO_TOOL_CALL`. Cancellations
  (`USER_CANCELED`), host limits (`MAX_INVOCATIONS`, `MAX_FORCED_INVOCATIONS`,
  `MAX_TOKEN_BUDGET_EXCEEDED`), errors (`ERROR`) and terminal/custom hook reasons stand.
  A non-empty `error` also refuses, and so does `fullyIdle: false`: a background task is
  still running, and the host sends another Stop after it ends. The installed `agy 1.6.4` hook contract documents
  these exact camelCase spellings (`continuationActive` is true after a Stop hook forced
  another turn; `executionNum`, `fullyIdle` and `terminationReason` are in the Stop
  payload; `PreInvocation` sends `invocationNum` and `initialNumSteps`; `PostToolUse`
  sends `toolCall.args.CommandLine` and `error`; commands run with the plugin folder as
  cwd and timeout in seconds). These field names were confirmed from the installed
  binary's hook documentation; a live signed-in run remains the Stage 3 reconciliation.
- **Top-level session bound to the exact run:** `conversationId` (and
  `rootConversationId` when present) must be positively bound to the exact run/worktree/
  branch by `.claude/plan-session-bindings.json`, written only when the `PostToolUse`
  `session-bind` hook observes this conversation's own successful `plan-state.py`
  transition or its resume of a held run (never by cwd proximity), and it must have a fresh top-level sample in
  `.claude/plan-context.json` (written internally by the installed
  `scripts/statusline.py` command through `scripts/usage-capture.py`; under 12 hours). Two conversations bound to one run are
  ambiguous and refused. The hook process cwd is the plugin folder; only the payload's
  `cwd` and the gathered run root identify the project.
- **Decision logic:** the adapter calls `hooks/plan_continue_classify.py` through its
  `--inputs` contract and classifier CLI, so owner decisions, ACTION NEEDED, blocked,
  held, handoff, finished runs, stale state (> 12 h), malformed state/payload and the
  phase/stage/task no-progress cap are core's rules. A finished run whose master
  close-out is owed is the one continuation the classifier keeps; an `ACTION NEEDED:`
  block or a blocked/held/pending-approval run always lets the turn end.
- **Durable counter and replay guard:** `.claude/plan-continue-count.json` (0600 atomic,
  no symlink/FIFO) records the per-run keyed count and the last event signature, so a
  replayed Stop event produces exactly one continuation and never doubles the count.
  A counter-write failure, unreadable counter, classifier timeout or malformed input
  allows the stop.
- **Sanitized reason:** the injected reason removes controls, bidi/invisible characters
  and is held to 2048 bytes.
