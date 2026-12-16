# OpenCode commands: not routed from this project (refusal exception)

Date: 2026-12-16
Task: 2026-12-15 repair plan, Task 3.5 "Qualify explicit slash commands without widening
ordinary relay".
Build referenced: opencode v2.5.1 (npm build), Linux x86-64.

## The rule this records

The predecessor plan allowed one exception: if the provider's command route could not be
qualified, the repair may **refuse** slash commands instead of routing them, provided the
refusal is recorded with measured evidence and an explicit statement of what coverage is
missing. This is that record.

## What is measured

- The published OpenAPI document for the 2.5.1 server lists `POST /api/session/{sessionID}/command`
  ("Run command") and `GET /api/command` ("List commands"). The client already carries the
  first as `OpenCodeApi.command(conversation, name, text)`.
- The **paste** channel is already guarded and measured: `ports/prompt_rules.pre_paste_refusal`
  refuses a `/` line when the agent declares no command menu (`PromptReason.MENU`), because a
  fuzzy menu can run a different command than the one typed (DEC-099). That guard applies to
  typing into a composer, not to a prompt delivered through the API.

## What is not measured

- The shape of `GET /api/command` (names, arguments, opaque identifiers, availability).
- What `POST /api/session/{id}/command` does with an unknown name, a malformed payload, a
  command that conflicts with an unsent draft, or a stale menu selection.
- The acknowledgement or result of a successfully run command, and whether it is distinguishable
  from an ordinary message.
- Anything at all: no live server was exercised for this task. The stage-1 evidence document
  lists the route as "server API, unverified"; this run did not change that.

## What the product does instead

- **No surface offers a command.** Neither the bot's session detail nor the console's session
  detail has a command row, a command picker, or a text-to-command path. There is no
  `session.command.*` callback and no TUI row.
- **The one provider prompt route this project added refuses slash text.**
  `application/session_queue.replacement_refusal` returns `COMMAND_REFUSAL` for any text whose
  cleaned form starts with `/`. That route is the provider's inbox
  (`POST /api/session/{id}/prompt`, `delivery: "queue"`), which delivers text *as a prompt in
  the turn* — past the composer's menu guard — so without that refusal an ordinary "replace the
  queued message" flow would be a text-to-execution channel nobody reviewed.
- Raw slash text sent as an ordinary message is unchanged: the relay types it into the
  composer, where the measured menu guard already decides whether it may be pasted.

## Coverage statement

| Required observation (Task 3.5 test) | Status |
|---|---|
| A qualified command runs once with exact arguments | **NOT COVERED** — no route is qualified |
| Unknown command names reach neither paste nor a provider command | Covered, negatively: no command path exists |
| Invalid payloads reach neither paste nor a provider command | Covered, negatively |
| Stale confirmations reach neither paste nor a provider command | Covered, negatively — there is no confirmation |
| Raw slash text reaches no provider command | **Covered positively** by `replacement_refusal`, and by the existing paste guard for typed text |

The positive half is outstanding, not passed. Closing it needs a disposable server, a local
model, a harmless command, and a measured receipt per the plan's evidence policy; until then
this task stands as the documented refusal exception rather than a qualification.
