"""Interrupt is offered wherever an agent declares one, in the same words, once per press.

Each curated agent is driven through the real `SessionService` on both surfaces, wired by what
its own descriptor declares: a server control, its daemon, or a key. A made-up agent stands for
the next one, so a surface that named a profile would fail here (DEC-122).
"""

from __future__ import annotations

import asyncio
import html
import re
from datetime import UTC, datetime

import pytest
from backends import SessionUseCaseDouble, backend_for
from bot_screens import card_buttons, named
from fake_telegram import FakeChat
from surfaces import surface_pairs
from textual.widgets import OptionList
from tui_feedback import announcements

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.keys import name_refresh_key
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.services import SessionService
from remote_agents.application.session_actions import (
    INTERRUPT_ALL_LABEL,
    INTERRUPT_LABEL,
    interrupt_all_sentence,
    interrupt_sentence,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.terminal import PaneLook
from remote_agents.ports.turn_interrupt import InterruptOutcome

OWNER, CHAT = 7, 11
STARTED = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
STRANGER = "example-agent"
#: What the host can launch: beside the point here, and never the made-up agent.
LAUNCHABLE = ProfileAvailability("claude", True)

#: agent -> how it declares its interrupt, read off its descriptor
DECLARED = {
    str(d.profile_id): "nothing"
    if not d.interrupts
    else "its own"
    if d.turn_interrupt is not None
    else "control"
    for d in provider_descriptors()
} | {STRANGER: "its own"}
INTERRUPTIBLE = sorted(agent for agent, how in DECLARED.items() if how != "nothing")


class _Agent:
    """One running turn, reached as an `AgentControl` or as a `TurnInterrupt`."""

    def __init__(
        self,
        outcome: InterruptOutcome,
        *,
        declares_family: bool = False,
        family: bool | None = None,
        family_count: int = 3,
    ) -> None:
        self.outcome = outcome
        self.running = True
        self.asked = 0
        self.looks = 0
        self.interrupts_subagents = declares_family
        self.family = family
        self.family_count = family_count
        self.family_asked = 0

    async def working(self, _session_id) -> bool:
        return self.running

    async def turn_started_at(self, _session_id) -> datetime | None:
        return STARTED if self.running else None

    async def at_work(self, _session_id) -> bool | None:
        return self.family

    async def interrupt(self, _session_id) -> bool:
        return await self._end() is InterruptOutcome.INTERRUPTED

    async def interrupt_all(self, _session_id) -> int | None:
        self.family_asked += 1
        return self.family_count

    async def family_at_work(self, _session_id) -> tuple[str, ...] | None:
        if self.family is True:
            return ("ses_family",)
        return () if self.family is False else None

    async def running_turn(self, _session_id) -> datetime | None:
        self.looks += 1
        return STARTED if self.running else None

    async def interrupt_turn(self, _session_id, started: datetime) -> InterruptOutcome:
        assert started == STARTED
        return await self._end()

    async def _end(self) -> InterruptOutcome:
        self.asked += 1
        await asyncio.sleep(0.05)
        self.running = self.outcome is not InterruptOutcome.INTERRUPTED
        return self.outcome


class _Store:
    def __init__(self, record: SessionRecord) -> None:
        self.record = record

    async def get(self, _session_id) -> SessionRecord:
        return self.record


class _Sessions(SessionUseCaseDouble):
    """The real use case for the interrupt, and a host with nothing else for the rest."""

    def __init__(
        self,
        agent: str,
        how: str,
        turn: _Agent,
        *,
        state: SessionState = SessionState.RUNNING,
    ) -> None:
        self.record = SessionRecord(
            SessionId.new(),
            ProjectId("editor"),
            ProfileId(agent),
            SessionDisplayIdentity("Editor", agent, "regular", 1),
            state,
            datetime.now(UTC),
        )
        wired = {self.record.profile_id: turn}

        class _Busy:
            async def pane_look(self, _session_id):
                return PaneLook("busy", "")

        service = SessionService(
            _Store(self.record),  # type: ignore[arg-type]
            _Busy(),  # type: ignore[arg-type]
            control=wired if how == "control" else {},  # type: ignore[arg-type]
            interrupts=wired if how == "its own" else {},
        )
        self.running_turn = service.running_turn
        self.interrupt = service.interrupt
        self.at_work = service.at_work
        self.family_at_work = service.family_at_work
        self.interrupt_all = service.interrupt_all

    async def working(self, _session_id) -> bool | None:
        return None

    async def list_sessions(self):
        return (self.record,)

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None


async def _telegram(
    sessions: _Sessions, *, press: bool, label: str = INTERRUPT_LABEL
) -> tuple[list[str], str]:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = build_private_bot(
        OWNER, CHAT, backend=backend_for(sessions=sessions), profiles=(LAUNCHABLE,)
    )
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    listed = named(chat.messages[anchor])
    detail = next(data for name, data in listed.items() if "Editor" in name)
    await boundary.callback(chat.press(detail), None)
    labels = await card_buttons(chat, boundary, anchor, label)
    if not press:
        return list(labels), ""
    token = labels[label]
    await asyncio.gather(*(boundary.callback(chat.press(token), None) for _ in range(2)))
    said = html.unescape(re.sub(r"<[^>]+>", "", chat.messages[anchor].text))
    return list(labels), said


async def _tui(
    sessions: _Sessions, *, press: bool, label: str = INTERRUPT_LABEL
) -> tuple[list[str], str]:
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
        choices.highlighted = labels.index(label)
        choices.focus()
        await pilot.press("enter", "enter")
        for _ in range(40):
            await pilot.pause(0.05)
            if said := announcements(app):
                break
        await pilot.pause(0.2)
        return labels, "\n".join(said)


SURFACES = surface_pairs(telegram=_telegram, tui=_tui)


def test_every_curated_agent_declares_an_interrupt_one_way() -> None:
    """The table the rest of this file walks; an agent with none is offered none below."""
    for descriptor in provider_descriptors():
        controlled = descriptor.runtime is not None and descriptor.runtime.control is not None
        assert not (controlled and descriptor.turn_interrupt is not None), descriptor.profile_id
    assert set(INTERRUPTIBLE) == {
        "claude",
        "codex",
        "cursor-agent",
        "opencode",
        "pi",
        "agy",
        STRANGER,
    }


@pytest.mark.parametrize("agent", INTERRUPTIBLE)
@pytest.mark.parametrize("surface,drive", SURFACES)
async def test_a_declared_interrupt_is_offered_and_acts_once(surface, drive, agent) -> None:
    turn = _Agent(InterruptOutcome.INTERRUPTED)

    labels, said = await drive(_Sessions(agent, DECLARED[agent], turn), press=True)

    stops = [at for at, label in enumerate(labels) if "Stop and close" in label]
    assert stops and labels.index(INTERRUPT_LABEL) < stops[0], surface
    assert turn.asked == 1, f"a repeat press on {surface} reached the agent"
    assert interrupt_sentence(InterruptOutcome.INTERRUPTED) in said


@pytest.mark.parametrize("surface,drive", SURFACES)
async def test_drawing_a_session_looks_for_its_turn_once(surface, drive) -> None:
    """A look may start a program and wait on a daemon, and the bot answers nobody meanwhile."""
    turn = _Agent(InterruptOutcome.INTERRUPTED)
    labels, _said = await drive(_Sessions(STRANGER, "its own", turn), press=False)
    assert INTERRUPT_LABEL in labels
    assert turn.looks == 1, surface


@pytest.mark.parametrize("surface,drive", SURFACES)
async def test_nothing_is_offered_with_no_declaration_or_no_turn(surface, drive) -> None:
    for agent in DECLARED:
        turn = _Agent(InterruptOutcome.INTERRUPTED)
        labels, _said = await drive(_Sessions(agent, "nothing", turn), press=False)
        assert INTERRUPT_LABEL not in labels, (surface, agent)

        turn.running = False
        labels, _said = await drive(_Sessions(agent, "its own", turn), press=False)
        assert INTERRUPT_LABEL not in labels, (surface, agent)


@pytest.mark.parametrize("outcome", InterruptOutcome)
@pytest.mark.parametrize("surface,drive", SURFACES)
async def test_each_outcome_is_said_in_the_shared_words(surface, drive, outcome) -> None:
    turn = _Agent(outcome)
    _labels, said = await drive(_Sessions(STRANGER, "its own", turn), press=True)
    sentence = interrupt_sentence(outcome)
    # The same words; the console names its key where they say to refresh.
    assert (name_refresh_key(sentence) if surface == "tui" else sentence) in said, surface


@pytest.mark.parametrize("surface,drive", SURFACES)
async def test_interrupt_all_is_offered_for_a_declared_agent_whose_family_works(
    surface, drive
) -> None:
    turn = _Agent(
        InterruptOutcome.INTERRUPTED,
        declares_family=True,
        family=True,
        family_count=3,
    )
    turn.running = False  # own turn ended; only the family is still at work
    sessions = _Sessions("opencode", "control", turn)

    labels, said = await drive(sessions, press=True, label=INTERRUPT_ALL_LABEL)

    assert INTERRUPT_ALL_LABEL in labels, surface
    assert "Interrupt" not in labels, "own turn ended, so plain Interrupt is not offered"
    assert "queued" in INTERRUPT_ALL_LABEL and "drop" in INTERRUPT_ALL_LABEL.casefold()
    assert turn.family_asked == 1, f"one press on {surface} reached the family once"
    assert interrupt_all_sentence(3) in said


@pytest.mark.parametrize("surface,drive", SURFACES)
async def test_interrupt_all_is_not_offered_without_declaration_or_family_work(
    surface, drive
) -> None:
    cases = (
        (False, True, SessionState.RUNNING),
        (True, False, SessionState.RUNNING),
        (True, None, SessionState.RUNNING),
        (True, True, SessionState.PRESERVED),
    )
    for declares, family, state in cases:
        turn = _Agent(
            InterruptOutcome.INTERRUPTED,
            declares_family=declares,
            family=family,
        )
        sessions = _Sessions("opencode", "control", turn, state=state)
        labels, _said = await drive(sessions, press=False, label=INTERRUPT_ALL_LABEL)
        assert INTERRUPT_ALL_LABEL not in labels, (surface, declares, family, state)
        assert turn.family_asked == 0
