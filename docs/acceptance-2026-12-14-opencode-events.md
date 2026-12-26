# OpenCode 2's turn, ask and form events

Date: 2026-12-14
Build measured: opencode v2.5.1 (npm build), Linux x86-64, tmux 3.4.

## What was measured, and how

A disposable home and a disposable project, with a local OpenAI-compatible model server standing
in for a provider. No owner credential was read, copied or used, and no metered provider was
called. Panes ran with `--standalone` in a private tmux socket; the server's own event stream
(`GET /api/event`, HTTP Basic, user `opencode`) and the reply routes were driven directly. The
generated plugin was installed into the disposable home with
`install_agent_hooks(settings, provider="opencode", ...)` and its spool drained after each turn.

This supersedes the v1 measurements in `acceptance-2026-09-06-opencode-activity.md` for OpenCode 2
only. v1 subscriptions and payloads are unchanged.

## The events

One completed turn, in order:

`session.inbox.enqueued`, `session.execution.started`, `session.inbox.delivered`,
`session.step.started`, `session.step.first-token`, `session.text.started`, `session.text.delta`,
`session.text.ended`, `session.step.streamed`, `session.step.ended`, `session.usage.updated` ×2,
`session.renamed`, `session.execution.succeeded`.

Each admitted event's payload, and what the plugin sends:

| Wire event | Payload fields observed | Record the plugin delivers |
| --- | --- | --- |
| `session.execution.started` | `data.sessionID` | `session.execution.started`, `session_id` |
| `session.execution.succeeded` | `data.sessionID` | `session.execution.succeeded`, `session_id` |
| `session.execution.interrupted` | `data.sessionID`, `data.reason: "user"` | `session.execution.interrupted`, `session_id` |
| `session.execution.failed` | `data.sessionID`, `data.error` (on retries) | `session.execution.failed`, `session_id` |
| `permission.asked` | `data.{id, sessionID, action, resources, save, source}` | `permission.asked`, `session_id`, `permission` (`action`), `detail` (`resources[0]`) |
| `form.created` | `data.form.{id, sessionID, title, metadata, fields}` | `form.created`, `session_id`, `detail` (first field's description, else title) |
| `session.model.selected` (2.6.7, added 2026-12-26) | `data.sessionID`, `data.model.{id, providerID, variant}`, `data.previous` (the same three) | `session.model.selected`, `session_id`, `detail` (both models' names) |

The last row was measured on 2026-12-26 on 2.6.7: a private server in a throwaway home without a
network, and four presses of its own route `POST /api/session/<id>/model`. The first carried no
`previous`, because the session had named no model yet, and gives a line with the new name alone. It
also fires when only `variant` changed, and then nothing is sent. OpenCode loads a folder's plugins
with its first turn there, so a model chosen before that is not reported.

**Ownership across an adopted engine** (review repair): the server process outlives the pane
that started it, so its inherited session variable names the wrong owner after a resume. Every
v2 record carries the conversation root as `session_id`; the service's payload roster binds
that root to the newest verified live session, and the server adapter records the adopted
engine's owner binding and transfers the live turn marker and conversation mark to the
successor. The live real-restart-pass test checks markers, notices, interrupt through the
successor identity, completion and a second restart.

Two shapes matter for the plugin's session filter: every event above carries `data.sessionID`
except `form.created`, whose session id is `data.form.sessionID`.

`session.idle` was **not** observed on the v2 stream. v1's `session.idle` remains admitted and is
unchanged.

## What is licensed, and what is not

- **Licensed:** the fields above, bounded by the spool's own detail line.
- **Refused:** a permission ask's `patterns`, `metadata`, `save` and `source`; a form's `options`,
  `metadata` and `id`; the request id. Answering an ask is not this pipe's job -- OpenCode's reply
  route carries the decision, and nothing here reads it.
- **Not proposed:** the agent's last words on a completion. `session.execution.succeeded` carries
  the session id and nothing else. Getting the text means reading the session's messages, which is
  a DEC-013 retention decision rather than a parser widening.

## Behaviour seen once and needed by a later stage

- A turn ending emits exactly one of `succeeded`, `interrupted`, `failed`. Only `succeeded` is a
  completion; the other two end the marker and announce nothing.
- `permission.asked` carries the command in `resources[0]` (`echo proof`), and `save` is a glob
  over it (`echo *`).
- `form.created` carries typed fields; `GET /api/session/{id}/form` returns the same fields with
  their `key`s, and `POST .../reply` with `{"answer":{"q0":…}}` settles it.
- A provider that returns HTTP 500 produces `session.retry.scheduled` with growing attempts and
  delays and **no terminal event within 90 s**. A failed-turn notice therefore stays unclaimed
  until a terminal failure is observed.
- The v2 reply route takes `{"decision": "once" | "always" | "reject"}`; the plugin API's `reply`
  key is refused by the HTTP route with `Missing key ["decision"]`.

## What this changes in the tree

- The licence admits the turn's edges and both non-finishing endings, and admits `detail` on a
  permission ask and a form ask. DEC-076's refusal of the command is amended by the owner's
  decision of 2026-12-13.
- `HookLicence.conversation_event` became `conversation_events`, because OpenCode names the same
  conversation on v1's `session.idle` and v2's `session.execution.succeeded`.
- The conversation rule now admits a marker's own ending: a marker is recorded only when no turn
  held the session, or when the turn that just ended was this conversation's. An ownerless marker
  is not adoptable by a nested run.

## Not measured here

- The metered usage-limits payload (quota reads are opt-in, DEC-110).
- A terminal `session.execution.failed`, and any screen a failed turn leaves.
- Whether a v2 pane raises a folder-trust or plugin-trust dialog; none was observed.

## The owned server, measured the same day

`opencode serve --hostname 127.0.0.1 --port <n>` accepts a caller-chosen `OPENCODE_PASSWORD`
and answers `/api/info` to it; a client launched as `opencode --server <url> --session <id>`
with that password in its environment attaches to it rather than starting one of its own. The
server outlived its pane when the pane was killed, so its lifetime has to be this service's.

Two facts that shaped the wiring:

- **The plugin runs in the server.** It reads `REMOTE_AGENTS_SESSION_ID` and
  `REMOTE_AGENTS_OPENCODE_SESSION` from the process that loads it, so those must be in the
  server's environment, not only in the pane's. A pane launched onto a server without them
  spools nothing, which is what the first attempt at this drill showed.
- **The client authenticates too**, so the same credential is in the pane's environment.

A drill through the generated pieces: `OpenCodeServer.ensure` picked a port and minted a
password; `build_launch_profile(..., server=address)` produced `--server <url> --session <id>`
with `OPENCODE_PASSWORD` in the environment; the pane came up on that server, one prompt
produced `session.execution.succeeded` in the spool, and `stop` left no process and a closed
port.


## Follow-up on 2026-12-17

The local model in `tests/live/test_opencode_parity.py` returned HTTP 400 to OpenCode
2.5.1. The terminal failure ended the active marker without a completion or a failure
alert. A separate transient HTTP 500 followed by a successful response produced one
completion. The installed plugin also suppressed repeated endings for a single turn.
These observations supersede the earlier uncertainty about the failure event. A
dedicated failure alert remains unclaimed. Neither case establishes a quota stop.
