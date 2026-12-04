# Plan demo — 2026-12-01-limits-and-telegram-controls-plan

Environment: private tmux/SQLite/Telegram fixture journey, Textual test surface, and
separate disposable Codex 0.173.0 native homes. No private Telegram delivery,
physical handset, installed service, or fresh authenticated account reading was used.

# Stage 1

## Outcome 1
> The operator can distinguish two grants of the same type expiring on different dates, a verified zero, and a reading with missing details.
Verdict: PASS in automated rendering; account-specific coverage remains qualified.
Evidence: Stage 1 premises record a Codex account reading with an available credit and
detail row, plus a Claude reading with ordinary windows and an explicit empty inventory.
The implementation's fixture coverage supplies repeated grant types, zero/detail absence
cases, and the Stage 4 journey printed the matching fixture inventory in Textual and
Telegram.


## Outcome 2
> A provider failure leaves ordinary usage windows readable and identifies the inventory’s age or unavailability.
Verdict: PASS in automated rendering; live provider failure is not re-observed here.
Evidence: `tests/unit/adapters/agents/claude/test_usage_api.py::test_rejected_detail_query_preserves_the_ordinary_api_windows` verifies that a rejected
detail request returns the five-hour and week windows with no inventory. The 2026-12-02
account observation recorded a 429, then a separate successful retry with ordinary windows
and an empty grant list.


# Stage 2

## Outcome 3
> Sessions, Limits, Launch, Resume when supported, and Settings open the named screen. A session or notification action remains attached to the correct card.
Verdict: PASS for the fixture transport.
Evidence: `tests/unit/adapters/telegram/test_prompt_relay_flow.py::test_navigation_suspends_the_original_message_until_an_explicit_return` drives Sessions,
Limits, Launch, Resume and Settings while a card-bound prompt is open. The Stage 4 journey
serialized the same persistent five-button payload and used its Sessions and Limits routes.


## Outcome 4
> Pressing Limits during a guided prompt leaves the pending input recoverable and never queues or relays the navigation label.
Verdict: PASS for bot-side state; phone composer retention is not shown here.
Evidence: The joint journey opened Limits while Rename input was pending, then used
Return to input and delivered Work in progress to the selected session. Its assertions
show the navigation label did not become relayed content.


# Stage 3

## Outcome 5
> The selected session describes the pending hook count when available, the effect of trust, and both choices. Declining continues without the reviewed hooks.
Verdict: PASS with the version-specific affirmative qualification below.
Evidence: The fixture journey rendered four pending hooks and both Telegram choices.
Decline continued the pane and kept the hook untrusted. Native observations on Codex
0.173.0 show direct Trust and Decline behavior in separate disposable homes. Remote
affirmative returned the explicit native-pane refusal because the frozen reviewed set
cannot be verified.


## Outcome 6
> A changed prompt or an old session card tells the owner to inspect again and sends no confirmation into the new screen.
Verdict: PASS for guarded stale callbacks.
Evidence: `tests/integration/sqlite/test_trust_through_the_real_service.py::test_hook_choices_claim_once_after_lifecycle_and_owner_checks` verifies that a changed
hook-review identity returns CHANGED without terminal input. `tests/e2e/test_telegram_fake_backend.py::test_a_stale_trust_press_says_so_instead_of_going_silent`
verifies the Telegram owner receives a refusal for an old card. Native evidence separately
shows the changing-hook hold and the affirmative native-pane refusal.


# Stage 4

## Outcome 7
> Confirmation shows the source, folder/worktree, provider and effective permissions. The replacement opens as an empty conversation. The original receives its graceful close only after verification.
Verdict: PASS for the fixture journey.
Evidence: The confirmation named the selected source, project folder, provider, and
effective permissions. The journey launched one empty successor, held the original during
the hook review, then ended only the source after the successor became ready and idle.
The recorded final SQLite states are source ended, neighbor running, successor running.


## Outcome 8
> An active turn, draft, changed folder, pending hook decision or unavailable replacement gives the owner a recoverable result that identifies both sessions when created.
Verdict: PASS for covered recovery paths; handset behavior remains unobserved.
Evidence: The joint journey retained the original while the successor was hook-blocked,
then offered Finish replacement. Task 4.1's fake-transport suite covers duplicate taps,
restart, delivery failure, concurrent F6, already-closed predecessor, changed folder,
draft/pending input, and unavailable panes while preserving durable pair identity.

## Qualifications

The Stage 4 gate command was rerun on 2026-12-04 and passed 117 tests in 27.85s. Its
evidence is fixture-only. The physical handset remains outstanding for portrait placement,
button colors, Telegram's unsent composer draft, and opening the intended card after Fresh.
The plan also retains its account-specific limits qualification. On Codex 0.173.0,
remote decline is qualified. Affirmative trust remains a native-pane operation when the
reviewed hook set cannot be verified.
