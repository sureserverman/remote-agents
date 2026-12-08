# Stage 2 gate — mixed-version tmux drill (2026-12-08, 00:22–00:30 UTC)

Code: this worktree at 3158e617 (Task 2.2). Probe script: `drill_controls.py` beside this file.

## Setup

- Private tmux server `remote-agents-test-grokdrill` under a scratch `TMUX_TMPDIR`; disposable HOME
  with its own config, registry (one project, `grokdrill`) and database.
- Disposable alias `<home>/.local/bin/cursor-agent`: first legacy Cursor 2026.12.04-3564be9, then
  repointed to the pinned Grok Build 2.0.13 (sha256 1f7bb540…879d, matches candidate.sha256).
- No credentials: both agents ran signed out. No bot (a second bot on production credentials is
  forbidden), so Telegram was not driven live; its row renderer was run over the drill database.

## Results

| Check | Result |
|---|---|
| Launch A from the console (legacy alias) | live; row `cursor-agent (Cursor)`; bound `cursor`/`launch` |
| Repoint alias, launch B from the console | live; row `cursor-agent (Grok)`; bound `grok`/`launch` |
| Premise 3 via the real launch path | A: pane pid is node (argv names the alias), no child. B: pane pid's exe is the Grok binary, `--version` reads `grok 2.0.13`, no child. Holds. |
| Grok launch environment | `GROK_CLAUDE_HOOKS_ENABLED=0` in B's environ |
| Telegram row text (bot's `session_row_parts`) | `cursor-agent (Cursor)` / `cursor-agent (Grok)` |
| Controls, B on sign-in chooser | prompt refused (dialog), trust not pressed, stop `agent_asking`, screen unchanged |
| Controls, B continued signed out (Esc) | prompt refused (dialog), trust not pressed, stop `agent_asking`, screen unchanged |
| Controls, A at "Press any key to log in" | prompt refused (unrecognised), trust not pressed, screen unchanged; stop deliberately not sent (any key starts login; unchanged legacy behaviour) |
| Console restart (surface respawned) | both rows unchanged; panes %5/%6 and pids unchanged |
| Recovery pass (service's `generation_binder.recover`) | rows unchanged |
| Unbound rows (binding rows deleted in the drill database) | both rows read `cursor-agent (unverified)`; recovery bound A `cursor` (cmdline) and B `grok` (exe), source `recovered` |
| Attach | console handed A's pane %5 into `ra-console` at launch; `copy_attach` names each session's own target |

## Not shown here

- Positive Grok typing and exit (`Ctrl+D` twice) need a signed-in Grok; covered by
  `tests/e2e/test_grok_screen_change.py` and the fixture replay, not live.
- Telegram navigation live (needs a bot).

## Incident

The console's own panes were spawned by tmux with the server's inherited HOME (the owner's), not
the drill's. They opened the owner's production database and applied migration 29 (schema 28→29,
one empty table and trigger) at 00:22:11; `sessions.sqlite3.bak` was replaced by the pre-migration
snapshot. No session rows or events were written (newest event 00:19:15, the owner's own rollover;
database unchanged until the live service's 00:26 writes, after the drill console was killed at
~00:25:45). Production's `session_cli_generations` objects are byte-identical to this code's.
Owner decision: keep schema 29 and freeze migration 29 (pinned in 7686e12b).
