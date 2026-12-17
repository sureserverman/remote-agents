"""Which engine an OpenCode 2 session runs on: its own private server or the shared service.

Only the shared service is reachable from a paired phone, so a new session goes there. Two
things keep a session private: a private server that already holds its conversation, and the
owner having switched the shared service off in OpenCode's own settings.

**The choice is made from this project's records, never from what the service lists.** The
service rebuilds every conversation in the same data directory, so it also lists sessions that
run on a private server, with their pending requests. Answering such a copy is accepted and
settles nothing (`docs/acceptance-opencode-pairing-scope.md`).

**One conversation has one engine.** Whenever the records cannot rule out a second one, the
launch is held and the reason kept for the surface to word. The choice and the launch happen
under one lock across processes: each engine locks only its own records, so two launches could
otherwise choose differently before either had written anything.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from remote_agents.adapters.agents.opencode.pairing import OpenCodePairing
from remote_agents.adapters.agents.opencode.server import (
    _CONVERSATION_VARIABLE,
    OpenCodeServer,
    _file_lock,
)
from remote_agents.adapters.agents.opencode.shared import (
    BINDINGS_DIRECTORY,
    SharedOpenCodeServers,
)
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_server import AgentServerAddress, ServerHold
from remote_agents.ports.host_pairing import ServiceAvailability, ServiceConfiguration
from remote_agents.ports.private_directory import open_private_directory

_LOG = logging.getLogger(__name__)


@dataclass
class OpenCodeEngines:
    """Both engines behind one port, each session routed to the one that holds it."""

    private: OpenCodeServer
    shared: SharedOpenCodeServers
    pairing: OpenCodePairing
    _holds: dict[SessionId, ServerHold] = field(default_factory=dict, init=False, repr=False)

    async def _choose(
        self, session_id: SessionId, conversation: str
    ) -> OpenCodeServer | SharedOpenCodeServers | ServerHold:
        private = self.private.records(session_id) or await self.private.serves(conversation)
        bound = self.shared.binds(session_id) or self.shared.holds(conversation)
        if private is None or bound is None:
            return ServerHold.UNREADABLE
        if private:
            return ServerHold.CONFLICT if bound else self.private
        reading = await self.pairing.reading()
        if reading.configured is ServiceConfiguration.DISABLED:
            # A turn can outlive its pane on the service, so a bound conversation may still
            # be running there. A private server beside it would be a second engine.
            return ServerHold.CONFLICT if bound else self.private
        if reading.availability is ServiceAvailability.FOREIGN_LISTENER:
            return ServerHold.FOREIGN_LISTENER
        # Unreadable settings or state go there too: it starts and serves nothing unverified.
        return self.shared

    def held(self, session_id: SessionId) -> ServerHold | None:
        """Why this session's last `ensure` answered None, or None when it did not."""
        return self._holds.get(session_id)

    def shares(self, session_id: SessionId) -> bool | None:
        """Whether this session is on the shared service, which a paired phone can reach."""
        engine = self._engine(session_id)
        return None if engine is None else engine is self.shared

    def places(self) -> Mapping[SessionId, bool] | None:
        private, shared = self.private.recorded(), self.shared.bound()
        if private is None or shared is None:
            return None
        # Recorded on both counts as shared: what interrupts the service may interrupt it.
        return dict.fromkeys(private, False) | dict.fromkeys(shared, True)

    # -- the port --------------------------------------------------------

    async def ensure(
        self,
        session_id: SessionId,
        folder: Path,
        environment: Mapping[str, str],
        *,
        live: Collection[SessionId] | None = None,
    ) -> AgentServerAddress | None:
        self._holds.pop(session_id, None)
        conversation = environment.get(_CONVERSATION_VARIABLE, "")
        async with self._launching() as locked:
            if not locked:
                _LOG.error("could not lock the OpenCode launches; holding %s", session_id)
                self._holds[session_id] = ServerHold.UNREADABLE
                return None
            return await self._ensure(session_id, conversation, folder, environment, live)

    @contextlib.asynccontextmanager
    async def _launching(self):
        """One launch at a time on this host. Yields False when that cannot be had."""
        directory = open_private_directory(self.shared.state_directory / BINDINGS_DIRECTORY)
        if directory is None:
            yield False
            return
        async with contextlib.AsyncExitStack() as stack:
            try:
                await stack.enter_async_context(_file_lock(directory / ".launch.lock"))
            except OSError:
                yield False
                return
            yield True

    async def _ensure(
        self,
        session_id: SessionId,
        conversation: str,
        folder: Path,
        environment: Mapping[str, str],
        live: Collection[SessionId] | None,
    ) -> AgentServerAddress | None:
        chosen = await self._choose(session_id, conversation)
        if isinstance(chosen, ServerHold):
            self._holds[session_id] = chosen
            return None
        if chosen is self.shared:
            address = await self.shared.ensure(session_id, folder, environment, live=live)
        else:
            address = await chosen.ensure(session_id, folder, environment)
        if address is None:
            taken = chosen is self.shared and self.shared.holds(conversation, besides=session_id)
            self._holds[session_id] = (
                ServerHold.CONFLICT
                if taken
                else ServerHold.STATE_UNREADABLE
                if chosen is self.shared and await self._state_unreadable()
                else ServerHold.UNREADABLE
            )
        return address

    async def _state_unreadable(self) -> bool:
        """Whether the shared service's own state or settings cannot be read, read again now."""
        reading = await self.pairing.reading()
        return (
            reading.configured is ServiceConfiguration.UNREADABLE
            or reading.availability is ServiceAvailability.UNREADABLE
        )

    def _engine(self, session_id: SessionId) -> OpenCodeServer | SharedOpenCodeServers | None:
        """The one engine this session is recorded on. Recorded on both is neither."""
        private, shared = self.private.records(session_id), self.shared.binds(session_id)
        if private and shared:
            return None
        return self.private if private else self.shared if shared else None

    async def address(self, session_id: SessionId) -> AgentServerAddress | None:
        engine = self._engine(session_id)
        return None if engine is None else await engine.address(session_id)

    async def conversation(self, session_id: SessionId) -> str | None:
        engine = self._engine(session_id)
        return None if engine is None else await engine.conversation(session_id)

    async def end_turn(self, session_id: SessionId) -> bool:
        return not self.shared.binds(session_id) or await self.shared.end_turn(session_id)

    async def stop(self, session_id: SessionId, *, failed_launch: bool = False) -> None:
        """Stop the session's private server and drop its binding, whichever it has."""
        self._holds.pop(session_id, None)
        if self.private.records(session_id):
            await self.private.stop(session_id)
        if self.shared.binds(session_id):
            await self.shared.stop(session_id, failed_launch=failed_launch)

    def set_work_probe(self, probe: Callable[[SessionId], Awaitable[bool | None]]) -> None:
        self.private.set_work_probe(probe)
        self.shared.set_work_probe(probe)

    async def sweep(self, live: Collection[SessionId] | None) -> None:
        await self.private.sweep(live)
        await self.shared.sweep(live)
