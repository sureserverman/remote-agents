"""The service's side of a thread binding: which launches want one, and whether it came."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

#: What a thread set aside says when it is nobody's sub-agent: no pane claimed it.
FOREIGN = "foreign"
#: Ends a thread in what a pane was asked about when its question waited long for the pane. The
#: pane may have shown it in between, so its answer does not say the thread was never its own.
LATE = "?"
#: Ends a second entry beside a thread its pane was asked about twice. There is no third question.
#: It ends as `LATE` does, which every release passes over, so an older one never takes it for a
#: thread.
TWICE = "!" + LATE


class PendingBinding(StrEnum):
    """Where a session's binding stands, as its pending file says."""

    NONE = "none"
    """No file: the launch never asked, or the nonce has been spent."""
    WANTED = "wanted"
    """The launch asked, and nothing has been typed."""
    TRIED = "tried"
    """A nonce was minted for it. A service that finds this after a restart tries once more."""
    RETRIED = "retried"
    """A nonce was minted for the second try. No third."""
    GAVE_UP = "gave_up"
    UNTRUSTED = "untrusted"
    """The files are there and cannot be trusted. Nothing is typed."""

    @property
    def owed(self) -> bool:
        """Whether a line is still to be typed or answered."""
        return self in (PendingBinding.WANTED, PendingBinding.TRIED, PendingBinding.RETRIED)


@dataclass(frozen=True, slots=True)
class ProvenThread:
    """The thread a pane's own line named, and when it first did."""

    thread: str
    since: datetime


class ThreadBindings(Protocol):
    def request(self, session_id: str) -> None: ...
    def state(self, session_id: str) -> PendingBinding: ...
    def mint(self, session_id: str, *, retry: bool = False) -> str: ...
    def release(self, session_id: str, *, retry: bool = False) -> None:
        """Nothing was typed with the last nonce minted, so that try is not counted."""
        ...

    def give_up(self, session_id: str) -> None: ...
    def prune(self, live_sessions: Collection[str]) -> None: ...
    def names(self, session_id: str, hook_name: str) -> bool: ...
    def ask_again(self, session_id: str) -> None:
        """This session's pane is owed the question again. It keeps its thread until it answers."""
        ...

    def withdraw(self, session_id: str) -> None:
        """Drop a question no line was typed for."""
        ...

    def proven(self, session_id: str) -> ProvenThread | None: ...
    def owner(self, thread_id: str) -> str | None: ...
    def asked(self, session_id: str) -> tuple[frozenset[str], datetime] | None:
        """The threads its pane was asked about, and when last; None when never since launch.

        One it may be asked about once more ends in `LATE`; one asked about twice is there
        again, ending in `TWICE`."""
        ...

    def record_asked(
        self, session_id: str, threads: Collection[str], *, late: bool = False
    ) -> None: ...
    def restore_asked(
        self, session_id: str, earlier: tuple[frozenset[str], datetime] | None
    ) -> None: ...
    def aside(self, thread_id: str) -> str | None:
        """`FOREIGN`, or the parent of a sub-agent's thread; None for a thread not set aside."""
        ...

    def set_aside(
        self, thread_id: str, parent: str | None = None, *, sessions: Collection[str] = ()
    ) -> None: ...
    def left_by(self, thread_id: str) -> str | None:
        """The session whose pane last showed the thread and has left it."""
        ...

    def signs(self, sessions: Collection[str]) -> dict[str, datetime]:
        """The threads a hook named beside these sessions that some pane has yet to answer for."""
        ...

    def sign(self, thread_id: str, session_id: str) -> None:
        """A hook named the thread just now. Asks again whoever may be asked about it again."""
        ...

    def drop_sign(self, thread_id: str) -> None: ...
    def marked_elsewhere(
        self, session_id: str, thread_id: str | None, *, filed_under: str | None = None
    ) -> str | None:
        """The thread a hook marked for the session that its pane has not answered for.

        `filed_under` reads another session's mark: a hook may file this pane's turn there."""
        ...
