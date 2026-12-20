"""Bind each session of a profile whose alias runs several programs to the program its live
pane runs (Stage 2, ARCH-04). Which profiles those are is the program table's answer (BL-154).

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
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Protocol

from remote_agents.domain.cli_generation import (
    CliGeneration,
    GenerationSource,
    ProgramTable,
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
        *,
        programs: ProgramTable,
        now: Callable[[], float] = time.monotonic,
        retry_after: float = 300.0,
        probes: int = 4,
        recover_bound: float = 12.0,
    ) -> None:
        self._generations = generations
        # Which profiles are read at all, and which readings are believed: a reading no
        # program of the profile declares is not bound (BL-154).
        self._programs = programs
        self._live_process_id = live_process_id
        self._read = read_generation
        self._now = now
        self._retry_after = retry_after
        # The process each unverified session was last read at, and when. Not read again
        # until its pane runs another process or `retry_after` has passed: a read that landed
        # before a launcher script exec'd the agent (same pid), or a probe that timed out, is
        # not the pane's final answer.
        self._unverified: dict[SessionId, tuple[int, float]] = {}
        # How many panes one reconciliation pass reads at once, and how long the whole pass
        # may spend reading (BL-153): eight unbound panes after a restart used to cost eight
        # probe bounds, in turn, inside the pass.
        self._recover_bound = recover_bound
        # The probe slots, held from before a pane is read until its reader *thread* returns,
        # not until the task awaiting it does: a probe cut off by the bound keeps running its
        # thread (up to the reader's own bound), and the next pass must not start a fifth.
        self._slots = asyncio.Semaphore(probes)

    async def bind_launched(
        self, session_id: SessionId, profile_id: ProfileId
    ) -> CliGeneration | None:
        """Called once a launch reports its pane up."""
        return await self._bind(session_id, profile_id, GenerationSource.LAUNCH)

    async def recover(self, observations: Iterable[TerminalObservation]) -> None:
        """Called with every reconciliation pass's observations.

        The unbound panes are read together, at most `probes` reads at once -- counted until
        each read's thread returns, so a read the bound cut off still holds its slot in the
        next pass -- and the whole pass returns within `recover_bound`. A pane the bound cuts
        off is not marked read, so the next pass reads it; one probe that fails costs only its
        own binding. Cancelling the pass cancels every probe it started.
        """
        unbound = []
        for observation in observations:
            if not observation.live or observation.profile_id is None:
                continue
            if not self._programs.runs_several(observation.profile_id):
                continue
            try:
                if await self._generations.generation_of(observation.session_id) is not None:
                    continue
            except Exception:
                _LOG.exception("could not read the generation of %s", observation.session_id)
                continue
            unbound.append((observation.session_id, observation.profile_id))
        if not unbound:
            return

        async def probe(session_id: SessionId, profile_id: ProfileId) -> None:
            await self._slots.acquire()
            handed: list[asyncio.Future] = []
            try:
                await self._bind(
                    session_id, profile_id, GenerationSource.RECOVERED, on_read=handed.append
                )
            finally:
                if handed:
                    # The thread now owns the slot and gives it back when it returns.
                    handed[0].add_done_callback(lambda _read: self._slots.release())
                else:
                    self._slots.release()

        tasks = [asyncio.create_task(probe(*pane)) for pane in unbound]
        cut_off: set[asyncio.Task] = set(tasks)
        try:
            _done, cut_off = await asyncio.wait(tasks, timeout=self._recover_bound)
        finally:
            # On the bound, and when the pass itself is cancelled (a shutdown): no probe
            # outlives `recover` to write to a store its owner may be closing.
            for task in cut_off:
                task.cancel()
            if cut_off:
                await asyncio.gather(*cut_off, return_exceptions=True)
        if cut_off:
            _LOG.warning(
                "%d of %d unbound panes were not read within %.0fs; the next pass reads them",
                len(cut_off),
                len(unbound),
                self._recover_bound,
            )

    async def _bind(
        self,
        session_id: SessionId,
        profile_id: ProfileId,
        source: GenerationSource,
        *,
        on_read: Callable[[asyncio.Future], object] | None = None,
    ) -> CliGeneration | None:
        if not self._programs.runs_several(profile_id):
            return None
        try:
            pid = await self._live_process_id(session_id)
            if pid is None:
                return None
            previous = self._unverified.get(session_id)
            if (
                previous is not None
                and previous[0] == pid
                and self._now() - previous[1] < self._retry_after
            ):
                return None
            read = asyncio.get_running_loop().run_in_executor(None, self._read, pid)
            if on_read is not None:
                on_read(read)
            # Shielded: a cancelled probe stops waiting, and the read's own future still ends
            # only when its thread returns, which is when `recover` gives its slot back.
            generation = await asyncio.shield(read)
            # The pane must still run the process that was read: a PID that changed while
            # the probe ran was not this pane's program when the answer came back.
            if await self._live_process_id(session_id) != pid:
                return None
            if not self._programs.knows(profile_id, generation):
                self._unverified[session_id] = (pid, self._now())
                return None
            bound = await self._generations.bind(session_id, generation, source)
        except Exception:
            _LOG.exception("could not bind the cli generation of %s", session_id)
            return None
        self._unverified.pop(session_id, None)
        return bound
