"""Hearing from an agent's shared server when a session's turns start and end, and when it waits.

An agent whose server tells a second client declares it as `ProviderDescriptor.thread_watch`. A
watch only listens: it answers nothing the agent asks, and nothing of what the agent says or does
comes out of it. The conversation is the one the session's pane has proven, or none.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from remote_agents.domain.models import SessionId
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


type ThreadEvent = TurnStarted | TurnEnded | Waiting | Lost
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
