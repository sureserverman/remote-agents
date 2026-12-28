"""Restart, outage, duplicate-delivery, and shutdown resilience at real local boundaries."""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from test_terminal_launch import STARTUP_BUDGET, make_terminal

from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.runtime import LaunchProfile, TmuxTerminal
from remote_agents.application.commands import GracefulStopCommand, InspectQuery, LaunchCommand
from remote_agents.application.reconcile import ReconciliationService
from remote_agents.application.services import SessionService
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)


def _record(session_id: SessionId, state: SessionState, sequence: int) -> SessionRecord:
    return SessionRecord(
        session_id,
        ProjectId("opaque-editor"),
        ProfileId("fake"),
        SessionDisplayIdentity("opaque-editor", "fake", "regular", sequence),
        state,
        datetime.now(UTC),
    )


async def test_restart_reconciles_launch_running_stop_requested_and_preserved_states(
    tmp_path: Path,
) -> None:
    """A fresh reconciler recovers every persisted state from the isolated tmux evidence."""
    terminal, gateway = make_terminal(tmp_path, timeout=STARTUP_BUDGET)
    database_path = tmp_path / "sessions.sqlite3"
    store = SQLiteSessionStore(open_database(database_path))
    starting, running, stopping, preserved = (SessionId.new() for _ in range(4))
    try:
        for sequence, (session_id, state) in enumerate(
            (
                (starting, SessionState.STARTING),
                (running, SessionState.RUNNING),
                (stopping, SessionState.STOP_REQUESTED),
                (preserved, SessionState.PRESERVED),
            ),
            start=1,
        ):
            assert (
                await terminal.launch(session_id, ProjectId("opaque-editor"), ProfileId("fake"))
            ).live
            if state is SessionState.PRESERVED:
                assert (await terminal.graceful_stop(session_id, ProfileId("fake"))).preserved
            await store.save(_record(session_id, state, sequence))

        restarted_store = SQLiteSessionStore(open_database(database_path))
        results = await ReconciliationService(restarted_store, settle_after=timedelta(0)).reconcile(
            await terminal.managed_observations()
        )

        assert {item.session_id: item.state for item in results} == {
            starting: SessionState.RUNNING,
            running: SessionState.RUNNING,
            stopping: SessionState.RUNNING,
            preserved: SessionState.PRESERVED,
        }
        assert (await restarted_store.get(starting)).state is SessionState.RUNNING
        assert (await restarted_store.get(stopping)).state is SessionState.RUNNING
        assert (await restarted_store.get(preserved)).state is SessionState.PRESERVED
    finally:
        for session_id in (starting, running, stopping, preserved):
            try:
                await gateway.destroy(session_id)
            except RuntimeError:
                pass


async def test_restart_can_gracefully_stop_a_running_managed_session(tmp_path: Path) -> None:
    """Restart recovery must retain profile-owned stop behavior, not only inspection."""
    terminal, gateway = make_terminal(tmp_path, timeout=STARTUP_BUDGET)
    database_path = tmp_path / "sessions.sqlite3"
    store = SQLiteSessionStore(open_database(database_path))
    service = SessionService(store, terminal)
    command = LaunchCommand(ProjectId("opaque-editor"), ProfileId("fake"), "restart-stop")
    record = None
    try:
        record = (await service.launch(command)).record
        assert record.state is SessionState.RUNNING

        restarted = TmuxTerminal(
            gateway,
            {ProjectId("opaque-editor"): tmp_path},
            {
                ProfileId("fake"): LaunchProfile(
                    sys.executable,
                    (sys.executable, str(tmp_path / "fake_agent.py"), "ready"),
                    {"PATH": os.environ["PATH"]},
                    "READY",
                )
            },
            startup_timeout=STARTUP_BUDGET,
        )
        stopped = await SessionService(
            SQLiteSessionStore(open_database(database_path)), restarted
        ).graceful_stop(GracefulStopCommand(record.session_id, record.profile_id))

        assert stopped.preserved
        assert (await store.get(record.session_id)).state is SessionState.ENDED
    finally:
        if record is not None:
            try:
                await gateway.destroy(record.session_id)
            except RuntimeError:
                pass


async def test_duplicate_launch_delivery_creates_one_real_session(tmp_path: Path) -> None:
    terminal, gateway = make_terminal(tmp_path, timeout=STARTUP_BUDGET)
    store = SQLiteSessionStore(open_database(tmp_path / "sessions.sqlite3"))
    service = SessionService(store, terminal)
    command = LaunchCommand(ProjectId("opaque-editor"), ProfileId("fake"), "duplicate-update")
    try:
        first, second = await asyncio.gather(
            service.launch(command), service.launch(command), return_exceptions=True
        )

        records = await service.list_sessions()
        assert sum(not isinstance(item, Exception) for item in (first, second)) == 1
        assert len(records) == 1
        assert records[0].state is SessionState.RUNNING
        assert len(await terminal.managed_observations()) == 1
    finally:
        for record in await service.list_sessions():
            try:
                await gateway.destroy(record.session_id)
            except RuntimeError:
                pass


async def test_concurrent_inspect_and_graceful_stop_preserve_one_session(tmp_path: Path) -> None:
    terminal, gateway = make_terminal(tmp_path, timeout=STARTUP_BUDGET)
    store = SQLiteSessionStore(open_database(tmp_path / "sessions.sqlite3"))
    service = SessionService(store, terminal)
    try:
        record = (
            await service.launch(
                LaunchCommand(ProjectId("opaque-editor"), ProfileId("fake"), "inspect-stop")
            )
        ).record
        inspected, stopped = await asyncio.gather(
            service.inspect(InspectQuery(record.session_id)),
            service.graceful_stop(GracefulStopCommand(record.session_id, record.profile_id)),
        )

        assert inspected is None or inspected.session_id == record.session_id
        assert stopped.preserved
        assert (await store.get(record.session_id)).state is SessionState.ENDED
    finally:
        for record in await service.list_sessions():
            try:
                await gateway.destroy(record.session_id)
            except RuntimeError:
                pass


async def test_a_second_process_stops_a_session_it_never_launched(tmp_path: Path) -> None:
    """Production hands the terminal no static profiles, so the factories must carry the stop."""
    terminal, gateway = make_terminal(tmp_path, timeout=STARTUP_BUDGET)
    database_path = tmp_path / "sessions.sqlite3"
    store = SQLiteSessionStore(open_database(database_path))
    service = SessionService(store, terminal)
    command = LaunchCommand(ProjectId("opaque-editor"), ProfileId("fake"), "cross-process-stop")
    record = None
    try:
        record = (await service.launch(command)).record
        assert record.state is SessionState.RUNNING

        other_surface = TmuxTerminal(
            gateway,
            {ProjectId("opaque-editor"): tmp_path},
            {},
            startup_timeout=STARTUP_BUDGET,
            profile_factories={
                ProfileId("fake"): lambda session_id, remote_control, _server: LaunchProfile(
                    sys.executable,
                    (sys.executable, str(tmp_path / "fake_agent.py"), "ready"),
                    {"PATH": os.environ["PATH"]},
                    "READY",
                )
            },
        )
        stopped = await SessionService(
            SQLiteSessionStore(open_database(database_path)), other_surface
        ).graceful_stop(GracefulStopCommand(record.session_id, record.profile_id))

        assert stopped.preserved
        assert (await store.get(record.session_id)).state is SessionState.ENDED
    finally:
        if record is not None:
            try:
                await gateway.destroy(record.session_id)
            except RuntimeError:
                pass
