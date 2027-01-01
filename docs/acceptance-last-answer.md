# The last answer of Codex and OpenCode, read from outside (2027-01-01)

Codex 0.180.0 on its own shared daemon in a private `CODEX_HOME`, and OpenCode 2.6.7 (`opencode
serve`, its pane opened with `--server`) in a sandbox with no network. A stand-in model on
127.0.0.1 answered both. No login and no real turn were used. The panes ran on private tmux servers
of `scripts/dev/drill_tmux.sh`. Codex was asked over the client in
`adapters/agents/codex/thread_settings.py`, OpenCode over plain HTTP. Times are of this computer.

## Verdicts

Verdict, Codex read: `thread/turns/list` with `{threadId, limit, itemsView: "summary"}`, newest turn first. In a `completed` turn its `agentMessage` is the answer, unless its `phase` is `commentary` or `partial_answer`. It needs no `thread/resume` and no experimental capability, and an unloaded thread answers too. 120 turns with big tool outputs: 1.7 KB and 2 ms for one turn.

Verdict, pane unchanged: yes, for both. The same session was run alone and while read without a pause (3,184 reads of Codex, 1,804 of OpenCode). Screens, titles and times were the same with a draft in the input, a question answered by key and Escape. Only a tip and a spinner's frame differed.

Verdict, mid-turn: the running turn comes first and must be passed over. Codex marks it `inProgress`, and OpenCode's message has no `finish` yet but does hold the text written so far. A turn that was interrupted or failed can hold an answer's text too, so only the state tells.

Verdict, OpenCode read: `GET /api/session/{id}/message?limit=10&order=desc`. The newest `assistant` message with `finish: "stop"`, no `error` and some text closes the answer, and its `text` parts are the words. An answer cut by the output limit goes on in a second message, so the `length` messages right before it belong to it. 120 turns with big tool outputs: 77 KB and 1.2 ms for ten messages.

Verdict, empty: Codex refuses a thread nobody has written to (`is not materialized yet`, error -32600), and returns turns without an `agentMessage` after the binding `!` line alone. OpenCode returns 200 and an empty `data`.

## Codex: what one turn returns

`summary` holds the turn's first message of the owner's and one `agentMessage`, without commands and
their output. `full` holds every item.

| The turn | `status` | `agentMessage` in `summary` |
|---|---|---|
| commentary, a command, commentary, `final_answer` | `completed` | the final answer |
| no phase at all, text before and after a command | `completed` | the last text |
| commentary, a command, then text with no phase | `completed` | the last text |
| two `final_answer` messages (the pane draws both) | `completed` | the second only |
| `final_answer`, a command, commentary | `completed` | the final answer |
| only commentary, or no word | `completed` | none |
| a `!` command, or `/compact` | `completed` | none, and no `userMessage` |
| running, also while the answer streams | `inProgress` | none; the streamed part is in no view |
| Escape while the answer streamed | `interrupted` | none |
| Escape after a `final_answer`, in a command | `interrupted` | that text |
| refused by the provider | `failed` | none |
| a plan in Plan mode | `completed` | the words beside it; the plan is an item `plan`, in `full` only |

- A turn with no answer is passed over, and the next page (`cursor: nextCursor`) is asked.
  `completedAt` dates the answer, which may be older than the last thing in the pane.
- **A `legacy` thread differs** (`historyMode` in `thread/read`; the pane opens `paginated` ones). Its
  `summary` holds the last `agentMessage` of any phase, also mid-turn. So the phase must be looked
  at, and commentary there can hide a final answer that only `full` shows.

## Codex: the other requests, and the cost

After 120 turns of a 200 KB command each (Codex keeps 64 KB of it). Opening the connection adds
about 23 ms to each.

| The request | Bytes | Time |
|---|---|---|
| `thread/turns/list`, `summary`, limit 1 / 10 | 1,667 / 13,061 | 2 ms |
| the same, `full`, limit 1 / 10 | 71,460 / 711,266 | 2 / 10 ms |
| `thread/items/list`, `desc`, limit 1 / 10 | 1,003 / 213,572 | 1 / 2 ms |
| `thread/read`, `includeTurns: true` | 8,531,230 | 119 ms |
| on a `legacy` thread: `summary`, limit 1 / 10 | 1,159 / 9,439 | 14 ms |

- `thread/items/list` is refused for a `legacy` thread and for one nobody has written to (-32601,
  `is not supported yet`). `thread/read` is over our client's limit of 1 MiB for one message.
- An answer of 300,011 characters was 313,647 bytes and 4 ms. One of 1,200,011 was 1,251,146 bytes:
  our client then says `the Codex daemon closed the connection`, which is not what happened.
- A reading connection is sent the thread's status changes and no words of the turn. Reading an
  unloaded thread did not load it.

## OpenCode: what the messages are

One step of the model is one `assistant` message, so a turn with two commands is three of them. Its
`content` has parts of the types `text`, `reasoning` and `tool`. An `idle` message ends each turn and
says how: `outcome` is `succeeded`, `failed` or `interrupted`.

| The message | `finish` | `time.completed` | `error.type` |
|---|---|---|---|
| a step that calls a tool, with or without words | `tool-calls` | yes | none |
| the closing one | `stop` | yes | none |
| running, with the text so far | none | no | none |
| ended with Escape, with the text so far | `error` | yes | `aborted` |
| refused by the provider | `error` | yes | `provider.invalid-request` |
| blocked by the provider, with its text | `content-filter` | yes | `provider.content-filter` |
| cut by the output limit | `length` | yes | none |
| no word from the model | `stop`, no parts | yes | none |

- **After `length` OpenCode asks the model to go on.** The rest comes in a new message, with a
  `synthetic` one between: `user`, `length`, `synthetic`, `stop`, `idle`. The reader walks back over
  `synthetic` and `length` and joins the texts, and stops at anything else. Cut three times, the
  turn is `failed` and has no `stop`.
- `/compact` and a `!` command add no `assistant` message, and older ones are still listed.

| The request, after 120 turns | Bytes | Time |
|---|---|---|
| `limit=1&type=assistant` | 909 | 0.7 ms |
| `limit=10` / `limit=200` | 76,700 / 1,892,237 | 1 / 14 ms |
| `/api/session/{id}/context` | 4,540,712 | 30 ms |

An answer of 1,200,011 characters is over the 1 MiB that `OpenCodeApi` reads, which then says status 0.

## When there is nothing to ask

| | Codex | OpenCode |
|---|---|---|
| the daemon or server is down | `no Codex daemon`, 15 ms | connection refused, under 1 ms |
| no such conversation | refused as not loaded, 66 ms | 404 `SessionNotFoundError`, 2 ms |
| an id of another form | error -32600, 25 ms | 400 `InvalidRequestError`, 1 ms |
| no pane is open | answers, loaded or not | answers |

Against the pane: a Markdown answer of 161 characters (heading, list, code, table, letters outside
ASCII) came back as its source. Each pane drew the same words in the same order, without the marks.

Not measured: a real provider's turn, since the stand-in showed every case, so which phases a real
model sets is not known from here; OpenCode's shared service, whose program is the same; a daemon or
server that takes the connection and does not answer; the turn of a sub-agent; a conversation that an
older Codex or OpenCode wrote; a plan with no words beside it; an answer with an image in it.
