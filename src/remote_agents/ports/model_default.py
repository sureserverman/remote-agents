"""The outcome of giving one session its stored default model after launch."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from remote_agents.domain.models import SessionId


@dataclass(frozen=True, slots=True)
class ModelDefaultOutcome:
    """What one attempt to set a session's default model did.

    `retryable` is False for a refusal another pass cannot fix (a malformed model name, a
    permanent 4xx), and True for a missing server or a 5xx/429. `awaits_conversation` is not a
    refusal: the agent has not created the conversation yet, and may only do so at its first
    prompt, so the default stays owed and no prompt may wait for it.
    """

    applied: bool
    reason: str | None = None
    retryable: bool = False
    awaits_conversation: bool = False

    @classmethod
    def no_conversation_yet(cls) -> ModelDefaultOutcome:
        return cls(False, awaits_conversation=True)

    @classmethod
    def done(cls) -> ModelDefaultOutcome:
        return cls(True)

    @classmethod
    def refused(cls, reason: str, *, retryable: bool = False) -> ModelDefaultOutcome:
        return cls(False, reason, retryable)


class SessionModelDefaultApplier(Protocol):
    """Give a session on a provider's server its stored default model and variant, once."""

    async def set_model_default(
        self, session_id: SessionId, model: str, effort: str | None = None
    ) -> ModelDefaultOutcome:
        """Apply the default, or say why not and whether another pass may retry."""
        ...
