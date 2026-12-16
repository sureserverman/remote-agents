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
import contextlib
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

    async def active(self, conversation: str) -> tuple[int, str | None, bool]:
        """This conversation's entry in the active-work map: (status, kind, well formed).

        Measured 2026-12-15: `{"data": {ROOT: {"type": "running"}}}` while a turn runs, an
        answer is pending, or the pane is gone but the work is not; `{"data": {}}` when nothing
        runs. **An empty map is not "idle" and it is not "safe to type"** -- an unsent draft
        reads the same way -- so a caller uses `running` to prove work survives and never uses
        absence to prove a pane is free.
        """
        status, document = await self._request("GET", "/api/session/active")
        if status != 200 or not isinstance(document, Mapping):
            return status, None, False
        data = document.get("data")
        if not isinstance(data, Mapping):
            # A 200 this project cannot read is not an idle session: the caller's next move is
            # a decision about typing or sweeping, and an empty answer must not authorise one.
            return status, None, False
        if conversation not in data:
            # Measured: `{"data": {}}` is a well-formed "nothing running for this root".
            return status, None, True
        entry = data[conversation]
        if not isinstance(entry, Mapping):
            return status, None, False
        kind = entry.get("type")
        if kind != "running":
            # OpenAPI's SessionActive has one measured type; null/empty/unknown is unknown.
            return status, None, False
        return status, "running", True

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

    async def enqueue(self, conversation: str, text: str, *, token: str, delivery: str) -> bool:
        """Hold a message in this session's inbox (measured: 200 with the created item).

        **The `id` must start with `msg_`** — 2.5.1 answers 400 "Expected a string starting
        with msg_" otherwise, which is how a bare uuid lost a queued message during review.
        The shape is composed here, in the one place that speaks the wire, from the caller's
        token; the token keeps the idempotency the route offers, so the same token sent twice
        returns the original item instead of adding a second one.
        """
        status, document = await self._request(
            "POST",
            f"/api/session/{conversation}/prompt",
            {"id": _message_id(token), "text": text, "delivery": delivery},
        )
        return status == 200 and isinstance(document, Mapping) and "data" in document

    async def inbox(self, conversation: str) -> list[dict[str, Any]] | None:
        """The session's inbox, or None when the server could not answer.

        `None` rather than `[]` on a failure: an empty list is the claim "nothing is waiting",
        and a caller confirming a removal by re-reading must not read an error as an absence.
        """
        status, document = await self._request("GET", f"/api/session/{conversation}/inbox")
        if status != 200 or not isinstance(document, Mapping):
            return None
        data = document.get("data")
        if not isinstance(data, list):
            return None
        return [row for row in data if isinstance(row, Mapping)]

    async def cancel(self, conversation: str, inbox_id: str) -> bool:
        status, _ = await self._request("DELETE", f"/api/session/{conversation}/inbox/{inbox_id}")
        return status in (200, 204)

    async def command(self, conversation: str, name: str, text: str) -> bool:
        status, _ = await self._request(
            "POST", f"/api/session/{conversation}/command", {"name": name, "text": text}
        )
        return status in (200, 204)


def _message_id(token: str) -> str:
    """The provider's message identifier for a caller's token: `msg_` plus the token.

    Measured on 2.5.1: the schema is `^msg_`, and the route's own idempotency is keyed on the
    whole id, so a stable token still means one item per token.
    """
    return token if token.startswith("msg_") else f"msg_{token}"


def _rows(status: int, document: object) -> list[dict[str, Any]]:
    """The `data` array of a list route, or nothing -- never a raise into a surface."""
    if status != 200 or not isinstance(document, Mapping):
        return []
    rows = document.get("data")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects on a request carrying the service password."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, D102
        return None


def request_json_sync(
    address: AgentServerAddress,
    path: str,
    timeout: float,
    *,
    max_bytes: int = 64 * 1024,
) -> tuple[int, object]:
    """One bounded, unredirected GET against the local service, answer as (status, document)."""
    credential = base64.b64encode(f"opencode:{address.password}".encode()).decode()
    request = urllib.request.Request(
        f"{address.base_url}{path}",
        method="GET",
        headers={"Authorization": f"Basic {credential}", "Accept": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as answer:
            status = answer.status
            raw = answer.read(max_bytes + 1)
    except urllib.error.HTTPError as error:
        try:
            return error.code, _parsed(error.read(max_bytes))
        finally:
            with contextlib.suppress(Exception):
                error.close()
    except (urllib.error.URLError, OSError, ValueError):
        return 0, None
    if status != 200 or len(raw) > max_bytes:
        return status, None
    return status, _parsed(raw)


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
