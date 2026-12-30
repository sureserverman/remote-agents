# Pi's events and files, measured (2026-12-23)

Pi 0.85.1 on Linux, in throwaway folders on a stand-in model at 127.0.0.1
(`tests/support/pi_stand_in.py`). A probe extension wrote down each event with its payload. No
login was used. The payloads are in `tests/provider_contract/fixtures/pi/`, with the paths
replaced; `context` there is what the handler was told beside the event.

Pi loads each file in its agent folder's `extensions/` and runs it inside its own process.

## Session id

`session_start` fires each time the conversation changes, and the handler's own context gives the
conversation's id (`ctx.sessionManager.getSessionId()`). The event itself holds no id.

| What the owner did | `reason` | The id |
|---|---|---|
| Started Pi | `startup` | new |
| Started Pi with `--session <id>` | `startup` | the one asked for |
| `/new` | `new` | new |
| `/resume` and another session | `resume` | that session's |
| `/fork` | `fork` | new |
| `/reload` | `reload` | unchanged |

`session_shutdown` comes before each change, and at the end with the reason `quit`.

The new id of `/new` and `/fork` is told at once, but its file is written only when an answer ends
(see Session files). Until then nothing can be resumed by it.

## Turn start and end

| The turn | The events |
|---|---|
| A plain answer | `agent_start`, `agent_end`, `agent_settled` |
| A command and an answer | the same three, once |
| An answer, with two messages sent during it | the same three, once. Pi answers both in the same run. |
| The model fails, with Pi set to two tries more | `agent_start` and `agent_end` three times, then `agent_settled` once. Pi's own setting is three tries more. |
| An answer that fills the context | `agent_start`, `agent_end`, the compaction, `agent_settled` |

So `agent_settled` is the end of a turn, and `agent_end` is not: more may follow it. A second
`agent_start` before the `agent_settled` belongs to the same turn.

`agent_settled` holds nothing but its own name. How the turn ended is told by the `agent_end` before
it, so an extension has to keep that until the turn settles:

- **Interrupted** is the handler's own context, `ctx.signal.aborted`, and never the message (next
  section).
- Otherwise it is the `stopReason` of the last **assistant** message in `messages`. Seen: `stop`;
  `length`, an answer cut at the model's limit, which is an ordinary end; and `error`, whose words
  are in `errorMessage`. Pi's types name others, `toolUse` among them, so a value not in this list
  is to be read as an ordinary end.
- The answer's words are that message's `content`.

A shell command typed with `!` and `/compact` start no turn.

## Interrupted turn

After `Escape` during an answer or a command the same three events come. The message does not always
say that it was `Escape`:

| What `Escape` ended | `stopReason` | `errorMessage` | `ctx.signal.aborted` |
|---|---|---|---|
| A streaming answer | `aborted` | `Operation aborted` | true |
| A running command | **`error`** | `This operation was aborted` | true |
| A wait to try the model again | `error` | the model's own error | false |
| A compaction Pi started by itself | `stop`, the answer was complete | none | false |

`ctx.signal` is there in the `agent_end` handler and gone in the `agent_settled` one. It was false
at the end of every turn nobody interrupted.

In the last two rows `agent_end` came **before** the `Escape`, and only `agent_settled` was still to
come. The third row is a turn that failed, and the owner stopped the further tries. The fourth is a
turn that finished. Nothing in these events tells either from one nobody touched. With a message
queued, Pi goes on to it instead: `agent_start` comes again and no `agent_settled` before it.

`agent_settled` does **not** say that a turn was interrupted: the plan's research expected an
`aborted` field on it, and there is none.

## How full the context is

Measured on 1.12.0 on 2026-12-30, with the stand-in model. `ctx.getContextUsage()` answers in every
handler, and what it says is the figure in the footer:

| When | `tokens` | `contextWindow` |
|---|---|---|
| `session_start` of a new conversation | 0 | the model's window |
| `agent_start` and the first `turn_start` | the count of the last answer, still | the same |
| `turn_end`, `agent_end` and `agent_settled` | the count of the last answer | the same |
| `model_select`, after `/model` | the same count | the new model's window |
| `session_compact`, after `/compact` | **null**, and the footer draws `?` | the same |
| The end of the next turn | the new count | the same |

`/compact` and `/model` fire no turn event, so a figure kept from the last turn would be wrong after
either. Only in a new conversation does the first message count before its answer: 0, then an
estimate of 1354. A `/compact` that failed fired `session_compact_failed` and moved nothing. Not run: a `!` command, whose output may count at once and fires none of these; `/tree`,
whose `session_tree` is Pi's documented event, and a Pi with no model, for which its source answers
`undefined`.

## Questions

- **An extension's question** (a choice, yes or no, or a line of text) fires `ui_prompt_start` when
  it is drawn and `ui_prompt_end` when it is gone. Both carry its `kind` and `title`.
- **The project-trust question** fires `project_trust` before it is drawn. The event has the folder
  and no conversation id. A handler for it must return an answer, `undecided` at the least. One
  that says yes or no takes the question away from the owner, and one that returns nothing draws an
  error in the pane. So the project's extension must not listen to it, and the question is found on
  the pane.
- **Pi's own pickers** (`/model` and others) fire nothing.

## Environment

The pane's variables reach the extension: `REMOTE_AGENTS_SESSION_ID` was the one set on the pane.

They also reach **another Pi** that a command inside the session starts. `pi -p hello`, run by the
model's own command, loaded the same extension with the same variable, and sent the whole set of
events, `agent_settled` among them, while the outer turn was still running. `ctx.mode` tells them
apart: `tui` in the pane, `print` in the nested one. An extension that reports must do so in `tui`
alone.

## Reporting command

`python -m remote_agents agent-event`, started from the extension with its input on stdin, took
110 to 139 ms in ten runs.

- A whole turn on the stand-in took about 40 ms. So the command for the start is still running when
  the turn ends, and two commands started side by side may finish in either order. They have to run
  one after the other.
- Started and not waited for, a command that fails, one that does not exist and one that takes six
  seconds changed nothing: the answer was on screen in 0.07 s, the turn settled in 40 to 46 ms, and
  Pi quit in under 0.2 s.
- When Pi quits, a command not yet started is lost with it.

## Session files

`<agent folder>/sessions/--<path>--/<time>_<id>.jsonl`. `<path>` is the folder without its first
`/`, with each `/`, `\` and `:` turned into `-`: `/home/owner/project` gives
`--home-owner-project--`. Two folders can give the same name (`/a/b-c` and `/a-b/c`), so the first line
decides whose a file is.

- The first line is `{"type":"session","version":3,"id":…,"timestamp":…,"cwd":…}`. A fork's also has
  `parentSession`.
- A name given with `/name` is a later line, `{"type":"session_info",…,"name":…}`. The last one
  counts, and an empty one takes the name away (read in Pi's code). Without a name, Pi's own list
  shows the first message.
- A message is `{"type":"message",…,"message":{"role":"user","content":[{"type":"text","text":…}]}}`.
  `tests/provider_contract/fixtures/pi/session.jsonl` is a whole file.
- **The file is written when the first answer ends**, not when the first message is sent. During
  the first answer there is no file; after an interrupt there is one. A Pi that is killed during
  its first answer leaves nothing to resume, and neither does a `/new` that got no answer: its id
  ended the next Pi at once.
- `PI_CODING_AGENT_DIR` moves the agent folder. `PI_CODING_AGENT_SESSION_DIR` and the setting
  `sessionDir` move the sessions alone, and then without a folder for each project.

## Resume

`pi --session <id>` from the conversation's own folder opens it, with the earlier messages on
screen and the same id.

- From another folder Pi asks `Fork this session into current directory? [y/N]` and waits. So a
  resume has to start in the folder the file's first line names.
- An id with no file ends Pi at once: `No session found matching '<id>'`.
- The start of an id is enough for Pi, so the whole id is passed.
