"""A domain store from before 0.42.0 is refused whole, before anything is written.

Until 0.42.0 the bot's own tables lived in the domain store. Migration 14 drops them, and the
code that first copied their rows into `ui.sqlite3` left with the 0.80.0 floor. So opening such
a store here would drop those rows and report success. It is refused with the way through
instead: 0.80.0 still carries the copy.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest

from remote_agents import bootstrap
from remote_agents.adapters.sqlite.database import (
    StoreBelowFloorError,
    backup_path,
    open_database,
    open_domain_database,
    open_ui_database,
    ui_database_path,
)
from remote_agents.adapters.sqlite.migrations import MIGRATIONS, UI_MIGRATIONS, current_version
from remote_agents.production import ProductionPaths

_HEAD = MIGRATIONS[-1][0]
_SESSION = "01234567-89ab-cdef-0123-456789abcdef"


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProductionPaths:
    """A disposable home, private as the service demands, with a config that names its store."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories(include_unit_directory=False)
    paths.config_path.write_text(
        f'[paths]\ndev_root = "{home}"\nregistry_path = "{home / "registry.yaml"}"\n'
        f'database_path = "{paths.database_path}"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\n"
        "activity_poll_seconds = 30\nactivity_quiet_polls = 3\n",
        encoding="utf-8",
    )
    paths.environment_path.write_text("", encoding="utf-8")
    paths.environment_path.chmod(0o600)
    return paths


def _store_at(path: Path, version: int) -> None:
    """A domain store as the release at `version` left it, with one row in a table it had."""
    connection = open_database(path, migrations=[m for m in MIGRATIONS if m[0] <= version])
    try:
        connection.execute(
            "INSERT INTO sessions(session_id, project_id, profile_id, display_identity, "
            "state, created_at) VALUES (?, 'p1', 'claude', 'Demo', 'running', ?)",
            (_SESSION, "2026-09-14T00:00:00+00:00"),
        )
        connection.commit()
    finally:
        connection.close()


def _files(directory: Path) -> dict[str, bytes]:
    """Everything beside the store and its bytes, except the lock every open takes."""
    return {
        entry.name: entry.read_bytes()
        for entry in directory.iterdir()
        if entry.is_file() and entry.suffix != ".lock"
    }


def _version(path: Path) -> int:
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return current_version(connection)
    finally:
        connection.close()


@pytest.mark.parametrize("version", range(1, 14))
def test_a_store_from_before_the_split_is_refused_and_nothing_is_written(
    paths: ProductionPaths, version: int
) -> None:
    """Every schema below the split, because a real host can have stopped at any of them."""
    _store_at(paths.database_path, version)
    before = _files(paths.database_path.parent)

    with pytest.raises(StoreBelowFloorError, match=r"0\.80\.0"):
        bootstrap._open_domain_store(paths, include_unit_directory=False)

    assert _files(paths.database_path.parent) == before, (
        "the refused store, or something beside it, was written"
    )


def test_a_read_only_store_from_before_the_split_is_refused_with_the_same_sentence(
    paths: ProductionPaths,
) -> None:
    """The version is read, not written, so a file nobody may write still gets the reason."""
    _store_at(paths.database_path, 13)
    paths.database_path.chmod(0o400)

    with pytest.raises(StoreBelowFloorError, match=r"0\.80\.0"):
        bootstrap._open_domain_store(paths, include_unit_directory=False)

    assert paths.database_path.stat().st_mode & 0o777 == 0o400


def test_nothing_is_written_through_a_symlinked_state_folder(tmp_path: Path) -> None:
    """The folder's own guard answers, not the floor, and leaves what the link points at alone."""
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    _store_at(real / "sessions.sqlite3", 13)
    before = _files(real)
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        open_domain_database(linked / "sessions.sqlite3")

    assert _files(real) == before


def test_the_plain_command_asks_the_real_composer_before_it_builds(
    paths: ProductionPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Nothing injected but the composer, so the check the owner's command makes is the one run."""

    class NoConsole:
        async def exists(self) -> bool:
            return False

        async def ensure(self) -> bool:
            pytest.fail("the console was built over a store no pane can open")

        async def show_projects(self) -> None:
            pytest.fail("a console that was not built was arranged")

    _store_at(paths.database_path, 13)
    monkeypatch.setattr(bootstrap, "_console_composer", NoConsole)

    assert bootstrap._enter_console(environment={}) == 1
    assert "0.80.0" in capsys.readouterr().err


async def _no_console() -> bool:
    return False


async def _a_console() -> bool:
    return True


@pytest.mark.parametrize("fault", ("an old store", "no config"))
def test_the_console_is_not_built_over_a_state_no_pane_can_start_on(
    paths: ProductionPaths, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    """Every pane would print its reason and leave, and tmux closes over it within a second."""
    if fault == "no config":
        paths.config_path.unlink()
    else:
        _store_at(paths.database_path, 13)

    async def _built() -> bool:
        pytest.fail("the console was built, and its panes take the reason with them")

    code = bootstrap._enter_console(
        environment={},
        console_exists=_no_console,
        ensure_console=_built,
        exec_argv=lambda program, argv: pytest.fail("attached to a console with no panes"),
    )

    assert code == 1
    said = capsys.readouterr().err
    assert ("0.80.0" if fault == "an old store" else "cannot read configuration") in said


def test_a_console_already_standing_is_entered_whatever_the_state_says(
    paths: ProductionPaths,
) -> None:
    """Its panes are running, and it is how the owner reaches the sessions in it."""
    paths.config_path.unlink()
    entered: list[str] = []

    code = bootstrap._enter_console(
        environment={},
        console_exists=_a_console,
        ensure_console=_a_console,
        exec_argv=lambda program, argv: entered.append(program),
    )

    assert (code, entered) == (0, ["tmux"])


def test_a_sound_state_builds_the_console(paths: ProductionPaths) -> None:
    entered: list[str] = []

    code = bootstrap._enter_console(
        environment={},
        console_exists=_no_console,
        ensure_console=_a_console,
        exec_argv=lambda program, argv: entered.append(program),
    )

    assert (code, entered) == (0, ["tmux"])


@pytest.mark.parametrize("version", range(14, _HEAD))
def test_every_store_from_the_split_on_still_migrates(paths: ProductionPaths, version: int) -> None:
    """The floor refuses what cannot be read whole, and nothing else."""
    _store_at(paths.database_path, version)

    bootstrap._open_domain_store(paths, include_unit_directory=False).close()

    assert _version(paths.database_path) == _HEAD
    assert _version(backup_path(paths.database_path)) == version


def test_a_current_store_opens_with_no_extra_step(paths: ProductionPaths) -> None:
    """No backup, no second file and no write: a start on a current store only reads it."""
    _store_at(paths.database_path, _HEAD)
    before = _files(paths.database_path.parent)

    bootstrap._open_domain_store(paths, include_unit_directory=False).close()

    assert _files(paths.database_path.parent) == before


def test_a_missing_store_is_created_at_the_current_schema(paths: ProductionPaths) -> None:
    assert not paths.database_path.exists()

    bootstrap._open_domain_store(paths, include_unit_directory=False).close()

    assert _version(paths.database_path) == _HEAD
    assert paths.database_path.stat().st_mode & 0o777 == 0o600
    assert not backup_path(paths.database_path).exists()


@pytest.mark.parametrize("stopped_at", (2, 7, 13, _HEAD))
def test_a_first_setup_that_stops_partway_is_set_up_by_the_next_start(
    paths: ProductionPaths, stopped_at: int
) -> None:
    """A full disk or a kill during a new install is not an old store, and must not be told so.

    Setting a store up is one transaction, so what stops it leaves no version between nothing
    and the current one, and a version below the floor can only come from an old release.
    """
    broken = (stopped_at, "CREATE TABLE broken (")
    with pytest.raises((sqlite3.Error, ValueError)):
        open_domain_database(
            paths.database_path, migrations=(*MIGRATIONS[: stopped_at - 1], broken)
        )
    assert _version(paths.database_path) == 0

    bootstrap._open_domain_store(paths, include_unit_directory=False).close()

    assert _version(paths.database_path) == _HEAD


def test_a_first_setup_stopped_before_its_first_version_is_set_up_by_the_next_start(
    paths: ProductionPaths,
) -> None:
    """The version table is committed before its one row, so a stop can leave it with none."""
    connection = sqlite3.connect(paths.database_path)
    connection.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    connection.commit()
    connection.close()

    bootstrap._open_domain_store(paths, include_unit_directory=False).close()

    assert _version(paths.database_path) == _HEAD


def test_the_floor_is_the_domain_stores_alone(tmp_path: Path) -> None:
    """The UI store counts its own versions from 1, so the same numbers mean nothing there."""
    path = ui_database_path(tmp_path / "sessions.sqlite3")
    open_database(path, migrations=UI_MIGRATIONS[:1]).close()

    open_ui_database(path).close()

    assert _version(path) == UI_MIGRATIONS[-1][0]


def _serve(paths: ProductionPaths) -> int:
    async def never(*_arguments: object) -> None:
        raise AssertionError("the bot was started on a store the service cannot read")

    return bootstrap.main(["serve", "--config", str(paths.config_path)], serve_runner=never)


def _surface(paths: ProductionPaths) -> int:
    def never(_context: object) -> None:
        raise AssertionError("a surface was started on a store it cannot read")

    return bootstrap._run_surface(paths.config_path, never, "the sessions pane")


def _history(paths: ProductionPaths) -> int:
    return bootstrap.main(["doctor", "--config", str(paths.config_path), "--history", _SESSION])


@pytest.mark.parametrize("entry_point", (_serve, _surface, _history))
def test_every_command_that_opens_the_store_says_so_in_one_sentence(
    paths: ProductionPaths,
    capsys: pytest.CaptureFixture[str],
    entry_point: Callable[[ProductionPaths], int],
) -> None:
    """The owner reads this in the journal or a pane, where a traceback buries the way out."""
    _store_at(paths.database_path, 13)

    status = entry_point(paths)

    error = capsys.readouterr().err.strip()
    assert status == 1
    assert len(error.splitlines()) == 1, error
    assert "before 0.42.0" in error and "0.80.0" in error
    assert not ui_database_path(paths.database_path).exists()
