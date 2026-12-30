# Codex: what a second client that only listens hears, and what it changes (2026-12-30)

Measured on Codex 0.180.0, on its own shared daemon in a private `CODEX_HOME`, with a stand-in model.
No login and no real turn were used. The listener connects, calls `thread/resume` with
`excludeTurns` on the thread the pane shows, and answers nothing. One run of each case.

## Does the pane change

Two runs of the same session, one with the listener there throughout: two plain turns, a command
approved with `y`, a command refused with Escape.

Verdict, pane unchanged: yes. The question came after 0.7 s with the same words and the same title in both, `y` ran the command and Escape ended the turn. The listener was sent the request too, and its silence held nothing up.

## Turn edges

Verdict, edges: yes. `turn/started` and `turn/completed` come in order for every turn, with the same `turn.id`, and `turn/completed` says how it ended.

| The turn | `status` | `items` of `turn/completed` | Hooks that run |
|---|---|---|---|
| answered by the model | `completed` | one `agentMessage` | `UserPromptSubmit`, `Stop` |
| ended with Escape | `interrupted` | not looked at | `UserPromptSubmit` |
| the provider refused it | `failed` | none | `UserPromptSubmit` |
| a `!` command | `completed` | none | none |
| `/compact` | `completed` | none | none |

- **A `!` command and a compaction are turns here.** The line that binds a fresh session is a `!`
  command, so "every completed turn is a finished one" would tell of a finish at each launch. The
  `agentMessage` tells an answered turn from them.
- `Stop` runs before `turn/completed` is sent: its hook had ended first each time.
- The connection also hears threads it did not resume: Codex's own, which names a new session, was
  `active` and then `idle` during the first turn. Each message has a `threadId`.

## Waits

Verdict, waits: yes. The thread's status gets a flag and the request follows in the same instant, with its kind as its method. `serverRequest/resolved` comes when the pane answers.

| What waits | The request | The flag | `PermissionRequest` hook |
|---|---|---|---|
| a command | `item/commandExecution/requestApproval` | `waitingOnApproval` | runs |
| a file edit | `item/fileChange/requestApproval` | `waitingOnApproval` | runs |
| wider permissions | `item/permissions/requestApproval` | `waitingOnApproval` | does not run |
| a question of its own | `item/tool/requestUserInput` | `waitingOnUserInput` | does not run |

With "Approve for me", Codex's own reviewer decided about a command: no flag and no request came,
though the hook ran. So a request that arrives is one the owner must answer.

## A connection that was lost

Verdict, reconnect: a turn still running is picked up, one that ended meanwhile is not told. Mid-turn, `thread/resume` said `active`, and `turn/completed` came with the turn's id; `turn/started` was not sent again. Past the end it said `idle` and nothing more came.

A request that still waits is sent again (`docs/acceptance-codex-questions.md`).

## A client that stops reading

A turn of 8000 pieces of answer, 1.5 MB, and two turns after it. One run had a listener that read
nothing for 62 s, and one had none.

Verdict, slow client: the daemon keeps everything for it and does not wait for it. The turn took 1.1 s and the pane 5.1 s in both runs, and the next two turns 0.4 s each. Read at last, the listener got all 8000 pieces and every turn's edges, in order, and the connection stayed.

A run with 30000 pieces (5.6 MB) lost nothing either. What the daemon holds meanwhile was not
measured. `optOutNotificationMethods` in `initialize` avoids it: a client that named every
notification but `turn/started`, `turn/completed`, `thread/status/changed` and `thread/closed` was
sent those and the requests, and nothing else.

## After the pane has exited

| | The thread is unloaded |
|---|---|
| nobody listens | 57 to 61 s after `/exit` |
| the listener stays | not within the 77 s watched; 56 to 60 s after it left |

Verdict, after exit: a listener keeps the thread loaded for as long as it stays, so it must leave when the session ends. Then the daemon unloads it a minute later, as it does without one.

After `/new` in the pane the listener still hears the old thread, which stayed loaded for the 10 s
watched. It hears nothing of the new one.

## One turn, one id

Verdict, same turn: yes. `turn_id` in the payload of `UserPromptSubmit`, `PermissionRequest` and `Stop` was the daemon's `turn.id`, in all nine payloads of four turns.

Not measured: a listener that stays for hours; the daemon's memory; an MCP server's own question
(`mcpServer/elicitation/request`); a turn of a sub-agent; a turn that the model ends without a word;
a real account.
