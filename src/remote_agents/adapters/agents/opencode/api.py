"""The server API of one OpenCode session, as far as this project reads and writes it.

Only the routes measured on 2.5.1 (`docs/acceptance-2026-12-14-opencode-events.md`) are named,
and each one is here because a surface needs it: the pending asks and their answers, a running
turn's interrupt, the queued messages, and a command.

Authentication is HTTP Basic with the user `opencode` and the password the server owner minted.
The transport is injectable so a test can answer without a server; the default runs the blocking
request in a thread, so a wedged server costs one bounded call rather than the event loop.
"""

from __future__ import annotations

import asyncio
import base64
import json
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from remote_agents.ports.agent_server import AgentServerAddress

#: One request's method, path and optional JSON body, answered with a status and a document.
Call = Callable[[str, str, Mapping[str, object] | None], Awaitable[tuple[int, object]]]

#: A wedged server must cost a bounded call, not a hung surface.
REQUEST_TIMEOUT_SECONDS = 5.0


@dataclass
class OpenCodeApi:
    """The measured subset of one session's server API."""

    address: AgentServerAddress
    timeout: float = REQUEST_TIMEOUT_SECONDS
    call: Call | None = None

    async def _request(
        self, method: str, path: str, body: Mapping[str, object] | None = None
    ) -> tuple[int, object]:
        if self.call is not None:
            return await self.call(method, path, body)
        return await asyncio.to_thread(request_sync, self.address, method, path, body, self.timeout)

    async def active(self, conversation: str) -> tuple[int, str | None]:
        """This conversation's entry in the active-work map: (status, kind or None).

        Measured 2026-12-15: `{"data": {ROOT: {"type": "running"}}}` while a turn runs, an
        answer is pending, or the pane is gone but the work is not; `{"data": {}}` when nothing
        runs. **An empty map is not "idle" and it is not "safe to type"** -- an unsent draft
        reads the same way -- so a caller uses `running` to prove work survives and never uses
        absence to prove a pane is free.
        """
        status, document = await self._request("GET", "/api/session/active")
        if status != 200 or not isinstance(document, Mapping):
            return status, None
        data = document.get("data")
        if not isinstance(data, Mapping):
            return status, None
        entry = data.get(conversation)
        if not isinstance(entry, Mapping):
            return status, None
        kind = entry.get("type")
        return status, kind if isinstance(kind, str) else None

    async def session_status(self, conversation: str) -> int:
        """The status of `GET /api/session/{id}`: 200 when this server holds that session."""
        status, _ = await self._request("GET", f"/api/session/{conversation}")
        return status

    async def pending_permissions(self, conversation: str) -> list[dict[str, Any]]:
        status, document = await self._request("GET", f"/api/session/{conversation}/permission")
        return _rows(status, document)

    async def reply_permission(self, conversation: str, request_id: str, decision: str) -> bool:
        status, _ = await self._request(
            "POST",
            f"/api/session/{conversation}/permission/{request_id}/reply",
            {"decision": decision},
        )
        return status in (200, 204)

    async def pending_forms(self, conversation: str) -> list[dict[str, Any]]:
        status, document = await self._request("GET", f"/api/session/{conversation}/form")
        return _rows(status, document)

    async def reply_form(self, conversation: str, form_id: str, answer: Mapping[str, str]) -> bool:
        status, _ = await self._request(
            "POST",
            f"/api/session/{conversation}/form/{form_id}/reply",
            {"answer": dict(answer)},
        )
        return status in (200, 204)

    async def cancel_form(self, conversation: str, form_id: str) -> bool:
        status, _ = await self._request("DELETE", f"/api/session/{conversation}/form/{form_id}")
        return status in (200, 204)

    async def interrupt(self, conversation: str) -> bool:
        status, document = await self._request("POST", f"/api/session/{conversation}/interrupt", {})
        return (
            status == 200 and isinstance(document, Mapping) and document.get("interrupted") is True
        )

    async def enqueue(self, conversation: str, text: str, *, item_id: str, delivery: str) -> bool:
        """Hold a message in this session's inbox (measured: 200 with the created item).

        `id` is the route's own idempotency key, so the same `item_id` sent twice returns the
        original item instead of adding a second one.
        """
        status, document = await self._request(
            "POST",
            f"/api/session/{conversation}/prompt",
            {"id": item_id, "text": text, "delivery": delivery},
        )
        return status == 200 and isinstance(document, Mapping) and "data" in document

    async def inbox(self, conversation: str) -> list[dict[str, Any]]:
        status, document = await self._request("GET", f"/api/session/{conversation}/inbox")
        return _rows(status, document)

    async def cancel(self, conversation: str, inbox_id: str) -> bool:
        status, _ = await self._request("DELETE", f"/api/session/{conversation}/inbox/{inbox_id}")
        return status in (200, 204)

    async def command(self, conversation: str, name: str, text: str) -> bool:
        status, _ = await self._request(
            "POST", f"/api/session/{conversation}/command", {"name": name, "text": text}
        )
        return status in (200, 204)


def _rows(status: int, document: object) -> list[dict[str, Any]]:
    """The `data` array of a list route, or nothing -- never a raise into a surface."""
    if status != 200 or not isinstance(document, Mapping):
        return []
    rows = document.get("data")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def request_sync(
    address: AgentServerAddress,
    method: str,
    path: str,
    body: Mapping[str, object] | None,
    timeout: float,
) -> tuple[int, object]:
    """One authenticated request, answered as (status, parsed body or text)."""
    credential = base64.b64encode(f"opencode:{address.password}".encode()).decode()
    data = None if body is None else json.dumps(dict(body)).encode()
    request = urllib.request.Request(
        f"{address.base_url}{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Basic {credential}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            status = answer.status
            raw = answer.read()
    except urllib.error.HTTPError as error:
        return error.code, _parsed(error.read())
    except (urllib.error.URLError, OSError, ValueError):
        return 0, None
    return status, _parsed(raw)


def _parsed(raw: bytes) -> object:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")
