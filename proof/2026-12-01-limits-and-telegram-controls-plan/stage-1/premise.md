# Stage 1 premises — 2026-12-01-limits-and-telegram-controls-plan

Goal: The operator can read held reset quantities and expiry dates by provider and type on the terminal and phone.
Risk: MEDIUM — availability and detail completeness vary by account, provider and source.

Outcomes:
- The operator can distinguish two grants of the same type expiring on different dates, a verified zero, and a reading with missing details.
- A provider failure leaves ordinary usage windows readable and identifies the inventory’s age or unavailability.

## Premise 1

Assumption: The installed Codex CLI can return held credits independently of the usual window data.
Checked: Exported the stable schema with `codex app-server generate-json-schema` and requested `account/rateLimits/read` with `excludeResetCreditDetails: false` through the application's JSON-RPC client on 2026-12-01.
Result: Codex 0.172.0 returned its window bucket, an available count of 1 and one detail row. The schema permits a capped or absent list, and a null expiry means the credit does not expire.
Verdict: holds.

## Premise 2

Assumption: Claude's configured reader can request a grant inventory while preserving the ordinary windows.
Checked: Confirmed the configured source is `usage-api`. The installed Claude Code version had advanced to 2.1.334. Its grant-status parser still reads `cedar_ember.grants` and the detailed GET still uses `cedar_ember=1&skip_spend=1`. Asked through the existing OAuth request builder, timeout and redirect-refusing opener.
Result: The first request received HTTP 429. A repeat on 2026-12-02 returned both five_hour and seven_day window objects and an explicit empty grants list. Positive Claude inventory is a fixture obligation.
Verdict: holds for this account and observation.
