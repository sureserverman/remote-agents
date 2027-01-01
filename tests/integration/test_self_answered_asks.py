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

from remote_agents.adapters.agents.registry import (
    profiles_answering_their_own_asks,
    profiles_waking_unseen,
    standing_cards,
)
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.database import (
    open_database,
    open_ui_database,
    ui_database_path,
)
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.runtime import TmuxTerminal
from remote_agents.application.activity import SelfAnsweredAsks, UnseenWakes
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
from remote_agents.ports.agent_activity import ActivityKind, AgentActivity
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
        assert isinstance(composition.wakes_unseen, UnseenWakes)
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


class _Cards:
    """One Grok session, looked at pass after pass, with whatever its pane shows by then."""

    def __init__(self, tmp_path) -> None:
        self.host = _Host(tmp_path, "")
        self.session = str(self.host.pane.session_id)
        self.shown: str | None = None
        self.fails = False
        self.asks = SelfAnsweredAsks(
            self.host,
            profiles_answering_their_own_asks(),
            self._asks_nothing,
            now=lambda: _NOW,
            sleep=self.host.sleep,
            cards=standing_cards(),
            screen=self._screen,
        )

    async def _asks_nothing(self, _session) -> bool:
        if self.fails:
            raise RuntimeError("no pane")
        return self.shown == IDLE

    async def _screen(self, _session) -> str | None:
        if self.fails:
            raise RuntimeError("no pane")
        return self.shown

    async def rings(self, screen: str | None, *, reported: int = 1) -> list[bool]:
        """Whether each report told in this pass is a question the owner has not heard of."""
        self.shown = screen
        ask = AgentActivity(self.session, ActivityKind.NEEDS_ANSWER, None, _NOW)
        told = await self.asks.dropped([ask] * reported)
        return [not one.still_asked for one in told]


CARD, LATER = _screen("helper_card_100"), _screen("helper_card_later_100")
OWN, IDLE = _screen("permission_card_command_100"), _screen("signed_in_idle_100")


async def test_a_helpers_standing_card_is_told_once(tmp_path) -> None:
    """Measured on 2.0.31: 13 more reports in 26 seconds while one helper's card waited."""
    pane = _Cards(tmp_path)
    assert await pane.rings(CARD) == [True]
    assert await pane.rings(LATER) == [False]
    assert await pane.rings(LATER.replace("1/3:select", "Tab:permission")) == [False]


@pytest.mark.parametrize(
    "between",
    (IDLE, OWN, None, CARD.replace("made.txt", "next.txt"), CARD.replace("asker", "other")),
    ids=("answered", "the session's own", "unreadable", "another command", "another helper"),
)
async def test_another_card_and_the_same_one_after_it_are_told(tmp_path, between) -> None:
    pane = _Cards(tmp_path)
    await pane.rings(CARD)
    assert await pane.rings(between) == ([] if between == IDLE else [True])
    assert await pane.rings(CARD) == [True]


async def test_a_card_seen_gone_with_no_report_is_new_when_it_comes_back(tmp_path) -> None:
    pane = _Cards(tmp_path)
    await pane.rings(CARD)
    assert await pane.rings(IDLE, reported=0) == []
    assert await pane.rings(CARD) == [True]


async def test_a_card_seen_before_its_report_is_still_told(tmp_path) -> None:
    pane = _Cards(tmp_path)
    await pane.rings(CARD)
    another = CARD.replace("made.txt", "next.txt")
    await pane.rings(another, reported=0)
    assert await pane.rings(another) == [True]


NEXT = CARD.replace("made.txt", "next.txt").replace("asker", "other")


@pytest.mark.parametrize("next_card", (NEXT, OWN), ids=("a helper's", "the session's own"))
async def test_a_question_that_waited_behind_the_card_is_told_when_it_comes(
    tmp_path, next_card
) -> None:
    """Measured on 2.0.31: the second question is reported while the first one's card is up, and
    not again when its own card comes."""
    pane = _Cards(tmp_path)
    assert await pane.rings(CARD) == [True]
    assert await pane.rings(CARD) == [False]
    assert await pane.rings(CARD, reported=0) == []
    assert await pane.rings(next_card, reported=0) == [True]
    assert await pane.rings(next_card, reported=0) == []
    assert await pane.rings(IDLE, reported=0) == []
    assert await pane.rings(next_card, reported=0) == [], "nothing waits behind it any more"


async def test_the_service_tells_of_it_in_a_pass_with_no_report(tmp_path) -> None:
    pane = _Cards(tmp_path)
    await pane.rings(CARD)
    await pane.rings(CARD)
    pane.shown = NEXT
    composition = ServiceComposition(
        channels_over(SimpleNamespace(notifier=pane.host)),
        None,
        None,
        activity_directory=pane.host.spool,
        self_answered_asks=pane.asks,
    )
    await _watch_activity_once(composition)
    await _watch_activity_once(composition)
    assert [(one.session_id, one.kind) for one in pane.host.delivered] == [
        (pane.session, ActivityKind.NEEDS_ANSWER)
    ]


async def test_two_questions_of_one_pass_and_a_third_are_told_one_by_one(tmp_path) -> None:
    pane = _Cards(tmp_path)
    assert await pane.rings(CARD, reported=3) == [True] * 3  # one message
    assert await pane.rings(NEXT, reported=0) == [True]
    assert await pane.rings(CARD.replace("made.txt", "last.txt"), reported=0) == [True]


async def test_reports_grok_answered_itself_leave_nothing_to_tell(tmp_path) -> None:
    pane = _Cards(tmp_path)
    await pane.rings(CARD)
    await pane.rings(CARD, reported=5)
    assert await pane.rings(IDLE, reported=0) == []
    assert await pane.rings(NEXT, reported=0) == []


async def test_a_pane_that_cannot_be_read_tells_nothing_and_forgets_nothing(tmp_path) -> None:
    pane = _Cards(tmp_path)
    await pane.rings(CARD)
    await pane.rings(CARD)
    pane.fails = True
    assert await pane.rings(NEXT, reported=0) == []
    pane.fails = False
    assert await pane.rings(NEXT, reported=0) == [True]


async def test_the_sessions_own_card_is_told_each_time(tmp_path) -> None:
    """Grok reports nothing else while it waits, so the second report is a second question."""
    pane = _Cards(tmp_path)
    assert await pane.rings(OWN) == [True]
    assert await pane.rings(OWN) == [True]


async def test_an_agent_that_cannot_tell_its_cards_apart_is_told_each_time(tmp_path) -> None:
    pane = _Cards(tmp_path)
    pane.asks._cards = {}
    assert await pane.rings(CARD) == [True]
    assert await pane.rings(CARD) == [True]


@pytest.mark.parametrize(
    ("screen", "goes_on"),
    (("signed_in_busy_100", True), ("signed_in_idle_100", False), ("", False)),
)
async def test_groks_own_wake_is_read_off_its_pane(tmp_path, screen, goes_on) -> None:
    """The wake sends no hook, and another turn may follow an end that lists nothing."""
    host = _Host(tmp_path, _screen(screen) if screen else "")
    look = UnseenWakes(host, profiles_waking_unseen(), host.pane.terminal.shows_a_turn)
    assert await look(str(host.pane.session_id)) is goes_on


async def test_no_other_agents_pane_is_read_for_a_wake(tmp_path) -> None:
    async def looked(_session) -> bool:
        raise AssertionError("its hooks tell of its wake")

    host = _Host(tmp_path, "", profile="claude")
    assert await UnseenWakes(host, profiles_waking_unseen(), looked)(_OTHER) is False


async def test_a_look_for_a_wake_that_fails_or_hangs_tells_the_end(tmp_path) -> None:
    async def fails(_session) -> bool:
        raise RuntimeError("no tmux")

    async def hangs(_session) -> bool:
        await asyncio.Event().wait()
        return True

    host = _Host(tmp_path, "")
    for busy in (fails, hangs):
        look = UnseenWakes(host, profiles_waking_unseen(), busy, limit=0.01)
        assert await look(str(host.pane.session_id)) is False


def test_only_grok_declares_it() -> None:
    assert profiles_waking_unseen() == {"cursor-agent"}
    assert profiles_answering_their_own_asks() == {"cursor-agent"}
    assert set(standing_cards()) == {"cursor-agent"}


# --- a Claude helper's question the bot cannot show (BL-207) -----------------------------------


@pytest.mark.parametrize(
    ("tool", "content", "held"),
    (
        ("Write", "x" * 4000, False),
        ("Write", '"' * 600, False),
        ("Write", "<&>" * 350, False),
        ("mcp__" + "a" * 90, "x", False),
        ("Write", "x" * 40, True),
    ),
    ids=("too long", "quotes", "markup", "a long tool name", "short"),
)
async def test_a_helper_is_held_only_for_a_question_the_bot_can_show(
    tmp_path, tool, content, held
) -> None:
    """A real hook, the service's fast check, and the notice. Claude draws a helper's question
    only once its hook has left, so a hook that leaves is a pane that asks. Quotes and markup
    take several characters of a message each."""
    from ask_phone import AskPhone, AskSessions
    from claude_ask import BASH, ClaudePane, ended, run_hook, until

    from remote_agents.adapters.agents.claude.ask_answer import ClaudeAskAnswers
    from remote_agents.adapters.agents.claude.ask_hook import HELPER_ACK_SECONDS
    from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
    from remote_agents.application.ask_text import HELPER_IN_THE_PANE, PERMISSION_TOO_LONG

    spool = tmp_path / "activity"
    phone = AskPhone(AskSessions("claude", ClaudeAskAnswers(spool, ClaudePane())))
    session = str(phone.sessions.record.session_id)
    FileTurnMarkers(spool).start(session, owner=BASH["session_id"])
    given = {"file_path": "/a", "content": content}
    helper = {**BASH, "agent_id": "helper-1", "tool_name": tool, "tool_input": given}
    process = run_hook(spool, session, helper)
    composition = ServiceComposition(
        channels_over(phone.boundary), None, None, activity_directory=spool
    )
    try:
        until(lambda: list((spool / "asks").glob("*.ask")))
        began = asyncio.get_running_loop().time()
        await service._acknowledge_helper_asks_once(composition)
        assert composition.activity_wake.is_set(), "the owner is told at once either way"
        composition.activity_wake.clear()
        await service._acknowledge_helper_asks_once(composition)
        assert not composition.activity_wake.is_set(), "and once"
        await phone.notice()
        if held:
            await asyncio.sleep(HELPER_ACK_SECONDS + 0.5)
            assert process.poll() is None, "a question that can be answered is waited on"
            assert "✅ Allow once" in phone.buttons
            return
        assert not list((spool / "asks").glob("*.ack"))
        assert PERMISSION_TOO_LONG in phone.text and "✅ Allow once" not in phone.buttons
        assert await asyncio.to_thread(ended, process) == b""
        assert asyncio.get_running_loop().time() - began < HELPER_ACK_SECONDS + 2
        await phone.later()
        assert HELPER_IN_THE_PANE in phone.text
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
