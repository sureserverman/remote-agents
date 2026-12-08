# Stage 3 premises — 2026-12-07-grok-build-migration-plan

Goal: Isolate Grok events to their managed root and make duplicate, delayed or misleading events harmless.
Risk: HIGH — hooks execute locally and a false completion can release a queued prompt.

Outcomes:
- Works: when a managed Grok pane finishes a turn, the owner gets one completion for that session, and a prompt queued for it is typed once, after the pane reads idle. Other panes, unmanaged Grok sessions and child agents receive nothing.
- When Grok quits, is cancelled, has a permission rejected, or sends an event that cannot be tied to one managed session, no completion is reported. The queued prompt stays pending and visible for the owner to release.

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: Grok 2.0.13 discovers a grouped native hook in its own file under `$GROK_HOME/hooks/` (or `~/.grok/hooks/`), next to Claude and flat Cursor hook files, and the remover takes it away.
Checked: `REMOTE_AGENTS_LIVE_ACCEPTANCE=1 REMOTE_AGENTS_GROK_BINARY=/tmp/ra-grok-run.Hh0tXHLw/grok .venv/bin/pytest -q tests/live/test_grok_hook_install.py` (sha256 1f7bb540…879d matches candidate.sha256), real `grok inspect --json`, default and overridden Grok home.
Result: 2 passed. One owned `stop` command entry sourced from the dedicated directory; Claude's entry listed too; gone after removal; legacy and Claude files byte-identical.
Verdict: holds

## Premise 2
Assumption: Each Grok pane's hook runs with that pane's environment, so `REMOTE_AGENTS_SESSION_ID` attributes the event to its managed session, and an idle quit fires `Stop` with `reason: shutdown` and no `promptId`.
Checked: two signed-out Grok panes (labels A and B) on a private tmux socket, disposable `GROK_HOME` with a recorder hook for SessionStart/Stop/SessionEnd that kept key names, event, reason and the env label only. Esc, `y` to trust, then double Ctrl+D in A only, later in B.
Result: SessionStart once per pane with its own label. Quitting A fired `SessionEnd`/`shutdown` and `Stop`/`shutdown` labelled A only; B's came only when B quit. Payloads carry both `hook_event_name` (`Stop`) and `hookEventName` (`stop`), `sessionId` equal to `session_id`, `stopHookActive`; no `status`, no `promptId` on a quit.
Verdict: holds

## Premise 3
Assumption: A default Grok launch is its own process tree, not a shared daemon serving several panes.
Checked: `ps -eo pid,ppid,args` during the drill above.
Result: pane B's agent host (`…/.grok/runtime/<hash>/node/bin/node`) is a child of B's pane PID, started under the pane's own HOME. No other host process ran.
Verdict: holds for default launches. The plan's "reuse the provider-ID roster if Grok uses a shared host" branch is not needed.

## Premise 4
Assumption: A signed-in parent turn ends with `Stop`, `reason: end_turn` and the turn's own `promptId`; quit, interrupt and permission rejection never look like that.
Checked: `tests/fixtures/grok_migration/lifecycle.json` (83 allowlisted events from Stage 1's signed-in drill of 2.0.13, 2026-12-07). Not re-run now: a signed-in turn spends the owner's quota.
Result: 16 `Stop`/`end_turn` rows, each with a `promptId`; 11 `Stop`/`shutdown` without; `StopCancelled` for `user_interrupt` and `permission_rejected`; child ends as `SubagentStop`.
Verdict: holds per Stage 1's measurement; re-observed in the gate's authenticated two-pane drill.

## Premise 5
Assumption: The owner's Grok sign-in still exists for the gate's authenticated drill.
Checked: `ls -la ~/.grok/auth.json` (presence and mode only; contents not read).
Result: present, mode 0600, last written 2026-12-07 19:23.
Verdict: not checkable here — validity is only known when a signed-in turn runs, at the gate drill.
