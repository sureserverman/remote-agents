# Task 5.1 — live migration rehearsal, backup, rollback (2026-12-08)

Everything here ran on disposable copies of the owner's install. The owner's aliases, logins,
`~/.cursor`, `~/.grok` and service were never written: after every run `cursor-agent` still
resolved to `versions/2026.12.04-3564be9`, `~/.local/bin/grok` did not exist, and the stat of
both logins (inode, size, mtime) was unchanged (`owner logins unchanged: yes`, each run).

## 1. The acceptance journey — `tests/live/test_grok_migration.py`

Run with `tests/live/grok_migration_sandbox.sh <empty scratch dir>`. One bwrap sandbox with its
own PID namespace holds the whole harness: a copy of the legacy install mounted over `~`, the
owner's two logins bound read-only (DEC-145), this repo and its interpreter bound read-only,
a private `/tmp` and tmux server. The test performs the real `cursor-agent update --channel
grok` and `--channel cursor`, on a terminal (`script`), as the operator types them. The
updater downloaded and installed **Grok Build 2.0.15** (`agent-host-2.0.15-linux-x86_64`,
sha256 `20ffe0ce67642d8e…`), so this run is also the requalification of the build the owner's
switch will install (Stages 2–4 qualified 2.0.13).

Run 15, 2026-12-08, `1 passed in 77.99s`:

| Row | Result |
|---|---|
| legacy: alias runs legacy Cursor before the switch | passed |
| legacy: launch, guarded trust, recorded generation cursor | passed |
| legacy: one completion for one short turn | passed |
| switch: update --channel grok exits 0 and every alias runs Grok | passed |
| grok: launch, guarded trust, recorded generation grok | passed |
| mixed: the legacy pane survives the switch on its own program | passed |
| grok: one parent completion for the canary turn | passed |
| grok: the queued follow-up is typed once, into its own pane | passed |
| isolation: nothing of either prompt reaches the legacy pane | passed |
| restart: Grok resumed with --resume <its mark>, confirmed by Grok's record | passed |
| restart: the legacy session is skipped, not resumed | passed |
| rollback: update --channel cursor exits 0 and the alias runs legacy Cursor | passed |
| rollback: a fresh legacy session completes a turn | passed |

Quota: three short turns and one long one on the owner's accounts per full run; 15 runs, most
of them stopping in their first rows. Run 12 met Cursor's own "Error: High Load … high demand
for Composer 2.5" on its first turn; the rerun three minutes later passed that row. The model
setting was not changed.

### What the runs found, by evidence

1. **Cursor's switch gate is open** (runs 3, 4). With no opt-out file, a legacy pane in the
   copy switched every alias of the copy to Grok seconds after launch (`grok-switch-background
   .json`: `attempts 1`, `lastResult switched`). Recorded under Stage 5 Premise 3; the owner's
   install still reads `attempts 0` (OD-2, "Leave it"). The fixture writes the CLI's own
   opt-out so the test chooses the moment; `--channel grok` removes it, `--channel cursor`
   writes it back (seen after run 15).
2. **The owner's custom status line is part of the legacy footer** (runs 4–6). `cli-config.json`
   sets `statusLine` to the planning plugin's chain, whose base is `~/.cursor/statusline.sh`.
   Missing in a copy, the footer is blank and no composer state is recognised (`refused:
   unrecognised`). On the owner's machine it prints `Composer 2.5 · allowlist · <path>`, which
   the composer reads. The sandbox binds `~/.cursor/plugins/local` and copies the base script.
3. **Product defect, pre-existing: a legacy launch could be recorded RUNNING over its trust
   question** (runs 9–11). The first launch after Cursor's one-time `hasShownAgentCommandTip`
   flag is unset prints `Tip: You can start the Cursor CLI with \`agent\`…`, which holds the
   `Cursor` readiness marker, before the dialog. Frames from the service's own launch (run 11):
   tip at 0.40 s, dialog at 0.62 s, session event `ready` with no `trust_required`; the backend
   then refuses to answer trust for a RUNNING record. Measured on bare launches into fresh git
   repos: tip-first in 16 of 16 launches with the flag unset, gap 0.155–0.186 s; dialog-first
   in 30 of 30 with it set. The owner's real `agent-cli-state.json` has the flag unset, so the
   installed v0.79.1 would hit this on the next legacy launch. Fixed: `cursor-agent` gets a
   0.35 s trust settle (`adapters/tmux/profiles._TRUST_SETTLE_SECONDS`, Codex's 1.6× rule over
   the worst gap, 0.22 s); pinned in `tests/unit/adapters/tmux/test_profiles.py` on the
   measured frames, which fail without the entry (3 tests). Class swept: the table lists every
   profile with a readiness marker; `claude` (0.0, measured) and `codex` (0.75) were measured
   for this race; `opencode` raises no trust dialog. Grok Build raised no trust question in
   the manually switched copy measured, so its gap is unmeasured; the window covers both
   programs of the profile.
4. **Harness-only gaps, fixed in the test**: session ids compared as text against UUIDs; a
   first prompt submitted to a pane still starting (the relay rightly queues it); the restart
   harness's runtime built without `generation_of`, which production passes, so a Grok dialog
   was read with Cursor's declaration (`tests/live/test_restart_resume_live._Process` now
   takes it as an optional keyword, default unchanged); a launch after the restarted process
   had drained its locks. A stopped run left the sandbox's daemonized tmux server running;
   the sandbox now has its own PID namespace (`--unshare-pid`).

Open observation, not chased: the copy switched by the CLI itself (run 4) asked Grok's trust
question in a new folder, and so did the harness's (run 13 on); a copy switched by hand then
launched bare (`gm-tipprobe`) did not. The harness row passes either way.

## 1b. The four aliases, both directions — `rehearse_switch.sh`

`bash proof/2026-12-07-grok-build-migration-plan/5.1/rehearse_switch.sh <scratch>`, the same
disposable-copy method without the service; log `rehearsal-5.log` (2026-12-08):

| Snapshot | `agent`, `grok`, `cursor-agent`, `cursor agent` | hooks.json | cli-config keys, chats | opt-out |
|---|---|---|---|---|
| before | legacy `2026.12.04-3564be9` ×3; `grok` absent | `239f89e959b1233a` | 12 chat files `f80b3497c960c5b3` | present |
| after `--channel grok` (exit 0) | `grok 2.0.15 (f5c6f2a85b5a, public 1.0.106) [unified]` ×4 | same | same | removed |
| after `--channel cursor` (exit 0) | legacy `2026.12.04-3564be9` ×3; `grok` absent | same | same | written |

The legacy pane started before the switch was alive after each direction; a pane launched
after the forward switch drew Grok's composer, signed in. The legacy version folder stayed in
place throughout, so the switch back needs no download.

## 2. Backup and restore — `backup_restore.py`

`python3 proof/2026-12-07-grok-build-migration-plan/5.1/backup_restore.py <scratch>`, read-only
on the source:

```
== backup
sessions.sqlite3: 19 tables, 23095 rows, integrity ok
ui.sqlite3: 10 tables, 189 rows, integrity ok
== restore compared
sessions.sqlite3: integrity ok, every table's row count equal: True
ui.sqlite3: integrity ok, every table's row count equal: True
.cursor/hooks.json: hash equal: True
.claude/settings.json: hash equal: True
.codex/hooks.json: hash equal: True
.config/opencode/plugin/remote-agents.js: absent on this host (nothing to keep)
.local/bin/cursor: hash equal: True
.local/bin/agent: target kept: True (2026.12.04-3564be9)
.local/bin/cursor-agent: target kept: True (2026.12.04-3564be9)
.local/bin/grok: target kept: True (absent)
== the restored database, opened by each release
installed (remote-agents): sessions listed: 1290
candidate (.venv): sessions listed: 1290
```

The databases are copied with SQLite's online backup API, so a live service's write cannot
tear them. The installed release (v0.79.1) and the candidate both open the restored copy.

## 3. Rollback revision and recovery points

- **Rollback revision: v0.79.1**, the installed release, on the **same database path**
  (`~/.local/state/remote-agents/sessions.sqlite3`). 0.79.1's own migrations end at 28; the live
  database has been at schema 29 (`session_cli_generations`, additive) since the 2026-12-08 drill
  migrated it, and the installed 0.79.1 ran on it from then until the 0.80.0 upgrade. No
  down-migration is needed. *(Corrected 2026-12-09 at the Stage 5 gate: the earlier wording said
  0.79.1 "already runs on schema 29" without the reason. Checked the same day with the v0.79.1
  code on a copy of the live schema-29 database: it opens it, lists 1319 sessions, leaves it at
  29, and `database_is_ready` answers False, so its doctor reports the store unavailable.)*
- **Package** fails or misbehaves: `XDG_RUNTIME_DIR=/run/user/1000 remote-agents upgrade
  --version v0.79.1` (restarts the service since v0.48.0; it prints `restarted: pid A -> B`),
  then respawn the four surface panes.
- **Hook** misbehaves: `remote-agents install-agent-hooks --provider grok --remove`; restore
  `~/.cursor/hooks.json` from the backup if it differs. Legacy hooks are untouched by the
  switch (rehearsal 4: same hash before and after both switches).
- **Alias** must go back: `cursor-agent update --channel cursor` (exit 0, legacy again, opt-out
  written — rows 12–13 and rehearsal 4). Surviving legacy panes keep running through both
  switches (row 6, rehearsal 4).
- **Service** fails to start: `systemctl --user status remote-agents`; with the database
  restored from the backup copy, start v0.79.1 as above.
