# Stage 2 premises — 2026-12-18-backlog-sweep-sub-01-one-press-plan

Goal: the owner changes a limits source, the Codex host's Remote Control, OpenCode pairing and a schedule with one press on either surface.
Risk: HIGH — one press now exposes the host to the internet, restarts the Codex daemon or interrupts running turns. The owner chose this on 2026-12-18 (master OD-18, OD-19, OD-20).

Outcomes:
- Works: a limits row moves to its next value at once; the value's label says what it reads and where it calls
- Works: the Codex host's Remote Control turns on or off at once; the screen that offers it says the daemon restarts and running Codex sessions lose their conversation
- Works: each OpenCode pairing action runs at once; the action list says what each one does to the host and to running sessions
- Works: a schedule's Delete removes it at once
- A pairing press made against an older state of the service → refused as stale, and the list is redrawn
- A limits press whose write the config file refuses → the row shows the unchanged value, as today

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: `cursor-agent` on this host runs Grok Build, so Cursor's limits label (which now carries what the removed question said) must name the Grok step DEC-160 added.
Checked: `timeout 10 cursor-agent --version` (version only; no login used, no usage call); `ls -la ~/.config/cursor/auth.json ~/.grok/auth.json` (modes only, not read)
Result: `grok 2.0.15 (f5c6f2a85b5a, public 1.0.106) [unified]`; both login files exist, mode 0600.
Verdict: holds

## Premise 2
Assumption: turning the Codex host's Remote Control on or off restarts the Codex daemon, and running Codex sessions lose their conversation, so the screen must say so before the press (the press no longer asks).
Checked: no command. Running the toggle here would restart the owner's live Codex daemon and end their running Codex sessions; the plan's isolation line forbids touching the live service.
Result: recorded behavior only: memory "Codex Remote Control is a daemon setting" (`stop` kills attached panes); the owner accepted the cost in OD-19.
Verdict: not checkable here — the only check restarts the owner's live Codex daemon

## Premise 3
Assumption: each OpenCode pairing action does to the host and to running sessions what its current confirmation text says (an exposure opens the host to the internet; a stop or route change interrupts working turns), so that text can move to the action list unchanged in substance.
Checked: no command. Running any action here would change the owner's shared OpenCode service or expose the host.
Result: the consequences are pinned by the existing pairing tests and WF-OC-004; the owner accepted one-press exposure in OD-20.
Verdict: not checkable here — every check changes the owner's live OpenCode service or exposes the host
