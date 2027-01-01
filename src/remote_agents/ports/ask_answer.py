"""Answering a permission ask from outside the pane that draws it.

The half of `AgentControl` that an agent without a server of its own can still offer: read the one
ask or form a session waits on, and give it one answer. Each vertical says how: what a waiting hook
prints (Claude), a reply on its daemon (Codex), or one key onto a card that was read (Grok,
Antigravity). An agent with an `AgentControl` (OpenCode) offers the same calls there.

The rule is `application.ask_answers`, once for every agent. An adapter never decides to answer.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.ports.agent_control import PendingForm, PendingPermission, PermissionAnswer
from remote_agents.ports.turn_interrupt import PresentConversation

type NewestReport = Callable[[str], Awaitable[tuple[ActivityKind, int] | None]]
"""What a session last reported (DEC-162), and that report's own number: a later one's is higher."""


class AskUnreadable(RuntimeError):
    """The agent could not be asked what it waits on. Never raised once an answer went out."""


class AskDelivery(StrEnum):
    """What became of one answer handed to an agent."""

    TAKEN = "taken"
    """The agent was seen to take it."""
    NOT_SENT = "not-sent"
    """It never left. The ask was over, had changed, or the agent could not be reached."""
    UNCONFIRMED = "unconfirmed"
    """It left, and the agent was not seen to take it. It may have."""


class AskAnswers(Protocol):
    """One agent's asks, read and answered without its pane being typed into."""

    asks: str
    """What its requests may be for, in the words of the parity page."""
    served: bool
    """The ask lives at a server or a daemon, which tells every client of it, so the console
    answers it too. One that lives in its pane alone is answered there on the console."""

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        """The ask this session waits on, whole, or None when there is none that may be answered
        from outside. Raises `AskUnreadable` when that cannot be told.

        `generation` and `request_id` together name one ask and no other, a later one with the same
        text included: an ask is answered once, and these two are what that is counted by."""
        ...

    async def answer_permission(
        self,
        session_id: SessionId,
        request_id: str,
        answer: PermissionAnswer,
        *,
        expected: PendingPermission,
    ) -> AskDelivery:
        """Answer `expected` and nothing else, once. An `AskUnreadable` here means not sent."""
        ...

    async def pending_form(self, session_id: SessionId) -> PendingForm | None:
        """The agent's own question this session waits on, every field of it, or None when there is
        none that may be answered from outside. As `pending_permission` in all else."""
        ...

    async def answer_form(
        self,
        session_id: SessionId,
        form_id: str,
        answer: Mapping[str, str] | None,
        *,
        expected: PendingForm,
    ) -> AskDelivery:
        """Answer every field of `expected` by its key, once; None closes it with no answer."""
        ...


@runtime_checkable
class SeveralAsks(Protocol):
    """An agent that can wait on more than one ask at a time, each in a place of its own."""

    async def waiting_permission(
        self, session_id: SessionId, shown: PendingPermission
    ) -> PendingPermission | None:
        """The ask `shown` names, as it waits now, whatever else waits beside it. None when it is
        over. As `pending_permission` in all else."""
        ...


class NoForms:
    """The form half of `AskAnswers` for an agent whose own questions only its pane answers."""

    served = False

    async def pending_form(self, session_id: SessionId) -> PendingForm | None:
        return None

    async def answer_form(
        self,
        session_id: SessionId,
        form_id: str,
        answer: Mapping[str, str] | None,
        *,
        expected: PendingForm,
    ) -> AskDelivery:
        return AskDelivery.NOT_SENT


class AskPane(Protocol):
    """What an answer may ask of a session's pane."""

    async def shows_dialog(self, session_id: SessionId) -> bool | None:
        """Whether the pane shows a question its agent declares, or None if unreadable."""
        ...

    async def screen(self, session_id: SessionId) -> str | None:
        """The pane as drawn, escapes included, less decorations beside the conversation. None for
        a pane that is gone, unreadable, or not verified to run its program (DEC-177)."""
        ...

    async def press_when(
        self, session_id: SessionId, key: str, allowed: Callable[[str], bool]
    ) -> bool:
        """Send one key, once, onto a `screen` that `allowed` accepts at that moment. False: not
        sent. Any raise means that is not known."""
        ...

    async def settle_turn(self, session_id: SessionId) -> None:
        """Take the running turn's mark away if the pane shows that it is over, for an agent whose
        hook does not tell of a turn that an answer ended. Never raises."""
        ...


@dataclass(frozen=True, slots=True)
class AskAnswerContext:
    """What the composition root hands each vertical to build its `AskAnswers`."""

    activity_directory: Path
    present_conversation: PresentConversation
    pane: AskPane
    newest: NewestReport
