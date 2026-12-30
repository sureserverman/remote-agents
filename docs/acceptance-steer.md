# Steering: what a message sent into a running turn does

Date: 2026-12-30. Task: message-routes Sub-plan 4, 1.1.

OpenCode 2.6.7, Codex 0.180.0 and Pi 1.12.0, each in throwaway homes against a stand-in model on
127.0.0.1, with its panes on private tmux servers. OpenCode ran in bubblewrap with its own network,
on the shared service and on a private server: 32 facts, the same on both. No account and no
provider was used.

| | the call | the answer |
|---|---|---|
| OpenCode | `POST /api/session/{id}/prompt` with `delivery: "steer"` | 200 and the created item |
| Codex | `turn/steer` with `{threadId, expectedTurnId, input}` | `{"turnId": …}`, the running turn's |
| Pi | `pi.sendUserMessage(text, {deliverAs: "steer"})` | nothing |

## A turn is running

Each agent was given a message while a tool ran (4 to 6 seconds), and another while an answer was
being written, with a draft in the input.

- **OpenCode**: the model gets the message once, right after the tool or the answer, in the same
  turn: one "finished" event for both. The pane draws it at once, above the input. The draft stays.
- **Codex**: the same after a tool. An answer being written is **cut**, and the model is asked again
  at once with the message. A message typed in the pane by hand does that too. The turn's id stays,
  and the pane draws the message when the model gets it. Until then it shows nothing of it. The
  draft stays.
- **Pi**: the model gets the message once, after the tool or the answer, before the turn settles.
  Until then the pane shows `Steering: <text>`. The draft stays. Two messages go one after another.

Verdict: OpenCode, a running turn -- it reads the message once, and the pane draws it.
Verdict: Codex, a running turn -- it reads the message once, and the pane draws it when it does.
Verdict: Pi, a running turn -- it reads the message once, and the pane draws it.

## The turn ended just before

- **OpenCode** does not refuse. An idle session answers 200 and starts a turn of its own. Twelve
  messages were sent 0.22 to 0.44 s after a turn of about 0.3 s began: each got a 200, and the model
  got each one once.
- **Codex** refuses: `no active turn to steer` (error -32600). The model gets nothing, the pane
  shows nothing. With another turn running it is `expected active turn id … but found …`, and
  without an id `missing field expectedTurnId`. Of 24 messages sent around the end of a turn, 9 were
  taken and 15 refused. The model got the 9 once each and none of the 15.
- **Pi** does not refuse. The option is ignored when it is idle, and the message starts a turn. One
  sent from inside its `turn_end` and `agent_end` events still joined that run, and one from
  `agent_settled` started another. Each reached the model once.

Verdict: OpenCode, the turn just ended -- the message starts a turn of its own, once.
Verdict: Codex, the turn just ended -- refused, nothing is sent, and it can be sent as a new message.
Verdict: Pi, the turn just ended -- the message starts a turn of its own, once, so ask `isIdle` first.

## What proves that it was taken

- **OpenCode**: the 200 with our id, as for any message.
- **Codex**: the reply with the turn's id. It comes within 1 ms.
- **Pi**: the call returns nothing. `message_start` tells of the text only when the model gets it,
  which can be minutes later. But `ctx.hasPendingMessages()` is true from the next moment on (read
  after 0, 20 and 200 ms) until the model gets it. After a call that Pi refused it stays false.

`ctx.signal` is there only while a turn runs. It is undefined when Pi is idle, during a `/compact`
and during a compaction Pi starts by itself, while `isIdle()` is false in both compactions.
A steer into the second kind was taken all the same, and ran after it.

Verdict: proof on Pi -- a message that waits (`hasPendingMessages`), or the `message_start` with its
text. A second message sent while a first still waits looks the same, and Pi took it.

## The agent waits for an answer

- **OpenCode** took the message (200) and kept it. The question stayed, and the model got the
  message after the answer.
- **Codex** did the same: `turn/steer` was taken, and the question stayed. The thread's `activeFlags`
  say `waitingOnApproval` before.

Pi asks nothing of its own (DEC-193).

Verdict: a waiting question -- neither agent refuses, so the route must look first.

## Work that is no turn

| running in the pane | OpenCode | Codex | Pi |
|---|---|---|---|
| a `!` command | the session reads idle; the message starts a turn beside it | **taken, and the model hears it only in the next turn**, whenever that is; the pane draws it | reads idle; the message starts a turn beside it |
| `/compact` | not measured | refused: `cannot steer a compact turn` | refused, with an error in the pane |

Codex's `!` command is a turn to the daemon, with an id and `inProgress`. What tells it apart is in
`thread/turns/list` with `itemsView: "summary"`: a turn the owner's message started holds a
`userMessage` from its first moment, and a `!` command's holds no item at all.

Verdict: a `!` command on Codex -- steer only a turn that holds a `userMessage`.

## The turn is interrupted before the message is read

- **OpenCode** keeps it in the inbox, and it goes to the model with the next message.
- **Codex** drops it. The pane never showed it, and the next turn does not have it.
- **Pi** puts it back into the input as a draft.

Verdict: interrupted first -- on Codex alone the message is lost, and nothing says so.

## A text that starts with `/`

`/new`, steered into Pi, went to the model as words.

Not measured: a real provider's turn, since the stand-in showed every case. A steer into
OpenCode's `/compact`. Codex's `/review`, which its schema names beside `compact` as a turn that
cannot be steered. A second program that steers the same turn. Another Pi extension that takes or
rewrites the message in its own `input` handler.
