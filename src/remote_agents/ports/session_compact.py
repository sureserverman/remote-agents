"""Asking an agent to compact its conversation: summarise it, and go on from the summary alone.

An agent that takes this from outside its pane declares it as `ProviderDescriptor.compact`. What was
compacted is gone for good, so the conversation named is the one the pane shows, or none.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, Self

from remote_agents.domain.models import SessionId


class CompactOutcome(StrEnum):
    """What came of asking once."""

    STARTED = "started"
    """The agent took it. It works on the summary now, and can still fail at it."""
    BUSY = "busy"
    """Not asked: the agent works or waits for an answer, and compacting would cut into that."""
    UNAVAILABLE = "unavailable"
    """Not asked, or refused by the agent: nothing was compacted."""
    UNCONFIRMED = "unconfirmed"
    """Asked, and no answer proved that the agent took it. Never asked again by itself."""


@dataclass(frozen=True, slots=True)
class CompactResult:
    outcome: CompactOutcome
    reason: str | None = None
    """Why it is unavailable: a key for the log, never a sentence (DEC-043)."""

    def __post_init__(self) -> None:
        if (self.outcome is CompactOutcome.UNAVAILABLE) != bool(self.reason):
            raise ValueError("one that is unavailable says why, and no other does")

    @classmethod
    def unavailable(cls, reason: str) -> Self:
        return cls(CompactOutcome.UNAVAILABLE, reason)


class SessionCompact(Protocol):
    async def compact(self, session_id: SessionId) -> CompactResult:
        """Ask once, for the conversation the session's pane shows. Returns before the summary is
        written, and raises for nothing the agent does."""
        ...
