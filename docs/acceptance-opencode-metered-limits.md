# OpenCode metered limits acceptance, OD-10 and Task 5.1

Date: 2026-12-16
Build: opencode v2.5.1 (npm build), Linux x86-64.

## What was implemented and checked

- Opt-in preference `limits.opencode_limits_source` (`off` default, `usage-api` opt-in),
  with the shared Settings row/confirmation on both surfaces and `doctor` wording.
- `OpenCodeLimitsSource` routes account reads only when the exact `usage-api` literal is on;
  with it off, no service file is opened and no request is made. Session context still comes
  from local `opencode.db` token accounting, never from the account route.
- `OpenCodeAccountLimitsReader` reads the running shared service's state record, verifies its
  loopback URL and recorded service identity (`/api/info` pid/version), then makes one bounded,
  unredirected GET to the documented read-only route `GET /api/experimental/usage/limits`.
  It never starts the shared service, changes settings, reads or copies the Console workspace
  login, or sends the provider login itself. A missing/unknown/partial payload, auth denial,
  timeout or fault is `UNREADABLE`; `data: null` is `NO_READING` with `SIGN_IN`; expired
  windows are dropped, never shown as current.
- The sanitized fixture `tests/provider_contract/fixtures/opencode/usage_limits.json` follows
  the documented 2.5.1 OpenAPI schema (`UsageLimits.Info`, `UsageLimits.Go`,
  `UsageLimits.Meter`, `UsageLimits.Budget`) with synthetic values and no identifiers or
  credentials. This is a documented-shape fixture, not a claimed live metered capture.

## OD-10 live probe result

Command run once with the opt-in flags:

```
REMOTE_AGENTS_LIVE_ACCEPTANCE=1 RA_OC_READ_METERED_LIMITS=1 .venv/bin/pytest -q tests/live/test_opencode_metered_read.py
```

Result: **BLOCKED / unqualified** — the existing running shared service had no readable
state registration record for this reader (`~/.local/state/opencode/service.json` absent), and
the legacy config password was refused (`401`) by the running service. The probe stopped
without starting the service, altering settings, copying credentials, extracting tokens or
spending quota. Normal suite: `1 skipped` (opt-in only).

**Held:** the metered payload shape and a live sanitized receipt remain unqualified until an
authorized OD-10 probe can reach the existing logged-in provider. The preference remains
default-off; the local reader keeps its existing windowless answer when no switch is wired.

## Review repair at 765e50a9

The review found that the opt-in route still exposed schema-matching data as live and had no
unqualified indicator. Repaired:

- `METERED_SHAPE_QUALIFIED = False` is the single qualification gate. The product `limits()`
  route reports `LimitsAbsence.UNQUALIFIED` (word: `unqualified`) and makes no account request
  while false; the shared surfaces render that word, and no unqualified windows reach display,
  stop or lift decisions.
- The separate `OpenCodeAccountLimitsReader.probe()` performs the OD-10 read and returns parsed
  windows marked `qualified=False` and `live=False`; the live probe calls it directly, asserts
  both, and writes `qualified: false` in its sanitized receipt. `OpenCodeLimitsSource` also
  withholds any unqualified windows from a reader as `UNQUALIFIED`.
- The Settings on-label and confirmation now say the shape is unqualified, no measured sample
  exists, and limits stay withheld until a separate authorized change qualifies them.
- The synthetic fixture and simulated lift remain regression evidence only, not a qualified
  metered sample.
