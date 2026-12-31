"""A running session whose agent asks something says so on both surfaces, for as long as it asks.

Read off what each surface renders. The fact is the pane's own (`TmuxTerminal.waiting_reason`),
so it holds for every agent and ends with the question.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import re
from datetime import UTC, datetime

import pytest
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from surfaces import surface_pairs
from telegram.error import BadRequest, Forbidden, TimedOut
from textual.widgets import OptionList

from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application import session_views
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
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
    at = next(at for at, line in enumerate(page) if line.startswith("#1 editor"))
    # A row of the list says its state in the heading over its group.
    heading = next(line for line in reversed(page[:at]) if not line.startswith("#") and line)
    row = f"{heading} {page[at]}"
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

    assert ("Active" if surface == "telegram" else "running") in row, surface
    assert WAITS not in row, surface
    # The bot's card says it in the state itself; a sentence repeating it left with the redesign.
    says = "🟢 running" if surface == "telegram" else "The agent is running."
    assert says in detail and WAITS not in detail, surface


@pytest.mark.parametrize("surface,draw", SURFACES)
async def test_only_a_running_session_s_pane_is_read(surface: str, draw) -> None:
    pane = _Pane("Approval requested")

    row, _detail = await draw(_record(SessionState.PRESERVED), pane)

    assert "preserved" in row.lower() and pane.reads == 0, surface


async def test_a_read_that_fails_or_hangs_costs_the_word_and_never_the_list(monkeypatch) -> None:
    monkeypatch.setattr(session_views, "WAITING_READ_SECONDS", 0.05)
    failing, hanging, asking = _record(), _record(), _record()

    async def read(session_id: SessionId) -> str | None:
        if session_id == failing.session_id:
            raise RuntimeError("tmux went away")
        if session_id == hanging.session_id:
            await asyncio.sleep(30)
        return "Approval requested"

    assert await waiting_sessions(read, (failing, hanging, asking)) == {
        str(asking.session_id): "Approval requested"
    }
    assert await waiting_sessions(None, (asking,)) == {}


async def test_the_open_bot_page_drops_the_word_with_no_change_in_the_store() -> None:
    """An answer in the pane writes nothing, so the page is asked again on a clock while it says
    that a session waits -- also when a press drew it."""
    record, pane, chat = _record(), _Pane("Approval requested"), FakeChat()
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_Sessions(record), waiting_reason=pane.waiting_reason),
    )
    boundary.attach_bot(chat.bot)
    pane.question = None
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    assert await boundary.redraw_sessions_if_open(chat.bot) is True  # leaves a key with no word
    pane.question = "Approval requested"
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    assert boundary._session_list_state.waiting == {str(record.session_id)}

    reads = pane.reads
    boundary._redraw_allowed_at = 0.0
    await boundary.redraw_while_waiting()
    assert pane.reads == reads + 1 and boundary._session_list_state.waiting

    pane.question = None
    boundary._redraw_allowed_at = 0.0
    await boundary.redraw_while_waiting()
    assert boundary._session_list_state.waiting == frozenset()
    reads = pane.reads
    await boundary.redraw_while_waiting()
    assert pane.reads == reads, "a page that says nothing waits is left alone"


async def test_an_edit_that_failed_is_tried_again_on_the_same_clock() -> None:
    record, pane, chat = _record(), _Pane("Approval requested"), FakeChat()
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_Sessions(record), waiting_reason=pane.waiting_reason),
    )
    boundary.attach_bot(chat.bot)
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    pane.question = None
    chat.bot.edit_error = TimedOut()
    with contextlib.suppress(TimedOut):
        await boundary.redraw_while_waiting()
    assert boundary._session_list_state.waiting != frozenset()

    chat.bot.edit_error = None
    boundary._redraw_allowed_at = 0.0
    await boundary.redraw_while_waiting()
    assert boundary._session_list_state.waiting == frozenset()


@pytest.mark.parametrize("error", [Forbidden("bot was blocked"), BadRequest("chat not found")])
async def test_an_edit_telegram_refuses_is_not_tried_again_on_the_clock(error) -> None:
    """The same edit gets the same answer, so a blocked bot must not ask every ten seconds."""
    record, pane, chat = _record(), _Pane("Approval requested"), FakeChat()
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_Sessions(record), waiting_reason=pane.waiting_reason),
    )
    boundary.attach_bot(chat.bot)
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    pane.question = None
    chat.bot.edit_error = error
    with pytest.raises(type(error)):
        await boundary.redraw_while_waiting()

    reads = pane.reads
    boundary._redraw_allowed_at = 0.0
    await boundary.redraw_while_waiting()
    assert pane.reads == reads


async def test_the_bot_s_project_page_says_which_session_waits() -> None:
    record, pane = _record(), _Pane("Approval requested")
    project = CatalogProject("editor", "Editor", "tools", "Registered")
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            sessions=_Sessions(record),
            catalogue=(project,),
            refresh_catalogue=lambda: (project,),
            waiting_reason=pane.waiting_reason,
        ),
    )

    async def labels() -> list[str]:
        page = await boundary.launch_resume._project_sessions_reply("editor")
        return [button.text for row in page.keyboard for button in row]

    assert any("#1" in label and WAITS in label for label in await labels())
    pane.question = None
    assert not any(WAITS in label for label in await labels())
