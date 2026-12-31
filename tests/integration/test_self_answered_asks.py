"""An ask that Grok approved itself is not told to the owner; one that waits always is.

Measured on Grok 2.0.31 (2026-12-29): in always-approve, each permission a helper agent asks for
fires the `permission_prompt` hook although Grok approved it within 17 ms. One session sent 93 in
an hour, and no card was drawn for any of them.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from interrupt_pane import FIXTURES, InterruptPane
from owner_channels import channels_over

from remote_agents.adapters.agents.registry import profiles_answering_their_own_asks
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.database import (
    open_database,
    open_ui_database,
    ui_database_path,
)
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.runtime import TmuxTerminal
from remote_agents.application.activity import SelfAnsweredAsks
from remote_agents.composition import service, tui
from remote_agents.composition.service import ServiceComposition, _watch_activity_once
from remote_agents.config import AppConfig
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.production import ProductionPaths

_NOW = datetime(2026, 12, 29, 19, 16, tzinfo=UTC)
_OTHER = "00000000-0000-4000-8000-00000000000a"
_THIRD = "00000000-0000-4000-8000-00000000000b"


def _screen(name: str) -> str:
    return (FIXTURES / "grok_migration" / f"{name}.txt").read_text(encoding="utf-8")


def _spool(folder, session: str, kind: str, observed_at: datetime, number: int) -> None:
    (folder / f"{session}-20261229T19154000000{number}Z.json").write_text(
        json.dumps(
            {
                "session_id": session,
                "event": "Notification",
                "reason": None,
                "observed_at": observed_at.isoformat(),
                "detail": None,
                "kind": kind,
                "confidence": "reported",
            }
        ),
        encoding="utf-8",
    )


class _Host:
    """One managed pane, the service's activity pass over it, and what reached the owner."""

    def __init__(self, tmp_path, screen: str, *, profile: str = "cursor-agent", **pane) -> None:
        self.pane = InterruptPane(tmp_path, profile, screen, marked=False, **pane)
        self.spool = tmp_path / "activity"
        self.spool.mkdir()
        self.connection = open_database(tmp_path / "state.sqlite3", migrations=MIGRATIONS)
        self.delivered: list = []
        self.slept: list[float] = []

    async def get(self, session_id):
        return SimpleNamespace(session_id=session_id, profile_id=ProfileId(self.pane.profile))

    async def deliver(self, activities) -> None:
        self.delivered.extend(activities)

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    def report(
        self,
        kind: str = "needs_answer",
        *,
        age: float = 20,
        number: int = 1,
        session: str | None = None,
    ) -> None:
        session = session or str(self.pane.session_id)
        _spool(self.spool, session, kind, _NOW - timedelta(seconds=age), number)

    async def run(self, asks_nothing=None, *, limit: float = 5) -> list[ActivityKind]:
        """One pass. What was recorded is what was delivered, in every case here."""
        store = SQLiteActivityStore(self.connection)
        await _watch_activity_once(
            ServiceComposition(
                channels_over(SimpleNamespace(notifier=self)),
                None,
                None,
                activity_directory=self.spool,
                activity_store=store,
                self_answered_asks=SelfAnsweredAsks(
                    self,
                    profiles_answering_their_own_asks(),
                    asks_nothing or self.pane.terminal.asks_nothing,
                    now=lambda: _NOW,
                    sleep=self.sleep,
                    limit=limit,
                ),
            )
        )
        kinds = [activity.kind for activity in self.delivered]
        recorded = [row.kind for row in await store.recent(limit=9)]
        assert Counter(recorded) == Counter(kinds)
        self.connection.close()
        return kinds


@pytest.mark.parametrize(
    "screen", ("signed_in_busy_100", "signed_in_busy_50", "wide_idle_183", "wide_sidebar_183")
)
async def test_an_ask_with_no_card_on_the_screen_is_not_told(tmp_path, screen) -> None:
    host = _Host(tmp_path, _screen(screen))
    host.report(number=1)
    host.report(number=2)
    host.report("completed", number=3)
    assert await host.run() == [ActivityKind.COMPLETED]


@pytest.mark.parametrize(
    "screen",
    (
        "permission_card_command_100",
        "permission_card_command_183",
        "permission_card_edit_100",
        # Its keys given away with `Esc`: the question still waits.
        "permission_card_unfocused_100",
        # Drawn above an input box that is still there.
        "signed_in_plan_approval_100",
        "signed_in_plan_approval_50",
        "plan_approval_34",
        "plan_approval_20",
        # Nothing this project recognises: told, as before.
        "current_idle_100",
    ),
)
async def test_an_ask_that_waits_or_cannot_be_looked_for_is_told(tmp_path, screen) -> None:
    host = _Host(tmp_path, _screen(screen))
    host.report()
    assert await host.run() == [ActivityKind.NEEDS_ANSWER]


async def test_a_pane_not_verified_to_run_grok_is_told(tmp_path) -> None:
    host = _Host(tmp_path, _screen("signed_in_busy_100"), verified=False)
    host.report()
    assert await host.run() == [ActivityKind.NEEDS_ANSWER]


async def test_a_look_that_fails_costs_nothing(tmp_path) -> None:
    async def fails(_session) -> bool:
        raise RuntimeError("no tmux")

    host = _Host(tmp_path, _screen("signed_in_busy_100"))
    host.report()
    assert await host.run(fails) == [ActivityKind.NEEDS_ANSWER]


async def test_another_agents_ask_is_told_without_a_look(tmp_path) -> None:
    async def looked(_session) -> bool:
        raise AssertionError("only an agent that declares it is looked at")

    host = _Host(tmp_path, "", profile="claude")
    host.report()
    assert await host.run(looked) == [ActivityKind.NEEDS_ANSWER]


async def test_a_report_just_made_is_given_time_to_draw_its_card(tmp_path) -> None:
    host = _Host(tmp_path, _screen("signed_in_busy_100"))
    host.report(age=0.5)
    await host.run()
    assert host.slept == [1.5]


async def test_a_service_stopped_during_the_look_has_told_the_other_sessions(tmp_path) -> None:
    looking = asyncio.Event()

    async def stuck(_session) -> bool:
        looking.set()
        await asyncio.Event().wait()
        return True

    host = _Host(tmp_path, _screen("signed_in_busy_100"))
    host.report(number=1)
    host.report("completed", number=2, session=_OTHER)
    service = asyncio.create_task(host.run(stuck, limit=60))
    await asyncio.wait_for(looking.wait(), 5)
    service.cancel()
    with pytest.raises(asyncio.CancelledError):
        await service
    assert [(one.session_id, one.kind) for one in host.delivered] == [
        (_OTHER, ActivityKind.COMPLETED)
    ]
    rows = await SQLiteActivityStore(host.connection).recent(limit=9)
    assert [row.session_id for row in rows] == [_OTHER]


async def test_a_sessions_own_order_is_kept(tmp_path) -> None:
    async def waits(_session) -> bool:
        return False

    host = _Host(tmp_path, _screen("permission_card_command_100"))
    own = str(host.pane.session_id)
    host.report("completed", age=40, number=1)
    host.report("completed", age=30, number=2, session=_OTHER)
    host.report(age=20, number=3)
    host.report("completed", age=10, number=4)
    await host.run(waits)
    assert [one.kind for one in host.delivered if one.session_id == own] == [
        ActivityKind.COMPLETED,
        ActivityKind.NEEDS_ANSWER,
        ActivityKind.COMPLETED,
    ]


async def test_the_whole_look_has_one_limit_and_then_tells_what_it_did_not_judge(tmp_path) -> None:
    host = _Host(tmp_path, _screen("signed_in_busy_100"))
    judged = str(host.pane.session_id)
    looked: list[str] = []

    async def stuck_after_the_first(session) -> bool:
        looked.append(str(session))
        if len(looked) > 1:
            await asyncio.Event().wait()
        return True

    host.report(age=40, number=1)
    host.report(age=30, number=2, session=_OTHER)
    host.report(age=20, number=3, session=_THIRD)
    await asyncio.wait_for(host.run(stuck_after_the_first, limit=0.2), 3)
    assert looked == [judged, _OTHER]
    assert [one.session_id for one in host.delivered] == [_OTHER, _THIRD]


@pytest.mark.parametrize("asks_nothing", (True, False))
async def test_the_composed_service_looks_before_it_tells(
    tmp_path, monkeypatch, asks_nothing
) -> None:
    """Red without the filter's lines in `compose_service`: no other test here would notice."""

    async def no_process(*_argv, **_kwargs) -> str:
        return ""

    async def look(_terminal, _session) -> bool:
        return asks_nothing

    monkeypatch.setattr(tui.AsyncTmuxRunner, "run", no_process)
    monkeypatch.setattr(tui.AsyncTmuxRunner, "feed", no_process)
    monkeypatch.setattr(tui, "_resolve_profile_executable", lambda executable, home: None)
    monkeypatch.setattr(service, "_resolve_profile_executable", lambda executable, home: None)
    monkeypatch.setattr(TmuxTerminal, "asks_nothing", look)
    paths = ProductionPaths.for_home(tmp_path / "home")
    paths.ensure_directories()
    (tmp_path / "home" / "dev").mkdir()
    config = AppConfig(
        tmp_path / "home" / "dev", tmp_path / "registry.yaml", paths.database_path, 40, 10, 30
    )
    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    ui = open_ui_database(ui_database_path(paths.database_path))
    try:
        composition = service.compose_service(
            config, connection, paths, ui_connection=ui, channels=()
        )
        now = datetime.now(UTC)
        await SQLiteSessionStore(connection).save(
            SessionRecord(
                SessionId.parse(_OTHER),
                ProjectId("project"),
                ProfileId("cursor-agent"),
                SessionDisplayIdentity("project", "Grok", "regular", 1),
                SessionState.RUNNING,
                now,
            )
        )
        _spool(paths.activity_directory, _OTHER, "needs_answer", now - timedelta(seconds=20), 1)
        await _watch_activity_once(composition)
        told = [row.kind for row in await composition.activity_store.recent(limit=9)]
    finally:
        connection.close()
        ui.close()
    assert told == ([] if asks_nothing else [ActivityKind.NEEDS_ANSWER])


def test_only_grok_declares_it() -> None:
    assert profiles_answering_their_own_asks() == {"cursor-agent"}
