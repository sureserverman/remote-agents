"""The last tool call an agent's hook noted, for an ask that only the agent's screen shows."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True)
class AskNote:
    """One tool call, told before anybody knows whether the agent will ask about it."""

    at: datetime
    """When the hook ran, always zone-aware. Two calls of one session differ by it."""

    detail: str
    """What the call is about, as one bounded line (`bounded_detail_line`)."""

    ask: str | None
    """The class of thing it would ask about, as a token `ask_class` reads."""

    aside: bool = False
    """Whether a subagent made the call, which goes on while the conversation itself waits."""


@dataclass(frozen=True, slots=True, eq=False)
class AskCard:
    """The question on an agent's screen, as its vertical reads it."""

    mark: str
    """What tells this question from the next one, holding no word of either: a digest."""

    shows: Callable[[str], bool]
    """Whether the question is about this note's `detail`, as far as the screen shows it all."""

    holds_up: bool = True
    """Whether the conversation itself asks, and so makes no other call until it is answered."""


class AskNotes(Protocol):
    """At most one note per session, the last; never raises."""

    def keep(self, session_id: str, note: AskNote) -> None: ...

    def latest(self, session_id: str) -> AskNote | None: ...

    def forget(self, session_id: str) -> None: ...

    def sweep(self, kept: Collection[str]) -> None:
        """Forget every session's but these, and what a killed hook left half written."""
        ...
