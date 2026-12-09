# Stage 5 premises — 2026-12-07-grok-build-migration-plan

Goal: Switch new launches with working notifications and queue delivery, and demonstrate that the previous channel can be restored.
Risk: HIGH — channel aliases are account-wide and the package upgrade can restart the supervisor.

Outcomes:
- Works: the owner launches a Grok session, sends a prompt, receives one notification and sends a queued follow-up once. Surviving Cursor panes keep their original controls.
- If the canary cannot confirm the running pane or the signed-in completion, the operator sees a hold and can continue using the previous verified route.

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: The installed Cursor CLI switches the aliases to Grok with `cursor-agent update --channel grok` and back with `cursor-agent update --channel cursor`.
Checked: `cursor-agent --version`; `cursor-agent update --help` (read-only).
Result: `2026.12.04-3564be9`. Help: "grok switches agent, grok, cursor-agent and `cursor agent` to the Grok CLI. To switch back, run `cursor-agent update --channel cursor`".
Verdict: holds

## Premise 2
Assumption: Today every alias runs the legacy CLI, so the production service launches only legacy panes until the switch.
Checked: `command -v` and `readlink -f` for `agent`, `grok`, `cursor-agent`, `cursor`.
Result: `agent` and `cursor-agent` -> `~/.local/share/cursor-agent/versions/2026.12.04-3564be9/cursor-agent`; no `grok`; `cursor` is a shell shim that looks for the IDE's `cursor` on PATH.
Verdict: holds

## Premise 3
Assumption: The aliases change only when the operator runs the switch at the approved cutover ("a separately observable channel switch").
Checked: the installed bundle (`versions/2026.12.04-3564be9/6218.index.js`, `3541.index.js`, `8199.index.js`, read-only) and `~/.cursor/grok-switch-background.json` (fields only).
Result: The legacy CLI has its own switch to Grok. (a) A background switch on an auto-update in an interactive (TTY) run: skipped only when headless, CI, a proxy variable is set, `~/.cursor/grok-switch-opt-out.json` exists, a switch record exists, 3 attempts were made, within 24 h of an attempt, logged out, or a server-side gate is closed; otherwise it switches with trigger `background_update`. (b) A plain interactive `cursor-agent update` may switch the same way (`updateMaySwitchToGrok`). Managed `cursor-agent` panes are interactive TTYs and logged in. The marker reads `attempts 0`, `lastProcessSkipReason headless` (written 2026-12-04); no opt-out file exists. The manual `--channel grok` ignores the opt-out file and removes it on success; `--channel cursor` writes it.
Verdict: false — the switch can happen without the operator, whenever Cursor opens its gate. The installed service (v0.79.1) has none of this plan's Grok support, so a switch now would launch Grok panes under the legacy controls and hooks. Mitigation, the CLI's own post-rollback state: create `~/.cursor/grok-switch-opt-out.json`; it does not block the planned `--channel grok`. Owner decision. Owner, 2026-12-08: "Leave it" (OD-2): the risk is accepted and the stage continues; installing the dual-support release closes most of it.
Observed 2026-12-08 (Task 5.1 harness runs 3 and 4, disposable copy only): Cursor's gate is now open. A legacy pane launched in the copy, with no opt-out file, switched every alias of the copy to Grok 2.0.15 within seconds (`grok-switch-background.json`: `attempts 1`, `lastResult switched`; `grok-switch.json` `previous.cursorVersion 2026.12.04-3564be9`). The owner's own marker still reads `attempts 0`; the service has launched no cursor-agent pane since 2026-09-26. So the next legacy pane the installed v0.79.1 launches will most likely switch the owner's aliases. The harness fixture now writes the CLI's own opt-out file so the test, not the CLI, picks the moment; the owner's home is unchanged, per OD-2.

## Premise 4
Assumption: The release path is the repo's normal one: a tag, then `remote-agents upgrade --version`, which restarts the user service.
Checked: `uv tool list`; `systemctl --user is-active remote-agents`.
Result: `remote-agents v0.79.1` installed as a uv tool; service `active`.
Verdict: holds

## Premise 5
Assumption: A rehearsal can run the real updater on a disposable copy of the install without touching the owner's install, aliases or logins.
Checked: not yet run; Stage 1 found the forward updater on a disposable copy stops at its sign-in prerequisite.
Result: pending Task 5.1 (a bwrap home overlaying `~` with the copy, the Cursor login bound read-only, as Stage 1 did for legacy sign-in).
Verdict: not checkable here — it is Task 5.1's first measurement.

## Premise 6
Assumption: Grok's limit screen is known, so limit stops in Grok panes are recognised as Cursor's are today.
Checked: Stage 4 premise 5 and the Stage 4 gate.
Result: unobserved; observing it needs an exhausted account, which the plan forbids manufacturing.
Verdict: not checkable here — accepted as a loss for the switch, owner, 2026-12-08: "Accept all four" (OD-3).
