"""The owned OpenCode server: started once per session, reused, and stopped with it.

Every case here answers without a real OpenCode: the spawner and the probe are injected, and
the process checks are patched, so what is asserted is this module's decisions -- when a record
is trusted, when it is replaced, and what a failed start leaves behind -- rather than the
vendor's behaviour. The live drill that qualified the vendor side is
`docs/acceptance-2026-12-14-opencode-events.md`.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import time
from pathlib import Path

import pytest

from remote_agents.adapters.agents.opencode import server as server_module
from remote_agents.adapters.agents.opencode.server import OpenCodeServer, ServerRecord
from remote_agents.domain.models import SessionId


class FakeProcess:
    """A process that answers what the module asks: a pid and a return code."""

    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid
        self.returncode: int | None = None


def _server(
    tmp_path: Path,
    *,
    spawned: list[tuple[str, ...]] | None = None,
    answers: int | None = 1,
    exit_immediately: bool = False,
    probe_results: list[bool] | None = None,
) -> OpenCodeServer:
    """A server whose child and probe are fakes, recording every spawn argv."""
    calls = spawned if spawned is not None else []
    spawned_environment: list[dict[str, str]] = []
    results = list(probe_results or [])
    state = {"left": answers}

    async def spawn(argv, folder, environment, log_path):  # noqa: ANN001 - test double
        calls.append(argv)
        spawned_environment.append(dict(environment))
        log_path.write_text("", encoding="utf-8")
        process = FakeProcess()
        process.returncode = 1 if exit_immediately else None
        return process

    async def probe(port, password):  # noqa: ANN001 - test double
        if results:
            return results.pop(0)
        if answers is None:
            return True
        left = state["left"]
        state["left"] = max(0, left - 1)
        return left > 0

    server = OpenCodeServer(
        executable=Path("/usr/bin/opencode"),
        state_directory=tmp_path,
        environment={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        startup_timeout=2.0,
        stop_timeout=0.05,
        spawn=spawn,
        probe=probe,
    )
    server.spawned_environment = spawned_environment  # type: ignore[attr-defined]
    return server


def _record(server: OpenCodeServer, session_id: SessionId, *, pid: int = 4242) -> ServerRecord:
    return ServerRecord(pid=pid, port=41000, password="recorded-password")


def test_ensure_starts_one_server_and_records_where_it_listens(tmp_path: Path) -> None:
    spawned: list[tuple[str, ...]] = []
    server = _server(tmp_path, spawned=spawned)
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
    record = json.loads(server._path(session).read_text(encoding="utf-8"))
    assert record["port"] == int(address.base_url.rsplit(":", 1)[1])
    assert record["password"] == address.password
    assert stat.S_IMODE(server._path(session).stat().st_mode) == 0o600
    # The credential lives in the record and the child's environment, nowhere else.
    assert address.password not in (tmp_path / "opencode-servers").joinpath(
        f"{session.value.hex}.log"
    ).read_text(encoding="utf-8")


def test_a_live_record_that_answers_is_reused_without_starting_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[tuple[str, ...]] = []
    server = _server(tmp_path, spawned=spawned)
    session = SessionId.new()
    monkeypatch.setattr(server_module, "_alive", lambda pid: True)
    assert server._write(session, _record(server, session))

    address = asyncio.run(server.ensure(session, tmp_path))

    assert address is not None and address.password == "recorded-password"
    assert spawned == [], "a healthy server must not be started twice"


def test_a_record_whose_probe_fails_is_replaced(tmp_path: Path, monkeypatch) -> None:
    spawned: list[tuple[str, ...]] = []
    # The recorded server refuses its credential; the one started after it answers.
    server = _server(tmp_path, spawned=spawned, probe_results=[False, True])
    session = SessionId.new()
    monkeypatch.setattr(server_module, "_alive", lambda pid: True)
    assert server._write(session, _record(server, session))

    address = asyncio.run(server.ensure(session, tmp_path))

    assert len(spawned) == 1
    assert address is not None and address.password != "recorded-password"


def test_a_record_whose_process_is_gone_is_replaced(tmp_path: Path, monkeypatch) -> None:
    spawned: list[tuple[str, ...]] = []
    server = _server(tmp_path, spawned=spawned)
    session = SessionId.new()
    monkeypatch.setattr(server_module, "_alive", lambda pid: False)
    assert server._write(session, _record(server, session))

    address = asyncio.run(server.ensure(session, tmp_path))

    assert len(spawned) == 1 and address is not None


def test_a_server_that_exits_before_answering_leaves_no_record(tmp_path: Path) -> None:
    server = _server(tmp_path, exit_immediately=True, answers=0)
    session = SessionId.new()

    assert asyncio.run(server.ensure(session, tmp_path)) is None
    assert not server._path(session).exists(), "a dead server must not be trusted later"


def test_a_server_that_never_answers_times_out_and_leaves_no_record(
    tmp_path: Path, monkeypatch
) -> None:
    server = _server(tmp_path, answers=0)
    server.startup_timeout = 0.2
    session = SessionId.new()
    killed: list[int] = []
    monkeypatch.setattr(server_module, "_alive", lambda pid: False)
    monkeypatch.setattr(server_module.os, "kill", lambda pid, signal: killed.append(pid))

    assert asyncio.run(server.ensure(session, tmp_path)) is None
    assert not server._path(session).exists()
    assert killed, "a server that never answered is terminated, not abandoned"


def test_stop_signals_the_recorded_process_and_forgets_it(tmp_path: Path, monkeypatch) -> None:
    server = _server(tmp_path)
    session = SessionId.new()
    killed: list[tuple[int, int]] = []
    alive = {"now": True}

    def kill(pid: int, signal: int) -> None:
        killed.append((pid, signal))
        alive["now"] = False

    monkeypatch.setattr(server_module.os, "kill", kill)
    monkeypatch.setattr(server_module, "_alive", lambda pid: alive["now"])
    assert server._write(session, _record(server, session))

    asyncio.run(server.stop(session))

    assert killed and killed[0][0] == 4242
    assert not server._path(session).exists()


def test_stop_without_a_record_is_a_no_op(tmp_path: Path, monkeypatch) -> None:
    server = _server(tmp_path)
    killed: list[int] = []
    monkeypatch.setattr(server_module.os, "kill", lambda pid, signal: killed.append(pid))

    asyncio.run(server.stop(SessionId.new()))

    assert killed == []


def test_two_ensures_for_one_session_start_one_server(tmp_path: Path, monkeypatch) -> None:
    spawned: list[tuple[str, ...]] = []
    server = _server(tmp_path, spawned=spawned, answers=None)
    session = SessionId.new()
    monkeypatch.setattr(server_module, "_alive", lambda pid: True)

    async def twice():
        return await asyncio.gather(
            server.ensure(session, tmp_path), server.ensure(session, tmp_path)
        )

    first, second = asyncio.run(twice())

    assert len(spawned) == 1, "two callers must not start two servers for one session"
    assert first == second


def test_address_is_none_when_nothing_is_recorded(tmp_path: Path) -> None:
    assert asyncio.run(_server(tmp_path).address(SessionId.new())) is None


def test_a_record_with_a_broken_password_is_not_trusted(tmp_path: Path) -> None:
    server = _server(tmp_path)
    session = SessionId.new()
    server._path(session).parent.mkdir(parents=True, exist_ok=True)
    server._path(session).write_text(
        json.dumps({"pid": os.getpid(), "port": 41000, "password": 7}), encoding="utf-8"
    )

    assert server._read(session) is None


def test_a_credential_never_prints_through_the_address(tmp_path: Path) -> None:
    server = _server(tmp_path)
    address = asyncio.run(server.ensure(SessionId.new(), tmp_path))

    assert address is not None
    assert address.password not in str(address)


def test_the_launch_environment_reaches_the_server(tmp_path: Path) -> None:
    """An agent's hooks run in the server, so the session's identity must be in its env."""
    server = _server(tmp_path)
    identity = {"REMOTE_AGENTS_SESSION_ID": "session-1", "REMOTE_AGENTS_OPENCODE_SESSION": "ses_1"}

    asyncio.run(server.ensure(SessionId.new(), tmp_path, identity))

    assert server.spawned_environment, "the server was never spawned"
    assert server.spawned_environment[0]["REMOTE_AGENTS_SESSION_ID"] == "session-1"
    assert server.spawned_environment[0]["REMOTE_AGENTS_OPENCODE_SESSION"] == "ses_1"
    assert server.spawned_environment[0]["OPENCODE_PASSWORD"]


def _record_file(server: OpenCodeServer, session: SessionId, *, age: float) -> None:
    assert server._write(session, _record(server, session))
    stamp = time.time() - age
    os.utime(server._path(session), (stamp, stamp))


def test_a_sweep_stops_an_old_record_whose_session_is_not_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path)
    orphan = SessionId.new()
    _record_file(server, orphan, age=600)
    killed: list[tuple[int, int]] = []
    alive = {"now": True}
    monkeypatch.setattr(server_module, "_alive", lambda pid: alive["now"])

    def kill(pid: int, signal: int) -> None:
        killed.append((pid, signal))
        alive["now"] = False

    monkeypatch.setattr(server_module.os, "kill", kill)

    asyncio.run(server.sweep({SessionId.new()}))

    assert killed, "an old server with no live session is stopped"
    assert not server._path(orphan).exists()


def test_a_sweep_leaves_a_live_session_and_a_fresh_record_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path)
    live = SessionId.new()
    fresh = SessionId.new()
    _record_file(server, live, age=600)
    _record_file(server, fresh, age=1.0)
    killed: list[int] = []
    monkeypatch.setattr(server_module, "_alive", lambda pid: True)
    monkeypatch.setattr(server_module.os, "kill", lambda pid, signal: killed.append(pid))

    asyncio.run(server.sweep({live}))

    assert killed == [], "a live session's server and a just-started one both survive"
