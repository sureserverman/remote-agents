"""Binding a `cursor-agent` session to the CLI generation its live pane was verified to run.

At launch, and again after a restart for a live session with no binding yet (an old row, or
a launch the service did not finish recording). A pane whose program cannot be verified
stays unbound, so it reads as unverified on both surfaces and is left for manual attach.
"""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import UTC, datetime

import pytest

from remote_agents.adapters.agents.cursor.generation import GROK as GROK_PROGRAM
from remote_agents.adapters.agents.registry import program_table
from remote_agents.adapters.sqlite.cli_generations import SQLiteCliGenerations
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.application.cli_generations import GenerationBinder
from remote_agents.domain.cli_generation import CliGeneration
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.terminal import TerminalObservation


class _Host:
    """Live panes by session, and what each PID's program reads as."""

    def __init__(self) -> None:
        self.pids: dict[SessionId, int] = {}
        self.programs: dict[int, CliGeneration | None] = {}
        self.reads: list[int] = []

    async def live_process_id(self, session_id: SessionId) -> int | None:
        return self.pids.get(session_id)

    def read(self, pid: int) -> CliGeneration | None:
        self.reads.append(pid)
        return self.programs.get(pid)


@pytest.fixture
def parts(tmp_path):
    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    generations = SQLiteCliGenerations(connection)
    host = _Host()
    binder = GenerationBinder(
        generations, host.live_process_id, host.read, programs=program_table()
    )
    return store, generations, host, binder


async def _saved(store, profile: str = "cursor-agent") -> SessionId:
    session_id = SessionId.new()
    await store.save(
        SessionRecord(
            session_id,
            ProjectId("opaque-editor"),
            ProfileId(profile),
            SessionDisplayIdentity("opaque-editor", profile, "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )
    )
    return session_id


def _live(session_id: SessionId, profile: str = "cursor-agent") -> TerminalObservation:
    return TerminalObservation(session_id, True, False, profile_id=ProfileId(profile))


async def test_a_launch_binds_what_the_pane_runs(parts) -> None:
    store, generations, host, binder = parts
    session_id = await _saved(store)
    host.pids[session_id] = 100
    host.programs[100] = GROK_PROGRAM

    assert await binder.bind_launched(session_id, ProfileId("cursor-agent")) == GROK_PROGRAM
    assert await generations.generation_of(session_id) == GROK_PROGRAM


async def test_a_bound_pane_keeps_its_reading_across_a_restart(parts, tmp_path) -> None:
    """A bound pane is never read again; one that runs something else is never bound."""
    store, generations, host, binder = parts
    other, grok = await _saved(store), await _saved(store)
    host.pids |= {other: 100, grok: 200}
    host.programs |= {100: CliGeneration("cursor"), 200: GROK_PROGRAM}
    await binder.bind_launched(other, ProfileId("cursor-agent"))
    await binder.bind_launched(grok, ProfileId("cursor-agent"))

    restarted = GenerationBinder(
        SQLiteCliGenerations(open_database(tmp_path / "sessions.sqlite3")),
        host.live_process_id,
        host.read,
        programs=program_table(),
    )
    host.reads.clear()
    await restarted.recover((_live(other), _live(grok)))

    assert host.reads == [100], "a bound session is never read again"
    records = {r.session_id: r for r in await store.list()}
    assert records[other].profile_id == records[grok].profile_id == ProfileId("cursor-agent")
    assert records[other].cli_generation is None
    assert records[grok].cli_generation == GROK_PROGRAM


async def test_recovery_binds_an_old_row_from_its_live_pane(parts) -> None:
    store, generations, host, binder = parts
    old = await _saved(store)
    host.pids[old] = 300
    host.programs[300] = GROK_PROGRAM

    await binder.recover((_live(old),))

    assert await generations.generation_of(old) == GROK_PROGRAM


async def test_an_ambiguous_pane_stays_unverified_and_is_not_read_twice(parts) -> None:
    store, generations, host, binder = parts
    unknown = await _saved(store)
    host.pids[unknown] = 400
    host.programs[400] = None

    await binder.recover((_live(unknown),))
    await binder.recover((_live(unknown),))

    assert await generations.generation_of(unknown) is None
    assert host.reads == [400]


async def test_a_dead_or_missing_pane_is_not_read(parts) -> None:
    store, generations, host, binder = parts
    gone, dead = await _saved(store), await _saved(store)
    host.pids[dead] = 500
    host.programs[500] = GROK_PROGRAM

    await binder.recover((_live(gone), TerminalObservation(dead, False, True)))

    assert host.reads == []
    assert await generations.generation_of(gone) is None
    assert await generations.generation_of(dead) is None


async def test_a_pid_that_changed_during_the_read_is_not_bound(parts) -> None:
    """A stale PID: the pane's process changed between finding it and reading it."""
    store, generations, host, binder = parts
    session_id = await _saved(store)
    host.pids[session_id] = 600
    original = host.read

    def read_then_replace(pid: int) -> CliGeneration | None:
        host.pids[session_id] = 601
        return original(pid) or GROK_PROGRAM

    binder = GenerationBinder(
        generations, host.live_process_id, read_then_replace, programs=program_table()
    )

    assert await binder.bind_launched(session_id, ProfileId("cursor-agent")) is None
    assert await generations.generation_of(session_id) is None


async def test_other_profiles_are_never_read(parts) -> None:
    store, generations, host, binder = parts
    claude = await _saved(store, profile="claude")
    host.pids[claude] = 700

    assert await binder.bind_launched(claude, ProfileId("claude")) is None
    await binder.recover((_live(claude, profile="claude"),))

    assert host.reads == []


async def test_a_session_the_store_does_not_know_is_not_bound(parts) -> None:
    _store, generations, host, binder = parts
    stranger = SessionId.new()
    host.pids[stranger] = 800
    host.programs[800] = GROK_PROGRAM

    await binder.recover((_live(stranger),))

    assert await generations.generation_of(stranger) is None


async def test_a_failing_reader_costs_the_binding_never_the_pass(parts) -> None:
    store, generations, host, _binder = parts
    session_id = await _saved(store)
    host.pids[session_id] = 900

    def broken(pid: int) -> CliGeneration | None:
        raise OSError("proc unreadable")

    binder = GenerationBinder(generations, host.live_process_id, broken, programs=program_table())

    await binder.recover((_live(session_id),))
    assert await binder.bind_launched(session_id, ProfileId("cursor-agent")) is None


async def test_an_unverified_pane_is_read_again_once_the_retry_time_has_passed(parts) -> None:
    """A read that lands before a launcher script execs the agent, or a probe that timed out,
    is not the pane's final answer: the same pid keeps the program it execs into (Stage 2
    review, passes A and B). Read again after `retry_after`, not on every pass."""
    store, generations, host, _binder = parts
    clock = [1000.0]
    binder = GenerationBinder(
        generations,
        host.live_process_id,
        host.read,
        programs=program_table(),
        now=lambda: clock[0],
        retry_after=300.0,
    )
    pane = await _saved(store)
    host.pids[pane] = 500
    host.programs[500] = None

    await binder.recover((_live(pane),))
    clock[0] += 299.0
    await binder.recover((_live(pane),))
    assert host.reads == [500]

    host.programs[500] = GROK_PROGRAM
    clock[0] += 2.0
    await binder.recover((_live(pane),))

    assert host.reads == [500, 500]
    assert await generations.generation_of(pane) == GROK_PROGRAM


class _SlowHost(_Host):
    """Each read takes `seconds` (or blocks until `release` is set), and counts how many run
    at once. Reads run on worker threads, as `GenerationBinder` runs them."""

    def __init__(self, seconds: float = 0.0) -> None:
        super().__init__()
        self.seconds = seconds
        self.release: threading.Event | None = None
        self.running = 0
        self.most = 0
        self._lock = threading.Lock()
        self.raises: set[int] = set()

    def read(self, pid: int) -> CliGeneration | None:
        with self._lock:
            self.running += 1
            self.most = max(self.most, self.running)
        try:
            if self.release is not None:
                self.release.wait(10.0)
            else:
                time.sleep(self.seconds)
            if pid in self.raises:
                raise OSError("proc unreadable")
            return super().read(pid)
        finally:
            with self._lock:
                self.running -= 1


async def _unbound_panes(store, host: _Host, count: int) -> list[SessionId]:
    panes = []
    for index in range(count):
        pane = await _saved(store)
        host.pids[pane] = 2000 + index
        host.programs[2000 + index] = GROK_PROGRAM
        panes.append(pane)
    return panes


async def test_eight_unverified_panes_are_probed_together_four_at_a_time(tmp_path) -> None:
    """BL-153: one probe in turn per pane made a restart with eight unbound panes wait eight
    probe bounds. Four at once makes it two."""
    connection = open_database(tmp_path / "sessions.sqlite3")
    store, generations = SQLiteSessionStore(connection), SQLiteCliGenerations(connection)
    host = _SlowHost(seconds=0.3)
    binder = GenerationBinder(
        generations, host.live_process_id, host.read, programs=program_table()
    )
    panes = await _unbound_panes(store, host, 8)

    started = time.monotonic()
    await binder.recover([_live(pane) for pane in panes])
    elapsed = time.monotonic() - started

    assert elapsed < 0.3 * 4, f"eight probes took {elapsed:.2f}s, as if run in turn"
    assert host.most == 4
    assert [await generations.generation_of(pane) for pane in panes] == [GROK_PROGRAM] * 8


async def test_recover_returns_within_its_bound_when_every_probe_hangs(tmp_path, caplog) -> None:
    connection = open_database(tmp_path / "sessions.sqlite3")
    store, generations = SQLiteSessionStore(connection), SQLiteCliGenerations(connection)
    host = _SlowHost()
    host.release = threading.Event()
    binder = GenerationBinder(
        generations,
        host.live_process_id,
        host.read,
        programs=program_table(),
        recover_bound=0.4,
    )
    panes = await _unbound_panes(store, host, 6)

    started = time.monotonic()
    try:
        await binder.recover([_live(pane) for pane in panes])
        elapsed = time.monotonic() - started
    finally:
        host.release.set()
    assert elapsed < 1.5, f"recover took {elapsed:.2f}s past its 0.4s bound"
    assert host.most <= 4
    assert [await generations.generation_of(pane) for pane in panes] == [None] * 6
    assert "6 of 6 unbound panes were not read within 0.4s" in caplog.text

    # The panes the bound cut off are not marked read: the next passes read and bind them. Reads
    # this slow do not all fit in one pass, as on a busy machine: as many passes as it needs.
    host.release, host.seconds = None, 0.25
    for _ in range(50):
        await binder.recover([_live(pane) for pane in panes])
        bound = [await generations.generation_of(pane) for pane in panes]
        if None not in bound:
            break
    assert bound == [GROK_PROGRAM] * 6


async def test_one_probe_that_raises_does_not_stop_the_others(tmp_path) -> None:
    connection = open_database(tmp_path / "sessions.sqlite3")
    store, generations = SQLiteSessionStore(connection), SQLiteCliGenerations(connection)
    host = _SlowHost(seconds=0.05)
    binder = GenerationBinder(
        generations, host.live_process_id, host.read, programs=program_table()
    )
    panes = await _unbound_panes(store, host, 5)
    host.raises.add(host.pids[panes[0]])

    await binder.recover([_live(pane) for pane in panes])

    assert await generations.generation_of(panes[0]) is None
    assert [await generations.generation_of(pane) for pane in panes[1:]] == [GROK_PROGRAM] * 4


async def test_a_cut_off_read_keeps_its_slot_into_the_next_pass(tmp_path) -> None:
    """A read the bound cut off still runs its thread; the next pass must not start a fifth."""
    connection = open_database(tmp_path / "sessions.sqlite3")
    store, generations = SQLiteSessionStore(connection), SQLiteCliGenerations(connection)
    host = _SlowHost()
    host.release = threading.Event()
    binder = GenerationBinder(
        generations, host.live_process_id, host.read, programs=program_table(), recover_bound=0.3
    )
    first = await _unbound_panes(store, host, 4)
    try:
        await binder.recover([_live(pane) for pane in first])
        assert host.running == 4
        later = []
        for index in range(4):
            pane = await _saved(store)
            host.pids[pane] = 3000 + index
            host.programs[3000 + index] = GROK_PROGRAM
            later.append(pane)
        await binder.recover([_live(pane) for pane in later])
        assert host.most == 4, "a second pass read while four cut-off reads still ran"
    finally:
        host.release.set()
    host.release = None
    for _ in range(50):
        if host.running == 0:
            break
        await asyncio.sleep(0.02)
    # As many passes as the machine needs: each has the same 0.3 seconds, and a busy one cuts it.
    for _ in range(50):
        await binder.recover([_live(pane) for pane in first + later])
        bound = [await generations.generation_of(pane) for pane in first + later]
        if None not in bound:
            break
    assert bound == [GROK_PROGRAM] * 8


async def test_cancelling_the_pass_cancels_every_probe_it_started(tmp_path) -> None:
    connection = open_database(tmp_path / "sessions.sqlite3")
    store, generations = SQLiteSessionStore(connection), SQLiteCliGenerations(connection)
    host = _SlowHost()
    host.release = threading.Event()
    binder = GenerationBinder(
        generations, host.live_process_id, host.read, programs=program_table()
    )
    panes = await _unbound_panes(store, host, 6)
    before = asyncio.all_tasks()
    try:
        running = asyncio.create_task(binder.recover([_live(pane) for pane in panes]))
        for _ in range(50):
            if host.running == 4:
                break
            await asyncio.sleep(0.02)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert asyncio.all_tasks() - before - {asyncio.current_task()} == set()
    finally:
        host.release.set()
    assert [await generations.generation_of(pane) for pane in panes] == [None] * 6


async def test_a_row_the_sessions_profile_does_not_declare_reads_unverified(tmp_path) -> None:
    """A `grok` row on a Claude session is a hand edit: it is not that session's program."""
    connection = open_database(tmp_path / "sessions.sqlite3")
    store, generations = SQLiteSessionStore(connection), SQLiteCliGenerations(connection)
    claude = await _saved(store, "claude")
    connection.execute(
        "INSERT INTO session_cli_generations(session_id, generation, source) VALUES (?, ?, ?)",
        (str(claude), "grok", "launch"),
    )

    assert await generations.generation_of(claude) is None
    record = await store.get(claude)
    assert record.cli_generation is None
    assert record.display.agent_label == "claude"
