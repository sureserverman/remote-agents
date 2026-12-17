# OpenCode's queue: the measured wire, and what a replacement may do

Date: 2026-12-16
Tasks: repair plan 3.4, and the review findings at 3568dc0a (criticals 1 and 2).

## The measured routes

OpenCode v2.5.1, disposable home and project, loopback model. The inbox shape is pinned by the
build's own OpenAPI document and was confirmed against a live server:

- `GET /api/session/{id}/inbox` → `{data: [{id, sessionID, time:{created}, type, payload:{text}, delivery}]}`,
  `delivery` ∈ `{queue, steer}`.
- `POST /api/session/{id}/prompt` `{id, text, delivery}` → 200 `{data: <created item>}`.
  **`id` must match `^msg_`**: a bare uuid returns 400
  `Expected a string starting with "msg_"`, which is how the first revision lost a queued
  message (it removed the old item and then could not add the new one).
- `DELETE /api/session/{id}/inbox/{inboxID}` → 204. **A delete for an item that is already gone
  also returns 204**, so a 204 proves nothing about which actor removed it.

## What the adapter does now

- The caller supplies an idempotency **token**; `OpenCodeApi._message_id` composes `msg_<token>`.
- `GET /inbox` answers `None` on any non-200 or unreadable body, so a confirmation read can
  never mistake an error for an absence.
- A row is bound only when `sessionID` is the requested conversation, `delivery` is one of the
  two measured words, and it carries an id and text. Anything else is dropped rather than bound.

## What a cancellation may claim

A cancel re-reads the inbox and deletes only when the id, the delivery and the whole text
still match what the surface showed. When the item is already absent before the delete it is
`gone`. OpenCode's DELETE answers 204 even for an unavailable item, so the provider gives no
affirmative cancellation evidence; the adapter declares `affirmative_cancellation = False`,
and a delete that answers success is reported as `uncertain`, never `cancelled`. The surface
says the message's fate could not be confirmed — it may still be waiting or already delivered
— and never claims it was unsent.

## What a replacement may do

The provider has no atomic replace and no affirmative cancellation evidence, so the review at
`765e50a9` tightened the rule further:

1. The replacement text passes the relay's own text rules, plus a `/` refusal (see the commands
   note) — refused before anything is removed.
2. A `steer` item is never replaced: it is delivered into the running turn.
3. **On a provider with no affirmative cancellation evidence, replacement is withheld whole.**
   After re-reading and matching the item, the service returns `uncertain` before any delete or
   enqueue, keeps the replacement text, and both surfaces show the text for manual recovery.
   The live race test (`tests/live/test_opencode_queue_race.py`) delivers the old queued item
   immediately after the match and proves the model receives only the original prompt, never
   the synthetic replacement.
4. For a provider that can give affirmative evidence, a running turn still withholds the
   replacement (`not-attempted`), and an idle removal confirms by re-reading then enqueues once
   with the `msg_`-prefixed token. A confirmed removal followed by a refused enqueue reports
   `removed-not-replaced` and keeps the owner's text.

## Evidence

- Live diagnostic at this revision: the seeded item, the 400 on a bare uuid, the `msg_` shape
  accepted, the real `SessionService` withholding a replacement while the turn ran, and two
  DELETEs for one item both answering 204.
- Automated: `tests/unit/application/test_session_queue.py` (the decision table, including a
  delivery between observation and deletion, uncertain cancel/replacement, an unconfirmed
  removal, a refused enqueue and a repeated replacement), both Telegram and TUI surface suites
  proving the replacement text stays and no `cancelled`/`replaced` claim is made,
  `tests/unit/adapters/agents/opencode/test_control.py` (wire shape, error reads,
  session/delivery checks), `tests/frontend_contract/test_queue_surfaces.py`, and the live
  race replay in `tests/live/test_opencode_queue_race.py`.
