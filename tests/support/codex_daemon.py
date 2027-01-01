"""Codex's shared daemon, as the client's tests meet it.

A real WebSocket server on a real unix socket, inside the test: the client's handshake, masking
and framing are what is under test, so nothing below the socket is faked. The socket lives in a
short `/tmp` folder because a pytest `tmp_path` can pass the 107-byte limit on socket paths.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import shutil
import struct
import tempfile
from pathlib import Path

from remote_agents.adapters.agents.codex.remote_control import CommandResult
from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
THREAD = "01a1cfbe-ba7d-7050-8760-1563efb05e5f"


class FakeRunner:
    def __init__(self, result: CommandResult) -> None:
        self.result = result
        self.calls: list[tuple[str, ...]] = []

    async def run(self, argv, *, timeout):
        self.calls.append(argv)
        return self.result


def _version(socket_path: Path) -> CommandResult:
    payload = {"status": "running", "socketPath": str(socket_path), "appServerVersion": "0.167.2"}
    return CommandResult(0, json.dumps(payload), "")


async def _read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes, bool]:
    head = await reader.readexactly(2)
    opcode, masked, length = head[0] & 0x0F, bool(head[1] & 0x80), head[1] & 0x7F
    if length == 126:
        length = struct.unpack(">H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack(">Q", await reader.readexactly(8))[0]
    mask = await reader.readexactly(4) if masked else b"\0\0\0\0"
    data = await reader.readexactly(length)
    return opcode, bytes(b ^ mask[i % 4] for i, b in enumerate(data)), masked


def _frame(payload: bytes, opcode: int = 1) -> bytes:
    n = len(payload)
    if n < 126:
        return bytes([0x80 | opcode, n]) + payload
    if n < 65536:
        return bytes([0x80 | opcode, 126]) + struct.pack(">H", n) + payload
    return bytes([0x80 | opcode, 127]) + struct.pack(">Q", n) + payload


class FakeDaemon:
    """A WebSocket JSON-RPC peer. `answer(message)` returns the reply to send, or None for none."""

    def __init__(self, answer, *, status: bytes = b"101", accept: bytes | None = None) -> None:
        self.answer = answer
        self.status = status
        self.accept = accept
        self.received: list[dict] = []
        self.opcodes: list[int] = []
        self.unmasked = False
        self.connections = 0
        self.lines: list[asyncio.StreamWriter] = []
        """The connections that stand, the newest last."""
        self.closed = asyncio.Event()
        self.folder = Path(tempfile.mkdtemp(prefix="ra-ws-", dir="/tmp"))
        self.path = self.folder / "s.sock"

    async def __aenter__(self):
        self.server = await asyncio.start_unix_server(self._serve, path=str(self.path))
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()
        shutil.rmtree(self.folder, ignore_errors=True)

    async def _serve(self, reader, writer):
        self.connections += 1
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            key = next(
                line.split(b":", 1)[1].strip()
                for line in request.split(b"\r\n")
                if line.lower().startswith(b"sec-websocket-key:")
            )
            accept = self.accept or base64.b64encode(hashlib.sha1(key + _GUID.encode()).digest())
            writer.write(
                b"HTTP/1.1 " + self.status + b" Switching Protocols\r\nUpgrade: websocket\r\n"
                b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n"
            )
            await writer.drain()
            self.lines.append(writer)
            while True:
                opcode, data, masked = await _read_frame(reader)
                self.unmasked |= not masked
                self.opcodes.append(opcode)
                if opcode == 8:
                    break
                if opcode != 1:
                    continue
                message = json.loads(data)
                self.received.append(message)
                for reply in self.answer(message) or ():
                    if reply == "close":
                        writer.close()
                        return
                    if isinstance(reply, bytes):
                        writer.write(reply)  # a raw frame, written as the test built it
                    else:
                        writer.write(_frame(json.dumps(reply).encode()))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.closed.set()
            if writer in self.lines:
                self.lines.remove(writer)
            with contextlib.suppress(Exception):
                writer.close()


def _cooperative(message):
    """Answer like the real daemon, with a notification first and a reply past 125 bytes."""
    if "id" not in message:
        return ()
    note = {"method": "thread/status/changed", "params": {"threadId": "someone-else"}}
    result = (
        {"userAgent": "codex/0.167.2 " + "x" * 200} if message["method"] == "initialize" else {}
    )
    return (note, {"id": message["id"], "result": result})


def _client(
    socket_path: Path, *, timeout: float = 5.0
) -> tuple[CodexThreadPermissions, FakeRunner]:
    runner = FakeRunner(_version(socket_path))
    return CodexThreadPermissions(runner=runner, timeout=timeout), runner


NOT_OFFERED = {
    "code": -32600,
    "message": "Invalid request: unknown variant `turn/start`, expected one of `initialize`",
}
"""What a daemon says of a method it does not have."""
TURN = "01a2c694-33af-7c72-9a86-1b902b489001"
"""The turn a working thread runs."""


def refused(text: str) -> dict[str, object]:
    return {"code": -32600, "message": text}


class ThreadsDaemon(FakeDaemon):
    """A daemon with threads on it, answering what a message to one of them asks: which are
    loaded, what each is, `turn/start`, and `turn/steer` with the turns it asks about first. As
    measured on 0.180.0 (`docs/acceptance-codex-message-route.md`, `docs/acceptance-steer.md`)."""

    def __init__(self) -> None:
        super().__init__(self._answered)
        self.threads: dict[str, dict] = {}
        self.how: object = "taken"
        """What `turn/start` and `turn/steer` get: `taken`, `other` (a reply that names no turn),
        `lost` (the connection ends), or a JSON-RPC error. An error for the method itself,
        `NOT_OFFERED`, comes before any look at what was asked of it."""
        self.turn: dict[str, object] = {
            "id": TURN,
            "status": "inProgress",
            "items": [{"type": "userMessage", "id": "item-1", "content": []}],
        }
        """The newest turn of every thread. A `!` command's has no item."""
        self.before_a_steer = lambda: None

    def thread(self, identity: str = THREAD, **fields) -> None:
        self.threads[identity] = {
            "id": identity,
            "name": "Fix the tabs",
            "cwd": "/dev/project",
            "ephemeral": False,
            "parentThreadId": None,
            "status": {"type": "idle"},
        } | fields

    @property
    def started(self) -> list[dict]:
        return [m["params"] for m in self.received if m.get("method") == "turn/start"]

    @property
    def steered(self) -> list[dict]:
        return [m["params"] for m in self.received if m.get("method") == "turn/steer"]

    @property
    def compacted(self) -> list[dict]:
        return [m["params"] for m in self.received if m.get("method") == "thread/compact/start"]

    def _steer(self, message):
        params = message["params"]
        self.before_a_steer()
        if self.how == "lost":
            return ("close",)
        found = self.turn["id"]
        error = None if isinstance(self.how, str) else self.how
        if error is None and self.threads[params["threadId"]]["status"]["type"] != "active":
            error = refused("no active turn to steer")
        elif error is None and (expected := params["expectedTurnId"]) != found:
            error = refused(f"expected active turn id `{expected}` but found `{found}`")
        if error is not None:
            return ({"id": message["id"], "error": error},)
        result = {"turnId": self.turn["id"]} if self.how == "taken" else {}
        return ({"id": message["id"], "result": result},)

    def _answered(self, message):
        method, params = message.get("method"), message.get("params", {})
        if method == "turn/start" and self.how == NOT_OFFERED:
            return ({"id": message["id"], "error": NOT_OFFERED},)
        if method == "turn/start" and "threadId" not in params:
            text = "Invalid request: missing field `threadId`"
            return ({"id": message["id"], "error": {"code": -32600, "message": text}},)
        if method == "turn/steer":
            return self._steer(message)
        if method == "thread/compact/start":
            if self.how == "lost":
                return ("close",)
            if isinstance(self.how, dict):
                return ({"id": message["id"], "error": self.how},)
            return ({"id": message["id"], "result": {} if self.how == "taken" else None},)
        if method == "thread/turns/list":
            result = {"data": [self.turn], "nextCursor": None}
        elif method == "thread/loaded/list":
            result = {"data": list(self.threads), "nextCursor": None}
        elif method in ("thread/read", "turn/start") and params["threadId"] not in self.threads:
            text = f"thread not found: {params['threadId']}"
            return ({"id": message["id"], "error": {"code": -32600, "message": text}},)
        elif method == "thread/read":
            result = {"thread": self.threads[params["threadId"]]}
        elif method == "turn/start":
            if self.how == "lost":
                return ("close",)
            if isinstance(self.how, dict):
                return ({"id": message["id"], "error": self.how},)
            taken = {"turn": {"id": "01a2c473-9ca4-72f1-9c21-71c4da8d2aa2", "items": []}}
            result = taken if self.how == "taken" else {}
        else:
            return _cooperative(message)
        return ({"id": message["id"], "result": result},)


def said(text: str, phase: str | None = "final_answer") -> dict[str, object]:
    return {"type": "agentMessage", "id": "item-9", "text": text, "phase": phase}


def turn(*items: dict, status: str = "completed", full: list[dict] | None = None) -> dict:
    """A turn as `summary` shows it, and as `full` does where that differs."""
    asked = {"type": "userMessage", "id": "item-1", "content": []}
    return {
        "id": f"turn-{id(items)}",
        "status": status,
        "summary": [asked, *items],
        "full": [asked, *(items if full is None else full)],
    }


class AnsweringDaemon(ThreadsDaemon):
    """One that pages through each thread's `turns`, the newest first, as measured on 0.180.0
    (`docs/acceptance-last-answer.md`)."""

    def __init__(self) -> None:
        super().__init__()
        self.turns: dict[str, list[dict]] = {}
        self.refusal: dict | None = None

    @property
    def listed(self) -> list[dict]:
        return [m["params"] for m in self.received if m.get("method") == "thread/turns/list"]

    def _answered(self, message):
        if message.get("method") != "thread/turns/list":
            return super()._answered(message)
        if self.refusal is not None:
            return ({"id": message["id"], "error": self.refusal},)
        params = message["params"]
        turns = self.turns.get(params["threadId"], [])
        at, limit = int(params.get("cursor") or 0), params["limit"]
        page = [
            {"id": each["id"], "status": each["status"], "items": each[params["itemsView"]]}
            for each in turns[at : at + limit]
        ]
        after = str(at + limit) if at + limit < len(turns) else None
        return ({"id": message["id"], "result": {"data": page, "nextCursor": after}},)


class ListenedDaemon(FakeDaemon):
    """A daemon with one loaded thread, which a client resumes and then hears from through `say`.
    As measured on 0.180.0 (`docs/acceptance-codex-thread-watch.md`)."""

    def __init__(self, thread: str = THREAD) -> None:
        super().__init__(self._answered)
        self.thread = thread
        self.state: dict[str, object] = {"type": "idle"}
        self.turns: list[dict] = []
        self.asks: list[dict] = []
        """The requests that stand: sent to each client that resumes the thread."""

    @property
    def resumed(self) -> list[str]:
        return [
            m["params"]["threadId"] for m in self.received if m.get("method") == "thread/resume"
        ]

    async def say(self, *messages: dict) -> None:
        (line,) = self.lines
        for message in messages:
            line.write(_frame(json.dumps(message).encode()))
        await line.drain()

    async def hang_up(self) -> None:
        for line in tuple(self.lines):
            line.close()

    def _answered(self, message):
        method = message.get("method")
        if method == "thread/read":
            return ({"id": message["id"], "result": {"thread": {"status": self.state}}},)
        if method == "thread/resume":
            answer = {"id": message["id"], "result": {"thread": {"status": self.state}}}
            return (answer, *self.asks)
        if method == "thread/turns/list":
            data = self.turns[: message["params"]["limit"]]
            return ({"id": message["id"], "result": {"data": data, "nextCursor": None}},)
        return _cooperative(message)
