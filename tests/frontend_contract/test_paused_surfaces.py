"""A paused turn reads the same wherever the owner looks (DEC-091).

One line, built once (`session_views.paused_line`): on the bot's message, the bot's session row and
card, the console's row and detail, and the feed. It is read off what each surface renders.
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from surfaces import surface_pairs

from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.telegram.notifications import render_activity
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tui.screens.feed import feed_rows
from remote_agents.application.notification_policy import SessionGroup
from remote_agents.composition.backend import paused_turns_reader
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    BackgroundWork,
)

RUNS = BackgroundWork(shells=2, helpers=1)
LINE = "Paused: 2 shells and 1 helper agent still running"


def _record(state: SessionState = SessionState.RUNNING) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-editor"),
        ProfileId("claude"),
        SessionDisplayIdentity("opaque-editor", "claude", "regular", 1),
        state,
        datetime.now(UTC),
    )


def _pause(session_id: str, detail: str | None = "The suite runs.") -> AgentActivity:
    return AgentActivity(
        session_id,
        ActivityKind.PAUSED,
        detail,
        datetime.now(UTC),
        ActivityConfidence.REPORTED,
        background=RUNS,
    )


class _Sessions(SessionUseCaseDouble):
    def __init__(self, record: SessionRecord) -> None:
        self.record = record

    async def list_sessions(self):
        return (self.record,)

    async def get(self, _session_id):
        return self.record

    async def inspect(self, _query):
        return None

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None


def _reader(paused: dict[str, BackgroundWork | None]):
    async def read(session_ids: Sequence[str]) -> dict[str, BackgroundWork | None]:
        return {session: paused[session] for session in session_ids if session in paused}

    return read


def _paused(record: SessionRecord) -> dict[str, BackgroundWork | None]:
    return {str(record.session_id): RUNS}


def _plain(markup: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", markup))


def _boundary(record: SessionRecord, paused, **capabilities):
    return build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_Sessions(record), paused_turns=paused, **capabilities),
    )


async def _telegram_list(record: SessionRecord, paused, **capabilities) -> str:
    boundary = _boundary(record, paused, **capabilities)
    return _plain((await boundary.sessions._sessions_reply(records=(record,))).text)


async def _telegram_card(record: SessionRecord, paused, **capabilities) -> str:
    boundary = _boundary(record, paused, **capabilities)
    return _plain((await boundary.sessions._detail_reply(str(record.session_id))).text)


def _app(record: SessionRecord, paused, **capabilities):
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    return RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_Sessions(record),  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
                paused_turns=paused,
                **capabilities,
            ),
            profiles=(ProfileAvailability("claude", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )


async def _tui_list(record: SessionRecord, paused, **capabilities) -> str:
    from remote_agents.adapters.tui.rows import session_contents

    app = _app(record, paused, **capabilities)
    await app.refresh_rollover_marks((record,))
    await app.refresh_waiting((record,))
    return str(session_contents([app.row_parts(record)], None)[0])


async def _tui_card(record: SessionRecord, paused, **capabilities) -> str:
    from textual.widgets import Static

    app = _app(record, paused, **capabilities)
    async with app.run_test(size=(160, 40)) as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        return " ".join(str(one.render()) for one in app.screen.query(Static))


LISTS = surface_pairs(telegram=_telegram_list, tui=_tui_list)
CARDS = surface_pairs(telegram=_telegram_card, tui=_tui_card)


@pytest.mark.parametrize("surface,render", [*LISTS, *CARDS])
async def test_a_paused_session_says_what_still_runs(surface: str, render) -> None:
    record = _record()

    assert (await render(record, _reader(_paused(record)))).count(LINE) == 1, surface


def test_the_message_and_the_feed_say_the_same_line() -> None:
    pause = _pause("s1")
    message = render_activity(
        SessionGroup("s1", (pause,)), display="opaque-editor · claude", open_session=None
    )
    ((_key, row, _disabled),) = feed_rows((pause,), {"s1": ("opaque-editor · claude", 1)})

    assert LINE in _plain(message.text) and "The suite runs." in message.text
    assert LINE in str(row)


def test_an_open_feed_row_adds_the_agents_words_to_the_line() -> None:
    pause = _pause("s1")
    ((key, _row, _disabled),) = feed_rows((pause,))
    opened = " ".join(str(row).strip() for _key, row, _ in feed_rows((pause,), opened=key)[1:])

    assert LINE in opened and "The suite runs." in opened


@pytest.mark.parametrize("surface,render", LISTS)
async def test_a_session_that_is_not_paused_does_not_say_it(surface: str, render) -> None:
    record = _record()

    async def broken(_session_ids):
        raise RuntimeError("store gone")

    assert "Paused" not in await render(record, _reader({})), surface
    assert "Paused" not in await render(record, None), surface
    assert "Paused" not in await render(record, broken), surface
    kept = replace(record, state=SessionState.PRESERVED)
    assert "Paused" not in await render(kept, _reader(_paused(kept))), surface


async def test_the_bot_lists_a_paused_session_under_active() -> None:
    record = _record()
    page = await _telegram_list(record, _reader(_paused(record)))

    assert "Active · 1" in page and "Needs attention" not in page


@pytest.mark.parametrize("surface,render", LISTS)
async def test_a_question_on_the_pane_is_said_before_the_pause(surface: str, render) -> None:
    record = _record()

    async def asks(_session_id):
        return "a helper asks"

    row = await render(record, _reader(_paused(record)), waiting_reason=asks)

    assert "waiting for input" in row and LINE in row, surface


class _Markers:
    def __init__(self, started: datetime | None) -> None:
        self.started = started

    def started_at(self, _session_id: str) -> datetime | None:
        return self.started


async def test_a_session_reads_as_paused_until_its_next_turn_starts(tmp_path) -> None:
    store = SQLiteActivityStore(open_database(tmp_path / "s.sqlite3"))
    pause = _pause("s1")
    await store.append(pause)
    before, after = (pause.observed_at + timedelta(seconds=by) for by in (-5, 5))

    for started, reads in ((None, {"s1": RUNS}), (before, {"s1": RUNS}), (after, {})):
        assert await paused_turns_reader(store, _Markers(started))(("s1", "s2")) == reads

    await store.append(
        AgentActivity("s1", ActivityKind.COMPLETED, None, after, ActivityConfidence.REPORTED)
    )
    assert await paused_turns_reader(store, _Markers(None))(("s1",)) == {}


async def test_an_open_page_follows_a_pause_and_a_wake_that_writes_no_row() -> None:
    record, chat = _record(), FakeChat()
    paused: dict[str, BackgroundWork | None] = {}
    boundary = _boundary(record, _reader(paused))
    boundary.attach_bot(chat.bot)

    def page() -> str:
        return _plain(chat.content_messages[-1].text)

    async def after(redraw) -> bool | None:
        boundary._redraw_allowed_at = 0.0
        return await redraw()

    await boundary.sessions_command(chat.message_update("/sessions"), None)
    await after(boundary.redraw_sessions_if_open)
    assert LINE not in page()

    paused.update(_paused(record))
    assert await after(boundary.redraw_sessions_if_open) is True
    assert LINE in page()
    assert await after(boundary.redraw_sessions_if_open) is False, "nothing changed"

    paused.clear()
    await after(boundary.redraw_while_waiting)
    assert "Sessions" in page() and LINE not in page()
