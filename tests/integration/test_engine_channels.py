"""The engine composed with no channel and with two (ARCH-08, Sub-plan 1 Task 3.2).

Composed over a temporary home, the real stores and a tmux runner that answers every call with
nothing: no bot token, no tmux server, no agent binary. `_resolve_profile_executable` finds no
agent, so nothing is probed and the screen check finds nothing installed.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest
from owner_channels import RecordingChannel

from remote_agents.application.schedules import MISSED_GRACE, FireOutcome, FireReport
from remote_agents.domain.models import ProfileId, ProjectId
from remote_agents.ports.schedules import Repeat, Schedule


class _SilentRunner:
    """Every tmux call answers empty: no server, no panes, and no process started."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        self.calls: list[tuple[str, ...]] = []

    async def run(self, *argv: str) -> str:
        self.calls.append(argv)
        return ""

    async def feed(self, data: str, *argv: str) -> str:
        self.calls.append(argv)
        return ""


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """`compose(*builders)` -> the composition; closes its stores afterwards."""
    from remote_agents.adapters.sqlite.database import (
        open_database,
        open_ui_database,
        ui_database_path,
    )
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.composition import service, tui
    from remote_agents.config import AppConfig
    from remote_agents.production import ProductionPaths

    started: list[object] = []

    def no_process(*args: object, **kwargs: object):
        started.append(args)
        raise AssertionError(f"the engine test started a process: {args[:3]}")

    # Recorded as well as refused: a pass that catches the refusal must still fail the test.
    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_process)
    monkeypatch.setattr(subprocess, "Popen", no_process)
    monkeypatch.setattr(tui, "AsyncTmuxRunner", _SilentRunner)
    monkeypatch.setattr(tui, "_resolve_profile_executable", lambda executable, home: None)
    monkeypatch.setattr(service, "_resolve_profile_executable", lambda executable, home: None)
    home = tmp_path / "home"
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories()
    (home / "dev").mkdir()
    config = AppConfig(home / "dev", home / "registry.yaml", paths.database_path, 40, 10, 30)
    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    ui = open_ui_database(ui_database_path(paths.database_path))

    def compose(*builders):
        return service.compose_service(
            config, connection, paths, ui_connection=ui, channels=builders
        )

    compose.connection = connection  # type: ignore[attr-defined]
    yield compose
    connection.close()
    ui.close()
    assert started == [], f"a process was started: {started}"


async def _tick_every_pass(composition) -> None:
    """One tick of each pass `compose_service` wires, by the entry point `serve` uses."""
    from remote_agents.composition.service import _watch_activity_once

    observations = await composition.terminal.managed_observations()
    await composition.reconciler.reconcile(observations)
    await _watch_activity_once(composition)
    await composition.schedule_pass.run()
    await composition.thread_binder.run_once()
    await composition.permission_apply.run_once()
    if composition.rollover_pass is not None:
        await composition.rollover_pass.run_once()
    await composition.screen_check_pass.run_once()
    await composition.limit_lift_watcher.pass_once()
    await composition.worktree_cleanup.pass_once()
    if composition.restart_resume is not None:
        await composition.restart_resume.snapshot()
    await composition.channels.store_changed()
    await composition.channels.flush()


async def test_with_no_channel_every_pass_ticks_and_a_store_change_completes(engine) -> None:
    composition = engine()

    assert composition.channels.channels == ()
    await _tick_every_pass(composition)


async def _missed_schedule(connection) -> None:
    from remote_agents.adapters.sqlite.schedule_store import SQLiteScheduleStore

    now = datetime.now(UTC)
    await SQLiteScheduleStore(connection).add(
        Schedule(
            id="s1",
            project_id=ProjectId("project"),
            profile_id=ProfileId("claude"),
            prompt="say hello",
            when=Repeat.weekdays(time(9, 0)),
            paused=False,
            # Past its grace, so the fire is MISSED and nothing is launched.
            next_fire_at=now - MISSED_GRACE - timedelta(minutes=5),
            created_at=now - timedelta(days=1),
        )
    )


async def test_two_channels_each_get_the_one_fire_report_and_share_one_backend(engine) -> None:
    built: dict[str, object] = {}

    def builder(name: str):
        def build(parts):
            built[name] = parts.backend
            return RecordingChannel(name=name)

        return build

    composition = engine(builder("first"), builder("second"))
    await _missed_schedule(engine.connection)

    await composition.schedule_pass.run()

    first, second = composition.channels.channels
    for channel in (first, second):
        reports = [n for n in channel.notices if isinstance(n, FireReport)]
        assert [r.outcome for r in reports] == [FireOutcome.MISSED], channel.name
    assert built["first"] is built["second"] is composition.backend


async def test_a_channel_that_raises_on_the_report_leaves_the_other_its_copy(
    engine, caplog: pytest.LogCaptureFixture
) -> None:
    async def refuse(notice) -> None:
        raise RuntimeError("the first channel refused")

    composition = engine(
        lambda parts: RecordingChannel(name="first", notify=refuse),
        lambda parts: RecordingChannel(name="second"),
    )
    await _missed_schedule(engine.connection)

    with caplog.at_level(logging.ERROR, logger="remote_agents.application.owner_channel"):
        await composition.schedule_pass.run()

    _, second = composition.channels.channels
    assert [type(n) for n in second.notices] == [FireReport]
    lines = [r for r in caplog.records if r.name == "remote_agents.application.owner_channel"]
    assert len(lines) == 1 and "first" in lines[0].getMessage()
