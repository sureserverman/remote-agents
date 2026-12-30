# Pi: what a message sent by an extension does

Date: 2026-12-30. Task: message-routes Sub-plan 3, 1.1.

Pi 1.12.0 on Linux, offline, in throwaway folders on a loopback stand-in model
(`tests/support/pi_stand_in.py`), in a pane on a private tmux server. No login and no provider was
used. A throwaway extension looked into a folder every 100 ms, renamed each message it found there,
called `pi.sendUserMessage(text)` and wrote down every event.

## An idle pane

One turn starts. The model gets the text once, line breaks kept. The pane draws the message exactly
as it draws the same words typed, colours included, and the answer under it.

Verdict: idle -- one message is one turn, drawn as typed.

## What proves that Pi took it

The call returns nothing, and `ctx.isIdle()` is still true right after it. A refusal comes later, as
an extension error in the pane, and the extension is not told:

| When | What the pane says | A turn |
|---|---|---|
| a turn is running | `Agent is already processing. Specify streamingBehavior …` | none of ours |
| a `/compact` is running | `Cannot submit a prompt while compaction is in progress. …` | none |
| the model has no login | `No API key found for the selected model.` | none |
| a second message right after the first | `Agent is already processing. …` | the first one's alone |

A message Pi took is told in `message_start`, with `role: "user"` and the very text. None of the four
refused ones had that event.

Verdict: proof -- only a `message_start` with the text we sent says that Pi took it. The call's
return says nothing, and two messages must not be handed over at once.

## A busy pane

`ctx.isIdle()` is false during a turn and during `/compact`. A message sent all the same, with no
`deliverAs`, is refused as above, and the running turn goes on undisturbed.

It is true while a command the owner typed with `!` runs, and while Pi's own `/model` list is open.
A message sent then starts its turn at once. The command and the list stay as they are. A paste
refuses both.

Verdict: busy -- ask `ctx.isIdle()` first and do not send when it is false. Pi would refuse the
message and leave an error in the pane.

## A draft in the input

The message starts its turn, and the draft is still in the input afterwards. The model never saw the
draft.

Verdict: draft -- untouched, and no reason to refuse.

## A text that starts with `/`

`/new` and `/skill:nothing here`, sent without `expandPromptTemplates`, went to the model as plain
messages. No command ran.

Verdict: slash -- a `/` message has to be typed to be a command.

## `/reload`, `/new` and `/resume`

Each one ends the loaded extension with `session_shutdown`, loads the file again and starts it with
`session_start`. The next
message went to the conversation the pane showed, once, in all three cases:

| typed in the pane | the message went to |
|---|---|
| `/reload` | the same conversation |
| `/new` | the new one |
| `/resume` and the older one | the older one |

Five messages left in the folder half a second apart while a `/reload` ran each arrived once, in
order.

Verdict: reload -- the message goes to the conversation on the screen, and a file that waits through
a reload is taken once by the new load.

## Watching the folder

`fs.watch` told of 20 files of 20 made 150 ms apart, 20 of 20 made at once, and 20 of 20 after a
`/reload`. When the folder was removed and made again it told of none of 5, and gave no error. A look
every 100 ms missed nothing. Only Linux was measured, and `fs.watch` is another mechanism on macOS.

Verdict: watch -- `fs.watch` is reliable here only while the folder stays. A look on a timer is
used: it needs nothing of the folder or of the system.

Not measured: a real provider's turn, since the stand-in showed every case. Another extension's own
question open while the pane is idle, and another extension that rewrites what is typed (`input`).
Its text would not be the one we sent, so the message would read as unconfirmed.
