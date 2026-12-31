# Claude: a turn that ends while its own work still runs, and the wake (2026-12-31)

Measured on Claude Code 2.1.358 on Linux, in a throwaway `HOME` and project, with a stand-in model
on 127.0.0.1 that scripts the tool calls. No login and no real turn were used. 25 runs, each with
its own Claude in a pane opened by `scripts/dev/drill_tmux.sh`. A probe hook sat on 22 events and
wrote down when it started. The drill looked for the `sleep` process every 20 ms. Payloads stayed
in the throwaway home; only key names, kinds, counts and times are here.

All times are seconds after the first `Stop`, unless a line says otherwise.

## What the `Stop` lists

| What the turn left running | Runs | `type` | `status` | Keys of the entry |
|---|---|---|---|---|
| `sleep 40` as a background shell | 2 | `shell` | `running` | `command`, `description`, `id`, `status`, `type` |
| a background helper agent | 2 | `subagent` | `running` | `agent_type`, `description`, `id`, `status`, `type` |
| a monitor on two sleeps with a line between | 2 | `monitor` | `running` | `command`, `description`, `id`, `status`, `type` |
| two shells and one helper | 2 | three entries | `running` | as above |

Verdict: (shell) yes. The `Stop` of a turn with a background shell lists it in `background_tasks` as one entry with the keys `command`, `description`, `id`, `status` and `type`; `type` is `shell` and `status` is `running`.

Verdict: (other kinds) yes for both. A background helper agent is one entry of `type` `subagent`, with `agent_type` in place of `command`; a monitor is one entry of `type` `monitor`, with the same keys as a shell.

- Two shells and one helper were three entries, so counts by kind can be read from `type`.
- `session_crons` was there and empty in every run.
- A shell that a helper started is listed too. The helper ended 0.1 s after the first `Stop`, and
  the next `Stop` of the main conversation listed one `shell`. Two runs.

## The wake

The order in the first run of `sleep 40`. In the second it was the same, and every time after the
`Stop` was within 0.1 s of these.

| Time | What happened |
|---|---|
| -0.162 | `UserPromptSubmit` (the typed prompt) |
| -0.108 to -0.033 | `PreToolUse`, `PostToolUse`, `PostToolBatch` |
| 0.000 | `Stop`, one entry in `background_tasks` |
| 39.947 | the `sleep` process was gone |
| 39.967 | `UserPromptSubmit`, its `prompt` opening with `<task-notification>` |
| 39.988 | the model was asked |
| 40.004 | `Stop`, `background_tasks` empty |

Verdict: (wake) `UserPromptSubmit` fires, and it is the first and only hook before the wake's own work. It ran 0.02 s and 0.01 s after the shell's process ended. Its keys are those of a typed prompt; only the `prompt` text tells them apart.

- So a wake starts a turn like any other. The maker's page
  (code.claude.com/docs/en/hooks, read the same day) names helpers, scheduled tasks and messages
  from other sessions for this event, and does not name shells. A shell does it too.
- A shell that failed by itself (`sleep 20`, then exit code 3; one run) woke the session the same way.
- A monitor wakes the session for each line it prints, and once more when it ends. The `Stop` between
  the two still listed the monitor. The line's wake came 0.2 s after the line, in both runs.
- With two shells and a helper there were three wakes. The `Stop`s listed 3, 2, 1 and 0 entries.

Verdict: (the end) yes. The `Stop` of the wake's own turn has `background_tasks` as an empty list when nothing else runs; while other work of the session runs, it lists what is left.

### Work that ends while the woken turn still runs

Two shells of 8 and 12 seconds, and a wake whose answer took 8 seconds. Two runs; a third with three
shells was alike.

| Time | What happened |
|---|---|
| 0.000 | `Stop`, two entries |
| 7.88 | the first shell's wake: `UserPromptSubmit` |
| 11.93 | the second shell ended, and no hook said so |
| 15.92 | `Stop` of that wake, `background_tasks` empty |
| 15.95 | the second shell's wake: `UserPromptSubmit` |
| 23.98 | `Stop`, `background_tasks` empty |

So an empty list is not yet the end: the next wake follows 0.03 s later, and nothing in the payload
announces it. The service waits two seconds before it says that a paused session finished.

## A helper's end

| | Run 1 | Run 2 |
|---|---|---|
| the helper's model answered | 24.872 | 24.938 |
| `SubagentStop`, with an `agent_id` | 24.884 | 24.954 |
| `UserPromptSubmit` of the wake | 24.927 | 25.004 |
| `Stop`, empty list | 24.966 | 25.050 |

Verdict: (helper end) yes, before the wake. `SubagentStop` fires when a background helper ends, and the wake's `UserPromptSubmit` follows about 0.05 s later.

- `SubagentStop` has a `background_tasks` of its own, and it still lists the helper that is ending as
  `running`. Only the main conversation's `Stop` is right about what is left.
- When a helper's own shell ended, the helper was started again first (`SubagentStart`, then
  `SubagentStop`), and the main conversation woke 0.03 s after that. Two runs.

## Work that is killed, stopped or never ends

| What happened | Runs | What fired |
|---|---|---|
| the shell's process got SIGTERM from outside | 2 | the wake, 0.04 s and 0.03 s after the signal, then `Stop` with an empty list |
| the same with SIGKILL | 2 | the same, 0.03 s after the signal |
| `sleep 3600`, watched for 303 s | 1 | nothing but `Notification` (`idle_prompt`) at 60.0 |
| `sleep 3600` with the tool's `timeout` at 20 s, watched for 63 s and 153 s | 2 | the same; the timeout did not end it |
| the owner stopped the shell in `/tasks` with `x` | 4 | **nothing**, watched for 132 s at the longest |
| the owner stopped a helper in `/tasks` with `x` | 1 | the wake within 0.1 s, no `SubagentStop`, `Stop` with an empty list |
| the owner stopped helpers with `Ctrl+X Ctrl+K` twice | 2 | the same; the wake came while the keys were being sent |

Verdict: (no wake) a shell killed from outside does wake the session, like one that ended: `UserPromptSubmit`, then `Stop` with an empty list. A shell that never ends wakes nothing: in 303 s only `Notification` with `idle_prompt` came, 60 s after the `Stop`.

Verdict: (stopped by hand) a shell the owner stops in `/tasks` ends with no hook at all. The last `Stop` said one shell runs, and nothing corrects it until the next turn, whose `Stop` has an empty list (2 runs with a second prompt).

**This last one contradicts a plain "the session wakes when the work ends".** A session paused on a
shell that its owner then stops by hand would read as paused until something else happens in it.

## Limits

Not measured: a signed-in account and a real model, which may get features this home does not; the kinds `workflow`, `teammate`, `cloud session` and `MCP task`, which the maker's page names beside these three, any kind passed on under a raw name, and a monitor that runs no command; a shell that runs longer than 303 s; a command first run in the foreground and moved to the background; work that ends while another turn runs; a task the model stops with its own tool; a monitor that times out or has no end; `/clear`, a resume or a compaction while work runs; macOS; any version other than 2.1.358.
