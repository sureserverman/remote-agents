"""Only the conversation a pane has proven is given permissions, interrupted or answered.

The passes and the resolver are the ones `serve` builds, over the real stores and the real hook.
The pane and Codex's daemon are stand-ins: a pane shows a thread, and its `!` line answers from it.
"""

from __future__ import annotations

import dataclasses
import io
import json
import shlex
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.agents.activity_spool import spool_agent_event
from remote_agents.adapters.agents.codex.hooks import HOOK_LICENCE
from remote_agents.adapters.agents.codex.turn_interrupt import CodexTurnInterrupt
from remote_agents.adapters.agents.hook_identity import FileHookRoster
from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.agents.thread_binding import (
    consume_nonce,
    mint_nonce,
    request_binding,
    thread_of,
)
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.composition.backend import build_conversation_resolution
from remote_agents.composition.service import (
    build_conversation_prover,
    build_permission_apply_pass,
    build_thread_binder,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.state_machine import LifecycleEvent
from remote_agents.ports.hook_roster import RosterSession
from remote_agents.ports.loaded_threads import LoadedThread
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason
from remote_agents.ports.turn_interrupt import InterruptOutcome

CODEX = ProfileId("codex")
FULL, ASK = PermissionPreset.FULL_ACCESS, PermissionPreset.ASK
_count = iter(range(1, 1_000_000))


def _thread(ago: float = 0.0) -> str:
    """A version-7 id minted `ago` seconds before now, apart from every file written around it."""
    time.sleep(0.02)
    digits = f"{int((time.time() - ago) * 1000):012x}"
    time.sleep(0.02)
    return f"{digits[:8]}-{digits[8:]}-7abc-8def-{next(_count):012x}"


class Daemon:
    """Codex's shared daemon: every thread it has loaded, with what each was last told."""

    def __init__(self) -> None:
        self.loaded: dict[str, LoadedThread] = {}
        self.given: list[tuple[str, PermissionPreset]] = []
        self.running: dict[str, tuple[str, float]] = {}
        self.interrupted: list[str] = []

    async def loaded_threads(self) -> frozenset[str]:
        return frozenset(self.loaded)

    async def thread_about(self, thread_id: str) -> LoadedThread:
        return self.loaded[thread_id]

    async def server_identity(self) -> str:
        return "daemon-A"

    async def apply(self, thread_id, preset, *, writable_roots=()) -> None:
        self.given.append((thread_id, preset))

    async def running_turn(self, thread_id: str):
        return self.running.get(thread_id)

    async def interrupt_turn(self, thread_id: str, turn: str) -> None:
        self.interrupted.append(thread_id)


class Host:
    def __init__(self, tmp_path: Path) -> None:
        self.folder = tmp_path / "orchard"
        self.folder.mkdir()
        self.spool = tmp_path / "activity"
        self.spool.mkdir(mode=0o700)
        self.connection = open_database(tmp_path / "state.sqlite3", migrations=MIGRATIONS)
        self.store = SQLiteSessionStore(self.connection)
        self.states = SQLitePermissionBindings(self.connection)
        self.daemon = Daemon()
        self.shows: dict[SessionId, str] = {}
        self.busy: set[SessionId] = set()
        self.told: list[SessionId] = []
        self.descriptors = tuple(
            dataclasses.replace(found, thread_permissions=self.daemon, loaded_threads=self.daemon)
            if found.profile_id == CODEX
            else found
            for found in provider_descriptors()
        )
        self.start()

    def start(self) -> None:
        """A run of the service: what an earlier one held in memory is gone."""
        common = {
            "store": self.store,
            "descriptors": self.descriptors,
            "activity_directory": self.spool,
            "connection": self.connection,
        }
        binder = build_thread_binder(terminal=self, **common)
        prover = build_conversation_prover(
            binder, terminal=self, folder_for=self.folder_for, **common
        )
        self.apply_pass = build_permission_apply_pass(binder=binder, notify=self.notice, **common)
        self.passes = (binder, prover, self.apply_pass)
        self.resolve = build_conversation_resolution(self.store, self.spool)

        async def present(session_id: SessionId) -> str | None:
            return (await self.resolve(session_id)).addressable

        self.interrupts = CodexTurnInterrupt(self.daemon, present)

    async def folder_for(self, _session_id, _project_id) -> Path:
        return self.folder

    async def notice(self, record: SessionRecord, _reason: str) -> None:
        self.told.append(record.session_id)

    async def pane_idle(self, session_id: SessionId) -> bool:
        return session_id not in self.busy

    async def send_binding_line(self, session_id: SessionId, line: str) -> PromptDelivery:
        if session_id in self.busy:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)
        nonce = shlex.split(line)[-1]
        consume_nonce(self.spool, str(session_id), nonce, self.shows[session_id])
        return PromptDelivery(PromptOutcome.SENT)

    async def run(self, passes: int = 3) -> None:
        for _ in range(passes):
            for one in self.passes:
                await one.run_once()

    def opens(self, thread: str) -> str:
        self.daemon.loaded[thread] = LoadedThread(self.folder)
        return thread

    async def session(self, preset: PermissionPreset = FULL, *, ago: float = 60.0) -> SessionId:
        record = SessionRecord(
            SessionId.new(),
            ProjectId("orchard"),
            CODEX,
            SessionDisplayIdentity("orchard", "Codex", "regular", next(_count)),
            SessionState.RUNNING,
            datetime.now(UTC) - timedelta(seconds=ago + 1),
        )
        await self.store.save(record, permissions=preset)
        key, thread = str(record.session_id), self.opens(_thread(ago))
        self.shows[record.session_id] = thread
        request_binding(self.spool, key)
        assert consume_nonce(self.spool, key, mint_nonce(self.spool, key), thread) is None
        await self.roster()
        return record.session_id

    async def roster(self) -> None:
        live = [r for r in await self.store.list() if r.state is SessionState.RUNNING]
        FileHookRoster(self.spool).write(
            "codex",
            [RosterSession(str(r.session_id), self.folder, r.created_at) for r in live],
        )

    def new(self, session_id: SessionId) -> str:
        """`/new` in that pane."""
        self.shows[session_id] = thread = self.opens(_thread())
        return thread

    def turn(self, thread: str) -> None:
        """A turn begins in `thread`."""
        self.daemon.running[thread] = (f"turn-{thread}", time.time())
        self.hook("UserPromptSubmit", thread)

    def ends(self, thread: str) -> None:
        del self.daemon.running[thread]
        self.hook("Stop", thread)

    def hook(self, name: str, thread: str) -> None:
        """The real hook runs, in the daemon."""
        event = {
            "hook_event_name": name,
            "session_id": thread,
            "cwd": str(self.folder),
            "turn_id": f"turn-{thread}",
        }
        spool_agent_event(
            io.BytesIO(json.dumps(event).encode()),
            environment={},
            activity_directory=self.spool,
            licence=lambda: HOOK_LICENCE,
            hook_name="codex",
        )

    async def interrupt(self, session_id: SessionId) -> InterruptOutcome | None:
        started = await self.interrupts.running_turn(session_id)
        if started is None:
            return None
        return await self.interrupts.interrupt_turn(session_id, started)


@pytest.fixture
def host(tmp_path: Path):
    host = Host(tmp_path)
    yield host
    host.connection.close()


async def test_a_codex_started_by_hand_is_given_nothing(host: Host) -> None:
    session = await host.session()
    own = host.shows[session]
    await host.run()
    by_hand = host.opens(_thread())
    host.turn(by_hand)
    await host.run()

    assert host.daemon.given == [(own, FULL)]
    assert (await host.resolve(session)).addressable == own
    assert await host.interrupt(session) is None, "the turn that runs is not the pane's"
    host.turn(own)
    assert await host.interrupt(session) is InterruptOutcome.INTERRUPTED
    assert host.daemon.interrupted == [own]
    assert (await host.states.state(session)).failure is None and host.told == []

    host.start()
    host.turn(by_hand)
    await host.run()
    assert host.daemon.given == [(own, FULL)], "nor after a restart"
    assert (await host.resolve(session)).addressable == own


async def test_a_foreign_turn_is_nobodys_once_it_is_known(host: Host) -> None:
    session = await host.session()
    by_hand = host.opens(_thread())
    host.turn(by_hand)
    assert FileTurnMarkers(host.spool).owner(str(session)) == by_hand, "filed there at first"
    await host.run()
    assert FileTurnMarkers(host.spool).owner(str(session)) is None
    host.turn(by_hand)
    assert FileTurnMarkers(host.spool).owner(str(session)) is None


async def test_a_new_conversation_gets_the_permissions_once_it_is_proven(host: Host) -> None:
    session = await host.session()
    old = host.shows[session]
    await host.run()
    thread = host.new(session)
    await host.run()

    assert host.daemon.given == [(old, FULL), (thread, FULL)]
    host.turn(thread)
    assert await host.interrupt(session) is InterruptOutcome.INTERRUPTED
    assert host.daemon.interrupted == [thread]
    host.start()
    await host.run()
    assert host.daemon.given == [(old, FULL), (thread, FULL)], "a restart applies nothing again"


async def test_going_back_to_an_earlier_conversation_gives_it_the_permissions(host: Host) -> None:
    session = await host.session()
    first = host.shows[session]
    await host.run()
    second = host.new(session)
    await host.run()
    host.shows[session] = first
    host.turn(first)
    await host.run()
    assert host.daemon.given == [(first, FULL), (second, FULL), (first, FULL)]


async def test_two_sessions_in_one_folder_each_keep_theirs(host: Host) -> None:
    older, newer = await host.session(FULL, ago=60), await host.session(ASK, ago=30)
    await host.run()
    host.turn(host.shows[newer])
    host.turn(host.shows[older])
    await host.run()
    for session in (older, newer):
        assert (await host.states.state(session)).failure is None
        assert (await host.resolve(session)).addressable == host.shows[session]

    host.ends(host.shows[older])
    opened = host.new(older)
    host.turn(opened)
    await host.run()
    assert thread_of(host.spool, str(older)) == opened
    assert host.daemon.given[-1] == (opened, FULL)
    assert (await host.resolve(newer)).addressable == host.shows[newer]
    assert [given for given in host.daemon.given if given[1] is ASK] == [(host.shows[newer], ASK)]
    host.turn(opened)
    assert FileTurnMarkers(host.spool).owner(str(older)) == opened, "and its turns are its own"
    assert host.told == []


async def test_an_older_conversation_opened_beside_another_session_is_proven(host: Host) -> None:
    """Older than both, so the hook can file its turn under neither."""
    first, second = await host.session(), await host.session(PermissionPreset.ASK)
    kept = host.shows[second]
    host.shows[first] = older = host.opens(_thread(3600))
    host.turn(older)
    await host.run()
    assert (await host.resolve(first)).addressable == older
    assert (await host.resolve(second)).addressable == kept
    assert (older, FULL) in host.daemon.given
    assert (older, PermissionPreset.ASK) not in host.daemon.given
    assert await host.interrupt(first) is InterruptOutcome.INTERRUPTED
    assert host.daemon.interrupted == [older]


async def test_a_later_session_that_ended_takes_nothing_away(host: Host) -> None:
    first, later = await host.session(ago=60), await host.session(ago=30)
    await host.run()
    host.turn(host.shows[later])
    await host.store.record_event(later, LifecycleEvent.VERIFIED_FORCE_STOP)
    await host.roster()
    del host.daemon.loaded[host.shows[later]]
    await host.run()

    assert (await host.resolve(first)).addressable == host.shows[first]
    assert (await host.states.state(first)).failure is None
    host.turn(host.shows[first])
    assert await host.interrupt(first) is InterruptOutcome.INTERRUPTED


async def test_nothing_is_addressed_while_the_proof_is_pending(host: Host) -> None:
    """The pane holds a draft after `/new`: which conversation it shows is not known yet."""
    session = await host.session()
    old = host.shows[session]
    await host.run()
    host.busy.add(session)
    thread = host.new(session)
    host.daemon.running[old] = ("left-behind", time.time())
    await host.run()

    found = await host.resolve(session)
    assert found.addressable is None and "empty, idle pane" in (found.pending or "")
    assert await host.interrupt(session) is None and host.daemon.interrupted == []
    assert host.daemon.given == [(old, FULL)]
    assert (await host.states.state(session)).failure is None, "waiting is no failure"

    host.busy.clear()
    await host.run()
    assert host.daemon.given == [(old, FULL), (thread, FULL)]


async def test_a_mark_alone_holds_the_controls_before_any_pass_has_run(host: Host) -> None:
    session = await host.session()
    await host.run()
    host.turn(host.opens(_thread()))
    found = await host.resolve(session)
    assert found.addressable is None and found.pending is not None


async def test_a_mark_that_cannot_be_read_refuses(host: Host) -> None:
    session = await host.session()
    FileConversationMarks(host.spool).record(str(session), host.shows[session])
    (host.spool / "conversations" / str(session)).chmod(0o644)
    found = await host.resolve(session)
    assert found.addressable is None and found.refusal is not None
