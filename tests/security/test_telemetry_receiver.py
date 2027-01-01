"""The receiver takes events from this computer only, of live sessions only, and keeps numbers.

Anyone on this computer can reach the port. So what a stranger sends changes nothing and costs
little, and what an agent sends leaves behind its event's name and time, a tool's name, and figures.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import stat
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path

import pytest
from telemetry_client import event, head, post, raw, request

from remote_agents.adapters.agents.registry import provider_descriptors, telemetry_readers
from remote_agents.adapters.agents.session_telemetry import FileTelemetryRecords
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.telemetry.receiver import BODY_BYTES
from remote_agents.composition.service import telemetry_receiver
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.session_telemetry import make_key, session_token
from remote_agents.production import ProductionPaths

_MARKER = "zq-telemetry-7d20c4-never-kept"


class Service:
    """The receiver as the service wires it, over a store of its own."""

    def __init__(self, home: Path, connection) -> None:
        self.home, self.connection = home, connection
        self.paths = ProductionPaths.for_home(home)
        self.paths.ensure_directories()
        self.store = SQLiteSessionStore(connection)
        with socket.socket() as asked:
            asked.bind(("127.0.0.1", 0))
            self.port = asked.getsockname()[1]
        self.receiver = telemetry_receiver(
            self.port, self.paths, self.store, telemetry_readers(provider_descriptors())
        )
        self.records = FileTelemetryRecords(self.paths.activity_directory)

    async def session(
        self, state: SessionState = SessionState.RUNNING, profile: str = "claude"
    ) -> str:
        made = SessionId.new()
        identity = SessionDisplayIdentity("demo", profile, "regular", 1)
        await self.store.save(
            SessionRecord(
                made, ProjectId("demo"), ProfileId(profile), identity, state, datetime.now(UTC)
            )
        )
        return str(made)

    def token(self, session_id: str) -> str:
        return session_token(make_key(self.paths.telemetry_key_path), session_id)

    def files(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.home)): path.read_bytes()
            for path in self.home.rglob("*")
            if path.is_file()
        }


@pytest.fixture
async def service(tmp_path: Path):
    connection = open_database(tmp_path / "state.sqlite3", migrations=MIGRATIONS)
    made = Service(tmp_path / "home", connection)
    assert await made.receiver.start()
    yield made
    await made.receiver.stop()
    connection.close()


async def test_it_listens_on_this_computer_alone(service: Service) -> None:
    addresses = [each.getsockname() for each in service.receiver._server.sockets]
    assert addresses == [("127.0.0.1", service.port)]
    with pytest.raises(OSError):
        async with asyncio.timeout(2):
            await asyncio.open_connection("127.0.0.2", service.port)


async def test_a_token_that_is_not_a_live_sessions_changes_nothing(service: Service) -> None:
    live, ended = await service.session(), await service.session(SessionState.ENDED)
    other = await service.session(profile="codex")
    unknown, good = str(SessionId.new()), service.token(live)
    await post(service.port, good, request(event("user_prompt")))
    before, rows = service.files(), list(service.connection.iterdump())
    tokens = [
        None,
        "",
        live,
        f"{live}.",
        good[:-1],
        good + "0",
        f"{other}.{good.partition('.')[2]}",
        f"../{live}.{good.partition('.')[2]}",
        *map(service.token, (ended, unknown, other)),
    ]
    for token in tokens:
        answer = await post(service.port, token, request(event("tool_result", tool_name="Bash")))
        assert answer == (401, b""), token
    assert service.files() == before
    assert list(service.connection.iterdump()) == rows


async def test_a_stranger_is_refused_before_the_body_is_read(service: Service) -> None:
    assert await raw(service.port, head(None, 500)) == (401, b"")


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"{",
        b"\xff\xfe",
        b"[]",
        b"{}",
        b'{"resourceLogs": 3}',
        b'{"resourceLogs": [3]}',
        b'{"resourceLogs": [{"scopeLogs": [{"logRecords": [{"attributes": [{"key": 1}]}]}]}]}',
        b'{"resourceLogs": [{"scopeLogs": [{"logRecords": [{"attributes": {}}]}]}]}',
        b'{"resourceLogs": [NaN]}',
        b"[" * 100_000,
        b'{"resourceLogs": ' + b"9" * 10_000 + b"}",
    ],
    ids=lambda body: repr(body[:24]),
)
async def test_a_body_that_is_not_the_export_is_refused(service: Service, body: bytes) -> None:
    live = await service.session()
    assert await post(service.port, service.token(live), body) == (400, b"")
    assert service.records.read(live) is None


async def test_a_body_over_a_mebibyte_is_refused(service: Service) -> None:
    live = await service.session()
    whole = request(event("user_prompt", prompt="x" * BODY_BYTES))
    assert len(whole) > BODY_BYTES == 1024 * 1024
    assert await post(service.port, service.token(live), whole) == (413, b"")
    assert service.records.read(live) is None
    nearly = request(event("user_prompt", prompt="x" * (BODY_BYTES - 1000)))
    assert (await post(service.port, service.token(live), nearly))[0] == 200


async def test_it_keeps_the_name_the_time_the_tool_and_the_figures(
    service: Service, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    live = await service.session()
    words = {
        "prompt": _MARKER,
        "prompt_text": _MARKER,
        "response": _MARKER,
        "error": _MARKER,
        "tool_input": _MARKER,
        "tool_parameters": _MARKER,
        "skill__name": _MARKER,
        "command_name": _MARKER,
        "user__id": _MARKER,
        "user__email": _MARKER,
        "organization__id": _MARKER,
        "session__id": _MARKER,
        "prompt__id": _MARKER,
        "model": _MARKER,
        "query_source": _MARKER,
        _MARKER: _MARKER,
    }
    names = ("user_prompt", "assistant_response", "api_error", "skill_activated", _MARKER)
    figures = {
        "input_tokens": 1200,
        "cache_creation_tokens": 50,
        "cache_read_tokens": 9000,
        "output_tokens": 42,
        "cost_usd": 0.25,
    }
    records = [
        *(event(name, **words) for name in names),
        event("api_request", **words, **figures),
        event("tool_decision", **words, tool_name="Bash", tool_use_id="t1", decision="accept"),
        event("tool_result", **words, tool_name="Bash", tool_use_id="t1"),
    ]
    assert (await post(service.port, service.token(live), request(*records)))[0] == 200
    bad = request(event("user_prompt", **words))[:-1]
    assert (await post(service.port, service.token(live), bad))[0] == 400

    kept = json.loads((service.paths.activity_directory / "telemetry" / live).read_text())
    assert kept["event"] == "tool_result" and kept["tool"] == "Bash"
    assert (kept["in"], kept["out"], kept["cost"]) == (1250, 42, 0.25)
    assert set(kept) == {"event", "at_ms", "tool", "in", "out", "cost", "of"}
    held = {name for name, said in service.files().items() if _MARKER.encode() in said}
    assert held == set()
    assert _MARKER not in "\n".join(service.connection.iterdump())
    assert _MARKER not in caplog.text


async def test_figures_and_names_that_make_no_sense_are_dropped(service: Service) -> None:
    live = await service.session()
    wrong = event(
        "api_request",
        input_tokens=-5,
        output_tokens="9",
        cache_creation_tokens=True,
        cost_usd=-1.0,
    )
    tool = event("tool_result", tool_name=f"rm -rf\n{_MARKER}", tool_use_id="t1")
    body = request(wrong, tool).replace(b"-1.0", b"1e999")
    assert (await post(service.port, service.token(live), body))[0] == 200
    kept = service.records.read(live)
    assert (kept.tokens_in, kept.tokens_out, kept.cost_usd, kept.tool) == (0, 0, 0.0, "")


async def test_the_sessions_file_is_private_and_goes_with_the_session(service: Service) -> None:
    live, over = await service.session(), await service.session()
    for session in (live, over):
        await post(service.port, service.token(session), request(event("user_prompt")))
    folder = service.paths.activity_directory / "telemetry"
    first = (folder / live).stat()
    assert stat.S_IMODE(first.st_mode) == 0o600 and stat.S_IMODE(folder.stat().st_mode) == 0o700
    await post(service.port, service.token(live), request(event("user_prompt")))
    assert (folder / live).stat().st_ino != first.st_ino, "written in place, not replaced whole"
    service.records.forget_except(frozenset({live}))
    assert [path.name for path in folder.iterdir()] == [live]


async def test_a_flood_for_one_session_costs_a_bounded_amount_of_memory(service: Service) -> None:
    """A hundred senders each offer a mebibyte and hold back its last byte."""
    live = await service.session()
    sent = head(service.token(live), BODY_BYTES) + b" " * (BODY_BYTES - 1)

    async def send() -> None:
        # By hand: a stream's own writer would hold what the receiver does not take.
        loop = asyncio.get_running_loop()
        with socket.socket() as client:
            client.setblocking(False)
            try:
                await loop.sock_connect(client, ("127.0.0.1", service.port))
                await loop.sock_sendall(client, sent)
            except OSError:
                return
            await asyncio.sleep(30)

    tracemalloc.start()
    senders = [asyncio.create_task(send()) for _ in range(100)]
    await asyncio.sleep(1.5)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    for sender in senders:
        sender.cancel()
    await asyncio.gather(*senders, return_exceptions=True)
    assert peak < 32 * BODY_BYTES, f"{peak / BODY_BYTES:.0f} MiB"
    assert service.records.read(live) is None
