"""The last tool call an agent's hook noted, for an ask that only the agent's screen shows."""

from __future__ import annotations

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


class AskNotes(Protocol):
    """At most one note per session, the last; never raises."""

    def keep(self, session_id: str, note: AskNote) -> None: ...

    def latest(self, session_id: str) -> AskNote | None: ...

    def sessions(self) -> tuple[str, ...]: ...

    def forget(self, session_id: str) -> None: ...
