# OpenCode: what our plugin hears of a tool, and what writing it down costs

Date: 2026-12-31. Task: agent-state Sub-plan 2, 1.2.

OpenCode v2.6.7, in a throwaway home inside bubblewrap with its own network and process space,
against a loopback stand-in model. No account and no provider was used. The sessions were driven
over the server's own API, with no pane. Our generated plugin was loaded, and beside it a probe
plugin that subscribes with the same call (`ctx.event.subscribe`) and wrote down each event.
Most cases ran once or twice. Times between events are from those few runs.

## Which events, and which keys

Verdict (events): sent -- `session.tool.input.started` names the tool, and `session.tool.called` holds its input but **not** its name, so the two must be joined.

| what | where |
|---|---|
| the tool's name | `event.data.name`, only on `session.tool.input.started` |
| the call, the session, the model's message | `event.data.id`, `.sessionID`, `.assistantMessageID`, on every tool event |
| the input | `event.data.input`, only on `session.tool.called` |
| when | `event.created`, milliseconds |

| tool | what the line needs |
|---|---|
| `shell` | `event.data.input.command` |
| `edit`, `write` | `event.data.input.path`, as the model wrote it |
| `patch` | no path key: the files are in the text `event.data.input.patchText`, on lines `*** Add File: `, `*** Update File: ` and `*** Move to: ` |
| `subagent` | the name is enough; its keys are `description`, `prompt`, `agent` |

- A model is offered `edit` and `write`, or `patch`: a model id with `gpt-` in it got `patch`. Also
  offered: `read`, `glob`, `grep`, `question`, `skill`, `webfetch`, `websearch`, `execute`.
- Private text is in `content`, `oldString`, `newString`, `patchText` and `prompt`.
- **The input is the model's own, unchecked.** `{"cmd": …}` for `shell` and `{"filePath": …}` for
  `write` arrived as `called` too, and then failed. A missing key must give no text, not an error.
- **The name is the model's own too.** A call to `bash` arrived as `bash`, and ran as `shell`.
- `called` comes when the input is complete. With arguments that took 3.3 s to stream, `started`
  came at once and `called` 3.3 s later. A shell command's own clock read 5 ms after `called`.
- **`called` comes before a permission is asked**, by 5 to 7 ms. The tool then waits for the owner,
  and has not run. `permission.asked` names the same call in `event.data.source.id`.
- **`execute` hides its tools.** It runs JavaScript that calls other tools. They send no events of
  their own. Only `session.tool.progress` names them, in `event.data.metadata.toolCalls[]` with
  `tool`, `status` and `input`. Without that event the step is just `execute`.
- The events are enough, so `ctx.tool.hook("execute.before")` was not tried.

## The end

Verdict (end): joined by `id` -- each call that ended sent one `session.tool.success` or `session.tool.failed` with the `id` of its start, in the same session.

| case | what came |
|---|---|
| a command that exits 3 | `success` |
| a missing file, a wrong key, an unknown tool | `called`, then `failed` |
| arguments that are not JSON, or a stream cut off | `failed`, with no `called` before it |
| three calls in one message | three `started`, three `called`, then each end as it came, out of order |
| the turn interrupted while a command runs | `failed`, 13 ms after the interrupt, then `session.execution.interrupted` |
| the same with two commands, or a permission refused | each call `failed`, then the same |
| interrupted while the arguments stream | `failed` with no `called`, then the same |
| a background shell, `sleep 4` | `success` after 15 ms, while the shell runs on. Its real end is `experimental.job.updated` |
| a command that outlives its timeout | the job turns `running`, then `success` |
| the server stopped while a command runs | **nothing** (2 of 2): the plugin hears no end. The step file stayed (4 of 4) |

An `id` may return. The stand-in sent `call_0` twice in one turn, and both calls came with `call_0`
but another `assistantMessageID`. The safe key is `sessionID`, `assistantMessageID` and `id`.

## A file of the plugin's own

Verdict (file): yes -- `node:fs` works in the plugin's runtime (Bun 1.4.4, which reports Node 26.3.0), on a private server and on `serve --service`, and starts no process.

`mkdirSync(folder, {recursive: true, mode: 0o700})`, `openSync(next, "wx", 0o600)`, `fchmodSync`,
`writeSync`, `closeSync`, then `renameSync(next, file)`; `rmSync(file, {force: true})` to clear.

- The file was 0600 and the folder 0700 under umask 022, 000 and 077. A folder that is already there
  as 0755 **stays 0755**: `mkdirSync` does not change it.
- 2000 writes in a row used no new process id; one `spawnSync` used one.
- An outside reader opened the file 368429 times during the writes. None was missing or half written.
- A link at the file's place was replaced, and its target untouched. In a folder it may not write
  to, `openSync` throws `EACCES`, which must be caught.
- With a step writer loaded, the file was there during a command, and gone after its end and after
  an interrupt, on both kinds of server.

## The cost

Verdict (cost): about 14 ms on a turn of twenty tool calls, 414 ms without and 428 ms with, and half of that is noise -- medians of 150 turns each, `true` twenty times, three servers taking turns in random order.

- The noise is a third server, set up as the first one: 420 ms.
- That is under 1 ms for a tool call, with a write at `called` and a removal at the end. One write
  alone took 0.04 to 0.05 ms (median of 2000).
- **A hook command for each step instead** took a turn from 507 to 3466 ms (12 turns each, a busier
  machine). One such command took about 135 ms, and `spawnSync` holds the whole server meanwhile.
- Other drills ran on this machine at the same time. The load was between 2 and 8.

## A helper agent

Verdict (helper): the same events with the same keys, but `event.data.sessionID` is the helper's own session -- the owner's session is reachable, as our plugin already does it for turns.

- `experimental.job.updated` with `data.info.sessionID` (the parent) and `data.info.childSessionID`
  came before the helper's first tool, by 25 to 51 ms (6 helpers). The helper's `session.created`,
  just before it, has the parent in `event.data.parentID`. A helper's helper is reached in two steps.
- **The parent's `subagent` call is over at once.** `success` came 17 to 20 ms after `called`, while
  the helper worked on. A line "a helper agent" cannot come from that call. It must come from the
  running job, or from the helper's own tools.
- The parent's tools and the helper's may run at the same time. Interrupting the helper sent
  `failed` for its tool, and the job as `cancelled`.
- With a second folder open the plugin is loaded twice in one process, and each copy gets every
  tool event. The name of a temporary file must differ between the copies.

Not measured: a real provider, so how often a real one sends an `id` twice or uses `execute` is not known. `patch` as a provider's free-form tool. Tools of an MCP server or of another plugin. `*** Delete File`. A helper used a second time. A pane's own keys, since no pane was opened. The cost on macOS.
