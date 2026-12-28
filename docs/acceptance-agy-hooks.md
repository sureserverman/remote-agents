# Antigravity's hooks, measured (2026-12-23)

Antigravity CLI 1.6.3 on Linux with `--no-server`, on the owner's login, in throwaway folders. A
recorder wrote down each event with its payload, time and environment. The payloads are in
`tests/provider_contract/fixtures/agy/`, with paths and ids replaced. The vendor's page is
[Hooks](https://antigravity.google/docs/hooks.md); where the program did something else, this
record says so.

## File and format

`hooks.json` maps a name of our choosing to its events:

```json
{"remote-agents": {
  "Stop": [{"type": "command", "command": "...", "timeout": 5}],
  "PreToolUse": [{"matcher": "", "hooks": [{"type": "command", "command": "...", "timeout": 5}]}]
}}
```

`PreToolUse` and `PostToolUse` wrap their handlers in a `matcher`; the other four do not. `/hooks`
lists the six events with a count each. The payload comes on standard input. A handler that prints
nothing decides nothing: the tool call goes on to Antigravity's own permission check.

**The file is read again at each turn.** One written after a session had answered was used by that
session's next message, and one deleted before the first message was not used. So installing needs
no restart.

## Session start

`SessionStart` does not fire when `agy` opens. It fires with the **first message of a new
conversation**, and again with the first message after `/clear`, with a new `conversationId`.

**It does not fire on `--conversation`.** The first event of a resumed session is `PreInvocation`
(`pre_invocation_resumed.json`). Every event carries `conversationId`, so the conversation is
learned from `PreInvocation`, not from `SessionStart` alone. **Only an event whose
`rootConversationId` is the same counts:** a subagent sends both events with its own id.

## Turn start and end

| The turn | The events |
|---|---|
| A plain answer | `PreInvocation` 0, `PostInvocation` 0, `Stop` |
| One tool call | `PreInvocation` 0, `PreToolUse`, `PostToolUse`, `PostInvocation` 0, `PreInvocation` 1, `PostInvocation` 1, `Stop` |

`invocationNum` counts from 0 in each turn. A finished turn's `terminationReason` is
`NO_TOOL_CALL`, with `error` empty. No other reason was seen.

A subagent sends the same events with its own `conversationId`. Its `rootConversationId` is the
parent's; in a top-level conversation both are the same. **A subagent's `Stop` is not the turn's
end**, and it says `fullyIdle: true` (`stop_subagent.json`).

## Cancelled turn

**Nothing is sent.** The vendor's page lists `USER_CANCELED` as a reason of `Stop`, but no `Stop`
came after any of seven cancels:

| What was cancelled | With |
|---|---|
| An answer, twice | `Escape` |
| An answer | `Ctrl+C` |
| A running command | `Escape` |
| A command card | its own `4. No, cancel` |
| An edit card | its own `2. No, reject this change` |
| A long answer, two seconds in | `Escape` |

`PostToolUse` and `PostInvocation` did not come either. So a cancelled turn is seen on the screen
alone: `⎿  Interrupted · What should Antigravity CLI do instead?` directly above the box
(`docs/acceptance-agy-screens.md` § Interrupt).

**What follows from that.** The service goes on taking the cancelled turn for a running one until the
session's next turn, or until you press Interrupt, send a message from the bot or from `remote-agents`'
own terminal screen (not typed into Antigravity's pane), or stop the session. After a **Deny** from
the bot the service looks at the pane and ends the turn itself.

**A new conversation takes the session over at its first message**, whether or not the turn before it was
told as ended. No payload tells it from another `agy` that the turn started, but the process does
(measured 2026-12-24, agy 1.6.4, `--no-server`):

| Whose hook | Terminal session (`getsid`) of the hook |
|---|---|
| The session's first conversation | the `agy` in the pane |
| The one after a No in the pane and `/clear` | the same |
| An `agy` that a command of the turn ran | its own, that of the shell Antigravity gives a command |

Not measured: an `agy` that one of your own Antigravity hooks, an MCP server or a plugin starts. It may
run in the pane's terminal session, and would then be taken for the session's new conversation.

So the turn's mark holds that number beside the conversation, and only a turn that starts in the same
one replaces another conversation's.

**Another `agy` run by the session** has the session's variable too. Its end is told as the session's.
While a turn of the session runs, its conversation is not recorded. One that starts after the turn ended
is recorded in the session's place, and a turn of the session that ends while it runs leaves the session
marked as running. The next turn that starts after it ended puts both right. If it was killed it tells no
end, and both last until you do one of the three things above. Meanwhile whose call is whose is wrong
too: the second of two questions drawn alike may not be told, a standing question that matches no call is
told again when the other `agy` makes one, and a command card of the session has no buttons in the bot.

**Two calls in one step** (measured 2026-12-24, agy 1.6.4): both `PreToolUse` came within 0.05 s, before
the first card. No other came while either card stood. The service keeps the last 32 calls, so each
question is told with its own words. Two of one step that are drawn alike, because the pane cuts both or
both say the same (one file edited twice), are told as one when nobody looked between them.

**A question the pane shows only in part**, such as a path cut at the pane's width or a command longer
than the pane, is told without words. Each change of the pane's width under it tells it once more.

**A turn that starts just as Interrupt settles** surely keeps its mark when its screen follows its hook
within 0.3 s, the time between the last two looks. Later than that it may lose it, and the session then
shows no Interrupt until its next turn. How late Antigravity's own screen can be is not measured.

**An owner's own hook that runs our command** is found by reading its command line: words, quotes,
comments, broken lines, `;` `&` `|`, parentheses and `sh -c`. Nothing else of the shell is followed, and
nothing of the owner's is changed.

- Our command inside a quoted `"$(…)"`, between backticks or behind `eval` is missed. With our entry
  installed, each event is reported twice and nothing says so. Without it, `doctor` says `missing` and
  the session's page says that activity is not reported, though it is.
- One in a here-document, or given as words to a program not known to print them, is taken for a run.
  The installer then says that each event is reported twice, and `doctor` says `changed by hand`. Without
  our entry, nothing then says that activity is not reported.

**An ending over 4 MiB** is read only in part. Its reason stands after the owner's message and is not
read, so a turn that ended with no error is told as finished.

## Background work

A turn that ends while a command of its own still runs sends `Stop` with `fullyIdle: false`
(`stop_background.json`). When the command ends, Antigravity wakes by itself: `PostToolUse`,
`PreInvocation` 0, `PostInvocation` 0, and a `Stop` with `fullyIdle: true`.

After a subagent the last `Stop` of the main conversation said `fullyIdle: false` too: it came
0.4 s before the subagent's own, and no later one followed. So `fullyIdle: false` can be the last
word of a session that is done.

An interrupt leaves background commands running, by Antigravity's own log
(`killBackgroundTasks=false`).

## Tool calls

`PreToolUse` fires 0.05 s **before** the permission card is drawn, and for a call that needs no
answer as well. `PostToolUse` comes once the call has run.

| Tool | `toolCall.name` | `toolCall.args` |
|---|---|---|
| A command | `run_command` | `CommandLine`, `WaitMsBeforeAsync`, `toolSummary` |
| A new file | `write_file` | `Path`, `Content` |
| An edit | `edit_file` | `Path`, `Target`, `Replacement` |
| Reading a file | `read_file` | `Path` |
| A question of its own | `ask_question` | `questions`: each `question`, `options`, `is_multi_select` |
| A subagent | `invoke_subagent` | not kept |
| A subagent's answer to its parent | `send_message` | `Recipient`, `Message` (`pre_tool_subagent.json`) |

A command's `CommandLine` is whole. Nothing in the payload says whether a card will follow.

## Environment

`REMOTE_AGENTS_SESSION_ID`, set on the pane, reaches every handler under `--no-server`, a
subagent's too. Antigravity adds `ANTIGRAVITY_CONVERSATION_ID`. A handler runs in the folder that
holds its `hooks.json`, not in the project; the project is in `cwd` and `workspacePaths`.

`lastUserInput` holds the owner's last message in every payload of the main conversation. In a
subagent's it is empty.

## Timing

Antigravity waits for a handler before it goes on.

- A `PreInvocation` handler that slept past its `timeout` of 2 seconds was ended there, and the
  model was asked then.
- While a `Stop` handler ran for 3 seconds the screen still showed the spinner. The empty box came
  0.03 s after the handler ended. So the report of a finished turn is written before the screen
  reads idle.
- A handler that exits with 3 stops nothing, on `SessionStart`, `PreInvocation` and `Stop`. The turn
  went on, and the screen said nothing about it.
- On `PreToolUse` and `PostToolUse`, five bad handlers together stopped nothing either: exit 1, exit 2
  with words on standard error, a program that does not exist, words that are not JSON, and one
  ended by its `timeout`. The card was drawn as ever, and the command ran once it was allowed. The
  handlers of one event run one after another, so each one's time adds up.
- The vendor gives 30 seconds as the timeout of a handler that names none. It was not measured.

## Global file

`~/.gemini/config/hooks.json` is read, by a session in a folder with no hooks of its own. It did not
exist before this task, was written for one turn, and is gone again.
