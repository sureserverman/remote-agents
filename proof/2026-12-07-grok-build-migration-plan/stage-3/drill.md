# Stage 3 gate drill — authenticated two-pane delivery (2026-12-08)

Code: `6b7b5d68` (round 1 committed). Harness: `drill_delivery.py` beside this file.
Grok 2.0.13 (`/tmp/ra-grok-run.Hh0tXHLw/grok`, sha256 1f7bb540…879d), signed in through the
owner's `~/.grok/auth.json` bound read-only into a disposable HOME with bwrap (DEC-145). The
login's inode, size and mtime were unchanged afterwards. Private tmux server
(`remote-agents-test-drill-*`). Managed panes A and B were launched by `TmuxTerminal` with
their own `REMOTE_AGENTS_SESSION_ID` and `GROK_CLAUDE_HOOKS_ENABLED=0`. U was started by hand
on the same server without the variable. The native hook was installed by
`install_agent_hooks(provider="grok")` with a private spool. A drain loop ran the real
`drain_activity` and `composition.service._retry_waiting_messages` against `PromptRelay`,
the SQLite queue and the tmux terminal, with one set of turn markers.

Recorded: event kinds, pane labels, relay outcomes, and counts of our own marker strings in
each pane's scrollback. No answer text, transcript or credential.

| Step | Observed |
| --- | --- |
| 1. A given a long turn, message queued for A | `submit A: queued busy` |
| B runs and finishes a turn | one `COMPLETED` for B; A had 0 completions and its message was still pending; marker-1 in A/B/U: 0/0/0 |
| A finishes | one `COMPLETED` for A, then `relay -> A: sent`; A's delivered turn completed; nothing pending; marker-1 in A/B/U: 1/0/0 |
| 2. Unmanaged U runs a turn | its prompt is in its scrollback; no record (completions stayed B, A, A) |
| 3. Message queued for A, then Ctrl+C cancels A's turn | 0 completions added; message still pending; marker-2 in A/B/U: 0/0/0 |
| 4. A's restored draft cleared, then Ctrl+D, 0.4 s, Ctrl+D | pane exited (`pane_dead=1`); 0 completions added; message still pending; marker-2: 0/0/0 |
| Relay announcements, whole drill | exactly one: `A sent` |

Earlier runs, on `4ebd0356`, before round 1: run 1 let A finish before B (its prompt was too
short) and never quit A. Run 2 had the right order, but its second Ctrl+D came too late, so A
never quit. Neither run delivered or completed anything wrongly. Both are superseded by the
run above.

Full log:

```
07:17:54 A: ready, signed in
07:17:55 B: ready, signed in
07:18:16 U: ready, signed in
07:18:16 == 1. delivery: queue for A while it works; B finishes; then A finishes
07:18:17 submit A: sent None
07:18:17 A busy on screen: True
07:18:17 submit A: queued busy
07:18:18 submit B: sent None
07:18:22 drained: B ActivityKind.COMPLETED
07:18:22 B completed: True
07:18:22 A completions when B completed: 0
07:18:22 A still pending after B: True
07:18:22 marker-1 counts after B: {'A': 0, 'B': 0, 'U': 0}
07:18:42 drained: A ActivityKind.COMPLETED
07:18:42 A first turn completed: True
07:18:43 relay -> A: sent None
07:18:48 drained: A ActivityKind.COMPLETED
07:18:48 A delivered turn completed: True
07:18:48 A pending after delivery: False
07:18:48 marker-1 counts: {'A': 1, 'B': 0, 'U': 0}
07:18:48 == 2. unmanaged pane U runs a turn: no record
07:19:04 U ran its turn (prompt in scrollback): True
07:19:04 completions so far: ['B', 'A', 'A']
07:19:04 == 3. cancellation: queue for A, Ctrl+C its turn
07:19:05 submit A: sent None
07:19:05 A busy on screen: True
07:19:05 submit A: queued busy
07:19:15 A completions added by the cancel: 0
07:19:15 A pending after cancel: True
07:19:15 marker-2 counts after cancel: {'A': 0, 'B': 0, 'U': 0}
07:19:15 == 4. idle quit of A with the message still queued
07:19:15 A composer holds text after the cancel: True
07:19:17 A composer holds text after clearing: False
07:19:25 A pane exited: True (pane_dead=1)
07:19:25 A completions added by the quit: 0
07:19:25 A pending after quit: True
07:19:25 marker-2 counts in B and U: {'A': 0, 'B': 0, 'U': 0}
07:19:25 relay announcements: [('A', 'sent', None)]
07:19:25 all completions: ['B', 'A', 'A']
07:19:25 owner login unchanged: True
exit=0
```
