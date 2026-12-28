"""The provider server one managed session's turns run in, owned by this service or shared.

Some agents run their turns in a process outside the pane: Codex in its shared app-server
daemon, and OpenCode 2 either in the shared background service or in a private server. Where
the pane is only a client, the pane cannot be asked what the agent is doing, and it cannot be
told to answer an ask -- both live on the server.

This port is the narrow part of using one: an address and a credential for a session. A server
this service owns is kept alive across a pane restart and stopped with the session. A shared
one belongs to the provider and the owner, so what starts and stops here is only the session's
place on it. It says nothing about which program
is behind it, what it speaks, or how many the host could run; each vertical implements it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Protocol

from remote_agents.domain.models import SessionId


@dataclass(frozen=True, slots=True)
class AgentServerAddress:
    """Where a session's server listens, and the credential that reaches it.

    Both halves are runtime facts, not configuration. For an owned server the port is chosen and
    the password minted when it starts; for a shared one both are read from the record the
    provider's running server keeps. The password is a secret and is never written to a log, a
    notification or a decision record.
    """

    base_url: str
    password: str = field(repr=False)
    instance: str = ""
    """Which run of the server this is, as an opaque value; empty when the owner cannot say.

    A server that restarts can keep its address and its password while every pending request
    in it is replaced. Two addresses with different instances are two different engines.
    """
    shared: bool = False
    """Whether other sessions, the owner's own included, run on this same server.

    A pane on a shared server finds it through the provider's own settings and is handed
    neither the credential nor this service's name for the session: a shared server started by
    that pane would pass both on to every session it runs.
    """

    def __str__(self) -> str:
        """The base URL alone: a str() of this must never leak the credential."""
        return self.base_url


class ServerHold(Enum):
    """Why a launch is held instead of being given a server, for a surface to word."""

    FOREIGN_LISTENER = "foreign listener"
    """Another program holds the address the server needs."""
    UNREADABLE = "unreadable"
    """No server could be started or verified: it did not come up, or did not answer as itself."""
    STATE_UNREADABLE = "state unreadable"
    """The shared service's own state or settings cannot be read, so it is not used."""
    CONFLICT = "conflict"
    """Two servers, or two sessions, may hold this conversation."""
    PERMISSIONS = "permissions"
    """The server did not take the permissions the owner chose for this session."""


class AgentServers(Protocol):
    """One provider's servers, keyed by the managed session whose turns they run."""

    async def ensure(
        self,
        session_id: SessionId,
        folder: Path,
        environment: Mapping[str, str],
        *,
        live: Collection[SessionId] | None = None,
    ) -> AgentServerAddress | None:
        """An address listening for this session, starting one when none answers.

        `environment` is the launch's own: an owned server is where an agent's hooks run, so
        the identity that tells those hooks which session they belong to has to be in the
        server's environment, not only in the pane's. A shared server never receives it: it
        runs other sessions too, and only the conversation is read from it here.

        `live` names the sessions whose agents are running, or is None when that could not be
        read. A resumed conversation may be taken over from a session that is not among them,
        and never from one that is.

        Returns None when no server could be verified. The caller holds the launch rather than
        opening a pane on an engine nobody tracks.
        """
        ...

    def held(self, session_id: SessionId) -> ServerHold | None:
        """Why this session's last `ensure` answered None, or None when no reason was kept."""
        ...

    def shares(self, session_id: SessionId) -> bool | None:
        """Whether this session is recorded on a shared server: False for one of its own, None
        when it is recorded on neither or on both."""
        ...

    def places(self) -> Mapping[SessionId, bool] | None:
        """Every session that has a record here: True on a shared server, False on its own.

        None when the records cannot all be named, which is never the same as none. A record
        whose content is unreadable still names its session.
        """
        ...

    async def address(self, session_id: SessionId) -> AgentServerAddress | None:
        """The address this session already has and that still answers, or None."""
        ...

    async def conversation(self, session_id: SessionId) -> str | None:
        """The provider conversation this session's server was launched for, if recorded.

        Recorded at launch, so a resumed session's controls address the conversation it was
        resumed into *before* its first turn writes a mark. None when this provider keeps no
        such record, or the session has no server.
        """
        ...

    async def end_turn(self, session_id: SessionId) -> bool:
        """End this session's running turn where its server outlives it. False when the server
        did not confirm that nothing of it runs any more.

        True with nothing done when `stop` ends the server itself, or when there is no server.
        """
        ...

    async def stop(self, session_id: SessionId, *, failed_launch: bool = False) -> None:
        """Stop this session's server and forget it; a session with none is a no-op.

        A shared server is left running: only the session's place on it is given up, and not
        even that while the session's turn is known to be running there. `failed_launch` says
        that no turn was ended first, so the place is then kept while that is unknown too.
        """
        ...

    def set_work_probe(self, probe: Callable[[SessionId], Awaitable[bool | None]]) -> None:
        """Tell the owner how to ask whether a session has work running.

        A sweep may only stop a server whose session is provably not working, and that answer
        comes from the provider's own control. An implementation that keeps no such probe is a
        no-op rather than an error: the capability is optional by construction.
        """
        ...

    async def sweep(self, live: Collection[SessionId] | None) -> None:
        """Do what `stop` does for sessions not among `live`, after a grace period.

        `None` means the caller could not take a trustworthy inventory, and answers "do
        nothing": an empty set from a failed read would stop every server on the host.

        A crash, a service restart or a stop that failed leaves a server with no pane. The
        grace period is what keeps a launch's own server, started a moment before its pane
        exists, out of the sweep.
        """
        ...
