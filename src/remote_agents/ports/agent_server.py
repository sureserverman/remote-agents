"""A provider server this service starts for one managed session and owns.

Some agents run their turns in a process outside the pane: Codex in its shared app-server
daemon, and OpenCode 2 either in the shared background service or in a private server. Where
the pane is only a client, the pane cannot be asked what the agent is doing, and it cannot be
told to answer an ask -- both live on the server.

This port is the narrow part of owning one: an address and a credential for a session, kept
alive across a pane restart and stopped with the session. It says nothing about which program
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
    """Where an owned server listens, and the credential that reaches it.

    Both halves are runtime facts, not configuration: the port is chosen when the server starts
    and the password is minted with it, so neither is ever read from the operator's files. The
    password is a secret and is never written to a log, a notification or a decision record.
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
    """The state that says which server is safe to use cannot be read or verified."""
    CONFLICT = "conflict"
    """Two servers, or two sessions, may hold this conversation."""


class AgentServers(Protocol):
    """One provider's owned servers, keyed by the managed session that owns them."""

    async def ensure(
        self, session_id: SessionId, folder: Path, environment: Mapping[str, str]
    ) -> AgentServerAddress | None:
        """An address listening for this session, starting one when none answers.

        `environment` is the launch's own: the server is where an agent's hooks run, so the
        identity that tells those hooks which session they belong to has to be in the
        server's environment, not only in the pane's. It is also where the credential is
        returned from -- as a value, never a stored secret.

        Returns None when no server could be brought up; the caller then launches the pane
        the way it did before this port existed, so a provider that cannot be served still
        starts rather than failing the launch.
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

    async def stop(self, session_id: SessionId) -> None:
        """Stop this session's server and forget it; a session with none is a no-op."""
        ...

    def set_work_probe(self, probe: Callable[[SessionId], Awaitable[bool | None]]) -> None:
        """Tell the owner how to ask whether a session has work running.

        A sweep may only stop a server whose session is provably not working, and that answer
        comes from the provider's own control. An implementation that keeps no such probe is a
        no-op rather than an error: the capability is optional by construction.
        """
        ...

    async def sweep(self, live: Collection[SessionId] | None) -> None:
        """Stop servers whose session is not among `live`, after a grace period.

        `None` means the caller could not take a trustworthy inventory, and answers "do
        nothing": an empty set from a failed read would stop every server on the host.

        A crash, a service restart or a stop that failed leaves a server with no pane. The
        grace period is what keeps a launch's own server, started a moment before its pane
        exists, out of the sweep.
        """
        ...
