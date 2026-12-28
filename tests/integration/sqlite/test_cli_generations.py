"""The CLI generation a `cursor-agent` session was verified to run (migration 29).

Its own table, never a field on `sessions` (DEC-115's reason), immutable once written, and
additive: a row from before the migration has no generation and reads as unverified.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from remote_agents.adapters.agents.cursor.generation import GROK as GROK_PROGRAM
from remote_agents.adapters.sqlite.cli_generations import (
    SQLiteCliGenerations,
    generation_from_row,
)
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS, apply_migrations, current_version
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.domain.cli_generation import CliGeneration, GenerationSource
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)


def _record(session_id: SessionId, profile: str = "cursor-agent") -> SessionRecord:
    return SessionRecord(
        session_id,
        ProjectId("opaque-editor"),
        ProfileId(profile),
        SessionDisplayIdentity("opaque-editor", profile, "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


def _insert_raw(connection: sqlite3.Connection, session_id: SessionId) -> None:
    with connection:
        connection.execute(
            "INSERT INTO sessions(session_id, project_id, profile_id, display_identity, state,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                str(session_id),
                "opaque-editor",
                "cursor-agent",
                "opaque-editor · cursor-agent · regular · #1",
                SessionState.RUNNING.value,
                datetime.now(UTC).isoformat(),
            ),
        )


def test_migration_29_adds_the_generation_table(tmp_path) -> None:
    path = tmp_path / "sessions.sqlite3"
    before = open_database(path, migrations=MIGRATIONS[:28])
    assert current_version(before) == 28
    before.close()

    connection = open_database(path, migrations=MIGRATIONS[:29])

    assert current_version(connection) == 29
    assert connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'session_cli_generations'"
    ).fetchone()


async def test_a_bound_generation_is_read_back_and_carried_on_the_record(tmp_path) -> None:
    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    generations = SQLiteCliGenerations(connection)
    grok, unread = SessionId.new(), SessionId.new()
    await store.save(_record(grok))
    await store.save(_record(unread))

    assert await generations.bind(grok, GROK_PROGRAM, GenerationSource.LAUNCH) == GROK_PROGRAM

    assert await generations.generation_of(grok) == GROK_PROGRAM
    got = await store.get(grok)
    assert got is not None and got.cli_generation == GROK_PROGRAM
    listed = {record.session_id: record.cli_generation for record in await store.list()}
    assert listed == {grok: GROK_PROGRAM, unread: None}


async def test_a_second_bind_never_replaces_the_first(tmp_path) -> None:
    """A pane's program cannot change, so a later, different reading is not believed: a pane
    stored as `cursor` before 0.89.0 stays unverified, and never gets Grok's keys."""
    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    generations = SQLiteCliGenerations(connection)
    session_id = SessionId.new()
    await store.save(_record(session_id))
    await generations.bind(session_id, CliGeneration("cursor"), GenerationSource.LAUNCH)

    kept = await generations.bind(session_id, GROK_PROGRAM, GenerationSource.RECOVERED)

    assert kept is None
    assert await generations.generation_of(session_id) is None
    stored = connection.execute("SELECT generation FROM session_cli_generations").fetchall()
    assert [row[0] for row in stored] == ["cursor"]


@pytest.mark.parametrize(("stored", "warned"), [("cursor", False), ("vim", True)])
def test_a_row_from_before_the_older_program_was_retired_is_read_quietly(
    caplog, stored, warned
) -> None:
    """Every ended session of the older program keeps its row, and every pass lists them all: a
    warning each would fill the journal for good. A value nothing ever wrote is still named."""
    with caplog.at_level("WARNING"):
        assert generation_from_row(stored, "cursor-agent") is None

    assert bool(caplog.records) is warned


def test_the_table_refuses_an_update_and_an_unknown_value(tmp_path) -> None:
    connection = open_database(tmp_path / "sessions.sqlite3")
    session_id = SessionId.new()
    _insert_raw(connection, session_id)
    with connection:
        connection.execute(
            "INSERT INTO session_cli_generations(session_id, generation, source)"
            " VALUES (?, 'cursor', 'launch')",
            (str(session_id),),
        )

    with pytest.raises(sqlite3.IntegrityError), connection:
        connection.execute(
            "UPDATE session_cli_generations SET generation = 'grok' WHERE session_id = ?",
            (str(session_id),),
        )
    other = SessionId.new()
    _insert_raw(connection, other)
    with pytest.raises(sqlite3.IntegrityError), connection:
        connection.execute(
            "INSERT INTO session_cli_generations(session_id, generation, source)"
            " VALUES (?, 'cursor-next', 'launch')",
            (str(other),),
        )


async def test_a_row_written_before_the_migration_reads_as_unverified(tmp_path) -> None:
    path = tmp_path / "sessions.sqlite3"
    session_id = SessionId.new()
    old = open_database(path, migrations=MIGRATIONS[:28])
    _insert_raw(old, session_id)
    old.close()

    connection = open_database(path)

    got = await SQLiteSessionStore(connection).get(session_id)
    assert got is not None and got.cli_generation is None
    assert await SQLiteCliGenerations(connection).generation_of(session_id) is None


async def test_the_previous_release_still_reads_a_migrated_store(tmp_path) -> None:
    """Rollback: the build before this one knows 29 migrations and never names `exact`."""
    path = tmp_path / "sessions.sqlite3"
    connection = open_database(path)
    session_id = SessionId.new()
    await SQLiteSessionStore(connection).save(_record(session_id))
    await SQLiteCliGenerations(connection).bind(session_id, GROK_PROGRAM, GenerationSource.LAUNCH)
    connection.close()

    rolled_back = sqlite3.connect(path)
    apply_migrations(rolled_back, MIGRATIONS[:29])
    row = rolled_back.execute(
        "SELECT session_id, profile_id, state FROM sessions WHERE session_id = ?",
        (str(session_id),),
    ).fetchone()

    assert row == (str(session_id), "cursor-agent", SessionState.RUNNING.value)
    assert current_version(rolled_back) == len(MIGRATIONS), (
        "the older build leaves the newer schema alone"
    )
    # Its own insert names no `exact` column and still lands, reading back as no claim.
    rolled_back.execute(
        "INSERT INTO agent_activity(session_id, kind, detail, confidence, observed_at)"
        " VALUES (?, 'completed', NULL, 'reported', '2026-12-26T09:00:00+00:00')",
        (str(session_id),),
    )
    rolled_back.commit()
    assert rolled_back.execute(
        "SELECT exact FROM agent_activity WHERE session_id = ?", (str(session_id),)
    ).fetchall() == [(None,)]


async def test_a_value_this_build_does_not_know_reads_as_unverified(tmp_path) -> None:
    """A downgraded or hand-edited row fails closed rather than costing every session."""
    connection = open_database(tmp_path / "sessions.sqlite3")
    session_id = SessionId.new()
    _insert_raw(connection, session_id)
    connection.execute("DROP TRIGGER session_cli_generations_immutable")
    connection.execute("CREATE TABLE loose AS SELECT * FROM session_cli_generations WHERE 0")
    connection.execute("DROP TABLE session_cli_generations")
    connection.execute("ALTER TABLE loose RENAME TO session_cli_generations")
    with connection:
        connection.execute(
            "INSERT INTO session_cli_generations(session_id, generation, source)"
            " VALUES (?, 'grok-3', 'launch')",
            (str(session_id),),
        )

    got = await SQLiteSessionStore(connection).get(session_id)
    assert got is not None and got.cli_generation is None
    assert await SQLiteCliGenerations(connection).generation_of(session_id) is None


async def test_every_positional_rebuild_in_the_store_keeps_the_generation(tmp_path) -> None:
    """`record_event`, `set_label` and `set_remote_control_state` rebuild the record by
    position; an appended field is exactly what such a rebuild drops (`grep -n
    'SessionRecord(' src/remote_agents/adapters/sqlite/session_store.py`)."""
    from remote_agents.domain.remote_control import RemoteControlState
    from remote_agents.domain.state_machine import LifecycleEvent

    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    session_id = SessionId.new()
    record = _record(session_id)
    await store.save(
        SessionRecord(
            record.session_id,
            record.project_id,
            record.profile_id,
            record.display,
            SessionState.STARTING,
            record.created_at,
        )
    )
    await SQLiteCliGenerations(connection).bind(session_id, GROK_PROGRAM, GenerationSource.LAUNCH)

    assert (
        await store.record_event(session_id, LifecycleEvent.READY)
    ).cli_generation == GROK_PROGRAM
    assert (await store.set_label(session_id, "canary")).cli_generation == GROK_PROGRAM
    assert (
        await store.set_remote_control_state(session_id, RemoteControlState.UNKNOWN)
    ).cli_generation == GROK_PROGRAM


def test_migration_29_is_frozen_as_production_applied_it() -> None:
    """Production ran migration 29 on 2026-12-08, before release (a Stage 2 drill's console
    panes inherited the real HOME). The owner kept it: a database already at 29 never runs
    this SQL again, so any change here would never reach it. Change the table with
    migration 30 instead."""
    import hashlib

    from remote_agents.adapters.sqlite.migrations import MIGRATIONS

    version, sql = next(m for m in MIGRATIONS if m[0] == 29)
    assert version == 29
    assert hashlib.sha256(sql.encode()).hexdigest() == (
        "4d141afec0f171cc9abecc6a31c642c80bfb8c278b38c179d03a16c0ef5f76bc"
    )


def test_the_previous_release_reads_a_migrated_database_as_not_at_its_head(tmp_path) -> None:
    """v0.79.1 keeps serving a schema-29 database, but its `doctor` and three diagnostics call
    it not ready, and its restore refuses an older backup (Stage 2 review, pass B). Expected
    during cutover and after a rollback, not a fault."""
    from remote_agents.adapters.sqlite.database import database_is_ready, open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS

    path = tmp_path / "sessions.sqlite3"
    open_database(path).close()

    assert database_is_ready(path)
    assert not database_is_ready(path, MIGRATIONS[:28])


async def test_renaming_a_grok_session_stores_the_profile_id_not_the_shown_name(tmp_path) -> None:
    """The row shows `grok`, but only the display changes (owner's ruling, 2026-12-11): a
    rename must not write the shown token into `display_identity` (v0.81.1 release review)."""
    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    session_id = SessionId.new()
    await store.save(_record(session_id))
    await SQLiteCliGenerations(connection).bind(session_id, GROK_PROGRAM, GenerationSource.LAUNCH)

    renamed = await store.set_label(session_id, "night-run")

    assert renamed.display.rendered == "opaque-editor · grok · regular · #1 · night-run"
    (stored,) = connection.execute(
        "SELECT display_identity FROM sessions WHERE session_id = ?", (str(session_id),)
    ).fetchone()
    assert stored == "opaque-editor · cursor-agent · regular · #1 · night-run"
