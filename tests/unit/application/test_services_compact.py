"""Compact and a message the service sends take turns (BL-226).

The real `SessionService` and the real `MessageDelivery`, wired as `composition.backend` wires
them, over an agent that does what Codex was measured to do (`docs/acceptance-compact.md`): a
compaction asked for during a turn ends that turn, and says nothing of it.

Not covered: the console. It is another program with locks of its own, so a Compact pressed there
can still meet a message the service sends.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from remote_agents.application.message_delivery import MessageDelivery
from remote_agents.application.services import SessionService
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.message_route import RouteState
from remote_agents.ports.session_compact import CompactOutcome, CompactResult
from remote_agents.ports.terminal import (
    PromptDelivery,
    PromptOutcome,
    PromptReason,
    TerminalObservation,
)

AGENT = ProfileId("example-agent")
SENT = PromptDelivery(PromptOutcome.SENT)
TURN_RUNNING = PromptDelivery(PromptOutcome.REFUSED, PromptReason.TURN_RUNNING)
STARTED = CompactResult(CompactOutcome.STARTED)
BUSY = CompactResult(CompactOutcome.BUSY)


class _Agent:
    """Its route and its compact: each looks whether it is idle, and then acts, some time later."""

    words = "through its test door"
    steers = False

    def __init__(self) -> None:
        self.working = False
        self.lost = 0
        """Turns a compaction ended."""
        self.looked = asyncio.Event()
        self.go_on = asyncio.Event()
        self.go_on.set()

    async def _idle(self) -> bool:
        idle = not self.working
        self.looked.set()
        await asyncio.sleep(0)
        await self.go_on.wait()
        return idle

    async def ready(self, _session_id: SessionId) -> RouteState:
        return RouteState.ready()

    async def send(self, _session_id: SessionId, _text: str, *, token: str) -> PromptDelivery:
        del token
        if not await self._idle():
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)
        self.working = True
        return SENT

    async def compact(self, _session_id: SessionId) -> CompactResult:
        if not await self._idle():
            return BUSY
        self.lost += self.working
        self.working = True
        return STARTED


class _Terminal:
    async def inspect(self, session_id: SessionId) -> TerminalObservation:
        return TerminalObservation(session_id, True, False, profile_id=AGENT)


class _Store:
    def __init__(self, record: SessionRecord) -> None:
        self.record = record

    async def get(self, _session_id: SessionId) -> SessionRecord:
        return self.record


class _World:
    def __init__(self, **bounds: float) -> None:
        self.agent = _Agent()
        self.record = SessionRecord(
            SessionId.new(),
            ProjectId("editor"),
            AGENT,
            SessionDisplayIdentity("Editor", str(AGENT), "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )
        terminal = _Terminal()
        self.delivery = MessageDelivery(terminal, {AGENT: self.agent}, **bounds)  # type: ignore[arg-type]
        self.sessions = SessionService(
            _Store(self.record),  # type: ignore[arg-type]
            terminal,  # type: ignore[arg-type]
            compacts={AGENT: self.agent},
            message_turn=self.delivery.turn_of,
        )

    def message(self, session_id: SessionId | None = None):
        return self.delivery.send(session_id or self.record.session_id, "hello")

    def compact(self):
        return self.sessions.compact(self.record.session_id)


async def _both(first, second, agent: _Agent):
    """`second` starts once `first` has found the agent idle and not acted on it yet."""
    agent.go_on.clear()
    one = asyncio.create_task(first)
    await agent.looked.wait()
    other = asyncio.create_task(second)
    for _ in range(20):
        await asyncio.sleep(0)
    agent.go_on.set()
    return await asyncio.wait_for(asyncio.gather(one, other), 5)


async def test_a_compact_waits_for_the_message_being_sent_and_then_answers_busy() -> None:
    world = _World()

    assert await _both(world.message(), world.compact(), world.agent) == [SENT, BUSY]
    assert world.agent.lost == 0


async def test_a_message_waits_for_the_compact_being_asked_for() -> None:
    world = _World()

    assert await _both(world.compact(), world.message(), world.agent) == [STARTED, TURN_RUNNING]
    assert world.agent.lost == 0


async def test_a_compact_whose_turn_does_not_come_asks_nothing() -> None:
    world = _World(turn_bound=0.01)

    async with world.delivery.turn_of(world.record.session_id):
        assert await asyncio.wait_for(world.compact(), 5) == BUSY
    assert not world.agent.looked.is_set()
    assert await world.compact() == STARTED


async def test_a_message_to_another_session_does_not_wait() -> None:
    world = _World()
    async with world.delivery.turn_of(world.record.session_id):
        assert await asyncio.wait_for(world.message(SessionId.new()), 5) == SENT


@pytest.mark.parametrize("compact_first", [True, False])
async def test_both_ways_at_once_finish_and_hold_up_no_other_press(compact_first) -> None:
    """The message's turn is taken before the session's lock, and never the other way round. So a
    compact that waits for a message leaves the lock to the session's other presses."""
    world = _World()
    async with world.delivery.turn_of(world.record.session_id):
        waiting = [asyncio.create_task(world.compact())]
        await asyncio.sleep(0)
        pressed = world.sessions.interrupt_all(world.record.session_id)
        assert await asyncio.wait_for(pressed, 5) is None
        calls = [world.compact, world.message] * 5
        for call in calls if compact_first else reversed(calls):
            waiting.append(asyncio.create_task(call()))
            waiting.append(
                asyncio.create_task(world.sessions.interrupt_all(world.record.session_id))
            )
        await asyncio.sleep(0)

    came = await asyncio.wait_for(asyncio.gather(*waiting), 5)
    assert sum(each in (SENT, STARTED) for each in came) == 1
    assert world.agent.lost == 0


async def test_a_host_with_no_sender_compacts_as_before() -> None:
    world = _World()
    alone = SessionService(
        _Store(world.record),  # type: ignore[arg-type]
        _Terminal(),  # type: ignore[arg-type]
        compacts={AGENT: world.agent},
    )
    assert await alone.compact(world.record.session_id) == STARTED
