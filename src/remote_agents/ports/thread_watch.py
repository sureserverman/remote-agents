"""Hearing from an agent's shared server when a session's turns start and end, and when it waits.

An agent whose server tells a second client declares it as `ProviderDescriptor.thread_watch`. A
watch only listens: it answers nothing the agent asks, and nothing of what the agent says comes out
of it. Of what the agent does, only the step it is at does (`Doing`). The conversation is the one
the session's pane has proven, or none.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_activity import BackgroundWork
from remote_agents.ports.current_step import CurrentStep, PlanProgress
from remote_agents.ports.turn_interrupt import PresentConversation


class WaitKind(StrEnum):
    """What a conversation waits for the owner to answer."""

    COMMAND = "command"
    EDIT = "edit"
    ACCESS = "access"
    """Wider permissions than it has."""
    QUESTION = "question"
    """A question of the agent's own."""


@dataclass(frozen=True, slots=True)
class TurnStarted:
    conversation: str
    turn: str
    at: datetime


@dataclass(frozen=True, slots=True)
class TurnEnded:
    conversation: str
    turn: str
    at: datetime
    answered: bool
    """Whether the agent ended it by itself, with an answer. False for one that was interrupted or
    failed, and for what is a turn to the server only: a command of the owner's, a compaction."""


@dataclass(frozen=True, slots=True)
class Waiting:
    conversation: str
    turn: str
    at: datetime
    kind: WaitKind
    stood: bool = False
    """Whether it waited already when the watch began to listen."""


@dataclass(frozen=True, slots=True)
class Lost:
    """The connection ended. It says nothing about the turn: that may still run."""

    conversation: str
    at: datetime


@dataclass(frozen=True, slots=True)
class Working:
    """What runs in the conversation from now on. Told when a listener begins and at each change,
    and after the turn's end it goes with.

    With nothing in it, it is also what is told once nobody can say what runs: the session shows
    another conversation, or none could be listened to for a while. A finish that comes too early
    is better there than a session that stays paused for ever."""

    conversation: str | None
    at: datetime
    in_turn: bool
    work: BackgroundWork
    """The commands and helper agents that run, those of a turn that goes on among them."""


@dataclass(frozen=True, slots=True)
class Doing:
    """What the agent does from now on, the whole of it. Told when a listener begins and at each
    change. With nothing in it: no turn runs, or nobody can say."""

    conversation: str
    at: datetime
    step: CurrentStep | None
    plan: PlanProgress | None


type ThreadEvent = TurnStarted | TurnEnded | Waiting | Lost | Working | Doing
type TellEvent = Callable[[ThreadEvent], Awaitable[None]]


class ThreadWatch(Protocol):
    async def listen(self, session_id: SessionId, tell: TellEvent) -> None:
        """Tell each event of the session's proven conversation, until cancelled.

        It follows the session to another conversation, and connects again by itself. A listener may
        keep the conversation loaded on the server, so it is cancelled when the session ends."""
        ...


@dataclass(frozen=True, slots=True)
class ThreadWatchContext:
    """What the composition root hands each vertical to build its `ThreadWatch`."""

    present_conversation: PresentConversation
    """As `MessageRouteContext.present_conversation`: None too for a pane off the shared server."""
