# Codex, Grok, Pi and Antigravity: a turn that ends with work still running (2026-12-31)

What each agent says when its turn ends and its own background work goes on, and what it says when
that work ends. Codex and Grok were run in throwaway homes on `scripts/dev/drill_tmux.sh`'s private
server, with a stand-in model on 127.0.0.1: no login, no real turn. Pi was read, not run.
Antigravity was not run: its lines come from an earlier record.

The background work was one `sleep 25` (one Grok run: `sleep 90`), or one helper agent whose
model took 25 s to answer. Times are seconds from the start of each run.

## Verdicts

Verdict (Codex shell): yes, a turn ends with its terminal still running, and no, nothing starts a turn when the terminal ends. `turn/completed` came 1.0 s after the terminal started and 23.8 s before its `sleep` ended; no turn followed in the 45 s and 130 s watched after. It can be read, but today's watch is not told: `item/started` with no `item/completed` says it, and the watch opts out of both.
Verdict (Codex helper): yes, the parent reads `idle` while its helper works, and no, the helper's end does not start a turn of the parent by default (watched for 60 s). It can be read: the watch is already sent the helper's own `thread/status/changed`, `turn/started` and `turn/completed`, under the helper's thread id and with nothing that names the parent. `thread/read` of that id gives `parentThreadId`.
Verdict (Grok): yes, `Stop` fires while a background command or a helper agent runs, its payload says so in `backgroundTasks`, and yes, the session wakes by itself when the work ends. The wake sends no `UserPromptSubmit`.
Verdict (Pi): no, by its documents, which know no background work that Pi waits for or wakes on. They say it has no sub-agents. No line says it of commands. Pi was not run.
Verdict (Antigravity): yes, a turn ends with its command still running, `Stop` says `fullyIdle: false`, and it wakes by itself. After a subagent `fullyIdle: false` can be the last word, with no wake. From the earlier record, no new run.

Not measured: a real account or a real model on Codex and Grok (what a signed-in account switches on by itself, Codex's `wake_on_agent_messages` among it); work that is killed or never ends; two pieces of work at once; a Grok monitor, schedule or `Execute` run (the stand-in's session was offered no `monitor` tool); Pi with an extension that starts work of its own; Antigravity anew (not allowed here); macOS.

## Codex 0.180.0

`codex-cli 0.180.0`, its own daemon in a private `CODEX_HOME`, full access. Two clients listened to
the thread the pane shows: one that leaves out what `thread_watch.py` leaves out, and one that hears
all. Seven runs: shell twice, helper five times.

### A background terminal

| Run 1 | Run 2 | What was sent | The watch hears it |
|---|---|---|---|
| 14.45 | 14.95 | `turn/started` | yes |
| 14.66 | 15.16 | `item/started`, `commandExecution`, `inProgress`, with a `processId` | no |
| 15.69 | 16.19 | thread `idle`, `turn/completed`, status `completed` | yes |
| 39.51 | 40.01 | `item/completed`, the same item, `completed`, with `exitCode` and `durationMs` | no |
| 85.07 | 170.58 | `turn/started`: the drill's next prompt | yes |

- `turn/completed` holds one `agentMessage` and no field about the terminal.
- `thread/backgroundTerminals/list` listed it at each look from the turn to its end, and nothing after.
  It is a request, only in the experimental schema. No notification of that name exists.
- The pane showed "1 background terminal running" under the idle composer until the end. The title
  said nothing.
- The hook `Stop` ran at the turn's end. No key of its payload is about running work.
- The model is told at the next prompt that the command exited. Nothing tells it before.

### A helper agent

Codex has two kinds of helper tools. The stand-in gets the first; `multi_agent_v2 = true` gives the
second. In this host's model list most models ask for `v2`. Each was run twice, with one result.

| v1 | v2 | What was sent | The watch hears it |
|---|---|---|---|
| 15.01 | 14.47 | helper's thread `active`, its `turn/started` | yes |
| 15.05 | 14.51 | parent `idle`, parent's `turn/completed` | yes |
| 40.10 | 39.54 | helper's thread `idle`, its `turn/completed` | yes |
| 100.59 | 100.03 | parent's `turn/started`: the drill's next prompt | yes |

- `thread/started` was never sent for the helper. `thread_watch.py` drops what names another thread,
  so today these are heard and thrown away. Codex's own title thread is heard the same way.
- On the parent's thread a full listener gets one item more: `collabAgentToolCall` (v1), or
  `subAgentActivity` with `kind` `started` and later `completed` (v2). The watch opts out of both.
- The hooks `SubagentStart` and `SubagentStop` ran at the helper's start and end, with an `agent_id`.
- The pane counted no running helper. With v2 its transcript had a line when the helper started and one
  when it completed.
- One more v2 run had `wake_on_agent_messages = true`, which is off by default and marked "under
  development". There the parent's `turn/started` came 0.01 s after the helper's end, with no
  `UserPromptSubmit`.

So a Codex pause has no wake to wait for. What ends it is the end of the work itself.

## Grok Build 2.0.31

`cursor-agent --version`: `grok 2.0.31 (6601fc1d2a9d, public 1.0.122) [unified]`, always-approve, no
leader. A hook of the drill's own wrote down key names, types and statuses. Two runs of each case.

| Shell 1 | Shell 2 | Helper 1 | Helper 2 | Hook | What it said |
|---|---|---|---|---|---|
| 2.15 | 2.81 | 2.85 | 2.84 | `UserPromptSubmit` | a `promptId` |
| 2.48 | 3.24 | 3.24 | 3.22 | `Stop`, `end_turn` | the same `promptId`; one entry in `backgroundTasks` |
| - | 63.27 | - | - | `Notification`, `idle_prompt` | sent although the command still ran |
| 27.47 | 93.19 | - | - | `Notification`, `task_complete` | the command ended |
| - | - | 28.36 | 28.36 | `SubagentStop` | the helper ended; has `subagentId` |
| 27.52 | 93.26 | 28.46 | 28.46 | `Stop`, `end_turn` | a new `promptId`; `backgroundTasks` empty |

- The entry has `id`, `type`, `status` and `description`. `type` was `shell` or `subagent`, and
  `status` was `running`. Grok's guide (`10-hooks.md`, line 789) also names `monitor`, and
  `sessionCrons` beside it for scheduled wakes. That list was there and empty.
- **The wake has no start.** The model was asked again 0.01 to 0.06 s after the hook that told the end
  of the work, and no `UserPromptSubmit` ran. The next hook of the main session was the wake's own `Stop`.
- **An empty list may not be the end either.** Two commands of 8 and 12 seconds, and a wake whose answer
  took 8 seconds (one run): the wake's `Stop` at 17.0 s had an empty `backgroundTasks`, and a second
  wake's `Stop` came at 25.1 s. `task_complete` came for each command as it ended, at 9.0 and 13.0 s.
  Between the two `Stop`s no hook ran, and the pane read as busy the whole time.
- `backgroundTasks` comes after `lastAssistantMessage` in the payload, so a payload cut at a size
  bound can lose it.
- A quit's `Stop` (`shutdown`) has no `backgroundTasks`.
- The helper's own hooks carry `subagentType`, with a session id of their own.
- The pane listed "Tasks 1" or "Subagents 1" above the composer while the work ran, and
  still "Subagents 1" 0.3 s after the helper ended.

## Pi 1.12.0

From the installed package `@earendil-works/pi-coding-agent`, 1.12.0:

- `README.md`, line 19: "Pi ships with powerful defaults but skips features like sub-agents and plan
  mode."
- `docs/how-pi-works.md`, line 11: "If tool results or queued messages require another model request,
  Pi starts another turn. Otherwise, the run ends."
- `docs/extensions.md`, line 665: "`agent_settled` is final and notification-only; use it for status
  integrations that need to know Pi will not continue running automatically."

The plan expected a line that says Pi has no background work. There is none: a search of `README.md`
and `docs/` for background commands, tasks and processes found nothing about the `bash` tool.

## Antigravity

From `docs/acceptance-agy-hooks.md`, "Background work", lines 127 to 133:

> A turn that ends while a command of its own still runs sends `Stop` with `fullyIdle: false`
> (`stop_background.json`). When the command ends, Antigravity wakes by itself: `PostToolUse`,
> `PreInvocation` 0, `PostInvocation` 0, and a `Stop` with `fullyIdle: true`.
>
> After a subagent the last `Stop` of the main conversation said `fullyIdle: false` too: it came
> 0.4 s before the subagent's own, and no later one followed. So `fullyIdle: false` can be the last
> word of a session that is done.
