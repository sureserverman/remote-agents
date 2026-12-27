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


#: What the pane's mark or fallback names, and why a mark that exists cannot be addressed.
#: A refusal never falls back to the resumed conversation or the binding.
@dataclass(frozen=True, slots=True)
class ConversationResolution:
    thread: str | None = None
    refusal: str | None = None
    from_mark: bool = False
    marked_at: datetime | None = None
    """When the trusted mark was written, for the permission pass's restart check."""


#: Every refusal reason starts with this, so a transient refusal can be retried once it clears.
UNTRUSTED_CONVERSATION_PREFIX = "its conversation mark cannot be trusted"


#: The conversation the session's pane runs now, or None when no control may address one.
#: A trusted hook mark wins; with no mark, the resumed conversation and then the thread the
#: session's binding names are used as before; a mark that cannot be trusted answers None.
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
