"""An OTLP receiver for the sessions of this computer: `POST /v1/logs`, as JSON, and nothing else.

It listens on 127.0.0.1, which every program and user of this computer can reach. So a request is
judged by its token before its body is read, each request has one connection and a few seconds, and
only a few bodies are held at once. What it hands on is what the agent's own reader took from an
event. Nothing of a request is logged.

While it listens it holds the file that names its port (`ports.session_telemetry`), and a launch
exports only while that is held.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from remote_agents.ports.session_telemetry import (
    TELEMETRY_HEADER,
    AgentEvent,
    HeldPort,
    ReadTelemetryEvent,
    hold_port,
    make_key,
    session_told,
)

_LOG = logging.getLogger(__name__)

BODY_BYTES = 1024 * 1024
"""The largest body that is read. The largest one measured was 199 KB."""

_HEAD_BYTES = 16 * 1024
_SECONDS = 10.0
_CONNECTIONS = 64
_BODIES = 8
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_REASONS = {
    200: "OK",
    400: "Bad Request",
    401: "Unauthorized",
    404: "Not Found",
    411: "Length Required",
    413: "Content Too Large",
    415: "Unsupported Media Type",
    503: "Service Unavailable",
}

ReaderFor = Callable[[str], Awaitable[ReadTelemetryEvent | None]]
"""How a session's events are read, or None for a session that is not live or exports nothing."""


class TelemetryReceiver:
    def __init__(
        self,
        port: int,
        *,
        key_path: Path,
        port_path: Path,
        reader_for: ReaderFor,
        heard: Callable[[str, Sequence[AgentEvent]], None],
    ) -> None:
        self._port, self._key_path, self._port_path = port, key_path, port_path
        self._reader_for, self._heard = reader_for, heard
        self._key = b""
        self._server: asyncio.Server | None = None
        self._held: HeldPort | None = None
        self._open: set[asyncio.Task[None]] = set()
        self._bodies = asyncio.Semaphore(_BODIES)
        self._one_at_a_time = asyncio.Lock()

    async def start(self) -> bool:
        """Listen, or say in one line why not. The service goes on without it either way."""
        key = make_key(self._key_path)
        if key is None:
            _LOG.warning("no telemetry: its key %s cannot be used", self._key_path)
            return False
        self._key = key
        try:
            self._server = await asyncio.start_server(
                self._serve, "127.0.0.1", self._port, limit=_HEAD_BYTES
            )
        except OSError as error:
            _LOG.warning(
                "no telemetry: 127.0.0.1:%d cannot be listened on (%s); "
                "sessions launch without the export",
                self._port,
                error.strerror,
            )
            return False
        self._held = hold_port(self._port_path, self._port)
        if self._held is None:
            _LOG.warning("no telemetry: %s cannot be held", self._port_path)
            await self.stop()
            return False
        return True

    async def stop(self) -> None:
        if self._held is not None:
            self._held.close()
            self._held = None
        if self._server is not None:
            self._server.close()
            self._server = None
        open_now = list(self._open)
        for task in open_now:
            task.cancel()
        await asyncio.gather(*open_now, return_exceptions=True)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is None or len(self._open) >= _CONNECTIONS:
            writer.transport.abort()
            return
        self._open.add(task)
        try:
            await self._exchange(reader, writer)
        except (OSError, EOFError, TimeoutError):
            pass  # a sender that left, or one that was too slow
        finally:
            self._open.discard(task)
            writer.close()

    async def _exchange(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async with asyncio.timeout(_SECONDS):
            session, read, length = "", None, 0
            try:
                head = await reader.readuntil(b"\r\n\r\n")
            except asyncio.LimitOverrunError:
                status = 400
            else:
                status, session, read, length = await self._judge(head)
        if read is not None:
            async with self._bodies:
                async with asyncio.timeout(_SECONDS):
                    body = await reader.readexactly(length)
                status = await self._take(session, read, body)
        answer = b"{}" if status == 200 else b""
        writer.write(
            f"HTTP/1.1 {status} {_REASONS[status]}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(answer)}\r\nConnection: close\r\n\r\n".encode()
            + answer
        )
        async with asyncio.timeout(_SECONDS):
            await writer.drain()
            if read is None:
                # Closed on a body that nobody read, a connection is reset and the answer is lost.
                writer.write_eof()
                left = 2 * BODY_BYTES
                while left > 0 and (passed := await reader.read(_HEAD_BYTES)):
                    left -= len(passed)

    async def _judge(self, head: bytes) -> tuple[int, str, ReadTelemetryEvent | None, int]:
        """What a request's head alone says of it: a status, or whose body to read and how long."""
        line, *fields = head.decode("latin-1").split("\r\n")
        told: dict[str, str] = {}
        twice = False
        for each in filter(None, fields):
            name, _, value = each.partition(":")
            twice = twice or name.lower() in told
            told[name.lower()] = value.strip(" \t")
        session = session_told(self._key, told.get(TELEMETRY_HEADER, ""))
        read = None if session is None else await self._reader_for(session)
        if session is None or read is None:
            return 401, "", None, 0
        if line.split(" ")[:2] != ["POST", "/v1/logs"]:
            return 404, "", None, 0
        if twice:
            return 400, "", None, 0
        length = told.get("content-length", "")
        if "transfer-encoding" in told or not (length.isascii() and length.isdigit()):
            return 411, "", None, 0
        if told.get("content-encoding", "identity") != "identity":
            return 415, "", None, 0
        if len(length) > 9 or int(length) > BODY_BYTES:
            return 413, "", None, 0
        return 200, session, read, int(length)

    async def _take(self, session: str, read: ReadTelemetryEvent, body: bytes) -> int:
        def take() -> None:
            now = datetime.now(UTC)
            events = [read(name, at, said) for name, at, said in _events(body, now)]
            if heard := [event for event in events if event is not None]:
                self._heard(session, heard)

        try:
            # Two requests of one session would each add to what both read.
            async with self._one_at_a_time:
                await asyncio.to_thread(take)
        except (ValueError, RecursionError):
            return 400
        except Exception as error:  # noqa: BLE001 -- its words can hold the request's
            _LOG.warning("an exported batch could not be taken in: %s", type(error).__name__)
            return 503
        return 200


def _events(body: bytes, now: datetime) -> Iterator[tuple[str, datetime, dict[str, object]]]:
    """Every event of an OTLP request. A `ValueError` says that it is not one."""
    for resource in _list(_dict(json.loads(body)), "resourceLogs", needed=True):
        for scope in _list(resource, "scopeLogs"):
            for record in _list(scope, "logRecords"):
                said = _attributes(record)
                name = said.get("event.name")
                if isinstance(name, str):
                    yield name, _moment(record.get("timeUnixNano"), now), said


def _dict(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("not the export's shape")
    return value


def _list(held: dict[str, object], key: str, *, needed: bool = False) -> list[dict[str, object]]:
    value = held.get(key, None if needed else [])
    if not isinstance(value, list):
        raise ValueError("not the export's shape")
    return [_dict(each) for each in value]


def _attributes(record: dict[str, object]) -> dict[str, object]:
    said: dict[str, object] = {}
    for each in _list(record, "attributes"):
        key, value = each.get("key"), _dict(each.get("value"))
        if not isinstance(key, str):
            raise ValueError("not the export's shape")
        for kind in ("stringValue", "intValue", "doubleValue", "boolValue"):
            if kind in value:
                said[key] = value[kind]
    return said


def _moment(nanoseconds: object, now: datetime) -> datetime:
    """When an event was made. A time that makes no sense, or is still to come, is now."""
    try:
        return min(_EPOCH + timedelta(microseconds=int(str(nanoseconds)) // 1000), now)
    except (ValueError, OverflowError):
        return now
