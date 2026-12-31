# Claude: which hook names a step, and what hearing it costs (2026-12-31)

Measured on Claude Code 2.1.358 on Linux, in throwaway homes, with a stand-in model on 127.0.0.1
that scripts the tool calls. No login and no real turn were used. Each session had its own Claude,
in a pane on a server opened by `scripts/dev/drill_tmux.sh`. A probe hook sat on 17 events and
wrote down when it started. Every event case ran twice, and both runs gave the same events.
The maker's page is code.claude.com/docs/en/hooks, read the same day.

Added per tool call: 22 ms

That is one blocking `PreToolUse` hook: `python -I -m remote_agents <subcommand>`, the shape
installed today, with a module that only reads stdin and replaces one small 0600 file. The same hook
as a non-blocking one adds 4 to 5 ms. The figure is the blocking one because a non-blocking hook can
leave an older step in the file (see "Order"). Both are under 50.

## Verdicts

Verdict: (tool) `PreToolUse` names the step before it runs, and `PostToolUse` ends it. A shell command is `tool_name` `Bash` with `tool_input.command`; an edit is `Edit` with `tool_input.file_path`. A tool that fails sends `PostToolUseFailure` in place of `PostToolUse`. One that is refused or interrupted sends neither.

Verdict: (helper) `SubagentStart` and `SubagentStop` fire for a foreground and a background helper, with `agent_id` and `agent_type`. A helper's own tool call fires the session's hooks too, and has `agent_id`; the session's own call has no such key.

Verdict: (task) both fire where the task tools are on, and hold `task_id`, `task_subject` and `task_description`. The tools are off by default for a model Claude does not know, and the maker's page on tools says the same of its newer models. Then neither fires.

Verdict: (blocking) Claude waits for a hook command before it runs the tool. With `"async": true` on the hook it does not wait. The writes of two such hooks can then swap.

Verdict: (cost) a lean blocking hook adds 22 ms to the tool's start, and a lean non-blocking one 4 to 5 ms. Today's full entry point, `agent-event`, adds 137 to 138 ms when it blocks.

## Tool events

`PreToolUse` has the keys `session_id`, `transcript_path`, `cwd`, `prompt_id`, `permission_mode`,
`effort`, `model`, `context_window`, `hook_event_name`, `tool_name`, `tool_input` and `tool_use_id`.
`PostToolUse` adds `tool_response` and `duration_ms`. `PostToolUseFailure` adds `error`,
`is_interrupt` and `duration_ms`.

| Tool | Keys of `tool_input` | Keys of `tool_response` |
|---|---|---|
| `Bash` | `command`, `description`, and `run_in_background` where the model gave it | `stdout`, `stderr`, `interrupted`, `isImage`, `noOutputExpected` |
| `Edit` | `file_path`, `old_string`, `new_string`, `replace_all` | `filePath`, `oldString`, `newString`, `originalFile`, `replaceAll`, `structuredPatch`, `userModified` |

So an edit's payloads carry file text, and `PostToolUse` carries the whole file as it was.

| What happened to the call | Events after `PreToolUse` |
|---|---|
| it ran | `PostToolUse`, `PostToolBatch` |
| `exit 3`; a read of a missing file | `PostToolUseFailure` (`is_interrupt` false), `PostToolBatch` |
| the owner pressed Esc during `sleep 60` | `Interrupt` (`source` `user`, `reason` `stop`), and no `Stop` |
| the owner refused the question, with Esc or with "No" | `PermissionRequest`, `Interrupt` (`reason` `permission_denied`), and no `Stop` |
| a deny rule refused it | `PostToolBatch` only; the turn went on to its `Stop` |
| the edit's old text was not in the file | no `PreToolUse` either: only `PostToolBatch` |

- `PreToolUse` comes before the owner's question, so a call that waits for an answer reads as begun.
- **After an interrupt or a refusal only `Interrupt` says the step is over.** It is not installed today.
- Two calls in one answer ran together. Their `PreToolUse` hooks began together, and in one of the
  four pairs the second began first, by less than a microsecond. `tool_use_id` joins a start to its end.
- A command sent to the background sends `PostToolUse` at once, while it still runs.

## Helper events

| | Foreground | Background |
|---|---|---|
| the `Agent` tool's `PreToolUse` | 0.081, 0.097 | 0.083, 0.085 |
| `SubagentStart` | 0.125, 0.142 | 0.116, 0.127 |
| the `Agent` tool's `PostToolUse` | 1.315, 1.327 | 0.116, 0.126 |
| the session's `Stop` | 1.385, 1.382 | 0.208, 0.216 |
| `SubagentStop` | 1.277, 1.291 | 1.273, 1.277 |

Seconds after the prompt, two runs. The helper ran one `sleep 1`.

- In a terminal session a helper runs in the background unless fork mode is off. The foreground runs
  had `CLAUDE_CODE_FORK_SUBAGENT=0`.
- A background helper's tool events go on after the session's `Stop`. A step written by one of them
  would show in a session that has ended its turn.
- `SubagentStart` adds only `agent_id` and `agent_type` to `session_id`, `prompt_id`, `cwd`,
  `transcript_path` and `hook_event_name`. The `Agent` tool's `tool_input` has a `description`.
- `SubagentStop` adds nine more, among them `last_assistant_message`, the helper's own words.

## Task events

With `CLAUDE_CODE_ENABLE_TODO_TOOLS=1`, `TaskCreate` sent `PreToolUse`, `TaskCreated`, `PostToolUse`.
`TaskUpdate` to `in_progress` sent only the two tool events. `TaskUpdate` to `completed` sent
`TaskCompleted` between them. Neither task event holds the running task's words (`activeForm`); the
`tool_input` of `TaskCreate` did. Without the variable Claude answered "No such tool available", with no tool event.

## Blocking and order

| A `PreToolUse` hook that sleeps 3 s | The tool started, after the hook did | The hook ended |
|---|---|---|
| plain | 3.048, 3.049 | 3.012, 3.008 |
| `"async": true` | 0.039, 0.038 | 3.011, 3.009 |

The maker's page says the same: hooks "block Claude's execution until they complete", and `async`
runs one "in the background without blocking". Only a `command` hook has the field.

**Order.** With a first async hook that slept 2 s and a second that did not, the second ended first,
in both runs. Lean hooks on `PreToolUse` and `PostToolUse` swap by themselves too:

| Hooks | Sessions working at once | Calls | A call's `PreToolUse` write landed after its `PostToolUse` write |
|---|---|---|---|
| async | 1 | 400 | 0 |
| async | 6 | 1200 | 22 (20 of 600 reads, 2 of 600 `true` commands) |
| blocking | 1 | 400 | 0 |
| blocking | 6 | 1200 | 0 |

No payload carried the time it was made.

## Cost

Ten Claudes were open at once, one per form, and made one `Bash` call at a time, in a new random
order each round: 50 rounds after two of warm-up. The added time is from the stamp the stand-in model
took as it sent the call to the stamp the command itself wrote (`$EPOCHREALTIME`), less the median
of the two sessions with no hook. The middle half of the calls is in brackets.

| Form | Blocks | Run 1: added | Run 2: added |
|---|---|---|---|
| `agent-event`, as installed today | yes | 137.5 ms (132 to 148) | 137.7 ms (131 to 150) |
| lean module, `-I -m remote_agents …` | yes | 22.3 ms (21 to 25) | 22.6 ms (21 to 24) |
| the same | no | 4.4 ms (4 to 5) | 4.9 ms (4 to 6) |
| lean file, `-I -S <path>` | yes | 22.1 ms (21 to 24) | 22.1 ms (21 to 24) |
| lean file, started with `args`, so no `sh` | yes | 21.6 ms (20 to 24) | 21.1 ms (20 to 22) |

With no hook the command started 11.2 and 11.4 ms after the call in run 1, 11.0 and 11.1 ms in run 2.
The runs were eight minutes apart, on 16 cores, with a load average of 2.2 to 2.6 and 2.3 to 4.4.

- The lean module read the payload with `json`, checked the session's id, cut the words to 160
  characters, and replaced the file. It sat in a copy of this package, on Python 3.14.4.
- `agent-event` was the installed 7.2.0, with the session variable set as in a managed pane. It wrote
  nothing, since `PreToolUse` is not in its licence.
- Of the blocking lean forms, the file and `args` saved under two milliseconds. Non-blocking,
  `agent-event` and the lean file added 4 to 5 ms too.
- A second lean blocking hook, on `PostToolUse`, delays the answer to the model, not the
  tool. With both, the whole call took 42 and 44 ms longer; with the first alone, 22 and 22.

## Limits

Not measured: a signed-in account and a real model; a home with other hooks or plugins, whose hooks run beside this one; the `NotebookEdit`, MCP and web tools; auto mode and its `PermissionDenied`; a helper that is itself interrupted or refused; agent teams; tasks a helper creates; the cost on a busy or slow host, or with a cold disk; the time a lean module needs once it imports more of this package; macOS; any version other than 2.1.358.
