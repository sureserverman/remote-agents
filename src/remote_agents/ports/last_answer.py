"""An agent's last finished answer, read from the agent's own server when the owner asks.

A vertical whose agent can be asked for it declares a reader as `ProviderDescriptor.last_answer`.
The text is the agent's own words in full, which nothing else here holds (DEC-037): it is handed to
the one who asked and kept nowhere, so neither type here says it when it is printed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol, Self

from remote_agents.domain.models import SessionId


class AnswerState(StrEnum):
    """Whether there is an answer to show, and why not."""

    ANSWERED = "answered"
    NONE = "none"
    """The agent was asked, and its conversation holds no finished answer yet."""
    UNREACHABLE = "unreachable"
    """The agent's server did not say: it is down, refused, or did not answer in time."""
    UNPROVEN = "unproven"
    """Not asked: which conversation the session's pane shows is not proven (DEC-207)."""


@dataclass(frozen=True, slots=True)
class LastAnswer:
    state: AnswerState
    text: str = field(default="", repr=False)

    @classmethod
    def of(cls, text: str) -> Self:
        return cls(AnswerState.ANSWERED, text)

    @classmethod
    def without(cls, state: AnswerState) -> Self:
        if state is AnswerState.ANSWERED:
            raise ValueError("an answer has a text")
        return cls(state)


class LastAnswerReader(Protocol):
    async def read(self, session_id: SessionId) -> LastAnswer:
        """The last finished answer in the conversation the session's pane is proven to show,
        never what a running turn has written so far. Changes nothing in the session."""
        ...
