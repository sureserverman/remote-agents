# Codex: a turn's items and its plan, as a client that only listens hears them (2026-12-31)

Measured on Codex 0.180.0, on its own shared daemon in a private `CODEX_HOME`, with a stand-in model
on 127.0.0.1: no login, no real turn. The listener connects and resumes the thread as
`codex/thread_watch.py` does, with that file's opt-out list less `turn/plan/updated`. It answers
nothing. `item/commandExecution/outputDelta` stays unheard.

Each case ran with two kinds of model. One is unknown to Codex and calls each tool by itself. The
other is named `gpt-6-sol`, for which Codex uses "code mode": the model writes a script and the script
calls the tools. The items had the same keys in both. The script itself is no item.

## Verdicts

Verdict (items): yes. `item/started` comes as a command or a file change begins, and `item/completed` when it ends, with the same `item.id`. The command's text is in `item.command`, one string wrapped in the shell's own call. The files are in `item.changes[].path`, as absolute paths.
Verdict (plan): yes, whole each time. `turn/plan/updated` has every step with its status. But Codex offers the model its plan tool only where `config.toml` says `[tools.update_plan] enabled = true`.
Verdict (pane unchanged): yes. Over a turn of twenty tool calls with one approval, the question, the titles in order and the last screen were the same with the listener and without, and so were the times to within 0.06 s.
Verdict (helper): the item that starts a helper is over at once, within 0.02 s, so it does not say that a helper works. The helper's own commands, edits and plan arrive on the same connection, under the helper's `threadId`. While the parent waits for it, an item `collabAgentToolCall` with `tool` `wait` stays open.
Verdict (reconnect): what still runs in the turn is told again right after `thread/resume`, with its first `startedAtMs`. The plan is not told again, and no request tried gives it: it is unknown until the model next changes it.
Verdict (volume): 50 messages and 55 kB for a turn of twenty tool calls. 38 of them are items, 51 kB, and 3 are plans, 1 kB. A command's whole output is in its `item/completed`.

Not measured: a real account or model, and so how often one writes a plan; a file change too large to take whole (its `diff` is in both messages, and the watch keeps only the type and id of an item over 1 MiB); a shell other than bash; web searches, images, Plan mode and its item `plan`; an installed MCP server; a helper of a helper; `/compact`; the daemon's own memory and processor time; macOS.

## What an item says

`params` is `item`, `threadId`, `turnId`, and `startedAtMs` or `completedAtMs`.

| `item.type` | What to read | Also there |
|---|---|---|
| `commandExecution` | `command`, `status`, `source`, `startedAtMs` | `commandActions[]`, `cwd`, `processId`; at the end `aggregatedOutput`, `exitCode`, `durationMs` |
| `fileChange` | `changes[]`: `path`, `kind` | `diff` in each change; `status` |
| `collabAgentToolCall` | `tool`, `status` | `prompt`, `receiverThreadIds`, `agentsStates` |
| `subAgentActivity` | `kind`, `agentThreadId`, `agentPath` | `model`; it has no `status` |
| `mcpToolCall` | `server`, `tool`, `status` | `arguments`, `result` |

- **The command is wrapped.** `make test` came as `/bin/bash -lc 'make test'`, and as `/bin/bash -c …`
  when the model asked for no login shell. Python's `shlex.split` gave three parts each time, and the
  third was the model's text exactly: 14 commands, with both quotes, `$`, backticks, a here-document
  and line breaks among them. The text may have several lines.
- **`commandActions` is not the command.** It is a list, each with a `type` (`read`, `search`,
  `listFiles`, `unknown`) and a `command`. It loses parts: for `cat old.txt | head -5` it had
  `cat old.txt`, and for `cd /tmp && printf … | sort` it was empty.
- `status` is `inProgress`, then `completed` or `failed` (a command that exits with 1).
- `kind` is an object: `{"type": "add"}`, `{"type": "delete"}` or `{"type": "update", "move_path": …}`.
  One patch of three files was one item with three changes, sorted by path and not in the patch's order.
- **An item starts before it is allowed.** One that waits for approval is already told as started and
  `inProgress`, then the request comes with the same id as `itemId`. No second start comes after the
  answer, so the time since `startedAtMs` holds the wait. Such a command had `source` `agent` and no
  `processId`; one that needs no approval had `unifiedExecStartup`; the owner's `!` command `userShell`.
- **Two may run at once.** Two commands started together were two open items, and the second to be told
  ended first. A command left running stayed open past `turn/completed` while the next one came and went.
- Escape on a running command sent `turn/completed`, `interrupted`, and no end of the item. That came
  17 s later, when the command's own `sleep` was over.

## The plan

`params` is `threadId`, `turnId`, `explanation` (text or null) and `plan[]`, each with `step` and
`status`: `pending`, `inProgress` or `completed`. The plan tool makes no item.

## The pane, with and without the listener

Twenty calls: 15 commands, one of them asking, 2 edits and 3 plans. 14 commands print 1.5 kB each.
The pane was looked at every 0.05 s. The screens were compared less the clock, the durations and the
folder's name.

| | Nobody listens, 4 runs | The listener, 4 runs | And one that hears everything, 2 runs |
|---|---|---|---|
| Enter to the question | 1.03 s | 1.03 s | 1.03 and 1.04 s |
| `y` to the answer | 0.54 to 0.55 s | 0.49 to 0.55 s | 0.49 and 0.54 s |
| the next plain turn | 0.06 s | 0.06 s | 0.06 s |

The one that hears everything got 95 messages, 72 to 73 kB. The commands ended at once and sent no
output deltas. In another run a command that printed 45 kB over 3 s sent it 29 deltas, 62 kB. The
listener got none of them, and one `item/completed` of 58 kB. Of the end of a command that printed
1.5 MB it kept only the type and the id, and the connection stayed.

## A helper agent

Three kinds: the stand-in's first set of tools (v1), `multi_agent_v2 = true` (v2), and code mode, which
used the second set. The helper wrote a plan, ran a command of 5 s and added a file.

| On the parent's thread | v1 | v2 and code mode |
|---|---|---|
| the helper starts | `collabAgentToolCall`, `tool` `spawnAgent`, open for 0.01 s | `subAgentActivity`, `kind` `started`, begun and ended at once |
| the parent waits for it | `collabAgentToolCall`, `tool` `wait`, open for 5.2 s | the same, with no `receiverThreadIds` |
| the helper ends | nothing but the end of the wait | `subAgentActivity`, `kind` `completed`, begun and ended at once |

- When the parent does not wait, its turn ends, and the working helper's messages still come. Its
  `turn/started` has the parent's turn id as `rootTurnId`.
- **A listener that joins later hears less.** One that resumed the parent's thread while the helper worked
  was sent the open `wait` again, and later the helper's `thread/status/changed`. It was not sent the
  helper's items, plan or turn end, which the first listener got.

## A new connection in mid-turn

The listener left while a `sleep 20` ran, and another came 1 s later. Two runs, and one more for the rest.

| What was open when it came | Told again after `thread/resume` |
|---|---|
| a command running in the turn | `item/started`, with the same id and `startedAtMs` |
| a command or an edit waiting for approval | `item/started`, then the request |
| a command left running by a turn that had ended | nothing; its `item/completed` came at its end |
| the plan | nothing |

Listeners already there were not told twice. Of the requests, `thread/backgroundTerminals/list` had the
running command, unwrapped. `thread/turns/list` (`summary` and `full`), `thread/items/list`, `thread/read` with
turns and `thread/timeline/list` had neither the running command nor the plan.
