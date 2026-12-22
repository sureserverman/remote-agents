"""A running session whose agent asks something says so on both surfaces, for as long as it asks.

Read off what each surface renders. The fact is the pane's own (`TmuxTerminal.waiting_reason`),
so it holds for every agent and ends with the question.
"""

from __future__ import annotations

import html
import re
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from backends import SessionUseCaseDouble, backend_for
from surfaces import surface_pairs
from textual.widgets import OptionList

from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.session_views import waiting_sessions
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)

WAITS = "waiting for input"


def _record(state: SessionState = SessionState.RUNNING) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("editor"),
        ProfileId("cursor-agent"),
        SessionDisplayIdentity("editor", "grok", "regular", 1),
        state,
        datetime.now(UTC),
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


class _Pane:
    """The question on the pane now, or None."""

    def __init__(self, question: str | None) -> None:
        self.question = question
        self.reads = 0

    async def waiting_reason(self, _session_id: SessionId) -> str | None:
        self.reads += 1
        return self.question


def _plain(markup: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", markup))


async def _telegram(record: SessionRecord, pane: _Pane) -> tuple[str, str]:
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_Sessions(record), waiting_reason=pane.waiting_reason),
    )
    page = _plain((await boundary.sessions._sessions_reply()).text).splitlines()
    row = next(page[at + 1] for at, line in enumerate(page) if line.startswith("editor"))
    return row, _plain((await boundary.sessions._detail_reply(str(record.session_id))).text)


async def _tui(record: SessionRecord, pane: _Pane) -> tuple[str, str]:
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext

    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_Sessions(record),  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
                waiting_reason=pane.waiting_reason,
            ),
            profiles=(ProfileAvailability("cursor-agent", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await app.show_sessions()
        await pilot.pause()
        rows = app.screen.query_one("#choices", OptionList).options
        row = next(str(option.prompt) for option in rows if "editor" in str(option.prompt))
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        return row, str(app.screen.query_one("#status").render())


SURFACES = surface_pairs(telegram=_telegram, tui=_tui)


@pytest.mark.parametrize("surface,draw", SURFACES)
async def test_a_session_that_asks_reads_waiting_for_input(surface: str, draw) -> None:
    row, detail = await draw(_record(), _Pane("Approval requested"))

    assert WAITS in row and "running" not in row, surface
    assert WAITS in detail and "The agent is running." not in detail, surface


@pytest.mark.parametrize("surface,draw", SURFACES)
async def test_an_answered_session_reads_running_again(surface: str, draw) -> None:
    row, detail = await draw(_record(), _Pane(None))

    assert "running" in row and WAITS not in row, surface
    assert "The agent is running." in detail and WAITS not in detail, surface


@pytest.mark.parametrize("surface,draw", SURFACES)
async def test_only_a_running_session_s_pane_is_read(surface: str, draw) -> None:
    pane = _Pane("Approval requested")

    row, _detail = await draw(_record(SessionState.PRESERVED), pane)

    assert "preserved" in row and pane.reads == 0, surface


async def test_a_read_that_fails_costs_the_word_and_never_the_list() -> None:
    first, second = _record(), _record()

    async def read(session_id: SessionId) -> str | None:
        if session_id == first.session_id:
            raise RuntimeError("tmux went away")
        return "Approval requested"

    assert await waiting_sessions(read, (first, second)) == {str(second.session_id)}
    assert await waiting_sessions(None, (first, second)) == frozenset()


def test_an_open_bot_page_is_drawn_again_when_a_question_comes_or_goes() -> None:
    record = _record()
    asked = frozenset({str(record.session_id)})

    quiet = PrivateBotBoundary._page_key((record,), 1, frozenset())
    assert PrivateBotBoundary._page_key((record,), 1, asked) != quiet
    assert PrivateBotBoundary._page_key((replace(record),), 1, frozenset()) == quiet
