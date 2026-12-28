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

*Superseded by "The metered reading of 2026-12" below, which reached the service.*

Result: **BLOCKED / unqualified** — the existing running shared service had no readable
state registration record for this reader (`~/.local/state/opencode/service.json` absent), and
the legacy config password was refused (`401`) by the running service. The probe stopped
without starting the service, altering settings, copying credentials, extracting tokens or
spending quota. Normal suite: `1 skipped` (opt-in only).

**Held:** the metered payload shape and a live sanitized receipt remain unqualified until an
authorized OD-10 probe can reach the existing logged-in provider. The preference remains
default-off; the local reader keeps its existing windowless answer when no switch is wired.

## The metered reading of 2026-12 (backlog sweep, master OD-16)

Run once on the owner's running OpenCode service (`opencode service status`:
`http://127.0.0.1:49374`), over loopback, at 2026-12-19T01:12:56Z:

```
REMOTE_AGENTS_LIVE_ACCEPTANCE=1 RA_OC_READ_METERED_LIMITS=1 RA_OC_METERED_RECEIPT="$PWD/proof/opencode-metered-receipt.json" uv run --locked pytest -q -rs tests/live/test_opencode_metered_read.py
```

Result (2026-12-19): no account reading

The probe reported `SKIPPED … BLOCKED: existing provider is not signed in to a Console
workspace`, and wrote no receipt (it writes one only for a measured sample). That note has one
source in the reader (`OpenCodeAccountLimitsReader._limits_from`): the service record was read,
the recorded listener confirmed, `/api/info` answered with the recorded pid and version, and
the documented limits route answered `200` with `data: null`. So the route itself answered,
and it holds no OpenCode Console or Go account for this service: `opencode auth list`, run
the same night for the stage's premise check (provider names only), named Ollama Cloud,
OpenAI and OpenRouter only. Nothing was started, changed, copied or spent.

The metered shape stays unqualified (`METERED_SHAPE_QUALIFIED = False`): a sample needs an
OpenCode Console or Go login on the service, which is the owner's choice (BL-165).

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

## The metered reading of 2026-12-26 (backlog sweep, master OD-13)

Run once against the owner's running OpenCode service (`opencode v2.6.7`) over loopback, using
the owner's home state record (the service record is `~/.local/state/opencode/service.json`; no
scratch `HOME` was used), with the three switches:

```
REMOTE_AGENTS_LIVE_ACCEPTANCE=1 RA_OC_READ_METERED_LIMITS=1 RA_OC_METERED_RECEIPT=/tmp/opencode/opencode-metered-receipt-2026-12-26.json uv run --locked pytest -q -rs tests/live/test_opencode_metered_read.py
```

Result (2026-12-26): OpenCode Go meters — rolling 12% (resets 20:58 UTC), weekly 57% (resets
2026-12-28 00:00 UTC), monthly 28% (resets 2027-01-23 19:26 UTC); source `OpenCode API`,
`qualified: false`, `live: false`. The three windows are the Go meters (`rolling`, `weekly`,
`monthly`); no Console budget entry was in this sample. The receipt's `account_scope` string is a
fixed label written by the probe, not read from the payload.

The probe passed once (1 passed in 0.46 s): it read the running service's recorded listener,
`/api/info` answered with the recorded pid and version, and the limits route returned the three
windows. No service was started, no setting changed, no credential copied and the provider login
stayed inside OpenCode. The product route still withholds the shape
(`METERED_SHAPE_QUALIFIED = False`) until a separate authorized change qualifies it.
