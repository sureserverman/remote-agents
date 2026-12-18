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


async def _tick_the_passes(composition) -> None:
    """One tick of each pass below, driven by hand, as no `serve` loop runs here.

    Through `serve`'s own one-pass helpers where it has them (reconcile with its server sweep,
    the activity pass, the waiting-message check, the outcome prune); the others by the method
    their loop calls. The restart pass runs once at start, not on a clock, so only its
    snapshot is taken. Not ticked: the usage-record sweep and the channels' watches."""
    from remote_agents.composition.service import (
        _check_waiting_turns_once,
        _prune_limit_stop_outcomes_once,
        _reconcile_quietly,
        _watch_activity_once,
    )

    await _reconcile_quietly(composition)
    await _watch_activity_once(composition)
    await _check_waiting_turns_once(composition)
    await _prune_limit_stop_outcomes_once(composition)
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


async def test_with_no_channel_the_passes_tick_and_a_store_change_completes(engine) -> None:
    composition = engine()

    assert composition.channels.channels == ()
    await _tick_the_passes(composition)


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


async def test_the_lift_pass_retires_and_amends_a_line_in_every_channel(engine) -> None:
    """The limit-lift pass's three calls about a stop's line -- retire, settled, amend -- reach
    every channel through the fan-out, with the stop's session, `LIMIT_REACHED`, the stop's
    instant and the note. Red if `compose_service` reverts to one channel, drops the note or
    names another kind."""
    from remote_agents.ports.agent_activity import ActivityKind
    from remote_agents.ports.limit_stop_outcomes import LimitStop

    first, second = RecordingChannel(name="first"), RecordingChannel(name="second")
    composition = engine(lambda parts: first, lambda parts: second)
    watcher = composition.limit_lift_watcher
    stopped = datetime(2026, 12, 18, 9, 30, tzinfo=UTC)
    stop = LimitStop("session-1", stopped, None, stopped.isoformat())  # type: ignore[arg-type]

    assert await watcher._retire(stop) is True  # noqa: SLF001
    assert await watcher._resume.settled(stop) is True  # noqa: SLF001
    assert await watcher._resume.amend(stop, "busy") is True  # noqa: SLF001

    expected = [
        ("session-1", ActivityKind.LIMIT_REACHED, stopped, None),
        ("session-1", ActivityKind.LIMIT_REACHED, stopped, "busy"),
    ]
    assert first.retired == expected
    assert second.retired == expected
    assert first.settled == second.settled == [("session-1", ActivityKind.LIMIT_REACHED, stopped)]


async def test_serve_with_no_channel_refuses_at_once_and_says_why(engine) -> None:
    """With no channel, `OwnerChannels.run` has nothing to wait on, so `serve` used to return
    at once, run no pass, log nothing and exit 0 -- a service systemd would leave stopped with
    no word in the journal. It refuses instead, before any pass starts. Red if it returns."""
    from remote_agents.composition.service import _serve_with_reconciliation

    composition = engine()

    with pytest.raises(ValueError, match="no owner channel"):
        await _serve_with_reconciliation(composition, 3600)
