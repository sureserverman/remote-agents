"""The receiver: what it accepts, what it hands on, and when it listens."""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from pathlib import Path

import pytest
from telemetry_client import event, head, post, raw, request

from remote_agents.adapters.telemetry.receiver import TelemetryReceiver
from remote_agents.ports.session_telemetry import (
    AgentEvent,
    hold_port,
    make_key,
    port_held,
    session_token,
)

LIVE = "01234567-89ab-cdef-0123-456789abcdef"


def free_port() -> int:
    with socket.socket() as asked:
        asked.bind(("127.0.0.1", 0))
        return asked.getsockname()[1]


class Rig:
    def __init__(self, folder: Path) -> None:
        self.port, self.heard = free_port(), []
        self.key_path, self.port_path = folder / "telemetry.key", folder / "telemetry.port"
        self.attributes: list[dict[str, object]] = []
        self.receiver = TelemetryReceiver(
            self.port,
            key_path=self.key_path,
            port_path=self.port_path,
            reader_for=self._reader_for,
            heard=lambda session, events: self.heard.append((session, events)),
        )

    async def _reader_for(self, session_id: str):
        def read(name, at, attributes):
            self.attributes.append(dict(attributes))
            return None if name == "noise" else AgentEvent(name, at)

        return read if session_id == LIVE else None

    def token(self, session_id: str = LIVE) -> str:
        return session_token(make_key(self.key_path), session_id)


@pytest.fixture
async def rig(tmp_path: Path):
    made = Rig(tmp_path)
    assert await made.receiver.start()
    yield made
    await made.receiver.stop()


async def test_it_hands_on_what_a_live_session_sent(rig: Rig) -> None:
    body = request(event("tool_result", at=1_700_000_000.0, tool_name="Bash", n=3), event("noise"))
    assert await post(rig.port, rig.token(), body) == (200, b"{}")
    ((session, events),) = rig.heard
    assert session == LIVE
    assert [(each.name, each.at.timestamp()) for each in events] == [("tool_result", 1.7e9)]
    assert rig.attributes[0]["tool_name"] == "Bash" and rig.attributes[0]["n"] == 3


async def test_an_event_of_the_future_is_of_now(rig: Rig) -> None:
    await post(rig.port, rig.token(), request(event("x", at=time.time() + 3600)))
    assert abs(rig.heard[0][1][0].at.timestamp() - time.time()) < 5


async def test_events_that_say_nothing_are_accepted_and_not_handed_on(rig: Rig) -> None:
    assert (await post(rig.port, rig.token(), request(event("noise"))))[0] == 200
    assert (await post(rig.port, rig.token(), request()))[0] == 200
    assert rig.heard == []


@pytest.mark.parametrize(
    ("line", "more", "status"),
    [
        ("GET /v1/logs", "", 404),
        ("POST /v1/traces", "", 404),
        ("POST /v1/logs", "Content-Encoding: gzip\r\n", 415),
        ("POST /v1/logs", "Transfer-Encoding: chunked\r\n", 411),
        ("POST /v1/logs", "Content-Length: 1\r\n", 400),
    ],
)
async def test_it_takes_one_kind_of_request(rig: Rig, line: str, more: str, status: int) -> None:
    body = request(event("x"))
    assert await post(rig.port, rig.token(), body, line=line, more=more) == (status, b"")
    assert rig.heard == []


@pytest.mark.parametrize("length", [None, "x", "-1", "1_0"])
async def test_a_body_of_no_known_length_is_refused(rig: Rig, length: str | None) -> None:
    assert await raw(rig.port, head(rig.token(), length)) == (411, b"")


async def test_a_sink_that_fails_costs_one_request(rig: Rig, caplog) -> None:
    def fails(*_: object) -> None:
        raise OSError("disk gone")

    rig.receiver._heard, works = fails, rig.receiver._heard
    assert await post(rig.port, rig.token(), request(event("x"))) == (503, b"")
    rig.receiver._heard = works
    assert (await post(rig.port, rig.token(), request(event("x"))))[0] == 200


async def test_it_says_its_port_while_it_listens(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    assert port_held(rig.port_path) is None
    assert await rig.receiver.start()
    assert port_held(rig.port_path) == rig.port
    await rig.receiver.stop()
    assert port_held(rig.port_path) is None
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", rig.port)
    await rig.receiver.stop()


async def test_stopping_waits_for_no_client(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    await rig.receiver.start()
    _, writer = await asyncio.open_connection("127.0.0.1", rig.port)
    writer.write(b"POST /v1/logs HTTP/1.1\r\n")
    await asyncio.sleep(0.05)
    async with asyncio.timeout(2):
        await rig.receiver.stop()
    writer.close()


async def test_a_port_another_program_has_is_one_line_and_no_export(tmp_path: Path, caplog) -> None:
    rig = Rig(tmp_path)
    with socket.socket() as other:
        other.bind(("127.0.0.1", rig.port))
        other.listen()
        with caplog.at_level(logging.INFO):
            assert not await rig.receiver.start()
    assert [str(rig.port) in record.getMessage() for record in caplog.records] == [True]
    assert port_held(rig.port_path) is None
    await rig.receiver.stop()


async def test_it_does_not_listen_where_it_cannot_say_so(tmp_path: Path, caplog) -> None:
    rig = Rig(tmp_path)
    held = hold_port(rig.port_path, 4999)
    assert held is not None
    assert not await rig.receiver.start()
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", rig.port)
    assert port_held(rig.port_path) == 4999
    held.close()
