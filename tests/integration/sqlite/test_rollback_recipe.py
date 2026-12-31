"""The rollback commands in `docs/database-recovery.md`, read out of the guide and run."""

from __future__ import annotations

import re
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS, current_version

_GUIDE = Path(__file__).resolve().parents[3] / "docs" / "database-recovery.md"
_HEADING = "## Rolling back below 7.2.0, 0.103.0 or 0.100.0"
_NEWEST = MIGRATIONS[-1][0]
_WHEN = "2026-12-29T00:00:00+00:00"


def _recipe(target: int) -> str:
    """The guide's own commands for one target: every block that touches the store."""
    text = _GUIDE.read_text(encoding="utf-8")
    assert _HEADING in text, "the guide has no rollback section"
    section = text.split(_HEADING, 1)[1].split("\n## ", 1)[0]
    blocks = [
        block
        for block in re.findall(r"```bash\n(.*?)```", section, re.S)
        if "sessions.sqlite3" in block
    ]
    assert blocks, "the guide's rollback section has no commands"
    commands = "\n".join(blocks)
    assert "python3 - 29 " in commands, "the guide names the target on its command line"
    return commands.replace("python3 - 29 ", f"python3 - {target} ")


def _run(home: Path, target: int = 29, before: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", before + _recipe(target)],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _store(home: Path) -> Path:
    path = home / ".local/state/remote-agents/sessions.sqlite3"
    path.parent.mkdir(parents=True)
    with closing(open_database(path)) as connection, connection:
        assert current_version(connection) == _NEWEST
        connection.execute(
            """INSERT INTO sessions(session_id, project_id, profile_id, display_identity, state,
                   created_at) VALUES ('one', 'p', 'claude', '{}', 'ended', ?)""",
            (_WHEN,),
        )
        connection.execute(
            """INSERT INTO session_permission_state(session_id, requested, updated_at,
                   model_decided) VALUES ('one', 'ask', ?, 0)""",
            (_WHEN,),
        )
        connection.execute(
            """INSERT INTO agent_activity(session_id, kind, detail, confidence, observed_at, exact)
               VALUES ('one', 'completed', 'a turn', 'reported', ?, 1)""",
            (_WHEN,),
        )
    return path


def _columns(path: Path, table: str) -> set[str]:
    with closing(sqlite3.connect(path)) as connection:
        return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def _version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as connection:
        return current_version(connection)


@pytest.mark.parametrize("target", [29, 30, 31])
def test_a_rolled_back_store_migrates_up_again_with_its_rows(tmp_path: Path, target: int) -> None:
    path = _store(tmp_path)

    done = _run(tmp_path, target)

    assert done.returncode == 0, done.stdout + done.stderr
    assert _version(path) == target
    assert "background" not in _columns(path, "agent_activity")
    assert ("model_decided" in _columns(path, "session_permission_state")) is (target >= 31)
    assert ("exact" in _columns(path, "agent_activity")) is (target >= 30)
    copy = tmp_path / "sessions.sqlite3.before-rollback"
    assert _version(copy) == _NEWEST
    assert copy.stat().st_mode & 0o077 == 0, "the copy holds what the private store holds"

    with closing(open_database(path)) as connection:
        assert current_version(connection) == _NEWEST
        assert connection.execute(
            "SELECT session_id, requested FROM session_permission_state"
        ).fetchall() == [("one", "ask")]
        assert connection.execute("SELECT session_id, detail FROM agent_activity").fetchall() == [
            ("one", "a turn")
        ]


def test_a_file_already_at_the_backups_name_survives_and_stops_the_rollback(
    tmp_path: Path,
) -> None:
    path = _store(tmp_path)
    earlier = tmp_path / "sessions.sqlite3.before-rollback"
    earlier.write_bytes(b"an earlier copy")

    done = _run(tmp_path)

    assert done.returncode != 0
    assert "before-rollback" in done.stderr and "Traceback" not in done.stderr
    assert earlier.read_bytes() == b"an earlier copy"
    assert _version(path) == _NEWEST, "nothing is dropped without a copy"


def test_a_missing_store_stops_the_guide_before_any_change(tmp_path: Path) -> None:
    done = _run(tmp_path)

    assert done.returncode != 0
    assert "no store at" in done.stderr
    # Not an empty home: macOS keeps its Python's cache there, a `sqlite3` folder in it.
    left = [path for path in tmp_path.rglob("*") if path.name.startswith("sessions.sqlite3")]
    assert left == [], "neither a copy nor a new store is left"
    assert not (tmp_path / ".local").exists()


def test_a_store_at_a_schema_the_guide_does_not_know_is_left_alone(tmp_path: Path) -> None:
    path = _store(tmp_path)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE schema_version SET version = 99")

    done = _run(tmp_path)

    assert done.returncode != 0
    assert "99" in done.stderr and "Traceback" not in done.stderr
    assert not (tmp_path / "sessions.sqlite3.before-rollback").exists()
    assert "model_decided" in _columns(path, "session_permission_state")


def test_a_copy_that_could_not_be_finished_is_removed(tmp_path: Path) -> None:
    path = _store(tmp_path)

    done = _run(tmp_path, before="ulimit -f 8\n")

    assert done.returncode != 0
    assert "copy" in done.stderr and "nothing was changed" in done.stderr
    assert not (tmp_path / "sessions.sqlite3.before-rollback").exists()
    assert _version(path) == _NEWEST


def test_the_guide_removes_what_an_older_release_refuses_in_the_config() -> None:
    """0.102.x refuses a config with either table, and then nothing starts."""
    section = _GUIDE.read_text(encoding="utf-8").split(_HEADING, 1)[1].split("\n## ", 1)[0]
    before_the_install = section.split("Install the older release", 1)[0]
    assert "`[models]`" in before_the_install and "`[efforts]`" in before_the_install
    assert "operator-runbook.md#" in section, "the other steps of a rollback are in the runbook"


def test_the_guide_covers_every_schema_down_to_its_oldest_target() -> None:
    """A new migration must be added to the guide's list before it ships."""
    assert f"NEWEST = {_NEWEST}" in _recipe(29)
