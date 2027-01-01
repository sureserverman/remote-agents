"""An agent's export as the receiver gets it: OTLP JSON over one HTTP request."""

from __future__ import annotations

import asyncio
import json
import time

from remote_agents.ports.session_telemetry import TELEMETRY_HEADER

CONVERSATION = "00000000-0000-4000-8000-000000000001"


def value(given: object) -> dict[str, object]:
    if isinstance(given, bool):
        return {"boolValue": given}
    if isinstance(given, int):
        return {"intValue": given}
    return {"doubleValue": given} if isinstance(given, float) else {"stringValue": given}


def event(name: str, *, at: float | None = None, **attributes: object) -> dict[str, object]:
    """One log record. A double underscore in a name stands for a dot."""
    said = {"event.name": name, "session.id": CONVERSATION}
    said |= {key.replace("__", "."): given for key, given in attributes.items()}
    return {
        "timeUnixNano": str(int((time.time() if at is None else at) * 1e9)),
        "body": {"stringValue": f"claude_code.{name}"},
        "attributes": [{"key": key, "value": value(given)} for key, given in said.items()],
    }


def request(*records: dict[str, object]) -> bytes:
    return json.dumps({"resourceLogs": [{"scopeLogs": [{"logRecords": list(records)}]}]}).encode()


def head(
    token: str | None, length: int | None, *, line: str = "POST /v1/logs", more: str = ""
) -> bytes:
    lines = [f"{line} HTTP/1.1", "Host: 127.0.0.1", "Content-Type: application/json"]
    if length is not None:
        lines.append(f"Content-Length: {length}")
    if token is not None:
        lines.append(f"{TELEMETRY_HEADER}: {token}")
    return ("\r\n".join(lines) + f"\r\n{more}\r\n").encode("latin-1")


async def raw(port: int, sent: bytes) -> tuple[int, bytes]:
    """The answer's status and body."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(sent)
        async with asyncio.timeout(10):
            answer = await reader.read()
    finally:
        writer.close()
    said, _, body = answer.partition(b"\r\n\r\n")
    return int(said.split()[1]), body


async def post(
    port: int, token: str | None, body: bytes, *, line: str = "POST /v1/logs", more: str = ""
) -> tuple[int, bytes]:
    return await raw(port, head(token, len(body), line=line, more=more) + body)
