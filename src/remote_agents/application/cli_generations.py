"""Bind each `cursor-agent` session to the CLI generation its live pane runs (Stage 2, ARCH-04).

Two moments read a pane: right after a launch brings it up, and on every reconciliation pass
for a live session with no binding yet -- a row older than migration 29, or a launch the
service did not finish recording before a restart. Once bound, a session is never read
again: its program cannot change, and the binding is immutable.

**The pane is read, never the alias.** The channel switch repoints `cursor-agent` under any
pane that survives it, so what the alias resolves to now says nothing about a pane started
before. The process is the evidence (`adapters/agents/cursor/generation.py`).

**Unverified stays unverified.** A pane that reads as neither program is not bound, and is
not read again for the same process, so the pass does not run its probe every interval. It
is shown as unverified on both surfaces and left for manual attach. A reader or store failure
costs that binding, never the launch or the reconciliation pass around it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Protocol

from remote_agents.domain.cli_generation import (
    GENERATIONAL_PROFILES,
    CliGeneration,
    GenerationSource,
)
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.ports.terminal import TerminalObservation

_LOG = logging.getLogger(__name__)


class CliGenerations(Protocol):
    async def bind(
        self, session_id: SessionId, generation: CliGeneration, source: GenerationSource
    ) -> CliGeneration | None: ...

    async def generation_of(self, session_id: SessionId) -> CliGeneration | None: ...


class GenerationBinder:
    """Read a live pane's program once and keep the answer."""

    def __init__(
        self,
        generations: CliGenerations,
        live_process_id: Callable[[SessionId], Awaitable[int | None]],
        read_generation: Callable[[int], CliGeneration | None],
    ) -> None:
        self._generations = generations
        self._live_process_id = live_process_id
        self._read = read_generation
        # The process each unverified session was last read at, so it is not read again
        # until its pane runs another process.
        self._unverified: dict[SessionId, int] = {}

    async def bind_launched(
        self, session_id: SessionId, profile_id: ProfileId
    ) -> CliGeneration | None:
        """Called once a launch reports its pane up."""
        return await self._bind(session_id, profile_id, GenerationSource.LAUNCH)

    async def recover(self, observations: Iterable[TerminalObservation]) -> None:
        """Called with every reconciliation pass's observations."""
        for observation in observations:
            if not observation.live or observation.profile_id is None:
                continue
            if str(observation.profile_id) not in GENERATIONAL_PROFILES:
                continue
            try:
                if await self._generations.generation_of(observation.session_id) is not None:
                    continue
            except Exception:
                _LOG.exception("could not read the generation of %s", observation.session_id)
                continue
            await self._bind(
                observation.session_id, observation.profile_id, GenerationSource.RECOVERED
            )

    async def _bind(
        self, session_id: SessionId, profile_id: ProfileId, source: GenerationSource
    ) -> CliGeneration | None:
        if str(profile_id) not in GENERATIONAL_PROFILES:
            return None
        try:
            pid = await self._live_process_id(session_id)
            if pid is None or self._unverified.get(session_id) == pid:
                return None
            generation = await asyncio.to_thread(self._read, pid)
            # The pane must still run the process that was read: a PID that changed while
            # the probe ran was not this pane's program when the answer came back.
            if await self._live_process_id(session_id) != pid:
                return None
            if generation is None:
                self._unverified[session_id] = pid
                return None
            bound = await self._generations.bind(session_id, generation, source)
        except Exception:
            _LOG.exception("could not bind the cli generation of %s", session_id)
            return None
        self._unverified.pop(session_id, None)
        return bound
