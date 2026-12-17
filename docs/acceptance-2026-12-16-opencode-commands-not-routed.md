# OpenCode commands: measured, and still not routed (refusal exception)

Date: 2026-12-16
Task: 2026-12-15 repair plan, Task 3.5. Supersedes the first version of this note, which
claimed coverage for UI states that do not exist and recorded no measurement.

## What was measured, and how

OpenCode v2.5.1, Linux x86-64, disposable home, disposable project, loopback
OpenAI-compatible model, no owner credential, no external provider, no shell task. Two
projects: one clean, one with a local command template. Direct API diagnostics (not product
actions).

| Observation | Result |
|---|---|
| `GET /api/command` in a clean project | 200, four commands: `init`, `review`, `goal`, `automation` — each `{name, description}` only. No origin, no immutable provider identifier. |
| A command name that does not exist | 404 `CommandNotFoundError`, no turn started. |
| A non-string `text` | 400 `InvalidRequestError` ("Expected string"), no turn started. |
| `POST /api/session/{id}/command` `{name:"review", text:"<synthetic>"}` | 204. **One** model turn followed, containing the synthetic argument at the point the built-in review template expects it. |
| An unsent draft in the composer | Still visible after the command ran. A 204 therefore proves neither completion nor a clear composer. |
| Second project with a local template reusing the built-in description | The same request selected the **project's** template, verified by a synthetic marker in the user content. A name-only dispatch resolves to whatever that name means in the project. |

## Why no surface routes a command

- **Name-only dispatch is unsafe**: a project template shadows a built-in of the same name, and
  the list carries no immutable identifier to tell them apart. An app-minted opaque handle
  around a mutable name would still select whatever the name resolves to at submission.
- A provider-backed identity and an invocation that excludes project overrides are **not
  available** on this build; the OpenAPI document exposes no such selector.
- A 204 is an acknowledgement, not completion: it does not say the command finished, what it
  did, or that the composer is clear.

The plan permits refusal when qualification fails, with measured evidence and explicit
coverage. That is the outcome: **no surface offers a command** — no row, picker, callback or
text-to-command path — and the one provider prompt route this project added (queue
replacement) refuses a line whose cleaned form starts with `/`, because it delivers text as a
prompt inside the turn, past the composer's measured menu guard.

## Automated negative checks on both surfaces

| Claim | Where it is pinned |
|---|---|
| Neither surface renders a command action | `tests/contract/test_session_actions_parity.py`, `tests/frontend_contract/` surface sweeps |
| A `/` line is refused on the provider prompt route and nothing is removed or enqueued | `tests/unit/application/test_session_queue.py::test_a_slash_line_is_refused_on_the_provider_route_that_bypasses_the_paste_guard` |
| Typed text through the relay still meets the composer's menu guard | `ports/prompt_rules.pre_paste_refusal` + `tests/unit/ports/` rules |

## Coverage statement

| Required observation | Status |
|---|---|
| A qualified command runs once with exact arguments | **NOT COVERED** — no route is qualified |
| Unknown names / invalid payloads reach neither paste nor a provider command | Covered negatively (no path exists); measured 404/400 recorded above |
| Stale confirmations reach neither paste nor a provider command | Covered negatively — no confirmation exists |
| Raw slash text reaches no provider command | Covered positively on the replacement route |

The positive half stays open, not passed. Closing it needs a provider-backed selector that
excludes project overrides, or a decision to accept name-only dispatch with the collision
above documented as a product risk; neither exists today.
