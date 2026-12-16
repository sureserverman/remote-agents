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
still match what the surface showed. The outcome is `cancelled` when the provider accepted the
delete, and `gone` when the item is not there — because the agent may have delivered it at the
end of its turn. `gone` is the honest word for both "already cancelled" and "already
delivered"; the surface never claims the first when it might be the second.

## What a replacement may do

The provider has no atomic replace and no affirmative cancellation evidence. The implemented
rule is therefore conservative and stated in the code:

1. The replacement text passes the relay's own text rules, plus a `/` refusal (see the commands
   note) — refused before anything is removed.
2. A `steer` item is never replaced: it is delivered into the running turn.
3. **No removal while a turn is running.** Delivery only happens at a turn boundary, so "no
   turn running" is the one condition under which a removal can only have been a cancel. While
   a turn runs, the replacement is withheld with that reason and nothing is changed; both
   surfaces therefore draw the Replace row only when the session is idle.
4. With the session idle: remove, confirm the absence by re-reading, then enqueue once with the
   `msg_`-prefixed token. A confirmed removal followed by a refused enqueue reports
   `removed-not-replaced`, and the surfaces keep the owner's text.

## Evidence

- Live diagnostic at this revision: the seeded item, the 400 on a bare uuid, the `msg_` shape
  accepted, the real `SessionService` withholding a replacement while the turn ran, and two
  DELETEs for one item both answering 204.
- Automated: `tests/unit/application/test_session_queue.py` (the decision table, including a
  delivery between observation and deletion, an unconfirmed removal, a refused enqueue and a
  repeated replacement), `tests/unit/adapters/agents/opencode/test_control.py` (wire shape,
  error reads, session/delivery checks), both surface suites and
  `tests/frontend_contract/test_queue_surfaces.py`.
