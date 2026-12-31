# Database recovery

The SQLite database stores only managed-session metadata. A corrupt or unavailable database
blocks every mutation; it never grants a fallback path to launch, stop, clean up, or force-stop
an agent. Inspect managed tmux panes locally while the database is unavailable:

```bash
tmux -L remote-agents list-panes -a
```

Stop the user service before restoring. The command refuses to overwrite a healthy database,
preserves unreadable `sessions.sqlite3` evidence as `sessions.sqlite3.corrupt`, and restores
from a readable backup at the current schema or one behind it.

```bash
systemctl --user stop remote-agents.service
uv run --locked remote-agents restore-database \
  --database "$HOME/.local/state/remote-agents/sessions.sqlite3"
systemctl --user start remote-agents.service
```

The default backup path is `sessions.sqlite3.bak`; add `--backup /absolute/path/to/backup.sqlite3`
only when restoring a separately retained verified backup. Do not delete either the `.corrupt` or
`.bak` file until the restored service has passed its health check.

**The default `.bak` is usually one schema behind.** It is the snapshot taken just before a
migration ran, so it sits at the schema of the release before the one that wrote it. The command
migrates it forward in a private temporary copy first. Only then does it move the damaged file
aside and publish the copy. A migration that fails leaves the damaged file, its sidecars and the
backup exactly where they were. A backup two or more schemas behind is refused, naming its
version and this release's, for example "two or more schema versions behind (v17; this release is
v19)". Restore that one on a release whose schema is at most one ahead of it.

The surface store, `ui.sqlite3` beside it, restores the same way. It holds the bot's button tokens
and standing messages, and `remote-agents doctor` reports it as its own `ui_store` component. Its
schema has its own version counter, and the command judges it and its backup against that counter,
never the domain one:

```bash
systemctl --user stop remote-agents.service
uv run --locked remote-agents restore-database \
  --database "$HOME/.local/state/remote-agents/ui.sqlite3"
systemctl --user start remote-agents.service
```

Its default backup is `ui.sqlite3.bak`, written just before a UI migration runs on an existing
file, so like the domain `.bak` it is usually one UI schema behind and is migrated forward the
same way. The same refusals hold: a healthy `ui.sqlite3` is not replaced, one at a newer schema
than its backup is not rolled back, and a backup of the other store is refused even when its
version number matches. The target must be named `ui.sqlite3` for the UI counter to apply.

## Migration 13 rewrites profile ids

Migration 13 (0.41.0) renames the retired `claude-remote` profile to `claude` in
`sessions.profile_id` and `sessions.resume_profile_id`. It is the one migration to date that
edits existing rows rather than only the schema, so the pre-migration backup `open_database`
takes is the way back — the usual restore above, no special case.

Rolling the *code* back on its own needs no restore. Both versions curate `claude` as a profile,
so a migrated row is valid to the older build; what an older build cannot see is the
`--remote-control` launch flag, and a session started with it keeps running regardless.

One case inside that migration is worth naming, because a migration that *fails* is a different
problem from one you want to undo. `sessions_resume_identity` is unique on
`(resume_profile_id, resume_source_id)` for rows that are not ended, and while both profile ids
existed one provider conversation could legitimately be resumed under each — two different keys,
so both rows were allowed. Renaming would make those keys identical, which SQLite refuses:

```
sqlite3.IntegrityError: UNIQUE constraint failed:
    sessions.resume_profile_id, sessions.resume_source_id
```

The migration rolls back whole, the schema stays at 12, and because migrations run at every
start the service then fails to start repeatedly rather than once. Migration 13 therefore breaks
the tie before renaming: of the two rows, the one under the retired id gives up its
`resume_profile_id`/`resume_source_id` — the session, its state and its history are untouched,
and the row under the id that still exists keeps the conversation. Nothing is deleted.

If you need the cleared binding back, it is in the pre-migration backup, and the restore above is
how to read it. Such a row is otherwise indistinguishable from a session that was never resumed;
no host has produced one to date.

## Two files, and a store from before 0.42.0

This host keeps two databases side by side in `~/.local/state/remote-agents/`:

- `sessions.sqlite3`: session state, and the file the change watcher fingerprints.
- `ui.sqlite3`: what the bot writes about itself, such as button tokens, the live view's anchor and
  standing notifications.

Until 0.42.0 both lived in `sessions.sqlite3`. A store last opened by a version that old is refused
before anything is written, because this version would drop the bot's rows in it. The service (in
its journal), `remote-agents`, `tui` and `doctor --history` say so in one sentence and exit:

```
The service could not start: the session store was last opened by a version before 0.42.0 and this
version cannot read it: run `remote-agents upgrade --version v0.80.0`, let it start once, then
upgrade again; nothing was changed
```

Do what it says. 0.80.0 copies the rows into `ui.sqlite3` on its first start, and takes a full
snapshot first, `sessions.sqlite3.pre-split-<stamp>.bak`.

Such a snapshot may still be on a host that upgraded through 0.42.0. `restore-database` refuses it,
like any backup two or more schemas behind. Keep or delete it as you wish: nothing reads it.

## Rolling back below 7.2.0, 0.103.0 or 0.100.0

Three migrations each add one column that an older build ignores but whose schema number it refuses:

| Migration | Release | Column |
|---|---|---|
| 30 | 0.100.0 | `agent_activity.exact`: whether a hook record's thread was the session's own; NULL for every row written earlier |
| 31 | 0.103.0 | `session_permission_state.model_decided`: whether the session's default model was settled |
| 32 | 7.2.0 | `agent_activity.background`: how much still ran when a turn paused; NULL for every other row |

On an older build `doctor` reports the store not ready, because the recorded schema is newer than
it knows, and `restore-database` refuses to move a newer store back. So a rollback sets the
recorded version back **and** drops every column above it. A column left behind makes the next
upgrade fail with `duplicate column name`.

Stop the service and close the console first:

```bash
systemctl --user stop remote-agents.service
```

Then run this whole block. The number after `python3 -` is the schema to go back to: `29` for a
release below 0.100.0, `30` for 0.100.0 up to 0.102.x, `31` for 0.103.0 up to 7.1.x.

```bash
python3 - 29 <<'PY'
import os
import sqlite3
import sys
from pathlib import Path

NEWEST = 32
COLUMNS = {
    32: ("agent_activity", "background"),
    31: ("session_permission_state", "model_decided"),
    30: ("agent_activity", "exact"),
}

target = int(sys.argv[1])
store = Path.home() / ".local/state/remote-agents/sessions.sqlite3"
copy = Path.home() / "sessions.sqlite3.before-rollback"
if not store.is_file():
    raise SystemExit(f"no store at {store}; nothing was changed")
if sqlite3.sqlite_version_info < (3, 35):
    raise SystemExit(f"SQLite {sqlite3.sqlite_version} is too old, 3.35 is needed; nothing was changed")
connection = sqlite3.connect(store, isolation_level=None)
version = connection.execute("SELECT version FROM schema_version").fetchone()[0]
if target not in (29, 30, 31) or not target < version <= NEWEST:
    raise SystemExit(f"cannot go from schema {version} to {target} with this guide; nothing was changed")
try:
    os.close(os.open(copy, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
except FileExistsError:
    raise SystemExit(f"{copy} exists already; move it away first; nothing was changed") from None
saved = sqlite3.connect(copy)
try:
    connection.backup(saved)
except sqlite3.Error as error:
    copy.unlink()
    raise SystemExit(f"the copy could not be made ({error}); nothing was changed") from None
finally:
    saved.close()
connection.execute("BEGIN IMMEDIATE")
try:
    for step in range(version, target, -1):
        table, column = COLUMNS[step]
        connection.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    connection.execute("UPDATE schema_version SET version = ?", (target,))
except BaseException:
    connection.execute("ROLLBACK")
    raise
connection.execute("COMMIT")
connection.close()
print(f"schema {version} -> {target}; the store as it was is at {copy}")
PY
```

It stops before any change when there is no store, when a file is already at the copy's name, or
when the store's schema is not one this guide covers. The copy is made through SQLite, so it also
holds what was still in the write-ahead log. The drops and the version land together or not at all.

Below 0.103.0, delete the `[models]` and `[efforts]` tables from `config.toml` too, if it has either:
an older release refuses the file while they are there, and then nothing starts. The
[runbook](operator-runbook.md#rollback-and-local-recovery) lists what else each older release needs.

Install the older release and start the service. A later upgrade runs the migrations again: rows
written before it read as not exact, and their sessions keep the model they have. If anything else
is wrong, the copy is the way back.
