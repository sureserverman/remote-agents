"""An agent's own way in for a message, where it has one into the session its pane shows.

Every message used to be pasted into the pane (DEC-099). Some agents also take one from outside
it: over the server their turns run on, or through a file this project put in them. A vertical
that has such a way declares it as `ProviderDescriptor.message_route`, and
`application.message_delivery` alone chooses between it and the paste.

A route answers in the paste's own words (`PromptDelivery`), under the paste's own rule: once a
message may have left, an answer that does not prove it arrived is `UNCONFIRMED`, never `REFUSED`,
and nobody sends it again.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol, Self

from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_server import AgentServers
from remote_agents.ports.terminal import PromptDelivery
from remote_agents.ports.turn_interrupt import PresentConversation

#: Reads one thing off the session's pane: its terminal title, or its screen as plain text. Raises
#: when it cannot be read.
type PaneRead = Callable[[SessionId], Awaitable[str]]


class RouteUnusable(Exception):
    """A route that was ready closed before the message left. Raised only when nothing was sent,
    since the message is typed after it."""


class RouteStatus(StrEnum):
    """Whether a session's route can be used now."""

    READY = "ready"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class RouteState:
    """What a route says of one session before anything is sent."""

    status: RouteStatus
    reason: str | None = None
    """Why it is unavailable: a key for the log, never a sentence (DEC-043)."""

    def __post_init__(self) -> None:
        if (self.status is RouteStatus.UNAVAILABLE) != bool(self.reason):
            raise ValueError("an unavailable route says why, and a ready one has nothing to say")

    @classmethod
    def ready(cls) -> Self:
        return cls(RouteStatus.READY)

    @classmethod
    def unavailable(cls, reason: str) -> Self:
        return cls(RouteStatus.UNAVAILABLE, reason)

    @property
    def is_ready(self) -> bool:
        return self.status is RouteStatus.READY


class MessageRoute(Protocol):
    """One agent's way in for a message, addressed by session."""

    words: str
    """How a message reaches the agent, for the owner to read after "Messages go": `through its
    server`."""

    steers: bool
    """Whether `steer` can put a message into a turn that runs."""

    async def ready(self, session_id: SessionId) -> RouteState:
        """Whether a message can go this way now. Sends nothing.

        `UNAVAILABLE` sends the caller to the paste, so it is the answer only for a route that
        cannot be used at all. A running turn or an open question is `send`'s to refuse: pasted,
        the message would meet the same one.
        """
        ...

    async def send(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        """Start a turn with `text`, once. `token` is new for each message.

        `REFUSED` only when nothing was sent. An answer that does not prove the agent took the
        message is `UNCONFIRMED`. Raises `RouteUnusable` when `ready` would no longer hold, and
        only before anything was sent.
        """
        ...

    async def steer(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        """Put `text` into the turn that runs, once. Asked only of a route that `steers`.

        `REFUSED` only when nothing was sent: `NO_TURN` when no turn runs, `DIALOG` when the agent
        waits for an answer, which the text would be read beside, and `BUSY` when what runs takes
        no message. Otherwise as `send`: `UNCONFIRMED` without proof, and `RouteUnusable` only
        before anything was sent.
        """
        ...


@dataclass(frozen=True, slots=True)
class MessageRouteContext:
    """What the composition root hands each vertical to build its `MessageRoute`."""

    activity_directory: Path
    present_conversation: PresentConversation
    """The proven conversation, and None too for a session with no permission row: an older build
    started its pane with flags, off the server its agent shares."""
    servers: Mapping[str, AgentServers]
    """The servers this service owns, by profile. An agent with none is absent."""
    pane_title: PaneRead
    pane_screen: PaneRead
    """Both for an agent whose server can run what its pane does not show."""
