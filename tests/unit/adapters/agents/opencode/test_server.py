"""The owned OpenCode server: started once per session, reused, and stopped safely.

Every case answers without a real OpenCode: the spawner, the probe and the process identity are
injected, so what is asserted is this module's decisions -- when a record is trusted, when it is
replaced, what a failed start leaves behind, and that a process is signalled only when it is the
one this service started.

The identity is the point of most of the cases below. A pid is reused by the kernel, so a
record naming one is evidence of nothing until the creation time, executable and owner beside it
match the live process.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import time
import uuid
from pathlib import Path

import pytest

from remote_agents.adapters.agents.opencode import server as server_module
from remote_agents.adapters.agents.opencode.server import (
    OpenCodeServer,
    ProcessIdentity,
    ServerRecord,
)
from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileConversationOwners,
    FileTurnMarkers,
)
from remote_agents.domain.models import SessionId

_PID = 4242
_OWNER = "owner"


class World:
    """The processes this host is pretending to have, and the signals it received."""

    def __init__(self) -> None:
        self.processes: dict[int, ProcessIdentity] = {}
        self.killed: list[tuple[int, int]] = []

    def identity(self, pid: int) -> ProcessIdentity | None:
        return self.processes.get(pid)

    def kill(self, pid: int, signal_number: int) -> None:
        self.killed.append((pid, signal_number))
        self.processes.pop(pid, None)

    def start(self, pid: int = _PID, *, created: float = 100.0) -> ProcessIdentity:
        found = ProcessIdentity(pid, created, "/usr/bin/opencode", _OWNER)
        self.processes[pid] = found
        return found


class FakeProcess:
    def __init__(self, pid: int = _PID) -> None:
        self.pid = pid
        self.returncode: int | None = None


def _server(
    tmp_path: Path,
    *,
    world: World | None = None,
    spawned: list[tuple[str, ...]] | None = None,
    environments: list[dict[str, str]] | None = None,
    answers: int | None = 1,
    exit_immediately: bool = False,
    probe_results: list[bool] | None = None,
) -> tuple[OpenCodeServer, World]:
    processes = world if world is not None else World()
    calls = spawned if spawned is not None else []
    envs = environments if environments is not None else []
    results = list(probe_results or [])
    left = {"answers": answers}

    async def spawn(argv, folder, environment, log_path):  # noqa: ANN001 - test double
        calls.append(argv)
        envs.append(dict(environment))
        log_path.write_text("", encoding="utf-8")
        process = FakeProcess()
        processes.start(_PID)
        process.returncode = 1 if exit_immediately else None
        return process

    async def probe(port, password):  # noqa: ANN001 - test double
        if results:
            return results.pop(0)
        if left["answers"] is None:
            return True
        value = left["answers"]
        left["answers"] = max(0, value - 1)
        return value > 0

    return (
        OpenCodeServer(
            executable=Path("/usr/bin/opencode"),
            state_directory=tmp_path,
            environment={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
            startup_timeout=2.0,
            stop_timeout=0.05,
            spawn=spawn,
            probe=probe,
            identity=processes.identity,
        ),
        processes,
    )


def _record(server: OpenCodeServer, session: SessionId, world: World) -> ServerRecord:
    found = world.start()
    return ServerRecord(
        pid=found.pid,
        port=41000,
        password="recorded-password",
        start_time=found.created,
        executable=found.executable,
        owner=found.owner,
    )


def test_ensure_starts_one_server_and_records_where_it_listens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[tuple[str, ...]] = []
    environments: list[dict[str, str]] = []
    server, world = _server(tmp_path, spawned=spawned, environments=environments)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    session = SessionId.new()

    address = asyncio.run(server.ensure(session, tmp_path))

    assert address is not None
    assert address.base_url.startswith("http://127.0.0.1:")
    assert len(address.password) >= 32
    assert len(spawned) == 1
    assert spawned[0][1:] == (
        "serve",
        "--hostname",
        "127.0.0.1",
        "--port",
        address.base_url.rsplit(":", 1)[1],
    )
    document = json.loads(server._path(session).read_text(encoding="utf-8"))
    assert document["port"] == int(address.base_url.rsplit(":", 1)[1])
    assert document["password"] == address.password
    assert document["start_time"] == 100.0
    assert stat.S_IMODE(server._path(session).stat().st_mode) == 0o600
    assert address.password not in server._path(session).with_suffix(".log").read_text(
        encoding="utf-8"
    )


def test_a_live_record_that_answers_is_reused_without_starting_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    session = SessionId.new()
    assert server._write(session, _record(server, session, world))

    address = asyncio.run(server.ensure(session, tmp_path))

    assert address is not None and address.password == "recorded-password"
    assert spawned == [], "a healthy server must not be started twice"


def test_a_recycled_pid_is_never_signalled_or_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record names pid 4242 started at 100.0; the live 4242 started at 200.0."""
    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    session = SessionId.new()
    assert server._write(session, _record(server, session, world))
    world.start(_PID, created=200.0)  # same pid, another process

    assert asyncio.run(server.ensure(session, tmp_path)) is None
    assert spawned == [], "a stranger holding the pid must not get a second server"
    assert world.killed == [], "and must never be signalled"
    assert server._path(session).exists()

    asyncio.run(server.stop(session))
    assert world.killed == [], "stop refuses the stranger too"


def test_a_record_whose_process_is_gone_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    session = SessionId.new()
    assert server._write(session, _record(server, session, world))
    world.processes.clear()

    address = asyncio.run(server.ensure(session, tmp_path))

    assert len(spawned) == 1 and address is not None


def test_a_server_that_exits_before_answering_leaves_no_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, world = _server(tmp_path, exit_immediately=True, answers=0)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    session = SessionId.new()

    assert asyncio.run(server.ensure(session, tmp_path)) is None
    assert not server._path(session).exists(), "a dead server must not be trusted later"
    assert not server._children, "the failed child is not left in the local map"


def test_a_server_that_never_answers_is_terminated_and_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, world = _server(tmp_path, answers=0)
    server.startup_timeout = 0.2
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    session = SessionId.new()

    assert asyncio.run(server.ensure(session, tmp_path)) is None
    assert not server._path(session).exists()
    assert world.killed, "a server that never answered is terminated, not abandoned"


def test_stop_signals_the_recorded_process_and_forgets_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, world = _server(tmp_path)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    session = SessionId.new()
    assert server._write(session, _record(server, session, world))

    asyncio.run(server.stop(session))

    assert world.killed and world.killed[0][0] == _PID
    assert not server._path(session).exists()


def test_a_server_that_will_not_die_keeps_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unresponsive process is not forgotten: the next pass needs the record to retry."""
    server, world = _server(tmp_path)
    session = SessionId.new()
    assert server._write(session, _record(server, session, world))

    def kill(pid: int, signal_number: int) -> None:
        world.killed.append((pid, signal_number))  # recorded, but the process stays

    monkeypatch.setattr(server_module.os, "kill", kill)
    server.stop_timeout = 0.1

    asyncio.run(server.stop(session))

    assert server._path(session).exists(), "a surviving server stays on the books"
    assert [signal for _, signal in world.killed][-1] == server_module.signal.SIGKILL


def test_a_process_that_changes_between_term_and_kill_is_not_killed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The identity is re-read before SIGKILL too: a reused pid is never the old server."""
    server, world = _server(tmp_path)
    session = SessionId.new()
    assert server._write(session, _record(server, session, world))
    server.stop_timeout = 0.05
    signals: list[int] = []

    def kill(pid: int, signal_number: int) -> None:
        signals.append(signal_number)
        if signal_number == server_module.signal.SIGTERM:
            world.start(pid, created=900.0)

    monkeypatch.setattr(server_module.os, "kill", kill)

    asyncio.run(server.stop(session))

    assert signals == [server_module.signal.SIGTERM]
    assert server._path(session).exists(), "the unverified record stays for diagnosis"


def test_stop_without_a_record_is_a_no_op(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server, world = _server(tmp_path)
    monkeypatch.setattr(server_module.os, "kill", world.kill)

    asyncio.run(server.stop(SessionId.new()))

    assert world.killed == []


def test_two_ensures_for_one_session_start_one_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    session = SessionId.new()

    async def twice():
        return await asyncio.gather(
            server.ensure(session, tmp_path), server.ensure(session, tmp_path)
        )

    first, second = asyncio.run(twice())

    assert len(spawned) == 1, "two callers must not start two servers for one session"
    assert first == second


def test_address_is_none_when_nothing_is_recorded(tmp_path: Path) -> None:
    server, _world = _server(tmp_path)

    assert asyncio.run(server.address(SessionId.new())) is None


def test_a_record_with_a_broken_password_is_not_trusted(tmp_path: Path) -> None:
    server, _world = _server(tmp_path)
    session = SessionId.new()
    server._path(session).parent.mkdir(parents=True, exist_ok=True)
    server._path(session).write_text(
        json.dumps({"pid": os.getpid(), "port": 41000, "password": 7}), encoding="utf-8"
    )

    assert server._read(session) is None


def test_a_credential_never_prints_through_the_record(tmp_path: Path) -> None:
    server, world = _server(tmp_path)
    session = SessionId.new()
    record = _record(server, session, world)

    assert record.password not in repr(record)
    assert record.password not in str(record)


def _record_file(server: OpenCodeServer, session: SessionId, world: World, *, age: float) -> None:
    assert server._write(session, _record(server, session, world))
    stamp = time.time() - age
    os.utime(server._path(session), (stamp, stamp))


def test_a_sweep_stops_an_old_record_whose_session_is_not_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, world = _server(tmp_path)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    orphan = SessionId.new()
    _record_file(server, orphan, world, age=600)

    asyncio.run(server.sweep({SessionId.new()}))

    assert world.killed, "an old server with no live session is stopped"
    assert not server._path(orphan).exists()


def test_a_sweep_with_no_inventory_does_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed inventory is not an empty one; `None` must not mean "stop everything"."""
    server, world = _server(tmp_path)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    session = SessionId.new()
    _record_file(server, session, world, age=600)

    asyncio.run(server.sweep(None))

    assert world.killed == []
    assert server._path(session).exists()


def test_a_sweep_leaves_a_live_session_and_a_fresh_record_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, world = _server(tmp_path)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    live = SessionId.new()
    fresh = SessionId.new()
    _record_file(server, live, world, age=600)
    _record_file(server, fresh, world, age=1.0)

    asyncio.run(server.sweep({live}))

    assert world.killed == []
    assert server._path(live).exists() and server._path(fresh).exists()


def _sweep_with_work(server, world, monkeypatch, session, *, working):
    monkeypatch.setattr(server_module.os, "kill", world.kill)

    async def busy(_session):  # noqa: ANN001 - test double
        return working

    server.set_work_probe(busy)
    _record_file(server, session, world, age=600)
    asyncio.run(server.sweep({SessionId.new()}))
    return world


def test_a_sweep_does_not_stop_a_session_with_work_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The measured defect: no pane, 121s old, and a running turn -- the sweep stopped it."""
    server, world = _server(tmp_path)
    session = SessionId.new()

    _sweep_with_work(server, world, monkeypatch, session, working=True)

    assert world.killed == [], "a running session is not an orphan"
    assert server._path(session).exists()


def test_a_sweep_holds_when_it_cannot_learn_whether_work_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, world = _server(tmp_path)
    session = SessionId.new()

    _sweep_with_work(server, world, monkeypatch, session, working=None)

    assert world.killed == [], "an unknown answer must not be read as idle"
    assert server._path(session).exists()


def test_a_sweep_still_stops_a_provably_idle_orphan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, world = _server(tmp_path)
    session = SessionId.new()

    _sweep_with_work(server, world, monkeypatch, session, working=False)

    assert world.killed, "a session proven idle and gone is still cleaned up"
    assert not server._path(session).exists()


# --- a resume shares the engine that already holds its conversation -----------
#
# Measured 2026-12-16: after a pane loss the predecessor's engine still holds the running
# turn and its pending ask, and a successor started on its own engine under the same root has
# neither. Two sessions naming one conversation are two panes on one engine.

_CONVERSATION = "REMOTE_AGENTS_OPENCODE_SESSION"


def _conversation(value: str | None) -> dict[str, str]:
    return {} if value is None else {_CONVERSATION: value}


def test_a_resume_adopts_the_server_already_serving_its_conversation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    predecessor, successor = SessionId.new(), SessionId.new()

    first = asyncio.run(server.ensure(predecessor, tmp_path, _conversation("ses_root")))
    second = asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root")))

    assert first is not None and second is not None
    assert second.base_url == first.base_url
    assert second.password == first.password
    assert len(spawned) == 1, "a second engine beside the first is the defect this prevents"
    assert len(world.processes) == 1
    assert asyncio.run(server.conversation(successor)) == "ses_root"


def test_a_resume_in_another_folder_holds_instead_of_adopting_or_spawning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_folder = tmp_path / "one"
    second_folder = tmp_path / "two"
    first_folder.mkdir()
    second_folder.mkdir()
    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    predecessor, successor = SessionId.new(), SessionId.new()

    assert asyncio.run(server.ensure(predecessor, first_folder, _conversation("ses_root")))
    assert asyncio.run(server.ensure(successor, second_folder, _conversation("ses_root"))) is None

    assert len(spawned) == 1, "a different folder never shares, and a hold never starts one"


def test_a_failed_sibling_probe_holds_instead_of_spawning_a_second_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned, probe_results=[True, False])
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    predecessor, successor = SessionId.new(), SessionId.new()

    assert asyncio.run(server.ensure(predecessor, tmp_path, _conversation("ses_root")))
    assert asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root"))) is None
    assert len(spawned) == 1


def test_an_unreadable_sibling_record_holds_instead_of_adopting_or_spawning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    predecessor, successor = SessionId.new(), SessionId.new()
    assert asyncio.run(server.ensure(predecessor, tmp_path, _conversation("ses_root")))
    directory = server._directory()
    assert directory is not None
    (directory / f"{uuid.uuid4().hex}.json").write_text("{broken", encoding="utf-8")

    assert asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root"))) is None
    assert len(spawned) == 1


def test_a_failed_adoption_write_holds_instead_of_spawning_a_second_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    original = server._write
    calls = {"count": 0}

    def sometimes(session_id, record):  # noqa: ANN001 - wraps the real writer
        calls["count"] += 1
        return False if calls["count"] == 2 else original(session_id, record)

    monkeypatch.setattr(server, "_write", sometimes)
    predecessor, successor = SessionId.new(), SessionId.new()
    assert asyncio.run(server.ensure(predecessor, tmp_path, _conversation("ses_root")))
    assert asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root"))) is None
    assert len(spawned) == 1
    assert not server._path(successor).exists()


def test_adoption_transfers_owner_marker_and_conversation_to_the_successor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    predecessor, successor = SessionId.new(), SessionId.new()
    activity = tmp_path / "activity"
    assert asyncio.run(server.ensure(predecessor, tmp_path, _conversation("ses_root")))
    markers = FileTurnMarkers(activity)
    markers.start(str(predecessor), owner="ses_root")
    FileConversationMarks(activity).record(str(predecessor), "ses_root")

    assert asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root")))

    assert FileConversationOwners(activity).owner("ses_root") == str(successor)
    assert markers.started_at(str(predecessor)) is None
    assert markers.started_at(str(successor)) is not None
    assert markers.owner(str(successor)) == "ses_root"
    assert FileConversationMarks(activity).latest(str(predecessor)) is None
    assert FileConversationMarks(activity).latest(str(successor)) == "ses_root"
    asyncio.run(server.stop(predecessor))
    assert FileConversationOwners(activity).owner("ses_root") == str(successor)
    asyncio.run(server.stop(successor))
    assert FileConversationOwners(activity).owner("ses_root") is None


def test_a_second_adoption_follows_the_recorded_owner_not_an_older_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    first, second, third = SessionId.new(), SessionId.new(), SessionId.new()
    activity = tmp_path / "activity"
    assert asyncio.run(server.ensure(first, tmp_path, _conversation("ses_root")))
    assert asyncio.run(server.ensure(second, tmp_path, _conversation("ses_root")))
    FileConversationMarks(activity).record(str(second), "ses_root")

    assert asyncio.run(server.ensure(third, tmp_path, _conversation("ses_root")))
    assert len(spawned) == 1
    assert FileConversationOwners(activity).owner("ses_root") == str(third)
    assert FileConversationMarks(activity).latest(str(third)) == "ses_root"
    assert FileConversationMarks(activity).latest(str(second)) is None


def test_a_different_conversation_starts_its_own_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)

    first = asyncio.run(server.ensure(SessionId.new(), tmp_path, _conversation("ses_one")))
    second = asyncio.run(server.ensure(SessionId.new(), tmp_path, _conversation("ses_two")))
    plain = asyncio.run(server.ensure(SessionId.new(), tmp_path))

    assert len(spawned) == 3
    assert plain is not None, "a fresh launch with no conversation recorded still gets a server"
    assert first is not None and second is not None


def test_stopping_one_pane_of_a_shared_server_leaves_it_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, world = _server(tmp_path, answers=None, spawned=[])
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    predecessor, successor = SessionId.new(), SessionId.new()
    address = asyncio.run(server.ensure(predecessor, tmp_path, _conversation("ses_root")))
    assert asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root"))) is not None

    asyncio.run(server.stop(predecessor))

    assert world.killed == [], "the pane that adopted it is still attached"
    assert asyncio.run(server.address(successor)) is not None
    assert not server._path(predecessor).exists()

    asyncio.run(server.stop(successor))

    assert world.killed and world.killed[0][0] == _PID, "the last pane out removes the engine"
    assert world.processes == {}
    assert address is not None


def test_a_sweep_does_not_take_a_shared_server_through_a_stale_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, world = _server(tmp_path, answers=None, spawned=[])
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    predecessor, successor = SessionId.new(), SessionId.new()
    asyncio.run(server.ensure(predecessor, tmp_path, _conversation("ses_root")))
    asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root")))
    # Age the predecessor's record so the sweep would consider it an orphan.
    old = time.time() - 10_000
    os.utime(server._path(predecessor), (old, old))

    asyncio.run(server.sweep({successor}))

    assert world.killed == [], "the engine is still serving the live successor"
    assert asyncio.run(server.address(successor)) is not None


def test_a_failed_conversation_mark_transfer_preserves_marks_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from remote_agents.adapters.agents import turn_markers

    spawned: list[tuple[str, ...]] = []
    server, world = _server(tmp_path, spawned=spawned, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    predecessor, successor = SessionId.new(), SessionId.new()
    activity = tmp_path / "activity"
    assert asyncio.run(server.ensure(predecessor, tmp_path, _conversation("ses_root")))
    markers = FileTurnMarkers(activity)
    markers.start(str(predecessor), owner="ses_root")
    FileConversationMarks(activity).record(str(predecessor), "ses_root")

    real_replace = turn_markers.os.replace

    def fail_conversation(source, target):  # noqa: ANN001 - test double
        if "conversations" in str(target):
            raise OSError("controlled conversation rename failure")
        return real_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(turn_markers.os, "replace", fail_conversation)
        assert asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root"))) is None
    assert not server._path(successor).exists()
    assert FileConversationMarks(activity).latest(str(predecessor)) == "ses_root"
    assert markers.owner(str(predecessor)) == "ses_root"
    assert FileConversationOwners(activity).owner("ses_root") == str(predecessor)

    assert asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root")))
    assert FileConversationOwners(activity).owner("ses_root") == str(successor)
    assert FileConversationMarks(activity).latest(str(successor)) == "ses_root"
    assert FileConversationMarks(activity).latest(str(predecessor)) is None
    assert markers.owner(str(successor)) == "ses_root"
    assert markers.started_at(str(predecessor)) is None


def test_a_failed_turn_marker_transfer_preserves_both_markers_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from remote_agents.adapters.agents import turn_markers

    server, world = _server(tmp_path, spawned=[], answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    predecessor, successor = SessionId.new(), SessionId.new()
    activity = tmp_path / "activity"
    assert asyncio.run(server.ensure(predecessor, tmp_path, _conversation("ses_root")))
    markers = FileTurnMarkers(activity)
    markers.start(str(predecessor), owner="ses_root")
    FileConversationMarks(activity).record(str(predecessor), "ses_root")
    real_replace = turn_markers.os.replace

    def fail_turn(source, target):  # noqa: ANN001 - test double
        if "turns" in str(target):
            raise OSError("controlled turn rename failure")
        return real_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(turn_markers.os, "replace", fail_turn)
        assert asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root"))) is None
    assert not server._path(successor).exists()
    assert markers.owner(str(predecessor)) == "ses_root"
    assert FileConversationMarks(activity).latest(str(predecessor)) == "ses_root"
    assert FileConversationMarks(activity).latest(str(successor)) is None
    assert FileConversationOwners(activity).owner("ses_root") == str(predecessor)

    assert asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root")))
    assert markers.owner(str(successor)) == "ses_root"
    assert FileConversationMarks(activity).latest(str(successor)) == "ses_root"
    assert FileConversationMarks(activity).latest(str(predecessor)) is None


def test_a_failed_owner_binding_rolls_back_copied_marks_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, world = _server(tmp_path, spawned=[], answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    predecessor, successor = SessionId.new(), SessionId.new()
    activity = tmp_path / "activity"
    assert asyncio.run(server.ensure(predecessor, tmp_path, _conversation("ses_root")))
    markers = FileTurnMarkers(activity)
    markers.start(str(predecessor), owner="ses_root")
    FileConversationMarks(activity).record(str(predecessor), "ses_root")
    original = FileConversationOwners.record

    def fail_successor(self, conversation, session):  # noqa: ANN001 - test double
        if str(session) == str(successor):
            return False
        return original(self, conversation, session)

    with monkeypatch.context() as patch:
        patch.setattr(FileConversationOwners, "record", fail_successor)
        assert asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root"))) is None
    assert not server._path(successor).exists()
    assert markers.owner(str(predecessor)) == "ses_root"
    assert FileConversationMarks(activity).latest(str(predecessor)) == "ses_root"
    assert FileConversationMarks(activity).latest(str(successor)) is None
    assert FileConversationOwners(activity).owner("ses_root") == str(predecessor)

    assert asyncio.run(server.ensure(successor, tmp_path, _conversation("ses_root")))
    assert FileConversationOwners(activity).owner("ses_root") == str(successor)
    assert markers.owner(str(successor)) == "ses_root"
    assert FileConversationMarks(activity).latest(str(successor)) == "ses_root"


async def test_cancelled_probe_reaps_the_detached_child(tmp_path, monkeypatch):
    server, world = _server(tmp_path)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    entered = asyncio.Event()

    async def block(*_):
        entered.set()
        await asyncio.Event().wait()

    server.probe = block
    sid = SessionId.new()
    task = asyncio.create_task(server.ensure(sid, tmp_path))
    await asyncio.wait_for(entered.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not world.processes and not server._path(sid).exists()


async def test_unreadable_successor_prevents_predecessor_stop(tmp_path, monkeypatch):
    server, world = _server(tmp_path, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    old, new = SessionId.new(), SessionId.new()
    for sid in (old, new):
        assert await server.ensure(sid, tmp_path, _conversation("ses_owned"))
    server._path(new).write_text("{")
    await server.stop(old)
    assert not world.killed and server._path(old).exists()


async def test_reuse_requires_same_folder_root_and_owner(tmp_path):
    server, _ = _server(tmp_path, answers=None)
    sid = SessionId.new()
    assert await server.ensure(sid, tmp_path, _conversation("ses_one"))
    assert await server.ensure(sid, tmp_path, _conversation("ses_other")) is None
    assert await server.ensure(sid, tmp_path / "elsewhere", _conversation("ses_one")) is None
    assert await server.ensure(SessionId.new(), tmp_path, _conversation("ses_one"))
    assert await server.ensure(sid, tmp_path, _conversation("ses_one")) is None


async def test_timeout_with_unconfirmed_exit_preserves_record(tmp_path, monkeypatch):
    server, _ = _server(tmp_path, answers=0)
    server.startup_timeout = 0

    async def uncertain(*_):
        return False

    monkeypatch.setattr(server, "_terminate", uncertain)
    sid = SessionId.new()
    assert await server.ensure(sid, tmp_path) is None
    assert server._read(sid) is not None


async def test_abandoned_adoption_returns_markers_and_owner_or_holds(tmp_path, monkeypatch):
    server, world = _server(tmp_path, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    old, new = SessionId.new(), SessionId.new()
    root = "ses_root"
    activity = tmp_path / "activity"
    turns = FileTurnMarkers(activity)
    marks = FileConversationMarks(activity)
    owners = FileConversationOwners(activity)
    assert await server.ensure(old, tmp_path, _conversation(root))
    turns.start(str(old), owner=root)
    start = turns.started_at(str(old))
    marks.record(str(old), root)
    assert await server.ensure(new, tmp_path, _conversation(root))
    with monkeypatch.context() as patch:
        patch.setattr(FileConversationOwners, "record", lambda *_: False)
        await server.stop(new)
        assert server._path(new).exists() and owners.owner(root) == str(new)
        assert turns.started_at(str(new)) == start and marks.latest(str(new)) == root
    await server.stop(new)
    assert not server._path(new).exists() and not world.killed
    assert owners.owner(root) == str(old)
    assert turns.started_at(str(old)) == start and marks.latest(str(old)) == root
    assert turns.started_at(str(new)) is None and marks.latest(str(new)) is None


@pytest.mark.parametrize("marker", [FileConversationMarks, FileTurnMarkers])
async def test_adoption_rolls_back_if_source_marker_cannot_be_removed(
    tmp_path, monkeypatch, marker
):
    server, world = _server(tmp_path, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    old, new = SessionId.new(), SessionId.new()
    root = "ses_root"
    activity = tmp_path / "activity"
    assert await server.ensure(old, tmp_path, _conversation(root))
    FileTurnMarkers(activity).start(str(old), owner=root)
    FileConversationMarks(activity).record(str(old), root)
    original = marker.forget
    with monkeypatch.context() as patch:
        patch.setattr(marker, "forget", lambda this, key: key != str(old) and original(this, key))
        assert await server.ensure(new, tmp_path, _conversation(root)) is None
    assert not server._path(new).exists()
    assert FileConversationOwners(activity).owner(root) == str(old)
    assert FileTurnMarkers(activity).owner(str(old)) == root
    assert FileConversationMarks(activity).latest(str(old)) == root
    assert FileTurnMarkers(activity).started_at(str(new)) is None
    assert FileConversationMarks(activity).latest(str(new)) is None
    assert await server.ensure(new, tmp_path, _conversation(root))
    await server.stop(new)
    assert FileConversationOwners(activity).owner(root) == str(old)


async def test_same_name_replacement_folder_cannot_adopt_a_running_root(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    spawned = []
    server, world = _server(tmp_path, spawned=spawned, answers=None)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    original = SessionId.new()
    root = _conversation("ses_directory")
    assert await server.ensure(original, project, root)
    previous = tmp_path / "original"
    project.rename(previous)
    project.mkdir()
    assert await server.ensure(original, project, root) is None
    assert await server.ensure(SessionId.new(), project, root) is None
    project.rmdir()
    project.symlink_to(previous, target_is_directory=True)
    assert await server.ensure(SessionId.new(), project, root) is None
    project.unlink()
    previous.rename(project)
    assert await server.ensure(SessionId.new(), project, root)
    assert len(spawned) == 1


def test_a_clock_correction_does_not_change_who_a_process_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """psutil reports start times on the wall clock, which the network time service moves."""
    import psutil

    before = server_module.process_identity(os.getpid())
    wall_clock = psutil.Process().create_time()
    module = psutil._psplatform
    if not hasattr(module, "boot_time"):
        pytest.skip("this platform's start times do not derive from the boot time")
    real = module.boot_time
    monkeypatch.setattr(module, "boot_time", lambda: real() + 5)

    assert psutil.Process().create_time() != wall_clock, "the clock did not move"
    assert before is not None
    assert server_module.process_identity(os.getpid()) == before


@pytest.mark.parametrize(
    ("state", "served"),
    [("live", True), ("gone", False), ("another process", None), ("unreadable", None)],
)
async def test_whether_a_live_private_server_holds_a_conversation(
    tmp_path: Path, state: str, served: bool | None
) -> None:
    server, world = _server(tmp_path)
    session = SessionId.new()
    assert await server.serves("ses_one") is False
    await server.ensure(session, tmp_path, {"REMOTE_AGENTS_OPENCODE_SESSION": "ses_one"})
    if state == "gone":
        world.processes.clear()
    elif state == "another process":
        world.start(created=900.0)
    elif state == "unreadable":
        server._path(session).write_text("{", encoding="utf-8")

    assert await server.serves("ses_one") is served
    assert server.records(session)
    assert not server.records(SessionId.new())


@pytest.mark.parametrize(("failure", "answer"), [("NoSuchProcess", False), ("AccessDenied", None)])
def test_a_listener_that_cannot_be_checked_is_not_called_a_stranger(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failure, answer
) -> None:
    import psutil

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise getattr(psutil, failure)(os.getpid())

    monkeypatch.setattr(psutil.Process, "net_connections", refuse)

    assert server_module.holds_listener(os.getpid(), "127.0.0.1", 1) is answer
    assert (failure in caplog.text) is (answer is None)


def test_a_private_servers_address_names_the_run_it_belongs_to() -> None:
    """A successor on the same port with the same credential is another engine."""

    def address(pid: int, started: float):
        return ServerRecord(pid, 4096, "pw", start_time=started).address

    assert address(7, 1.0).instance
    assert address(7, 1.0) == address(7, 1.0)
    assert address(7, 1.0).instance != address(7, 2.0).instance != address(8, 2.0).instance


def _launched_through_a_shim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, created: float, owner: str
) -> tuple[OpenCodeServer, World]:
    """A server whose executable is a shell shim that `exec`s OpenCode: read at spawn it is the
    shell, and by the time the server answers it is OpenCode under the same pid. Measured live
    2026-12-20 (rollover-root-causes Sub-plan 5 Task 2.1): the record said `/usr/bin/dash`, the
    answering process was `.../bin/opencode.exe`, and the successor failed `server_unavailable`."""
    server, world = _server(tmp_path)
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    spawn = server.spawn

    async def through_a_shim(argv, folder, environment, log_path):  # noqa: ANN001
        process = await spawn(argv, folder, environment, log_path)
        world.processes[_PID] = ProcessIdentity(_PID, 100.0, "/usr/bin/dash", _OWNER)
        return process

    probe = server.probe

    async def answered_after_exec(port, password):  # noqa: ANN001
        world.processes[_PID] = ProcessIdentity(_PID, created, "/usr/bin/opencode", owner)
        return await probe(port, password)

    server.spawn, server.probe = through_a_shim, answered_after_exec
    return server, world


def test_a_launcher_that_execs_opencode_is_still_the_server_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, _world = _launched_through_a_shim(tmp_path, monkeypatch, created=100.0, owner=_OWNER)
    session = SessionId.new()

    address = asyncio.run(server.ensure(session, tmp_path))

    assert address is not None, "same pid, creation time and owner: the process it started"
    document = json.loads(server._path(session).read_text(encoding="utf-8"))
    assert document["executable"] == "/usr/bin/opencode"


@pytest.mark.parametrize(
    ("created", "owner"), [(101.0, _OWNER), (100.0, "stranger")], ids=["recycled", "foreign"]
)
def test_an_answering_process_with_another_start_or_owner_is_not_adopted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, created: float, owner: str
) -> None:
    server, world = _launched_through_a_shim(tmp_path, monkeypatch, created=created, owner=owner)

    assert asyncio.run(server.ensure(SessionId.new(), tmp_path)) is None
    assert not world.killed, "a process this service did not start is never signalled"


def test_a_launcher_that_execd_and_never_answered_is_still_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cold start that outlasts the startup timeout: the shim has already become OpenCode,
    so the spawn-time record (naming the shell) no longer matches the process. Stopping it by
    that record would leave a password-bearing server nobody could ever signal."""
    server, world = _server(tmp_path, answers=0)
    server.startup_timeout = 0.2
    monkeypatch.setattr(server_module.os, "kill", world.kill)
    spawn = server.spawn

    async def through_a_shim(argv, folder, environment, log_path):  # noqa: ANN001
        process = await spawn(argv, folder, environment, log_path)
        world.processes[_PID] = ProcessIdentity(_PID, 100.0, "/usr/bin/dash", _OWNER)
        return process

    probe = server.probe

    async def execd_but_silent(port, password):  # noqa: ANN001
        world.processes[_PID] = ProcessIdentity(_PID, 100.0, "/usr/bin/opencode", _OWNER)
        return await probe(port, password)

    server.spawn, server.probe = through_a_shim, execd_but_silent
    session = SessionId.new()

    assert asyncio.run(server.ensure(session, tmp_path)) is None
    assert world.killed and world.killed[0][0] == _PID, "the server it started is stopped"
    assert not server._path(session).exists()


def test_an_unreadable_executable_keeps_the_recorded_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, world = _server(tmp_path)
    session = SessionId.new()
    record = _record(server, session, world)
    world.processes[_PID] = ProcessIdentity(_PID, record.start_time, None, record.owner)

    assert server._settled(record) == record, "an unreadable executable is not written over"
