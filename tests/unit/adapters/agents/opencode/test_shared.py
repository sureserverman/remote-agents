"""Managed sessions bound to OpenCode's shared service, which this project does not own.

The service here is a real child process that answers the real identity probe over HTTP, so a
test that says "the service is still running" looked at a process that a signal would have
ended. Only the `opencode` command line is faked: it starts that child and writes the record
OpenCode writes.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping
from pathlib import Path

import loopback_http
import pytest

from remote_agents.adapters.agents.opencode import shared as shared_module
from remote_agents.adapters.agents.opencode.api import request_sync
from remote_agents.adapters.agents.opencode.pairing import OpenCodePairing
from remote_agents.adapters.agents.opencode.shared import SharedOpenCodeServers
from remote_agents.adapters.agents.opencode.usage import OpenCodeAccountLimitsReader
from remote_agents.adapters.agents.turn_markers import FileConversationOwners
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_usage import LimitsAbsence

_VERSION = "2.5.1"
_SERVICE = """
import base64, json, os, sys, threading
from http.server import BaseHTTPRequestHandler
from loopback_http import LoopbackServer

expected = "Basic " + base64.b64encode(("opencode:" + sys.argv[2]).encode()).decode()

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *arguments):
        pass
    def do_POST(self):
        Handler.posts.append(self.path)
        conversation = self.path.split("/")[3]
        if conversation in Handler.running and conversation != "ses_stubborn":
            Handler.running.remove(conversation)
            parent = Handler.parents.get(conversation)
            if parent is not None:
                threading.Timer(0.1, Handler.running.append, (parent,)).start()
        self.do_GET()
    running = ["ses_one", "ses_two", "ses_stubborn", "ses_child"]
    parents = {"ses_child": "ses_idle", "ses_idle": None}
    posts = []
    def do_GET(self):
        allowed = self.headers.get("Authorization") == expected
        document = {"pid": os.getpid(), "version": sys.argv[3]}
        if self.path == "/api/session/active":
            document = {"data": {name: {"type": "running"} for name in Handler.running}}
        if self.path.startswith("/api/session/") and self.path.count("/") == 3:
            name = self.path.split("/")[3]
            if name != "active":
                document = {"data": {"id": name, "parentID": Handler.parents.get(name)}}
        if self.path == "/posts":
            document = Handler.posts
        body = json.dumps(document).encode()
        self.send_response(200 if allowed else 401)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

server = LoopbackServer(("127.0.0.1", int(sys.argv[1])), Handler)
print("listening", flush=True)
server.serve_forever()
"""


class Service:
    """The host's one shared service: its process, its settings and the record it writes."""

    def __init__(self, home: Path) -> None:
        self.settings = home / ".config" / "opencode" / "service.json"
        self.record = home / ".local" / "state" / "opencode" / "service.json"
        for path in (self.settings, self.record):
            path.parent.mkdir(parents=True)
        with socket.socket() as chosen:
            chosen.bind(("127.0.0.1", 0))
            self.port = chosen.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.settings.write_text(json.dumps({"port": self.port}), encoding="utf-8")
        self.password = "first-service-password"
        self.process: subprocess.Popen[str] | None = None
        self.starts = 0
        self.claims_running = False
        """Make the status command name the URL although no service runs."""

    def start(self) -> None:
        self.starts += 1
        self.process = subprocess.Popen(
            [sys.executable, "-c", _SERVICE, str(self.port), self.password, _VERSION],
            env=os.environ | {"PYTHONPATH": str(Path(loopback_http.__file__).parent)},
            stdout=subprocess.PIPE,
            text=True,
        )
        assert self.process.stdout is not None
        assert self.process.stdout.readline() == "listening\n"
        self.write_record()

    def write_record(self, **changes: object) -> None:
        assert self.process is not None
        document = {
            "id": "service-1",
            "version": _VERSION,
            "url": self.url,
            "pid": self.process.pid,
            "password": self.password,
        } | changes
        self.record.write_text(json.dumps(document), encoding="utf-8")

    def end(self) -> None:
        if self.process is not None:
            self.process.kill()
            self.process.wait()
            assert self.process.stdout is not None
            self.process.stdout.close()

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    async def command(
        self, argv: tuple[str, ...], environment: Mapping[str, str]
    ) -> tuple[int, str]:
        if argv[1:] == ("service", "status"):
            return 0, self.url if self.running or self.claims_running else "stopped"
        assert argv[1:] == ("service", "start"), f"unexpected provider command {argv[1:]}"
        await asyncio.to_thread(self.start)
        return 0, self.url


@pytest.fixture
def service(tmp_path: Path) -> Iterator[Service]:
    found = Service(tmp_path / "home")
    yield found
    found.end()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    found = tmp_path / "project"
    found.mkdir()
    return found


def _servers(tmp_path: Path, service: Service) -> SharedOpenCodeServers:
    """One process's adapter. A second call stands for a second process: it shares no lock."""
    return SharedOpenCodeServers(
        OpenCodePairing(Path("/usr/bin/opencode"), service.settings, run=service.command),
        state_directory=tmp_path / "state",
        activity_directory=tmp_path / "activity",
    )


def _launch(conversation: str = "ses_one") -> dict[str, str]:
    return {"REMOTE_AGENTS_OPENCODE_SESSION": conversation}


def _binding(tmp_path: Path, session: SessionId) -> Path:
    return tmp_path / "state" / "opencode-bindings" / f"{session.value.hex}.json"


def _aged(path: Path) -> None:
    old = time.time() - 3600
    os.utime(path, (old, old))


async def test_concurrent_launches_start_one_service(tmp_path, service, folder) -> None:
    """Two adapters, so only the lock between processes can keep this to one start."""
    first, second = SessionId.new(), SessionId.new()

    addresses = await asyncio.gather(
        _servers(tmp_path, service).ensure(first, folder, _launch("ses_one")),
        _servers(tmp_path, service).ensure(second, folder, _launch("ses_two")),
    )

    assert service.starts == 1
    assert addresses[0] == addresses[1]
    assert addresses[0].base_url == service.url
    assert addresses[0].password == service.password
    assert addresses[0].instance


async def test_a_binding_is_private_and_holds_no_password(tmp_path, service, folder) -> None:
    session = SessionId.new()
    servers = _servers(tmp_path, service)

    await servers.ensure(session, folder, _launch())

    path = _binding(tmp_path, session)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    written = "".join(
        found.read_text(encoding="utf-8")
        for found in (tmp_path / "state").rglob("*")
        if found.is_file()
    )
    assert "ses_one" in written
    assert service.password not in written
    assert await servers.conversation(session) == "ses_one"
    assert FileConversationOwners(tmp_path / "activity").owner("ses_one") == str(session)


async def test_a_restart_or_a_new_password_is_picked_up(tmp_path, service, folder) -> None:
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    before = await servers.ensure(session, folder, _launch())

    assert await servers.address(session) == before
    service.end()
    service.start()
    restarted = await servers.address(session)
    service.end()
    service.password = "rotated-service-password"
    service.start()
    rotated = await servers.address(session)

    assert restarted.password == before.password
    assert rotated.password == "rotated-service-password"
    assert len({before.instance, restarted.instance, rotated.instance}) == 3


async def test_an_instance_says_nothing_about_the_credential(tmp_path, service, folder) -> None:
    address = await _servers(tmp_path, service).ensure(SessionId.new(), folder, _launch())

    assert service.password not in address.instance
    assert service.password not in repr(address)
    assert str(address) == service.url


@pytest.mark.parametrize("fault", ("foreign", "unreadable", "dead", "gone"))
async def test_an_unverified_service_has_no_address(tmp_path, service, folder, fault) -> None:
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(session, folder, _launch())

    if fault == "foreign":
        # A live process of this user, but not the one that listens.
        service.write_record(pid=os.getpid())
    elif fault == "unreadable":
        service.record.write_text("{", encoding="utf-8")
    elif fault == "dead":
        service.end()
    else:
        service.record.unlink()

    assert await servers.address(session) is None


@pytest.mark.parametrize("pid_reused", (False, True))
@pytest.mark.parametrize("reader", ("address", "launch", "limits"))
async def test_a_stranger_on_the_port_is_never_sent_the_password(
    tmp_path, service, folder, reader, pid_reused
) -> None:
    """Every reader of the service's record, with the recorded pid dead or another process's."""
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(session, folder, _launch())
    service.end()
    bystander = subprocess.Popen(["sleep", "60"]) if pid_reused else None
    if bystander is not None:
        service.write_record(pid=bystander.pid)
    service.claims_running = True
    received = []

    async def stranger(incoming, outgoing) -> None:
        received.append(await incoming.read(4096))
        outgoing.close()

    listener = await asyncio.start_server(stranger, "127.0.0.1", service.port)
    try:
        if reader == "address":
            assert await servers.address(session) is None
        elif reader == "launch":
            assert await servers.ensure(SessionId.new(), folder, _launch("ses_two")) is None
        else:
            answer = await asyncio.to_thread(
                OpenCodeAccountLimitsReader(state_path=service.record).probe
            )
            assert answer.absence is LimitsAbsence.UNREADABLE
    finally:
        listener.close()
        await listener.wait_closed()
        if bystander is not None:
            bystander.kill()
            bystander.wait()

    # A bare connect is how a busy port is noticed; it carries nothing.
    assert b"".join(received) == b""


async def test_a_launch_holds_when_the_port_belongs_to_a_stranger(
    tmp_path, service, folder
) -> None:
    session = SessionId.new()
    with socket.create_server(("127.0.0.1", service.port)):
        assert await _servers(tmp_path, service).ensure(session, folder, _launch()) is None

    assert service.starts == 0
    assert not _binding(tmp_path, session).exists()


async def test_a_replaced_folder_has_no_address(tmp_path, service, folder) -> None:
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(session, folder, _launch())

    folder.rename(tmp_path / "moved")
    folder.mkdir()

    assert await servers.address(session) is None
    assert await servers.ensure(session, folder, _launch()) is None


async def test_a_launch_must_name_its_conversation_and_keep_it(tmp_path, service, folder) -> None:
    session = SessionId.new()
    servers = _servers(tmp_path, service)

    assert await servers.ensure(session, folder, {}) is None
    assert await servers.ensure(session, folder, _launch("ses_one")) is not None
    assert await servers.ensure(session, folder, _launch("ses_two")) is None
    assert await servers.conversation(session) == "ses_one"


async def test_a_launch_that_is_not_allowed_does_not_start_the_service(
    tmp_path, service, folder
) -> None:
    servers = _servers(tmp_path, service)
    await servers.ensure(SessionId.new(), folder, _launch())
    service.end()

    assert await servers.ensure(SessionId.new(), folder, _launch()) is None
    assert service.starts == 1


async def test_a_conversation_already_bound_elsewhere_is_held(tmp_path, service, folder) -> None:
    first, second = SessionId.new(), SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(first, folder, _launch())

    assert await servers.ensure(second, folder, _launch()) is None
    assert not _binding(tmp_path, second).exists()
    assert FileConversationOwners(tmp_path / "activity").owner("ses_one") == str(first)


async def test_two_launches_of_one_conversation_bind_one_session(tmp_path, service, folder) -> None:
    sessions = SessionId.new(), SessionId.new()

    addresses = await asyncio.gather(
        *(_servers(tmp_path, service).ensure(s, folder, _launch()) for s in sessions)
    )

    winners = [s for s, address in zip(sessions, addresses, strict=True) if address]
    assert len(winners) == 1
    assert [_binding(tmp_path, s).exists() for s in sessions] == [s in winners for s in sessions]
    assert FileConversationOwners(tmp_path / "activity").owner("ses_one") == str(winners[0])


async def test_a_launch_that_fails_after_binding_leaves_nothing(
    tmp_path, service, folder, monkeypatch
) -> None:
    session = SessionId.new()
    servers = _servers(tmp_path, service)

    async def lost() -> None:
        assert _binding(tmp_path, session).exists()

    monkeypatch.setattr(servers.pairing, "serving", lost)

    assert await servers.ensure(session, folder, _launch()) is None
    assert not _binding(tmp_path, session).exists()
    assert FileConversationOwners(tmp_path / "activity").owner("ses_one") is None


async def test_an_unreadable_binding_holds_a_launch(tmp_path, service, folder) -> None:
    """It may name this very conversation, so it is not read as "no binding"."""
    first, second = SessionId.new(), SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(first, folder, _launch())
    _binding(tmp_path, first).write_text("{", encoding="utf-8")

    assert await servers.ensure(second, folder, _launch("ses_two")) is None
    assert await servers.address(first) is None


async def test_stop_and_sweep_leave_the_service_running(tmp_path, service, folder) -> None:
    stopped, ended, live = SessionId.new(), SessionId.new(), SessionId.new()
    servers = _servers(tmp_path, service)
    for session, conversation in ((stopped, "ses_one"), (ended, "ses_two"), (live, "ses_three")):
        await servers.ensure(session, folder, _launch(conversation))
        _aged(_binding(tmp_path, session))
    servers.set_work_probe(_answers(False))
    process = service.process

    await servers.stop(stopped)
    await servers.sweep({live})

    assert [_binding(tmp_path, s).exists() for s in (stopped, ended, live)] == [False, False, True]
    assert FileConversationOwners(tmp_path / "activity").owner("ses_one") is None
    assert service.process is process
    assert service.running
    assert await servers.address(live) is not None


def _answers(value: bool | None):
    async def working(_session: SessionId) -> bool | None:
        return value

    return working


@pytest.mark.parametrize("working", (True, None))
async def test_a_sweep_keeps_a_binding_whose_turn_may_still_run(
    tmp_path, service, folder, working
) -> None:
    """The service outlives the pane, so a turn can too; its notices need the owner record."""
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(session, folder, _launch())
    _aged(_binding(tmp_path, session))
    servers.set_work_probe(_answers(working))

    await servers.sweep(set())

    assert _binding(tmp_path, session).exists()


async def test_a_sweep_spares_a_new_launch_and_a_failed_inventory(
    tmp_path, service, folder
) -> None:
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    servers.set_work_probe(_answers(False))
    await servers.ensure(session, folder, _launch())

    await servers.sweep(set())
    _aged(_binding(tmp_path, session))
    await servers.sweep(None)

    assert _binding(tmp_path, session).exists()


async def test_a_sweep_spares_a_session_relaunched_while_it_waited(
    tmp_path, service, folder
) -> None:
    """The age was read before the lock was free, so it is read again once it is held."""
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    servers.set_work_probe(_answers(False))
    await servers.ensure(session, folder, _launch())
    _aged(_binding(tmp_path, session))
    async with servers._locked():
        sweeping = asyncio.create_task(servers.sweep(set()))
        await asyncio.sleep(0.1)
        os.utime(_binding(tmp_path, session))
    await sweeping

    assert _binding(tmp_path, session).exists()


async def test_a_relaunch_makes_its_binding_new_again(tmp_path, service, folder) -> None:
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(session, folder, _launch())
    _aged(_binding(tmp_path, session))

    assert await servers.ensure(session, folder, _launch()) is not None
    assert time.time() - _binding(tmp_path, session).stat().st_mtime < 60


async def test_a_public_state_directory_holds_the_launch(tmp_path, service, folder) -> None:
    (tmp_path / "state").mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "state" / "opencode-bindings").symlink_to(elsewhere)

    assert await _servers(tmp_path, service).ensure(SessionId.new(), folder, _launch()) is None
    assert list(elsewhere.iterdir()) == []
    shutil.rmtree(elsewhere)


async def _asked(servers: SharedOpenCodeServers, session: SessionId, path: str) -> object:
    address = await servers.address(session)
    assert address is not None
    status, document = await asyncio.to_thread(request_sync, address, "GET", path, None, 5.0)
    assert status == 200
    return document


async def test_ending_one_turn_interrupts_it_once_and_leaves_the_others(
    tmp_path, service, folder
) -> None:
    one, two = SessionId.new(), SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(one, folder, _launch("ses_one"))
    await servers.ensure(two, folder, _launch("ses_two"))
    process = service.process

    assert await servers.end_turn(one) is True

    assert await _asked(servers, two, "/posts") == ["/api/session/ses_one/interrupt"]
    running = (await _asked(servers, two, "/api/session/active"))["data"]
    assert sorted(running) == ["ses_child", "ses_stubborn", "ses_two"]
    assert service.process is process
    assert service.running


async def test_a_turn_that_does_not_stop_is_not_confirmed(
    tmp_path, service, folder, monkeypatch
) -> None:
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(session, folder, _launch("ses_stubborn"))
    monkeypatch.setattr(shared_module, "_END_TURN_SECONDS", 0.2)

    assert await servers.end_turn(session) is False
    assert await _asked(servers, session, "/posts") == ["/api/session/ses_stubborn/interrupt"]


async def test_a_turn_on_a_service_that_does_not_answer_is_not_confirmed(
    tmp_path, service, folder
) -> None:
    """OpenCode continues an interrupted turn when its service comes back."""
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(session, folder, _launch())
    service.end()

    assert await servers.end_turn(session) is False


async def test_a_conversation_another_session_owns_is_never_interrupted(
    tmp_path, service, folder
) -> None:
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(session, folder, _launch())
    FileConversationOwners(tmp_path / "activity").record("ses_one", str(SessionId.new()))

    assert await servers.end_turn(session) is False
    assert await _asked(servers, session, "/posts") == []


async def test_ending_a_turn_ends_its_subagent_and_the_turn_that_wakes(
    tmp_path, service, folder
) -> None:
    """A subagent runs while its parent is idle, and its end starts a new turn in the parent."""
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(session, folder, _launch("ses_idle"))

    assert await servers.end_turn(session) is True

    assert await _asked(servers, session, "/posts") == [
        "/api/session/ses_child/interrupt",
        "/api/session/ses_idle/interrupt",
    ]
    running = (await _asked(servers, session, "/api/session/active"))["data"]
    assert sorted(running) == ["ses_one", "ses_stubborn", "ses_two"]


async def test_a_turn_counts_as_over_only_after_two_quiet_readings_in_a_row(
    tmp_path, service, folder, monkeypatch
) -> None:
    """A reading that failed is not a quiet one."""
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(session, folder, _launch("ses_idle"))
    readings = [(), None, (), ()]

    async def at_work(_api, _conversation):
        return readings.pop(0)

    monkeypatch.setattr(shared_module.OpenCodeApi, "at_work", at_work)
    monkeypatch.setattr(shared_module, "_QUIET_SECONDS", 0.01)

    assert await servers.end_turn(session) is True
    assert readings == []


@pytest.mark.parametrize(
    "working,failed,kept",
    (
        (True, False, True),
        (False, False, False),
        (None, False, False),
        # A failed launch interrupted nothing, and a conversation it took over may be at work.
        (True, True, True),
        (False, True, False),
        (None, True, True),
    ),
)
async def test_stop_keeps_the_place_of_a_turn_that_may_be_running(
    tmp_path, service, folder, working, failed, kept
) -> None:
    """Giving it up would let a second engine take the conversation, and lose its notices."""
    session = SessionId.new()
    servers = _servers(tmp_path, service)
    await servers.ensure(session, folder, _launch())
    servers.set_work_probe(_answers(working))

    await servers.stop(session, failed_launch=failed)

    assert _binding(tmp_path, session).exists() is kept
