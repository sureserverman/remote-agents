# Acceptance: Ollama Cloud limits in OpenCode's row (BL-168)

Date: 2026-12-18 (run at 2026-12-19T00:06Z)
Owner authorization: master OD-15, "Build, use OpenCode's key (Recommended)": the key is read
from OpenCode's login store at each reading, never copied, and sent only to ollama.com, at most
once a minute.

## What was measured

One `GET https://ollama.com/api/balance` with the `ollama-cloud` key from
`~/.local/share/opencode/auth.json`, sent by `tests/live/test_ollama_cloud_balance.py` with
stdlib `urllib`, no redirect, a 5 s timeout and a 64 KiB cap.

Command:
`REMOTE_AGENTS_LIVE_ACCEPTANCE=1 RA_OLLAMA_READ_BALANCE=1 uv run --locked pytest -q -s tests/live/test_ollama_cloud_balance.py`

Shape: legacy

## Sanitized receipt

Status 200. The answer held `included.session` and `included.weekly`, each with
`remaining_percent` and `resets_at`, as Ollama documents for plans with session and weekly
limits. Drawn as used = 100 - `remaining_percent`:

| Window | Used | Resets |
|---|---|---|
| `5h` (session) | 54.51% | 2026-12-19T01:00:00Z |
| `week` (weekly) | 59.12% | 2026-12-21T00:00:00Z |

The receipt holds no key, no `Authorization` text, no account id and no dollar figure. The
owner's `auth.json` had the same size and modification time after the run.

## Findings

- The API still returns quota percentages for this account. The third-party claim that it
  stopped doing so on 2026-10-07 does not hold here.
- `remaining_percent` is a decimal (two places), not an integer; the reader accepts both.
- The monthly-allowance shape was not seen on this account. Its fixture,
  `tests/provider_contract/fixtures/opencode/ollama_balance_monthly.json`, is Ollama's own
  documented example, as is `ollama_balance_legacy.json`.

## The reading through the real reader (Task 2.6)

Run at 2026-12-19T00:32Z, after the reader landed (`b7b7d9ca`) and `ollama-cloud` became
OpenCode's third value (`8ca04d25`). The same live test now asks
`OllamaCloudBalanceReader` itself, as the service does, with the owner's real home:

`RA_OLLAMA_RECEIPT=<scratch path> REMOTE_AGENTS_LIVE_ACCEPTANCE=1 RA_OLLAMA_READ_BALANCE=1 uv run --locked pytest -q tests/live/test_ollama_cloud_balance.py`

One request, `1 passed`. The sanitized receipt the test wrote:

| Window | Used | Resets | Starts |
|---|---|---|---|
| `5h` | 59.6% | 2026-12-19T01:00:00Z | none |
| `week` | 60.02% | 2026-12-21T00:00:00Z | none |

Source `Ollama API`, `live: false`, shape legacy. The receipt has no key, `Authorization`
text, account id or dollar figure (a case-insensitive search for `key`, `bearer`, `token` and
`authorization` finds nothing). `auth.json` had the same size and modification time after
the run.
