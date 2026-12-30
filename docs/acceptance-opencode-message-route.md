# OpenCode: what a message posted to its server does

Date: 2026-12-29. Task: message-routes Sub-plan 1, 2.1.

OpenCode v2.6.7, in a throwaway home inside bubblewrap with its own network and process space,
against a loopback stand-in model. No account and no provider was used. The sessions were launched
by this project's own composition, on the shared service and on private servers. Each answer below
was the same on both, except where it says otherwise. The table of agents and models was measured
on the shared service alone, with a pane opened by hand.

The call is `POST /api/session/{id}/prompt` with `{id: "msg_…", text, delivery: "queue"}`.

## An idle session

- A session that has had a prompt: 200 within 10 ms. The turn starts, the model gets the text
  once, line breaks kept, and the pane draws the prompt and the answer as its own.
- A session on the agent's own permissions that never had a prompt: **404**. OpenCode creates the
  conversation at its first prompt. Nothing runs, and the same message typed afterwards works.
- A conversation created over the server before its pane opened: 200, and the pane draws it.

Verdict: pane follows -- while it shows this conversation, which is the next section.

## A pane that has left its conversation

`/new` typed in the pane opens another conversation. The launch record and this project's
conversation mark still name the first one, also after a whole turn in the new one. A message
posted then **ran in the first conversation, and the pane showed nothing of it**. The paste would
have reached the one on screen.

The pane's terminal title tells them apart:

| the pane shows | its title |
|---|---|
| no conversation: just opened, or after `/new` | `OpenCode` |
| a conversation with no title yet | `OpenCode` |
| a titled conversation, idle, busy or just reopened | `OC \| <title>` |

The title is the server's own (`GET /api/session/{id}`, `title`), a tab drawn as a space. The two
longer than 40 characters were cut to 37 and `…`. Two conversations can have the same title.
`GET /api/session?search=<text>` finds sessions by title.

Verdict: the pane's own conversation -- a message may be posted only when the pane's title is this
conversation's, and no other conversation has a title that would read the same.

## The agent and model picked in the pane

The pane keeps its choice to itself until something is typed there. The server's session row
(`agent`, `model: {id, providerID, variant}`) moves only then, and a posted message runs under it:

| picked in the pane, then posted | the pane's line | what ran |
|---|---|---|
| Plan, with Shift+Tab | `Plan · Drill One Drill` | **Build**, with every editing tool |
| another model | `Build · Other Model Drill` | the model before |
| another variant | `Build · Other Model Drill · low` | the variant before |

The same message typed in the pane ran under the choice shown, and a message posted after that one
did too. The line under the input is `<agent> · <model> <provider>`, then ` · <variant>` unless it
is `default`. The agent is its id, capitalised. The model's and the provider's names are the
server's: `GET /api/{model,provider}?location[directory]=<folder>`. Without the folder they leave
out what the project's configuration adds.

Read in the program's own code, not seen on a pane:

- A model with a usage limit adds two spaces and `$1.25 left`, `<$0.01 left` or `Limit reached`.
  That says nothing about the choice, and is left out of the comparison.
- A pane that approves by itself draws `Build auto · `, and a narrow one leaves out the provider,
  then the agent. Neither line matches, so those messages stay pasted.
- Two models can be drawn alike. Then the line proves nothing, and the message is pasted.

Verdict: the pane's own choice -- a message may be posted only when the line under the input names
the agent, model and variant the server holds.

## The reply

200 with the created item: `{data: {id, sessionID, type: "user", delivery, payload: {text},
time: {created}}}`. It comes back once the server holds the message, before the turn ends. It says
that the message was taken, not that a turn ran. An `id` without `msg_` is 400, an unknown
conversation 404, and a private server that has ended gives no answer at all. On the shared
service, a message posted 0.2 s after `opencode service stop` got a 200: an open pane had started
the service again.

Verdict: accepted -- a 200 whose item has this id and this `sessionID` proves the server has the
message. Nothing else does.

## A draft in the composer

The paste refuses (`composing`). The post is taken, the turn runs, the pane draws it, and the draft
is still in the input afterwards. The model never saw the draft.

Verdict: draft -- untouched, and no reason to refuse.

## A question pending, or a turn running

The post is taken (200) and waits in the inbox. The question stays open and the running turn is not
disturbed: the model gets the message only when the turn has ended, and then once.

Verdict: busy -- OpenCode holds the message itself, so one that crosses a starting turn is neither
lost nor joined to it.

## The same id twice

While the first is waiting: 200 with the same item, and the inbox still holds one. After it ran:
200 again, and nothing runs. With another text under the same id: 200 with the **first** text, and
the new text never reaches the model.

Verdict: same id -- one id is one message, so an id must never be used for a second one.

Not measured: a real provider's turn, since the stand-in showed every case. A pane whose owner
turned terminal titles off (it would never match, so its messages stay pasted). The title's cut
between 38 and 40 characters. A tmux client without a UTF-8 locale reads `_` for the `…` of a cut
title and for any letter outside ASCII, so those sessions stay pasted. What a compaction or an undo in progress does to a posted message.
