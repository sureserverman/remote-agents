"""The latest tool calls an agent's hook noted, for an ask that only the agent's screen shows."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

#: The longest command a note keeps whole. More than an answer can show (`ASK_TEXT_LIMIT`), so that
#: one too long to be answered is still told from one that was never noted.
MAXIMUM_COMMAND_CHARACTERS = 2000
#: The conversation's own calls kept of a session, and those made `aside`. With that many of either,
#: an earlier one may be gone. Those made aside are kept until the turn ends, so more of them.
CALLS_KEPT = 32
ASIDE_CALLS_KEPT = 128


@dataclass(frozen=True, slots=True)
class AskNote:
    """One tool call, told before anybody knows whether the agent will ask about it."""

    at: datetime
    """When the hook ran, always zone-aware. Two calls of one session differ by it."""

    detail: str | None
    """What the call is about, as one bounded line (`bounded_detail_line`), or None when it says
    nothing a surface could use and tells only that a call was made."""

    ask: str | None
    """The class of thing it would ask about, as a token `ask_class` reads."""

    aside: bool = False
    """Whether another than the session's own conversation made the call: a subagent, or an agent
    that the session runs as a command. Either goes on while the conversation itself waits."""

    command: str | None = None
    """The command it runs, exactly as the agent gave it, for the owner to allow. None for any other
    call, and for one longer than `MAXIMUM_COMMAND_CHARACTERS`: never a part of it."""

    letters: int | None = None
    """How many letters of a longer command its card is sure to show, to tell that card from a
    shorter one. None too when a control character in it could draw over them."""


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
    """The last calls of each session, as many as are kept of each kind; never raises."""

    def keep(self, session_id: str, note: AskNote) -> None: ...

    def latest(self, session_id: str) -> tuple[AskNote, ...]:
        """Oldest first."""
        ...

    def forget(self, session_id: str) -> None: ...

    def forget_own(self, session_id: str) -> None:
        """Forget all but the calls made `aside`."""
        ...

    def sweep(self, kept: Collection[str]) -> None:
        """Forget every session's but these, and what a killed hook left half written."""
        ...
