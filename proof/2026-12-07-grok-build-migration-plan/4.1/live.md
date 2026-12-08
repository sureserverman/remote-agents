# Task 4.1 — live quota check, 2026-12-08

Host: Linux, owner's `cursor_limits_source = "usage-api"`. Candidate Grok 2.0.13
(`/tmp/ra-grok-run.Hh0tXHLw/grok`, checksum-verified in Stage 1) wrapped in bwrap with a
disposable HOME and the owner's `~/.grok/auth.json` bound read-only (DEC-145); the login's
inode, size and mtime were unchanged afterwards and no Grok process was left. No token value,
email or prompt was printed or kept.

| # | Case | Answer |
|---|------|--------|
| 1 | `GrokUsageReader` on the real legacy alias (`2026.12.04-3564be9`) | `None` (not applicable); only `--version` ran, `usage` never ran |
| 2 | `GrokUsageReader` on the sandboxed candidate | `Grok usage`, live, `month` 9.9 %, resets 2027-01-01T23:28:25Z, no parts; 4.1 s |
| 3 | `CursorUsageApiReader` on the real login | `Cursor API`, live, `month` 9.9 %, same reset, parts `cursor`/`other` |
| 4 | Router on, expired synthetic Cursor login, Grok alias | `Grok usage` reading; the opener raised if called and was not called |
| 5 | Router on, expired synthetic Cursor login, legacy alias | `Cursor API` UNREADABLE + SIGN_IN ("sign in to cursor-agent") |
| 6 | Router off | NOT_REPORTED + OFF; the locator raised if called and was not called |

Telegram's block renders case 2 as `cursor-…  month █░░░░░░░ 10% ↻ 24d` and a signed-out
Grok as `cursor-…  sign in to cursor-agent`.

Not shown here: Grok's own limit stop (unobserved; exhausting quota is forbidden), and the
reading after the real alias is switched (Stage 5).
