"""Ending the turn an agent is running, with its session, its pane and its draft kept.

One question and one act for an agent reached without an `AgentControl`: over its own server by
the turn's id (Codex), or with the one key its screen was measured to take (`InterruptKey`, sent
by the terminal under its key lock). A turn is named by when it started, as `AgentControl` names
it: what was offered for one turn must not end the next (DEC-191).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from remote_agents.domain.models import SessionId


@dataclass(frozen=True, slots=True)
class ConversationResolution:
    """Which conversation a pane shows, as far as the pane itself has said.

    With `pending` or `refusal`, `thread` is what was last known, for the record only."""

    thread: str | None = None
    refusal: str | None = None
    """Why none can be addressed until something changes."""
    pending: str | None = None
    """Why none is addressed yet: the pane is still to be asked, or to answer."""
    proven_at: datetime | None = None
    """When the pane first said `thread`, for the permission pass's restart check. None for a
    conversation known since the session's launch."""

    @property
    def addressable(self) -> str | None:
        return None if self.refusal is not None or self.pending is not None else self.thread


#: What every refusal of a conversation starts with, so it can be tried again once it clears.
#: The first is also what 0.105.0 and earlier stored for a session that shared its folder.
UNTRUSTED_CONVERSATION_PREFIX = "its conversation mark cannot be trusted"
UNPROVEN_CONVERSATION_PREFIX = "its conversation is not proven"
#: What a session's page says while its pane is still to say which conversation it shows.
CONVERSATION_PENDING = "waiting for an empty, idle pane to confirm its conversation"
CONVERSATION_REFUSALS = (UNTRUSTED_CONVERSATION_PREFIX, UNPROVEN_CONVERSATION_PREFIX)


#: The conversation the session's pane has said it shows, or None when no control may address
#: one: `ConversationResolution.addressable`.
type PresentConversation = Callable[[SessionId], Awaitable[str | None]]


class InterruptOutcome(StrEnum):
    """What came of asking the agent to interrupt the running turn."""

    INTERRUPTED = "interrupted"
    NOT_RUNNING = "not-running"
    ALREADY_DONE = "already-done"
    STALE = "stale"
    UNKNOWN = "unknown"
    UNAVAILABLE = "unavailable"
    #: For an agent interrupted with a key: why none was sent.
    UNVERIFIED = "unverified"
    ASKING = "asking"
    HOLDS_TEXT = "holds-text"
    KEYS_BUSY = "keys-busy"


@dataclass(frozen=True, slots=True)
class InterruptKey:
    """The one key that ends a running turn. Sent once: a second may do something else."""

    key: str
    keeps_draft: bool
    """Whether a typed draft survives it. False sends nothing over a draft."""
    cut_off: str
    """The line the agent draws under a turn this key ended, as a pattern over the plain screen.
    Without it, the turn is over by the agent's own hook, or by the prompt back in the box."""
    waits: tuple[str, ...] = ()
    """The busy screens on which the key ends a wait of the agent's own, as patterns like
    `ComposerScreen.busy`. How the turn ended was settled before the wait, so what the agent
    reports next confirms nothing: the key is sent there, and never said to have interrupted."""
    hook_tells: bool = True
    """Whether the agent's hook tells of a turn this key ended. False for one that sends nothing:
    then a turn its hook ended had finished by itself, and only `cut_off` confirms the key."""
    closes: tuple[str, ...] = ()
    """The busy screens on which the key closes something the owner opened and leaves the turn
    running, as patterns like `ComposerScreen.busy`. No key is sent there."""


class TurnInterrupt(Protocol):
    async def running_turn(self, session_id: SessionId) -> datetime | None:
        """When the turn that can be ended now started, or None when there is none. Raises when
        that could not be read."""
        ...

    async def interrupt_turn(self, session_id: SessionId, started: datetime) -> InterruptOutcome:
        """End the turn that started at `started`, and no other. One request or key, never
        repeated. INTERRUPTED only when the agent was seen to stop."""
        ...
