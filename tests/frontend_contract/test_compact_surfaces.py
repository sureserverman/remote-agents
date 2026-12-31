"""Compact is offered wherever an agent declares it, in the same words, and acts once per press.

Each curated agent is driven through the real `SessionService` on both surfaces, wired by what its
own descriptor declares. A made-up agent stands for the next one, so a surface that named a profile
would fail here (DEC-122).
"""

from __future__ import annotations

import asyncio
import html
import re
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from backends import SessionUseCaseDouble, backend_for
from bot_screens import card_buttons
from fake_telegram import FakeChat
from surfaces import surface_pairs
from textual.widgets import OptionList
from tui_feedback import announcements

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.telegram.labels import unmarked
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.services import SessionService
from remote_agents.application.session_actions import COMPACT_LABEL, compact_sentence
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.session_compact import CompactOutcome, CompactResult

OWNER, CHAT = 7, 11
STRANGER = "example-agent"
LAUNCHABLE = ProfileAvailability("claude", True)
STARTED = CompactResult(CompactOutcome.STARTED)
RESULTS = [
    CompactResult(o, "no_conversation" if o is CompactOutcome.UNAVAILABLE else None)
    for o in CompactOutcome
]

DECLARED = {str(d.profile_id): d.compact is not None for d in provider_descriptors()} | {
    STRANGER: True
}


class _Agent:
    def __init__(self, result: CompactResult | Exception = STARTED) -> None:
        self.result, self.asked = result, 0

    async def compact(self, _session_id) -> CompactResult:
        self.asked += 1
        await asyncio.sleep(0.05)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class _Store:
    def __init__(self, record: SessionRecord) -> None:
        self.record = record

    async def get(self, _session_id) -> SessionRecord:
        return self.record


class _Sessions(SessionUseCaseDouble):
    """The real use case for the act, and a host with nothing else for the rest."""

    def __init__(self, agent: str, asked: _Agent, *, declared: bool = True) -> None:
        self.record = SessionRecord(
            SessionId.new(),
            ProjectId("editor"),
            ProfileId(agent),
            SessionDisplayIdentity("Editor", agent, "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )
        self.store = _Store(self.record)
        service = SessionService(
            self.store,  # type: ignore[arg-type]
            object(),  # type: ignore[arg-type]
            compacts={self.record.profile_id: asked} if declared else {},
        )
        self.compacts, self.compact = service.compacts, service.compact

    def now(self, state: SessionState) -> None:
        self.record = self.store.record = replace(self.record, state=state)

    async def working(self, _session_id) -> bool | None:
        return None

    async def running_turn(self, _session_id) -> None:
        return None

    async def list_sessions(self):
        return (self.record,)

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None


async def _telegram(sessions, *, press: bool, first=lambda: None) -> tuple[list[str], str]:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = build_private_bot(
        OWNER, CHAT, backend=backend_for(sessions=sessions), profiles=(LAUNCHABLE,)
    )
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id

    def buttons() -> dict[str, str]:
        rows = chat.messages[anchor].reply_markup.inline_keyboard
        return {unmarked(unpadded(b.text)): b.callback_data for row in rows for b in row}

    detail = next(data for label, data in buttons().items() if "Editor" in label)
    await boundary.callback(chat.press(detail), None)
    labels = await card_buttons(chat, boundary, anchor)
    if not press:
        return list(labels), ""
    first()
    token = labels[COMPACT_LABEL]
    await asyncio.gather(*(boundary.callback(chat.press(token), None) for _ in range(2)))
    return list(labels), html.unescape(re.sub(r"<[^>]+>", "", chat.messages[anchor].text))


async def _tui(sessions, *, press: bool, first=lambda: None) -> tuple[list[str], str]:
    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=sessions,  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
            ),
            profiles=(LAUNCHABLE,),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        labels = [str(option.prompt) for option in choices.options]
        if not press:
            return labels, ""
        choices.highlighted = labels.index(COMPACT_LABEL)
        choices.focus()
        first()
        await pilot.press("enter", "enter")
        said: list[str] = []
        for _ in range(40):
            await pilot.pause(0.05)
            if said := announcements(app):
                break
        await pilot.pause(0.2)
        return labels, "\n".join(said)


SURFACES = surface_pairs(telegram=_telegram, tui=_tui)


def test_the_agents_that_declare_it() -> None:
    assert {agent for agent, declared in DECLARED.items() if declared} == {
        "codex",
        "opencode",
        STRANGER,
    }


@pytest.mark.parametrize("agent", DECLARED)
@pytest.mark.parametrize("surface,drive", SURFACES)
async def test_it_is_offered_for_an_agent_that_declares_it_and_no_other(
    surface, drive, agent
) -> None:
    sessions = _Sessions(agent, _Agent(), declared=DECLARED[agent])
    labels, _said = await drive(sessions, press=False)
    assert (COMPACT_LABEL in labels) is DECLARED[agent], surface


# Neither surface lists an ended one.
@pytest.mark.parametrize(
    "state", sorted(set(SessionState) - {SessionState.RUNNING, SessionState.ENDED})
)
@pytest.mark.parametrize("surface,drive", SURFACES)
async def test_a_session_that_does_not_run_is_not_offered_it(surface, drive, state) -> None:
    sessions = _Sessions(STRANGER, _Agent())
    sessions.now(state)
    labels, _said = await drive(sessions, press=False)
    assert COMPACT_LABEL not in labels, surface


@pytest.mark.parametrize("result", RESULTS, ids=lambda r: r.outcome.value)
@pytest.mark.parametrize("surface,drive", SURFACES)
async def test_one_press_asks_once_and_says_what_came_of_it(surface, drive, result) -> None:
    agent = _Agent(result)
    _labels, said = await drive(_Sessions(STRANGER, agent), press=True)
    assert agent.asked == 1, f"a repeat press on {surface} reached the agent"
    assert compact_sentence(result) in said


@pytest.mark.parametrize("surface,drive", SURFACES)
async def test_a_press_that_failed_somewhere_is_not_called_nothing(surface, drive) -> None:
    """It may have been asked: only an answer says that nothing was compacted."""
    _labels, said = await drive(_Sessions(STRANGER, _Agent(OSError("no"))), press=True)
    assert compact_sentence(CompactResult(CompactOutcome.UNCONFIRMED)) in said, surface


@pytest.mark.parametrize("surface,drive", SURFACES)
async def test_a_stale_press_on_a_session_that_ended_asks_nothing(surface, drive) -> None:
    agent = _Agent()
    sessions = _Sessions(STRANGER, agent)
    _labels, said = await drive(
        sessions, press=True, first=lambda: sessions.now(SessionState.PRESERVED)
    )
    assert agent.asked == 0
    assert compact_sentence(None) in said, surface
