"""Which engine a managed OpenCode session gets: its own private server or the shared service.

The two engines are the real ones over fakes of the world outside: `World` is this host's
processes, the pairing adapter's command line and probes are scripted, and everything in
between (records, bindings, owner files, locks) is what production runs.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_server import _PID, World, _server

from remote_agents.adapters.agents.hook_identity import FileHookRoster, read_roster, roster_path
from remote_agents.adapters.agents.opencode import descriptor
from remote_agents.adapters.agents.opencode import pairing as pairing_module
from remote_agents.adapters.agents.opencode import server as server_module
from remote_agents.adapters.agents.opencode.engines import OpenCodeEngines
from remote_agents.adapters.agents.opencode.pairing import OpenCodePairing
from remote_agents.adapters.agents.opencode.server import RECORDS_DIRECTORY, ProcessIdentity
from remote_agents.adapters.agents.opencode.shared import (
    BINDINGS_DIRECTORY,
    SharedOpenCodeServers,
    binding_path,
)
from remote_agents.adapters.agents.registry import (
    profiles_conversation_roots,
    profiles_named_by_payload,
)
from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileConversationOwners,
    FileTurnMarkers,
)
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
from remote_agents.adapters.tmux.profiles import build_launch_profile
from remote_agents.adapters.tmux.runtime import TmuxTerminal
from remote_agents.application.commands import LaunchCommand
from remote_agents.application.hook_roster import HookRosterPublisher
from remote_agents.application.services import SessionService
from remote_agents.application.session_folders import SessionFolders
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import closed_profiles, opencode_session_id
from remote_agents.ports.agent_server import ServerHold

_URL = "http://127.0.0.1:49374"
_SERVICE_PID = 777


class Host:
    """One host: its OpenCode settings, its shared service, and the engines over both."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.world = World()
        self.spawned: list[tuple[str, ...]] = []
        self.commands: list[tuple[str, ...]] = []
        self.serving = False
        self.listener = False
        self.startable = True
        self.settings = tmp_path / "home" / ".config" / "opencode" / "service.json"
        self.record = tmp_path / "home" / ".local" / "state" / "opencode" / "service.json"
        for path in (self.settings, self.record):
            path.parent.mkdir(parents=True)
        self.state = tmp_path / "state"
        self.folder = tmp_path / "project"
        self.folder.mkdir()

        async def run(argv, environment):  # noqa: ANN001 - test double
            self.commands.append(argv[1:])
            if argv[1:] == ("service", "start") and self.startable:
                self.serve()
            return 0, _URL if self.serving else "stopped"

        async def verified(url, password, pid, version) -> bool:  # noqa: ANN001 - test double
            return self.serving and pid == _SERVICE_PID

        async def listening(host, port) -> bool:  # noqa: ANN001 - test double
            return self.listener or self.serving

        def identity(pid: int) -> ProcessIdentity | None:
            if pid == os.getpid():
                return ProcessIdentity(pid, 1.0, "/usr/bin/python", "owner")
            return self.world.identity(pid)

        monkeypatch.setattr(pairing_module, "process_identity", identity)
        monkeypatch.setattr(server_module.os, "kill", self.world.kill)
        private, _ = _server(self.state, world=self.world, spawned=self.spawned, answers=None)
        self.private = private
        pairing = OpenCodePairing(
            Path("/usr/bin/opencode"),
            self.settings,
            run=run,
            probe=verified,
            listener=listening,
        )
        self.shared = SharedOpenCodeServers(pairing, self.state)
        self.engines = OpenCodeEngines(private, self.shared, pairing)

    def serve(self) -> None:
        self.serving = True
        self.world.start(_SERVICE_PID)
        self.record.write_text(
            json.dumps(
                {
                    "id": "service",
                    "version": "2.5.1",
                    "url": _URL,
                    "pid": _SERVICE_PID,
                    "password": "service-password",
                }
            ),
            encoding="utf-8",
        )

    def configure(self, **settings: object) -> None:
        self.settings.write_text(json.dumps(settings), encoding="utf-8")

    async def launch(self, session: SessionId, conversation: str = "ses_one", live=None):
        return await self.engines.ensure(
            session, self.folder, {"REMOTE_AGENTS_OPENCODE_SESSION": conversation}, live=live
        )

    @property
    def activity(self) -> Path:
        return self.state / "activity"

    def mid_turn(self, session: SessionId, conversation: str = "ses_one") -> None:
        """What the hooks leave while this session's turn runs, and a binding from long ago."""
        assert FileConversationMarks(self.activity).record(str(session), conversation)
        FileTurnMarkers(self.activity).start(str(session), conversation)
        if self.shared.binds(session):
            os.utime(self.shared._path(session), (1, 1))

    def held_by(self, conversation: str = "ses_one") -> dict[str, object]:
        """Everything that says whose conversation this is."""
        marks, turns = FileConversationMarks(self.activity), FileTurnMarkers(self.activity)
        return {
            "owner": FileConversationOwners(self.activity).owner(conversation),
            "marks": sorted(s for s in marks.sessions() if marks.latest(s) == conversation),
            "turns": sorted(s for s in turns.sessions() if turns.owner(s) == conversation),
            "bindings": sorted(
                str(uuid.UUID(path.stem))
                for path in (self.state / "opencode-bindings").glob("*.json")
                if json.loads(path.read_text())["conversation"] == conversation
            ),
        }

    async def launch_private(self, session: SessionId, conversation: str = "ses_one"):
        return await self.private.ensure(
            session, self.folder, {"REMOTE_AGENTS_OPENCODE_SESSION": conversation}
        )


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    return Host(tmp_path, monkeypatch)


def _serving(host: Host) -> None:
    host.serve()


def _stopped(host: Host) -> None:
    pass


def _disabled(host: Host) -> None:
    host.configure(disabled=True)


def _disabled_but_running(host: Host) -> None:
    host.configure(disabled=True)
    host.serve()


def _foreign(host: Host) -> None:
    host.listener = True


def _bad_settings(host: Host) -> None:
    host.settings.write_text("{", encoding="utf-8")


def _bad_record(host: Host) -> None:
    host.serve()
    host.record.write_text("{", encoding="utf-8")


@pytest.mark.parametrize(
    ("state", "engine", "hold"),
    [
        (_serving, "shared", None),
        (_stopped, "shared", None),
        (_disabled, "private", None),
        (_disabled_but_running, "private", None),
        (_foreign, None, ServerHold.FOREIGN_LISTENER),
        (_bad_settings, None, ServerHold.STATE_UNREADABLE),
        (_bad_record, None, ServerHold.STATE_UNREADABLE),
    ],
)
async def test_a_new_session_gets_the_engine_the_host_allows(host, state, engine, hold) -> None:
    session = SessionId.new()
    state(host)

    address = await host.launch(session)

    chosen = None if address is None else "shared" if address.base_url == _URL else "private"
    assert chosen == engine
    assert host.engines.held(session) is hold
    assert await host.engines.address(session) == address
    assert (("service", "start") in host.commands) is (state is _stopped)
    assert bool(host.spawned) is (engine == "private")


async def test_a_session_with_a_private_server_stays_on_it(host) -> None:
    session = SessionId.new()
    before = await host.launch_private(session)
    host.serve()

    assert await host.launch(session) == before
    assert await host.engines.conversation(session) == "ses_one"
    assert len(host.spawned) == 1
    assert not host.shared.binds(session)


async def test_a_conversation_live_on_a_private_server_is_never_bound_to_the_service(
    host,
) -> None:
    """The running service lists a reconstructed copy of it. Answering that settles nothing."""
    first, successor = SessionId.new(), SessionId.new()
    before = await host.launch_private(first)
    host.serve()

    assert await host.launch(successor) == before
    assert not host.shared.binds(successor)
    assert len(host.spawned) == 1


async def test_a_conversation_whose_private_server_is_gone_goes_to_the_service(host) -> None:
    """No live engine holds it. The record of the dead one is another session's to clear."""
    first, successor = SessionId.new(), SessionId.new()
    await host.launch_private(first)
    host.private._release_owner(first, host.private._read(first))
    host.world.processes.pop(_PID)

    address = await host.launch(successor)

    assert address is not None and address.base_url == _URL


async def test_a_private_record_that_cannot_be_read_holds(host) -> None:
    """It may name this conversation, so it is not read as "no private server"."""
    other = SessionId.new()
    await host.launch_private(other, "ses_other")
    host.private._path(other).write_text("{", encoding="utf-8")
    session = SessionId.new()

    assert await host.launch(session) is None
    assert host.engines.held(session) is ServerHold.UNREADABLE


@pytest.mark.parametrize("same_session", (True, False))
async def test_a_conversation_on_both_engines_holds(host, same_session) -> None:
    first = SessionId.new()
    await host.launch(first)
    second = first if same_session else SessionId.new()
    host.private._write(second, await _private_record(host))

    for session in {first, second, SessionId.new()}:
        assert await host.launch(session) is None
        assert host.engines.held(session) is ServerHold.CONFLICT


async def _private_record(host: Host):
    """A live private engine for `ses_one`, written by a session this test then discards."""
    maker = SessionId.new()
    host.shared._owners.forget("ses_one")
    await host.launch_private(maker)
    record = host.private._read(maker)
    host.private._forget(maker)
    return record


async def test_a_session_on_both_engines_has_no_address(host) -> None:
    session = SessionId.new()
    await host.launch(session)
    host.private._write(session, await _private_record(host))

    assert await host.engines.address(session) is None
    assert await host.engines.conversation(session) is None


@pytest.mark.parametrize("running", (True, False))
async def test_a_bound_conversation_is_not_given_a_private_server_when_the_service_is_disabled(
    host, running
) -> None:
    """Its turn may still be on the service, and a private server would be a second engine."""
    await host.launch(SessionId.new())
    host.configure(disabled=True)
    host.serving = running
    successor = SessionId.new()

    assert await host.launch(successor) is None
    assert host.engines.held(successor) is ServerHold.CONFLICT
    assert host.spawned == []


async def test_a_hold_is_forgotten_once_the_launch_succeeds(host) -> None:
    session = SessionId.new()
    host.listener = True
    await host.launch(session)
    host.listener = False

    assert await host.launch(session) is not None
    assert host.engines.held(session) is None


async def test_stop_reaches_only_the_engine_the_session_is_on(host) -> None:
    private, shared = SessionId.new(), SessionId.new()
    await host.launch_private(private, "ses_private")
    await host.launch(shared, "ses_shared")

    await host.engines.stop(shared)
    assert host.world.killed == []
    assert not host.shared.binds(shared)

    await host.engines.stop(private)
    assert [pid for pid, _signal in host.world.killed] == [_PID]
    assert _SERVICE_PID in host.world.processes


async def test_both_engines_are_swept_with_the_same_work_probe(host) -> None:
    private, shared = SessionId.new(), SessionId.new()
    await host.launch_private(private, "ses_private")
    await host.launch(shared, "ses_shared")
    for path in (host.private._path(private), host.shared._path(shared)):
        os.utime(path, (1, 1))
    asked = []

    async def idle(session: SessionId) -> bool:
        asked.append(session)
        return False

    host.engines.set_work_probe(idle)
    await host.engines.sweep(set())

    assert set(asked) == {private, shared}
    assert not host.private.records(private)
    assert not host.shared.binds(shared)
    assert _SERVICE_PID in host.world.processes


@pytest.mark.parametrize("version", ("1.18.32", None))
def test_opencode_1_gets_no_engine(tmp_path, version) -> None:
    context = SimpleNamespace(version=version, state_directory=tmp_path)

    assert descriptor().runtime.servers(context) is None


async def test_a_service_that_will_not_start_is_not_called_a_conflict(host) -> None:
    """The session's own binding survives a reboot; it conflicts with nothing."""
    session = SessionId.new()
    await host.launch(session)
    host.serving = False
    host.startable = False

    assert await host.launch(session) is None
    assert host.engines.held(session) is ServerHold.UNREADABLE


async def test_two_processes_choosing_at_once_settle_on_one_engine(host) -> None:
    """One reads "switched off", the owner switches it on, and the other launches meanwhile."""
    first, second = SessionId.new(), SessionId.new()
    other = OpenCodeEngines(
        host.private,
        SharedOpenCodeServers(host.engines.pairing, host.state),
        host.engines.pairing,
    )
    host.configure(disabled=True)
    chosen, release = asyncio.Event(), asyncio.Event()
    choose = host.engines._choose

    async def slow(session: SessionId, conversation: str):
        answer = await choose(session, conversation)
        chosen.set()
        await release.wait()
        return answer

    host.engines._choose = slow
    launching = asyncio.create_task(host.launch(first))
    await chosen.wait()
    host.configure(disabled=False)
    racing = asyncio.create_task(
        other.ensure(second, host.folder, {"REMOTE_AGENTS_OPENCODE_SESSION": "ses_one"})
    )
    await asyncio.sleep(0.3)
    release.set()
    addresses = await asyncio.gather(launching, racing)

    engines = {address.base_url for address in addresses if address is not None}
    assert len(engines) == 1
    assert not (await host.private.serves("ses_one") and host.shared.holds("ses_one"))


def test_the_engines_say_where_a_session_runs(host: Host) -> None:
    async def scenario() -> None:
        shared, private = SessionId.new(), SessionId.new()
        host.serve()
        assert host.engines.shares(shared) is None
        await host.launch(shared)
        await host.launch_private(private, "ses_two")
        assert host.engines.shares(shared) is True
        assert host.engines.shares(private) is False
        await host.engines.stop(shared)
        assert host.engines.shares(shared) is None

    asyncio.run(scenario())


def test_a_fresh_launch_is_bound_and_on_the_roster_before_its_pane_starts(
    host: Host, tmp_path: Path
) -> None:
    """The plugin reads the roster on its first event, seconds after the pane appears."""
    project = ProjectId("editor")
    profile = ProfileId("opencode")
    activity = host.state / "activity"
    activity.mkdir(mode=0o700, parents=True)
    intents = tmp_path / "intents"
    definition = next(p for p in closed_profiles() if p.profile_id == profile)
    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    folders = SessionFolders({project: host.folder}, SQLiteWorktreeStore(connection))
    seen: dict[str, object] = {}

    class Gateway:
        intent_directory = intents

        async def launch(self, session_id, *_where) -> None:  # noqa: ANN001 - test double
            seen["shared"] = host.engines.shares(session_id)
            seen["roster"] = read_roster(roster_path(activity, "opencode"))
            seen["intent"] = json.loads((intents / f"{session_id}.json").read_text())
            raise RuntimeError("no pane in this test")

        async def inventory(self):  # noqa: ANN202 - test double
            return SimpleNamespace(managed=(), orphans=())

    def factory(session_id, _remote, server):  # noqa: ANN001, ANN202
        return build_launch_profile(
            definition,
            Path("/usr/bin/opencode"),
            session_id,
            {},
            version="opencode v2.5.1",
            server=server,
        )

    async def scenario() -> SessionId:
        terminal = TmuxTerminal(
            Gateway(),
            {project: host.folder},
            {},
            startup_timeout=1.0,
            profile_factories={profile: factory},
            servers={"opencode": host.engines},
        )
        publisher = HookRosterPublisher(
            store,
            folders.folder_for,
            profiles_named_by_payload(),
            FileHookRoster(activity),
            roots=profiles_conversation_roots(),
        )
        service = SessionService(store, terminal, before_pane=publisher.publish)
        host.serve()
        outcome = await service.launch(LaunchCommand(project, profile, "k1"))
        assert host.engines.shares(outcome.record.session_id) is None, "a failed launch lets go"
        return outcome.record.session_id

    session = asyncio.run(scenario())
    conversation = opencode_session_id(str(session))
    assert seen["shared"] is True
    assert [(e.session_id, e.conversation_id) for e in seen["roster"]] == [
        (str(session), conversation)
    ]
    assert seen["intent"]["argv"] == ["/usr/bin/opencode", "--session", conversation]
    assert "REMOTE_AGENTS_SESSION_ID" not in seen["intent"]["environment"]
    connection.close()


async def test_only_a_turn_on_the_shared_service_has_to_be_ended_apart(host, monkeypatch) -> None:
    """Stopping a private server ends its turn; the shared service outlives the session."""
    private, shared, neither = SessionId.new(), SessionId.new(), SessionId.new()
    await host.launch_private(private, "ses_private")
    await host.launch(shared, "ses_shared")
    asked = []

    async def end_turn(session: SessionId) -> bool:
        asked.append(session)
        return False

    monkeypatch.setattr(host.shared, "end_turn", end_turn)

    assert await host.engines.end_turn(private) is True
    assert await host.engines.end_turn(neither) is True
    assert await host.engines.end_turn(shared) is False
    assert asked == [shared]


# -- recovery: the conversation goes back to the engine that holds it --


def _all(session: SessionId, *, bound: bool = True) -> dict[str, object]:
    held = [str(session)]
    return {"owner": held[0], "marks": held, "turns": held, "bindings": held if bound else []}


async def test_a_lost_sessions_conversation_moves_whole_to_its_successor(host) -> None:
    lost, other, successor = SessionId.new(), SessionId.new(), SessionId.new()
    await host.launch(lost)
    await host.launch(other, "ses_other")
    host.mid_turn(lost)

    address = await host.launch(successor, live={other})

    assert address is not None and address.base_url == _URL
    assert host.held_by() == _all(successor)
    assert host.held_by("ses_other")["owner"] == str(other)
    assert await host.engines.address(lost) is None
    # The same start again, and the next one, find nothing left to take from the lost session.
    assert await host.launch(successor, live={other}) == address
    assert host.held_by() == _all(successor)


@pytest.mark.parametrize("case", ("live", "unknown", "just launched", "replaced folder"))
async def test_a_conversation_that_may_still_be_someones_is_not_taken(host, case) -> None:
    first, successor = SessionId.new(), SessionId.new()
    await host.launch(first)
    host.mid_turn(first)
    if case == "just launched":
        os.utime(host.shared._path(first))
    if case == "replaced folder":
        host.folder.rename(host.folder.with_name("moved"))
        host.folder.mkdir()
    live = {"live": {first}, "unknown": None}.get(case, set())

    assert await host.launch(successor, live=live) is None
    assert host.engines.held(successor) is ServerHold.CONFLICT
    assert host.held_by() == _all(first)


@pytest.mark.parametrize("live_private", (True, False))
async def test_a_private_conversation_moves_to_the_service_only_when_its_server_is_gone(
    host, live_private
) -> None:
    lost, successor = SessionId.new(), SessionId.new()
    before = await host.launch_private(lost)
    host.mid_turn(lost)
    host.serve()
    if not live_private:
        host.world.processes.pop(_PID)

    address = await host.launch(successor, live=set())

    assert address == before if live_private else address.base_url == _URL
    assert host.shared.binds(successor) is not live_private
    assert host.held_by() == _all(successor, bound=not live_private)


@pytest.mark.parametrize("fault", ("transfer", "address"))
async def test_a_move_that_fails_leaves_the_old_owner_in_place(host, monkeypatch, fault) -> None:
    lost, successor = SessionId.new(), SessionId.new()
    await host.launch(lost)
    host.mid_turn(lost)
    record = FileConversationOwners.record

    async def lost_service(_session):
        return None

    if fault == "transfer":
        monkeypatch.setattr(
            FileConversationOwners,
            "record",
            lambda self, c, owner: owner != str(successor) and record(self, c, owner),
        )
    else:
        monkeypatch.setattr(host.shared, "address", lost_service)

    assert await host.launch(successor, live=set()) is None
    assert host.held_by() == _all(lost)


async def test_the_places_name_every_recorded_session_and_its_engine(host) -> None:
    shared, private = SessionId.new(), SessionId.new()
    assert host.engines.places() == {}
    await host.launch(shared)
    await host.launch_private(private)

    assert host.engines.places() == {shared: True, private: False}

    # Unreadable is still bound: its pane is as live as any other.
    binding_path(host.state, shared).write_text("{", encoding="utf-8")
    assert host.engines.places() == {shared: True, private: False}


@pytest.mark.parametrize("folder", (BINDINGS_DIRECTORY, RECORDS_DIRECTORY))
@pytest.mark.parametrize("fault", ("not a folder", "a stranger's file", "a link to nothing"))
async def test_places_that_cannot_be_read_are_not_empty(host, folder, fault) -> None:
    directory = host.state / folder
    host.state.mkdir(exist_ok=True)
    if fault == "not a folder":
        directory.write_text("", encoding="utf-8")
    elif fault == "a link to nothing":
        directory.symlink_to(host.state / "gone")
    else:
        directory.mkdir(mode=0o700)
        (directory / "notes.json").write_text("{}", encoding="utf-8")

    assert host.engines.places() is None
