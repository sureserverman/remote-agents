"""A stuck pane on both surfaces: when Reconnect is offered, what it warns, and what it reports.

Read off what each surface renders. The verdict and the act are `application.pane_reconnect`'s;
these tests hold the surfaces to its words and to its every outcome.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from surfaces import surface_pairs
from textual.widgets import OptionList, Static

from remote_agents.adapters.telegram.labels import unmarked
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application.pane_reconnect import (
    RECONNECT_WARNING,
    STUCK_PANE,
    ReconnectOutcome,
    reconnect_sentence,
)
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.session_actions import RECONNECT, RECONNECT_LABEL
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)

OWNER, CHAT = 7, 11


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


@dataclass
class _Reconnect:
    """`PaneReconnect` as the surfaces meet it."""

    stuck: object = True
    outcome: object = ReconnectOutcome.RECONNECTED
    pressed: list[SessionId] = field(default_factory=list)

    async def stale(self, _session_id):
        if isinstance(self.stuck, Exception):
            raise self.stuck
        return self.stuck

    async def reconnect(self, session_id):
        self.pressed.append(session_id)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@dataclass
class _Seen:
    """What the owner met: the detail before the press, and what the press reported."""

    offered: bool
    explained: bool
    warned: bool = False
    report: str = ""


def _record() -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-editor"),
        ProfileId("opencode"),
        SessionDisplayIdentity("opaque-editor", "opencode", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


def _plain(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", text)).split())


async def _telegram(record, reconnect, press: int) -> _Seen:  # noqa: ANN001
    boundary = build_private_bot(
        OWNER, CHAT, backend=backend_for(sessions=_Sessions(record), pane_reconnect=reconnect)
    )

    def token(message, label: str) -> str | None:  # noqa: ANN001
        for row in message.reply_markup.inline_keyboard:
            for button in row:
                if unmarked(unpadded(button.text)) == label:
                    return button.callback_data
        return None

    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    first = chat.messages[anchor].reply_markup.inline_keyboard[0][0].callback_data
    await boundary.callback(chat.press(first), None)
    offer = token(chat.messages[anchor], RECONNECT_LABEL)
    before = _plain(chat.messages[anchor].text)
    seen = _Seen(offer is not None, STUCK_PANE in before, RECONNECT_WARNING in before)
    if not press or offer is None:
        return seen
    for _ in range(press):
        await boundary.callback(chat.press(offer, on=anchor), None)
        if not seen.report:
            seen.report = _plain(chat.messages[anchor].text)
    return seen


def _console(record, reconnect):  # noqa: ANN001, ANN202
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext

    return RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_Sessions(record),  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
                pane_reconnect=reconnect,
            ),
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )


async def _tui(record, reconnect, press: int) -> _Seen:  # noqa: ANN001
    app = _console(record, reconnect)
    async with app.run_test(size=(120, 50)) as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        detail = app.screen
        rows = {option.id for option in detail.query_one("#choices", OptionList).options}
        before = _screen_text(detail)
        seen = _Seen(RECONNECT in rows, STUCK_PANE in before, RECONNECT_WARNING in before)
        if not press or not seen.offered:
            return seen
        reports: list[str] = []
        detail.announce = lambda message, **_: reports.append(message)
        await detail.choose(RECONNECT)
        await pilot.pause()
        seen.report = " ".join(reports)
        return seen


def _screen_text(screen) -> str:  # noqa: ANN001
    return " ".join(" ".join(str(part.content) for part in screen.query(Static)).split())


_SURFACES = surface_pairs(telegram=_telegram, tui=_tui)


@pytest.mark.parametrize("surface,meet", _SURFACES)
@pytest.mark.parametrize("stuck", (True, False, RuntimeError("the store is locked")))
async def test_the_row_and_its_reason_are_shown_only_for_a_stuck_pane(surface, meet, stuck) -> None:
    seen = await meet(_record(), _Reconnect(stuck), 0)

    assert (seen.offered, seen.explained) == (stuck is True, stuck is True), surface


@pytest.mark.parametrize("surface,meet", _SURFACES)
async def test_a_host_without_the_capability_offers_nothing(surface, meet) -> None:
    assert not (await meet(_record(), None, 0)).offered, surface


@pytest.mark.parametrize("surface,meet", _SURFACES)
async def test_the_stuck_notice_says_an_unsent_draft_is_lost_before_the_press(
    surface, meet
) -> None:
    seen = await meet(_record(), _Reconnect(), 0)

    assert seen.warned, surface


@pytest.mark.parametrize("surface,meet", _SURFACES)
@pytest.mark.parametrize("outcome", ReconnectOutcome)
async def test_every_outcome_is_reported_in_the_shared_words(surface, meet, outcome) -> None:
    record, reconnect = _record(), _Reconnect(outcome=outcome)

    seen = await meet(record, reconnect, 1)

    assert reconnect_sentence(outcome) in seen.report, surface
    assert reconnect.pressed == [record.session_id]


@pytest.mark.parametrize("surface,meet", _SURFACES)
async def test_a_press_that_breaks_is_not_reported_as_done(surface, meet) -> None:
    seen = await meet(_record(), _Reconnect(outcome=RuntimeError("draining")), 1)

    assert reconnect_sentence(ReconnectOutcome.UNKNOWN) in seen.report, surface


async def test_a_second_tap_on_the_same_bot_button_reconnects_nothing_more() -> None:
    record, reconnect = _record(), _Reconnect()

    await _telegram(record, reconnect, 2)

    assert reconnect.pressed == [record.session_id]


@pytest.mark.parametrize("columns", [50, 90, 140])
async def test_the_console_draws_the_whole_warning_before_the_press(columns: int) -> None:
    """The page held it and cut it after two rows, before "not sent is lost"."""
    from tui_feedback import drawn

    record = _record()
    app = _console(record, _Reconnect())
    async with app.run_test(size=(columns, 40)) as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        assert f"{STUCK_PANE} {RECONNECT_WARNING}" in drawn(app)
