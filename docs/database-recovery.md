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

## Migration 30 adds the exact flag, and rolling back below 0.100.0

Migration 30 (0.100.0) adds one nullable column to `agent_activity`: `exact`, `1` when a
thread-filed hook record's thread was bound to the session or was its resume source, `0`
when the folder-and-time fallback filed it there, and NULL for an agent not filed by thread
and for every row written earlier. An older build still opens and serves the store with the
column present (its own SQL names its own columns), but `doctor` reports the store not ready
because its recorded schema version (30) is newer than an older build knows, and
`restore-database` refuses to move a newer-schema database back. Rolling back below 0.100.0
therefore sets the recorded version back to 29, and drops the column in the same transaction
so a later upgrade to 0.100.0 re-runs migration 30 cleanly instead of failing on a duplicate
column.

Stop the service, keep a copy of the store, then run both statements in one transaction
through Python's own SQLite (`autocommit=False` opens it before the `ALTER` as well as the
`UPDATE`; needs Python 3.12 or newer, and SQLite 3.35 or newer for `DROP COLUMN`; check with
`python3 -c 'import sqlite3; print(sqlite3.sqlite_version)'`):

```bash
cp "$HOME/.local/state/remote-agents/sessions.sqlite3" "$HOME/sessions.sqlite3.before-0.100.0"
python3 - <<'PY'
import sqlite3
from pathlib import Path

path = Path.home() / ".local/state/remote-agents/sessions.sqlite3"
if not path.is_file():
    raise SystemExit(f"no store at {path}")
connection = sqlite3.connect(path, autocommit=False)
try:
    with connection:
        connection.execute("ALTER TABLE agent_activity DROP COLUMN exact")
        connection.execute("UPDATE schema_version SET version = 29")
finally:
    connection.close()
PY
```

If either statement fails, the transaction rolls back and neither lands. Every row written
before a later upgrade reads as not exact. Install the older release and start the service;
the copy taken first is the way back if anything else is wrong.
