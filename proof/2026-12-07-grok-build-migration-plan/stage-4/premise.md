# Stage 4 premises — 2026-12-07-grok-build-migration-plan

Goal: Preserve workspace ownership and honestly represent each account capability across the switch.
Risk: HIGH — a wrong resume target or credential audience crosses an ownership boundary.

Outcomes:
- Works: with the owner's quota switch on, the `cursor-agent` limits row on both surfaces shows the account's month and reset, stamped with where it came from, whichever generation the panes run. With the switch off, no login is read and no request is sent. Anything the Grok generation cannot keep is labelled on both surfaces and listed for the cutover decision.
- Works: after a restart, the owner resumes a known Grok conversation in its recorded folder. Fresh starts a new one in the session's folder, after its confirmation.
- When a login has expired, the network fails, a reading is stale, an ID is invalid, a worktree is gone or a session is unmanaged, the owner sees it as unreadable or unavailable. No credential goes to a new audience, and manual recovery stays available.

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: The owner has the Cursor usage API switched on, so "existing enabled behavior" includes a live `cursor-agent` month row with its two pools.
Checked: `grep -n limits_source ~/.config/remote-agents/config.toml`
Result: `claude_limits_source = "usage-api"`, `cursor_limits_source = "usage-api"`.
Verdict: holds

## Premise 2
Assumption: The account Grok signs in to is the account the enabled Cursor reader reports, so the intended credential/endpoint pair (`~/.config/cursor/auth.json` → `api2.cursor.sh`) stays the right one across the switch, and no credential has to go to a new audience.
Checked: Grok 2.0.13 (checksum-verified candidate) `grok usage --json` in a bwrap home with the owner's `~/.grok/auth.json` bound read-only and a private leader socket (Grok's own CLI, own login, own server); then one `CursorUsageApiReader().limits()` call, the read the service already makes every minute.
Result: Grok: `status ok`, `plan Pro`, `period monthly`, `usedPercent` 9.9, `resetsAt 2027-01-01T23:28:25Z`, `payAsYouGo.mode disabled`, `partialFailure null`; no pool split. Cursor API: `month` 9.9 %, resets 2027-01-01 23:28:25 UTC, starts 2026-12-01, parts `cursor`/`other`. Same figure, same reset to the second. Grok's login inode/size/mtime unchanged; no Grok process left behind.
Verdict: holds — same account. The pool split is visible only through the Cursor API.

## Premise 3
Assumption: The lifetime of the login the enabled reader sends can be read on the host, so the reading's fate after the switch can be dated and labelled before the owner decides cutover. (The stage does not assume the login is renewed; the Execution authorization's "existing enabled features preserved" is Stage 5's cutover condition.)
Checked: JWT claims of `~/.config/cursor/auth.json` (exp/iss/aud only, values not recorded); `~/.grok/auth.json` key names only; `grep -a` of the Grok 2.0.13 binary for `cursor/auth.json` and `GetCurrentPeriodUsage`.
Result: The Cursor login (written 2026-11-14, `iss authentication.cursor.sh`) expires 2027-01-13 (36.2 days from now). Grok keeps its own `cursor::session` login in `~/.grok/auth.json`. The Grok binary names neither the legacy login path nor the usage RPC. Finding for the cutover decision: after the switch nothing renews the legacy login, so the enabled reading lapses at its expiry, and DEC-110's hint "sign in to cursor-agent" would then sign in Grok, not the reader's login.
Verdict: holds — the lapse is measurable and dated; it is a Stage 5 cutover risk, recorded by Task 4.1.

## Premise 4
Assumption: Exact resume does not depend on Grok listing its sessions: the managed session's Grok id comes from Stage 3's `SessionStart` binding. (The stage does not assume a structured list; the Research Summary already found `--json` rejected.)
Checked: `grok sessions list --help` (2.0.13).
Result: options `--limit` (default 20) and `--all`; no `--json`. Task 4.2's "offer a picker only on a bounded structured source" therefore keeps the picker disabled.
Verdict: holds

## Premise 5
Assumption: Grok's on-screen limit stop is known, so a Grok pane's stop is read correctly.
Checked: `tests/fixtures/grok_migration/terminal.json` exhaustion rows; Stage 1 handoff.
Result: `origin: unobserved`, action `withhold draft resubmission` for both generations. Cursor's limit screen keeps the draft, so its lift is retired and never nudged (DEC-110): no key reaches a pane either way.
Verdict: not checkable here — exhausting the owner's quota to capture it is forbidden by the task ("never manufacture exhaustion").

## Premise 6
Assumption: `grok --resume <id>` reopens that exact conversation and keeps its id; `--session-id <uuid>` creates one.
Checked: Stage 1 signed-in drill (handoff note: "`--resume <id>` keeps the id"); `grok --help` (2.0.13) lists `-r, --resume [<SESSION_ID_OR_TITLE>]`, `-s, --session-id`, and `--fork-session` "when resuming, create a new session ID".
Result: as assumed. Resume also accepts a title, so an argument must be an exact id, never free text.
Verdict: holds per Stage 1's measurement; re-observed in Task 4.2.
