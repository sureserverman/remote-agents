"""OpenCode's Remote Control: the machine's own pairing link, and whether it is being served.

Claude's Remote Control is a pane action and Codex's is a host setting on its daemon. OpenCode's
is a third shape: one background service per host, which prints a one-time link that connects a
browser or the app to *every* session that service owns. Turning it on means starting that
service; turning it off means stopping it, which disconnects what it served.

The internet-exposing variant exists (`opencode pair --remote`) and says so itself before it
runs. This port carries the reading and the three actions, and nothing about words: a surface
states the exposure in its own sentence (DEC-043).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol


class PairingState(Enum):
    """What the host's OpenCode service is doing, in the four readings that differ."""

    SERVING = "serving"
    """The service is up and answering; a link can be minted now."""
    STOPPED = "stopped"
    """Installed, not running: nothing is served and no phone can reach this host."""
    DISABLED = "disabled"
    """The operator has turned the shared service off, so a link would never work."""
    UNREACHABLE = "unreachable"
    """`opencode` did not answer, or is not installed. Never reported as "off"."""


@dataclass(frozen=True, slots=True)
class PairingReading:
    state: PairingState
    remote_route: bool
    """Whether the stored service settings carry a remote route, i.e. remote access was set up."""


@dataclass(frozen=True, slots=True)
class PairingLink:
    """A one-time link. It expires by the provider's own rule and is shown once."""

    url: str = field(repr=False)
    """The link itself: a credential. `repr=False`, so no log line or traceback carries it."""


class HostPairing(Protocol):
    """One provider's host-level pairing, read and changed by the surface that shows it."""

    async def reading(self) -> PairingReading:
        """What the service is doing now, from its own settings and status."""
        ...

    async def enable(self) -> bool:
        """Start the shared service. False when it would not start."""
        ...

    async def disable(self) -> bool:
        """Stop the shared service. False when it would not stop."""
        ...

    async def pair(self, *, remote: bool) -> PairingLink | None:
        """Mint a one-time link, exposing the server to the internet only when asked.

        None when the service refused -- which is what a stopped service does, because pairing
        needs the shared one.
        """
        ...
