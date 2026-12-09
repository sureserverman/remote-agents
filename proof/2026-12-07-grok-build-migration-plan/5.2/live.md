# Task 5.2 — deploy, switch, canary, restart (2026-12-09, live host)

All times UTC. Names, counts, states and short hashes only: no prompts beyond the fixed canary
words, no transcripts, no hook bodies, no account details.

## Release

| Step | Observed |
|---|---|
| plan-scope on `0bd8b882` | 11602 passed, 198 skipped, exit 0 (`plan-scope-0bd8b882.log`) |
| release review `v0.79.1..9d90fb42` | 0 Critical; Important #1 fixed in `4a01237c`; minors fixed in `0bd8b882` or filed BL-151..153 |
| release review `9d90fb42..0bd8b882` | APPROVE; 0 Critical, 0 Important; minors 1 and 2 (doc) go in the runbook commit |
| backup before release | `~/.local/state/remote-agents-cutover-2026-12-09` (sessions 19 tables / 23323 rows, ui 10 / 183, integrity ok; restore compared equal; both releases list 1317 sessions) |
| tag | `v0.80.0` → `0bd8b882`, pushed with `main` (`d80dd69c..0bd8b882`, fast-forward) |
| upgrade | `remote-agents upgrade --version v0.80.0`: installed 0.79.1 → 0.80.0, `restarted: pid 10801 -> 136925` |
| installed revision | `uv-receipt.toml` `rev=v0.80.0`; `remote_agents.__version__` 0.80.0 |
| surface panes | four respawned by process (`pane projects/sessions/feed/limits`, %6 %7 %8 %9), all started 17:06:14 after the upgrade |
| Grok hook | `install-agent-hooks --provider grok` (GROK_HOME unset): 4 hooks in `~/.grok/hooks/remote-agents.json` |
| doctor | healthy; `grok_hook: installed`; cursor-agent 2026.12.04-3564be9 (before switch) |

## Legacy still works (before the switch)

Session `670567b0` (tv-set · cursor-agent #1), launched from the installed console:
- generation `cursor`, source `launch`; pane runs `versions/2026.12.04-3564be9`.
- `trust_required` 17:07:40 (the trust dialog was on screen, after Cursor's Grok tip line: the 0.35 s settle held).
- Trust answered in the pane at about 17:08:35; `ready` 17:11:17. Promotion took about 2 min 40 s, not the
  next 60 s pass. Harmless: noted, not diagnosed.
- Turn "OK": one `completed`, `reported`, 17:11:58.
- Operator slip, recorded: one `a` keystroke went to the Projects surface pane (%6) first, because the
  launch swapped the agent pane into the console slot and the target was the session name. The key has
  no binding there; filter empty, list unchanged. Every later key went to an exact pane id.

## Switch

- Before: `cursor-agent`, `agent` → `versions/2026.12.04-3564be9`; no `grok`; Cursor's switch record
  `attempts 1, lastResult failure` (07:00, headless, before this session touched it).
- `cursor-agent update --channel grok`: exit 0, "Switched to Grok CLI 2.0.15".
- After: `cursor-agent`, `agent`, `grok` → `~/.grok/downloads/agent-host-2.0.15-linux-x86_64`;
  sha256 prefix `20ffe0ce67642d8e`, `grok 2.0.15 (f5c6f2a85b5a, public 1.0.106) [unified]`: the
  qualified build. `cursor` shim unchanged. No opt-out file (OD-2).
- Grok hook file unchanged by the switch; doctor healthy, `grok_hook: installed`, cursor-agent reads grok 2.0.15.
- Limits row: still the Cursor usage API with the pool split (OD-1: Cursor API while its login is usable).
- Pane inventory after the switch: six claude panes, legacy `%10` (in its own session), four surfaces;
  your console client on `ra-console`, focus on the Sessions pane.

## Grok canary (installed console)

Session `653d2399` (tv-set · cursor-agent #2), shared folder with the legacy session:
- generation `grok`, source `launch`; pane runs `agent-host-2.0.15`.
- `trust_required` 17:13:35. Grok's `trusted_folders.toml` written 17:13:49 by an answer from outside this
  session (the bot's trust notice for it is settled; this session typed nothing into that pane).
  `ready` 17:13:54.
- Turn "OK": exactly one `completed`, `reported`, 17:14:58, through the native Grok hook.

## Supervisor restart

- `systemctl --user restart remote-agents`: pid 136925 → 185128, active.
- Both panes alive; records `running` with generations `cursor` and `grok` kept.
- Turn "DONE" in each pane after the restart: one `completed` each, `reported`, attributed to its own
  session (`670567b0` 17:15:54, `653d2399` 17:16:02); no activity row for any other session.
- No session events, no restart-resume outcomes, no warnings or errors in the service log since the restart.

## Rollback (not run on the live host; rehearsed in Task 5.1)

`cursor-agent update --channel cursor`, then the runbook's "Rolling back below 0.80.0" if the release
goes back too. Backup above.

## Telegram canary (owner, through the production bot; no second bot)

Session `653d2399` (Grok). The owner sent a counting prompt, then a second prompt while it ran.
Times from Grok's own prompt record (types and times only) and the activity table:

| Event | Time |
|---|---|
| prompt 1 reaches Grok | 17:18:04.212 |
| completion 1 recorded (`reported`) | 17:18:06.425 |
| prompt 2 reaches Grok (held by the service, released on completion) | 17:18:06.502 |
| completion 2 recorded (`reported`) | 17:18:29.515 |

- Exactly one completion per turn; `queued_prompts` empty afterwards.
- No activity row and no new input for any other session; legacy pane `%10` ends on its own "DONE" turn.
- The only other activity row in the window is this executor's own session (`c3a3a9aa`, 17:16:48), before the canary.

## Guarded stop, both generations (installed console, Stage 5 gate, 17:26-17:27)

From the Sessions surface on a private tmux socket: detail, then "Stop and close", the product's
graceful stop (Grok: idle-only double `Ctrl+D`, the second only onto its exit notice; legacy:
Cursor's `/quit`). Both panes were idle.

| Session | stop requested | pane exited | cleanup |
|---|---|---|---|
| `653d2399` Grok | 17:26:48.897 | 17:26:49.831 | 17:26:49.842 |
| `670567b0` legacy | 17:27:12.301 | 17:27:12.672 | 17:27:12.680 |

Afterwards the managed server held exactly what it held before the canaries: six claude panes and
the four surfaces. The private socket was closed with `kill-session`.

## Runbook

`docs/operator-runbook.md` records pre/post versions, these outcomes, the backup path, the rollback
commands and the schema-29 doctor note for a 0.79.1 rollback.
