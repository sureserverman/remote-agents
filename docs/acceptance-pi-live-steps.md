# Pi: what a tool says as it starts and ends, and what hearing it costs (2026-12-31)

Pi 1.12.0 on Linux, offline, in a throwaway home on `scripts/dev/drill_tmux.sh`'s private server, with
a stand-in model on 127.0.0.1: no login, no real turn. The extension was a changed copy of our
generated one, in the private agent folder. "With" means two subscriptions more, through its own `on`:
the start writes a file `step` into the session's private folder with its own `put`, and the end
removes it. "Without" is the generated text as it is. Its reporting command was `/bin/true` in both.

## Verdicts

Verdict (start): yes, `tool_execution_start` arrives for every call, with `toolCallId`, `toolName` and `args`. `args.command` names the command of `bash`. `args.path` names the file of `read`, `edit` and `write`. `args` is what the model wrote, not yet checked: either key can be missing.
Verdict (end): yes, `tool_execution_end` arrived once for each `toolCallId` that started: after success, after failure, for both of two calls in one answer, after `Escape`, and after a quit with Ctrl+D. It has no `args`. A Pi that is killed sends none, and the step file stays.
Verdict (pane unchanged): yes, a subscription that only writes a file changed nothing: the same pane, colours included, and the same tool results. But Pi waits for the handler before it runs the tool, so a slow handler holds the tool. A handler that throws blocks nothing, but Pi draws the error in the pane unless the handler catches it.
Verdict (cost): about 4 to 7 ms for a turn of twenty calls, by the median of the paired differences: 0.2 to 0.4 ms a call. Medians of 14 runs: twenty `bash` calls 199 ms with, 191 and 192 ms without; twenty `read` calls 121 ms with, 96 and 109 ms without; twenty `read` calls in one answer 20 ms with, 16 and 15 ms without. The `read` runs one by one were noisy: the two without differ by 13 ms.

Not measured: a real model; tools of an MCP server or of another extension; `powershell`; a tool that reads an image; a call that another extension blocks; an answer cut at the model's limit; a compaction or `/new` while a tool runs; a private folder on a slow or full disk; macOS.

## What the events hold

| Event | Keys |
|---|---|
| `tool_execution_start` | `type`, `toolCallId`, `toolName`, `args` |
| `tool_execution_end` | `type`, `toolCallId`, `toolName`, `result`, `isError`, and `durationMs` if the tool ran |

Neither has a time of its own. Both also have `parentToolCallId` when another tool made the call.

| `toolName` | Keys seen in `args` | The target |
|---|---|---|
| `bash` | `command`, `timeout` | `command` |
| `read` | `path`, `offset`, `limit` | `path` |
| `edit` | `path`, `edits` | `path` |
| `write` | `path`, `content` | `path` |
| `grep`, `find`, `ls` (off by default) | `pattern`, `path` | a pattern or a folder, not one file |
| `codemode` (off by default) | `code` | none: a script |

- `edits`, `content` and `code` hold the text of files and scripts. A step has no use for them.
- `path` came as the model wrote it: `made.txt` stayed relative, `/etc/hostname` absolute.
- `command` came raw, with its line break and its escape sequences.
- `args` is raw in shape too. `edit` with `oldText` and `newText` beside `path`, and `edit` with `edits`
  as a string, both ran. `bash` with `cmd`, `read` with `file_path` and an unknown tool were told as
  started, then ended with `isError: true` and no `durationMs`.
- `codemode` ran `bash` inside itself: a start and an end for `codemode`, and between them a start and an
  end for `bash`, with the id `<parent id>/1`.
- A command the owner typed with `!` sent neither event. It sent `user_bash`.

## When they come

| The call | Start to end | `isError` |
|---|---|---|
| `read`, `edit`, `write`, small files | `durationMs` 0 to 4 | false |
| `bash`, `echo before; exit 3` | `durationMs` 4 | true |
| `read` of a missing file, `edit` of text not there | `durationMs` 0 and 1 | true |
| `bash`, `sleep 5` with a `timeout` of 1 | 1.0 s | true |
| `bash`, `sleep 30`, `Escape` after a second | 1.1 s | true |
| Two `sleep` at once, `Escape` after a second | both ended, 1.1 s | true, both |
| `bash`, `sleep 30`, Ctrl+D after a second | 1.1 s, then `agent_settled` and `session_shutdown` | true |

- **Two calls in one answer overlap.** `sleep 2` and `sleep 1` started within 1 ms, in the answer's order.
  The second ended first, at 1.0 s, and the first at 2.0 s. A file removed at any end is gone while the
  first still runs: the end's `toolCallId` has to be compared.
- **A file step is over at once.** An edit of a small file is on the screen for a few milliseconds, unless
  the step stays until the next one starts.
- **Nothing is said while the model writes the call.** A `write` whose text took 3.3 s to stream had its
  start only after the answer had ended, and 1 ms before its end.
- `agent_settled` came after every end, also after `Escape`. In 1.12.0 it has a key `aborted`: true in the
  three aborted turns, false in the six others.

## The pane, with and without

Twelve calls in three turns: each tool once, four that fail, two pairs. The pane was the same to the
character in two runs without and one with, and so was all the model got back. With a `sleep` running, 1.2 s in, it
was the same too. The file was there while the tool ran, whole, mode 0600, and gone after it.

| The handler of the start | The tool | The pane |
|---|---|---|
| Writes the file | ran, same result | the same |
| Throws, inside our `on` | ran, same result | the same: `on` catches it |
| Throws, given straight to `pi.on` | ran, same result | `Extension "…" error: …` and a stack, 58 lines on a pane 110 wide; also at the end's throw |
| Waits 1 s | two calls in one answer: both ran 2 s later | not compared |

The last row: the answer with two `sleep`s took 4.0 s and not 2.0 s: Pi waits at each start before it runs either. So the write must stay short, and
nothing in the handler may wait.

## The cost

Milliseconds from the model's first request to its last. Fourteen rounds of three runs, each in a new Pi
after a warm-up turn, in a rotating order. "Again" is a second run without, to show the noise.

| Twenty calls | Without | Again | With | With less without, median of the pairs |
|---|---|---|---|---|
| `bash` `true`, one an answer | 190.6 (170 to 258) | 191.8 (172 to 218) | 199.2 (171 to 239) | 7.0 and 6.4 |
| `read`, one an answer | 95.9 (89 to 264) | 109.3 (93 to 209) | 121.3 (93 to 173) | 6.5 and 4.2 |
| `read`, all in one answer | 15.5 (13 to 23) | 14.7 (13 to 18) | 20.4 (16 to 36) | 4.7 and 5.0 |

- Timed inside the handlers, 62 calls: the write took 0.12 ms (median, 0.34 at most) and the removal 0.05
  ms (0.16 at most). That is 3.5 ms for twenty calls.
- Other drills ran on the host. Its load was 2.1 to 3.8 on 16 cores. In the first two rows the noise is as
  large as the cost; the third row and the handlers' own times are the firmer figures.
