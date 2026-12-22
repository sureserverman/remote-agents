"""SQLite connection, pre-migration backup, and transactional migration boundary."""

from __future__ import annotations

import asyncio
import errno
import fcntl
import os
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from remote_agents.adapters.sqlite.migrations import (
    MIGRATIONS,
    UI_MIGRATIONS,
    apply_migrations,
    current_version,
)
from remote_agents.ports.private_directory import open_private_directory


def _current_task() -> object | None:
    """The running task if an event loop is up, else None — sync callers own themselves."""
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


class _EagerCursor:
    """Rows fetched before their connection closed, answering the store's cursor calls."""

    def __init__(self, rows: Sequence[tuple]) -> None:
        self._rows = list(rows)

    def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple]:
        return list(self._rows)


class LeasedConnection:
    """A `sqlite3.Connection` stand-in that holds no handle between operations.

    This is the stated position on the question DEC-023 recorded as unanswered: the local
    surface is long-lived beside attached sessions, and the guarantee the README makes is
    kept by construction — a real connection exists only inside a single bare `execute`
    or a single `with lease:` transaction block, and is closed before either returns.

    The surface it implements is exactly what `SQLiteSessionStore` uses and nothing more:
    `execute(...)` returning something answering `fetchone`/`fetchall`, the context-manager
    transaction protocol, and `close()`. A bare `execute` outside a transaction commits
    before its connection closes, so no write is ever lost to autocommit limbo; inside a
    `with` block every `execute` shares the one held connection, and `__exit__` delegates
    commit-or-rollback to sqlite3's own protocol before closing it.

    The serve composition never sees this class — it keeps its one long-lived connection,
    and the store cannot tell which composition it is running under.
    """

    def __init__(self, opener: Callable[[], sqlite3.Connection]) -> None:
        self._opener = opener
        self._held: sqlite3.Connection | None = None
        self._owner: object | None = None

    def execute(self, sql: str, parameters: Sequence = ()) -> object:
        if self._held is not None:
            self._require_owner()
            return self._held.execute(sql, parameters)
        connection = self._opener()
        try:
            rows = connection.execute(sql, parameters).fetchall()
            # A no-op for the bare reads that dominate this path; it exists so a bare
            # write can never be lost to autocommit limbo when the connection closes.
            connection.commit()
            return _EagerCursor(rows)
        finally:
            connection.close()

    def __enter__(self) -> LeasedConnection:
        # sqlite3 has no nested transactions, so pretending to support nesting would let
        # an inner exit commit work the outer block still believes it can roll back.
        # Failing loud is the honest answer; the store never nests (pinned by test).
        if self._held is not None:
            raise RuntimeError("leased transactions do not nest")
        self._held = self._opener()
        self._owner = _current_task()
        self._held.__enter__()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> bool:
        held = self._held
        assert held is not None, "transaction exit without a held connection"
        self._require_owner()
        self._held = None
        self._owner = None
        try:
            return bool(held.__exit__(exc_type, exc, traceback))
        finally:
            held.close()

    def close(self) -> None:
        """Release at rest; both compositions call this in a `finally`."""
        assert self._held is None, "close() during an open leased transaction"

    def _require_owner(self) -> None:
        # Safe today because no store method awaits inside a `with` block — but that
        # invariant is one edit away from silently breaking, and a second coroutine
        # joining a stranger's transaction is worse than the long-lived connection this
        # class replaced. A violation fails loudly instead of corrupting a write.
        # Known limit: the key is the asyncio task, so two loop-less OS threads both read
        # as owner None and the guard is blind to them. No store call runs on a
        # `thread=True` worker today (verified across `in_thread` callers); moving one
        # there means adding a real lock here first.
        if self._owner is not _current_task():
            raise RuntimeError("a leased transaction belongs to the task that opened it")


def leased_connection(path: Path, *, busy_timeout_ms: int = 1_000) -> LeasedConnection:
    """Return a per-operation lease over an already-migrated private database.

    Migrations and the pre-migration backup are `open_database`'s job, run once at
    composition time; each leased open only re-applies the connection pragmas. The
    private-directory guard runs here once — the path cannot change between opens.
    """
    if open_private_directory(path.parent) is None:
        raise ValueError("database directory cannot traverse a symlink")

    def opener() -> sqlite3.Connection:
        connection = sqlite3.connect(path, timeout=busy_timeout_ms / 1_000)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
        return connection

    return LeasedConnection(opener)


def watched_paths(database_path: Path) -> tuple[Path, Path]:
    """The files whose metadata says this store has changed.

    Named here rather than in the watcher because this module is what decides how a store is
    laid out on disk -- `_corrupt_snapshot` below moves the same trio -- and a second module
    spelling `f"{path}-wal"` would be a second opinion about that layout.

    **This project does not run in WAL mode, and the first version of this docstring argued as
    though it did.** Nothing in `src/` sets `journal_mode`, so SQLite's default stands: the
    live database reports `delete`, there is no `-wal` beside it and there never has been. All
    the change signal therefore rides on the database file itself, and the `-wal` entry is
    watched for the day that changes rather than because it carries anything today -- a path
    that is permanently absent costs one `stat` per poll and fingerprints as `None`.

    The `-shm` file stays out for a reason that is likewise conditional on WAL: its mtime
    moves on reads as well as writes, so under WAL it would publish a change every time a
    surface drew a list. Under `delete` it does not exist either. Recorded as reasoning about
    a mode this store does not use, rather than deleted, because it is the reason not to add
    it if WAL is ever turned on.
    """
    return (database_path, Path(f"{database_path}-wal"))


def ui_database_path(database_path: Path) -> Path:
    """Where the surface's own bookkeeping lives, beside the store it is about.

    Named here for the reason `watched_paths` is: this module decides how a store is laid out
    on disk, and a second module spelling the sibling's name would be a second opinion about
    that layout (DEC-011).

    The two are siblings rather than one file with two halves because the watcher's signal is
    a file's metadata. Anything sharing the domain store's bytes is indistinguishable from a
    session change, and the bot writes on every render.
    """
    return database_path.with_name("ui.sqlite3")


def open_ui_database(path: Path, *, busy_timeout_ms: int = 1_000) -> sqlite3.Connection:
    """Open the surface store, applying its own migration list.

    Deliberately the same opener as the domain store, under DEC-035 exactly as before: the
    composition root opens it and nothing holds it between operations. A second *connection* is
    not a second *lease* -- what that decision forbids is a handle kept across operations, and
    the watcher still opens none.
    """
    connection = open_database(path, migrations=UI_MIGRATIONS, busy_timeout_ms=busy_timeout_ms)
    # Owner-only, like the domain store, and for a sharper reason: this file holds live callback
    # tokens, the owner's user id and their chat id. `ProductionPaths.open_database` narrows the
    # domain store to 0600 explicitly; this one is opened directly and so was left at the
    # process umask -- measured at 0644 on a drilled copy, world-readable, with the tokens in it.
    os.chmod(path, 0o600)
    return connection


FIRST_SPLIT_VERSION = 14
"""The first domain schema without the bot's own tables (0.42.0).

Migration 14 drops them. The code that copied their rows into `ui.sqlite3` first left with the
0.80.0 floor, so a store below this version must never reach that migration here."""


class StoreBelowFloorError(ValueError):
    """A domain store from before 0.42.0. The message is the owner's way through, whole."""


def open_domain_database(
    path: Path,
    *,
    migrations: Iterable[tuple[int, str]] = MIGRATIONS,
    busy_timeout_ms: int = 1_000,
) -> sqlite3.Connection:
    """Open the domain store, refusing one whose rows migration 14 would drop.

    The one opener production uses for this store: `bootstrap._open_domain_store` is its only
    caller, and `test_no_domain_open_bypasses_the_floor` holds that.
    """
    return open_database(
        path,
        migrations=migrations,
        busy_timeout_ms=busy_timeout_ms,
        oldest_version=FIRST_SPLIT_VERSION,
    )


def open_database(
    path: Path,
    *,
    migrations: Iterable[tuple[int, str]] = MIGRATIONS,
    busy_timeout_ms: int = 1_000,
    oldest_version: int = 0,
) -> sqlite3.Connection:
    """Open a metadata database and apply pending migrations with a prior backup.

    A database that exists below `oldest_version` is refused with `StoreBelowFloorError`, under
    the set-up lock and before the backup, so neither the database nor its backup is written;
    the lock file is all that may be new. Version 0 is a database nothing has set up yet, and
    is created as always.
    """
    if busy_timeout_ms < 0:
        raise ValueError("database busy timeout cannot be negative")
    # Through the guard rather than a bare mkdir, so this function is safe called on its own
    # and not only after ProductionPaths.ensure_directories has already vetted the parent.
    # The database is owner-only state; the directory holding it is owner-only too.
    if open_private_directory(path.parent) is None:
        raise ValueError("database directory cannot traverse a symlink")
    with store_setup_lock(path):
        needs_backup = path.exists()
        connection = sqlite3.connect(path, timeout=busy_timeout_ms / 1_000)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
        try:
            before = current_version(connection)
            if 0 < before < oldest_version:
                raise StoreBelowFloorError(
                    "the session store was last opened by a version before 0.42.0 and this "
                    "version cannot read it: run `remote-agents upgrade --version v0.80.0`, let "
                    "it start once, then upgrade again; nothing was changed"
                )
            migrations = tuple(migrations)
            if any(version > before for version, _ in migrations) and needs_backup:
                _backup_connection(connection, backup_path(path))
            apply_migrations(connection, migrations)
            return connection
        except Exception:
            connection.close()
            raise


SETUP_LOCK_TIMEOUT_SECONDS = 120.0
"""How long a starter waits for another to finish setting the store up. Far beyond a migration
and backup of the owner's store (well under a second), so only a starter that is stuck -- a hung
home, a debugger -- makes the next one give up, with a reason rather than a silent hang."""

_SETUP_LOCK_POLL_SECONDS = 0.01


@contextmanager
def store_setup_lock(
    path: Path, *, timeout_seconds: float = SETUP_LOCK_TIMEOUT_SECONDS
) -> Iterator[None]:
    """Hold the one lock under which a store is created, backed up or migrated.

    Processes that start together each set the store up, and SQLite's write lock does not
    serialize that: the version is read before a migration's transaction begins, so a second
    starter re-applies what the first just applied ("table ... already exists"), and two
    backups race on one temporary file. The console starts four panes at once, and a fresh
    console lost one about one time in nine (measured 2026-11-14). Under this lock the second
    starter finds the store already at the head and only reads its version.

    The lock file sits beside the store, in the directory the caller has already vetted, and
    is never removed: removing it would let a third starter lock a new file while a second
    still holds the old one. Not reentrant: hold it around one setup step at a time.

    Bounded: a holder stuck for `timeout_seconds` makes this raise `TimeoutError` instead of
    blocking every later starter for ever, as SQLite's busy timeout bounded the wait before
    (v0.70.0 release review). A lock file that is a link is refused like a linked directory.
    """
    lock = path.with_name(path.name + ".lock")
    try:
        descriptor = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise ValueError("database lock cannot traverse a symlink") from None
        raise
    try:
        deadline = time.monotonic() + timeout_seconds
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"the store is being set up by another process and has been for "
                        f"{timeout_seconds:.0f} s; look for a stuck remote-agents process"
                    ) from None
                time.sleep(_SETUP_LOCK_POLL_SECONDS)
        yield
    finally:
        os.close(descriptor)


def backup_path(path: Path) -> Path:
    """Return the single recoverable snapshot path belonging to one state database."""
    return path.with_suffix(path.suffix + ".bak")


def restore_database(path: Path, backup: Path | None = None) -> None:
    """Atomically restore a verified backup after preserving unreadable database evidence.

    **Refuses to restore backwards over a newer schema.** `database_is_ready` means "at the
    newest schema *this binary* knows", not "healthy" — so a database migrated by a newer
    build reads as not-ready to an older one. Without the version check below, the sequence
    an operator is actually told to follow destroyed data: `doctor` reports the healthy
    newer database as unready, `docs/database-recovery.md` says the restore command "refuses
    to overwrite a healthy database" and gives the invocation, and the restore then moved the
    newer database aside as `.corrupt` and reinstated the pre-migration snapshot. Every
    session recorded since the upgrade disappeared, on a command documented as safe.

    Found by the Stage 4 gate's adversarial pass and reproduced end to end. The mechanism is
    generic rather than new — it has been reachable since the first migration — but this
    stage added migration 6 and hardened one column read against exactly the downgrade case
    while leaving the file-level path that eats the whole database.

    The refusal is deliberately narrow: it fires only when the live database is *ahead* of
    the backup, which is never a restore anyone wants and is always recoverable by running
    the newer build again.
    """
    source = backup_path(path) if backup is None else backup
    # The surface store versions on its own counter (BL-092), so every check below judges a
    # `ui.sqlite3` and its backup against `UI_MIGRATIONS`. The newer-schema comparison needs no
    # such choice: it compares the file with its own backup, two stores of the same kind.
    surface = path.name == ui_database_path(path).name
    migrations = UI_MIGRATIONS if surface else MIGRATIONS
    head = migrations[-1][0]
    # One schema behind is accepted and migrated forward (BL-129): the default `.bak` is the
    # snapshot `open_database` took just before a migration, so on the release that wrote it
    # it is exactly one behind. Two behind is refused rather than walked further, because a
    # long walk could run domain migration 14, which drops the UI tables with their rows
    # (`FIRST_SPLIT_VERSION`).
    version = _schema_version(source)
    if 0 < version < head - 1:
        raise ValueError(
            f"database backup is two or more schema versions behind "
            f"(v{version}; this release is v{head})"
        )
    if version not in (head - 1, head):
        raise ValueError("database backup is not a readable current schema")
    # A version number alone does not say which store a file is: an old domain store at
    # version 2 reads as a current UI store. Every domain store has `sessions` (migration 1)
    # and no UI store ever has, so that table decides the kind before anything is replaced.
    if _has_table(source, "sessions") == surface:
        kind = "the surface store (ui.sqlite3)" if surface else "the domain store"
        raise ValueError(f"database backup is not a backup of {kind}")
    if path.exists() and database_is_ready(path, migrations):
        raise ValueError("refusing to replace a healthy database")
    if path.exists() and _schema_version(path) > _schema_version(source):
        raise ValueError(
            "refusing to replace a database at a newer schema than the backup: run the "
            "build that created it, rather than restoring over it"
        )
    # The order is the safety argument. The copy is migrated in its temporary file first, so a
    # failing migration raises with the target and its sidecars exactly where they were;
    # preserving first would leave no store at all, publishing first a half-migrated one.
    # Never through `open_database`, which would write `.bak` again over the source.
    source_connection = _read_only_connection(source)
    try:
        temporary = _private_copy(source_connection, path)
    finally:
        source_connection.close()
    try:
        copy = sqlite3.connect(temporary)
        try:
            copy.execute("PRAGMA foreign_keys = ON")
            apply_migrations(copy, migrations)
        finally:
            copy.close()
        if path.exists():
            _preserve_corrupt_database(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    # A failure here leaves the migrated `.tmp` and no store, never a half-migrated one. A
    # re-run recovers: with `path` absent there is nothing to preserve, and the copy is rebuilt.
    os.replace(temporary, path)


def _backup_connection(source: sqlite3.Connection, destination: Path) -> None:
    """Use SQLite's online backup API and atomically publish only a complete snapshot."""
    os.replace(_private_copy(source, destination), destination)


def _private_copy(source: sqlite3.Connection, destination: Path) -> Path:
    """Copy `source` into an owner-only temporary file beside `destination`, and return it.

    Created 0600 before SQLite opens it, not narrowed afterwards: the UI store holds live
    callback tokens, and both its restored file and the `.bak` each upgrade writes used to be
    published at the process umask (0644 measured), world-readable until something else
    narrowed them -- and nothing ever narrowed the `.bak`.
    """
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    # Sidecars too: a journal left by a run killed mid-migration would read as hot to SQLite
    # and be replayed into the fresh copy.
    for leftover in (temporary, *(Path(f"{temporary}{s}") for s in ("-journal", "-wal", "-shm"))):
        leftover.unlink(missing_ok=True)
    os.close(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        target = sqlite3.connect(temporary)
        try:
            source.backup(target)
        finally:
            target.close()
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _preserve_corrupt_database(path: Path) -> None:
    """Move the database and any SQLite sidecars together before replacing it."""
    corrupt = path.with_suffix(path.suffix + ".corrupt")
    sources = (path, Path(f"{path}-wal"), Path(f"{path}-shm"))
    destinations = (corrupt, Path(f"{corrupt}-wal"), Path(f"{corrupt}-shm"))
    if any(destination.exists() for destination in destinations):
        raise FileExistsError("corrupt database evidence already exists")
    for source, destination in zip(sources, destinations, strict=True):
        if source.exists():
            os.replace(source, destination)


def _has_table(path: Path, table: str) -> bool:
    """Whether a readable database file carries `table`; False when it cannot be read."""
    try:
        connection = _read_only_connection(path)
        try:
            row = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
            ).fetchone()
            return row is not None
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        return False


def _read_only_connection(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def _schema_version(path: Path) -> int:
    """Read a database's recorded schema version, or -1 if it cannot be read at all.

    Separate from `database_is_ready` because the two ask different questions: that one asks
    "is this the schema I know", this one asks "which schema is it". An unreadable file
    answers -1 so a caller comparing versions treats it as older than anything, which is the
    direction that keeps the refusals above conservative.
    """
    if not path.is_file():
        return -1
    try:
        connection = _read_only_connection(path)
        try:
            return current_version(connection)
        finally:
            connection.close()
    except (OSError, sqlite3.Error, TypeError):
        return -1


def database_is_ready(path: Path, migrations: Sequence[tuple[int, str]] | None = None) -> bool:
    """Check an existing database is readable and at the head of `migrations`.

    The domain store and the UI store version independently (`UI_MIGRATIONS`), so the head a
    file is judged against is the list it is migrated by: a current UI store is not a current
    domain store, and the reverse (BL-092).

    `None` means the domain list, read from this module **when called**, not bound as a default:
    a default would freeze `MIGRATIONS` at import, and the rollback test reads it as a running
    older build by patching it."""
    head = (MIGRATIONS if migrations is None else migrations)[-1][0]
    if not path.is_file():
        return False
    try:
        connection = _read_only_connection(path)
        try:
            return current_version(connection) == head
        finally:
            connection.close()
    except (OSError, sqlite3.Error, TypeError):
        return False
