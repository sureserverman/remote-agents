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
import http.client
import json
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

from remote_agents.ports.agent_server import AgentServerAddress

#: One request's method, path and optional JSON body, answered with a status and a document.
Call = Callable[[str, str, Mapping[str, object] | None], Awaitable[tuple[int, object]]]

#: A wedged server must cost a bounded call, not a hung surface.
REQUEST_TIMEOUT_SECONDS = 5.0

#: How long ending a conversation and its family may take before it is unconfirmed.
END_TURN_SECONDS = 5.0

#: How long nothing may run before a turn counts as ended.
QUIET_SECONDS = 0.3

#: When to interrupt again what still runs: a subagent's end wakes its parent, which may start
#: a turn of its own.
INTERRUPT_AGAIN_SECONDS = 1.0

#: What ten messages may weigh. Ten were 77 KB, and one answer of 1.2 million characters 1.2 MB.
_MAX_PAGE_BYTES = 16 * 1024 * 1024

#: How many sessions one search by title may answer.
SEARCH_LIMIT = 100


@dataclass
class OpenCodeApi:
    """The measured subset of one session's server API."""

    address: AgentServerAddress
    timeout: float = REQUEST_TIMEOUT_SECONDS
    call: Call | None = None

    async def _request(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None = None,
        *,
        max_bytes: int = 1024 * 1024,
    ) -> tuple[int, object]:
        if self.call is not None:
            return await self.call(method, path, body)
        return await asyncio.to_thread(
            request_sync, self.address, method, path, body, self.timeout, max_bytes=max_bytes
        )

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

    async def running(self) -> tuple[str, ...] | None:
        """Every conversation with work running on this server, or None when it is unreadable."""
        status, document = await self._request("GET", "/api/session/active")
        data = document.get("data") if isinstance(document, Mapping) else None
        if status != 200 or not isinstance(data, Mapping):
            return None
        return tuple(str(conversation) for conversation in data)

    async def lineage(self, conversation: str) -> tuple[str, ...] | None:
        """This conversation and every one above it, or None when that cannot be read.

        Measured 2026-12-17: a subagent has a conversation of its own, which names its
        parent's as `parentID`.
        """
        found: list[str] = []
        current: object = conversation
        while isinstance(current, str):
            if current in found:
                return None
            found.append(current)
            status, document = await self._request("GET", f"/api/session/{current}")
            data = document.get("data") if isinstance(document, Mapping) else None
            if status != 200 or not isinstance(data, Mapping):
                return None
            current = data.get("parentID")
        return tuple(found) if current is None else None

    async def at_work(self, conversation: str) -> tuple[str, ...] | None:
        """What runs of this conversation: its subagents, then itself. None when unreadable.

        Measured 2026-12-17: a subagent runs on while its parent is idle and out of the active
        map, so the parent's own entry says nothing about it.
        """
        running = await self.running()
        if running is None:
            return None
        found = []
        for other in running:
            if other == conversation:
                continue
            line = await self.lineage(other)
            if line is None:
                return None
            if conversation in line:
                found.append(other)
        return (*found, conversation) if conversation in running else tuple(found)

    async def waiting(self, conversation: str) -> bool | None:
        """Whether a permission request or a form waits here, or None when it is unreadable."""
        for kind in ("permission", "form"):
            status, document = await self._request("GET", f"/api/session/{conversation}/{kind}")
            data = document.get("data") if isinstance(document, Mapping) else None
            if status != 200 or not isinstance(data, list):
                return None
            if data:
                return True
        return False

    async def session_status(self, conversation: str) -> int:
        """The status of `GET /api/session/{id}`: 200 when this server holds that session."""
        status, _ = await self._request("GET", f"/api/session/{conversation}")
        return status

    async def session(self, conversation: str) -> tuple[int, Mapping[str, Any]]:
        """What the server holds of a session, as (status, row); an empty row when unreadable."""
        status, document = await self._request("GET", f"/api/session/{conversation}")
        data = document.get("data") if isinstance(document, Mapping) else None
        return status, data if isinstance(data, Mapping) else {}

    async def named(self, kind: str, folder: str) -> list[Mapping[str, Any]]:
        """The `model` or `provider` rows of a folder, whose names the pane draws. Without the
        folder the answer lacks what the project's own configuration adds (2.6.7)."""
        path = f"/api/{kind}?{quote('location[directory]')}={quote(folder, safe='')}"
        status, document = await self._request("GET", path, max_bytes=_MAX_MODEL_BYTES)
        data = document.get("data") if isinstance(document, Mapping) else None
        if status != 200 or not isinstance(data, list):
            return []
        return [row for row in data if isinstance(row, Mapping)]

    async def titled(self, text: str) -> list[tuple[str, str | None]] | None:
        """The sessions whose title holds `text`, as (id, title), at most `SEARCH_LIMIT` of them.
        None when the answer could not be read whole."""
        path = f"/api/session?limit={SEARCH_LIMIT}&search={quote(text, safe='')}"
        status, document = await self._request("GET", path)
        data = document.get("data") if isinstance(document, Mapping) else None
        if status != 200 or not isinstance(data, list):
            return None
        if not all(isinstance(row, Mapping) and isinstance(row.get("id"), str) for row in data):
            return None
        return [(row["id"], row.get("title")) for row in data]

    async def messages(
        self, conversation: str, cursor: str | None = None
    ) -> tuple[int, list[Mapping[str, Any]] | None, str | None]:
        """Ten messages of a session, the newest first, as (status, messages, the next cursor).
        The messages are None when they could not be read. A cursor carries the order with it."""
        at = "order=desc" if cursor is None else f"cursor={quote(cursor, safe='')}"
        status, document = await self._request(
            "GET", f"/api/session/{conversation}/message?limit=10&{at}", max_bytes=_MAX_PAGE_BYTES
        )
        data = document.get("data") if isinstance(document, Mapping) else None
        if status != 200 or not isinstance(data, list):
            return status, None, None
        after = document.get("cursor")
        following = after.get("next") if isinstance(after, Mapping) else None
        return (
            status,
            [each for each in data if isinstance(each, Mapping)],
            following if isinstance(following, str) and following else None,
        )

    async def permission_rules(self, conversation: str) -> tuple[int, list[object] | None]:
        """This session's own permission rules, as (status, rules); None when it has none.

        A 200 whose rules cannot be read is answered as status 0: "none" would be a claim.
        """
        status, document = await self._request("GET", f"/api/session/{conversation}")
        if status != 200:
            return status, None
        data = document.get("data") if isinstance(document, Mapping) else None
        rules = data.get("permissions") if isinstance(data, Mapping) else None
        if not isinstance(data, Mapping) or not isinstance(rules, list | None):
            return 0, None
        return status, rules

    async def create_session(
        self, conversation: str, folder: Path, rules: list[dict[str, str]] | None
    ) -> int:
        """Create a session with its rules, or with none of its own (None), as OpenCode does.

        An existing one is answered unchanged (measured).
        """
        body: dict[str, object] = {"id": conversation, "location": {"directory": str(folder)}}
        if rules is not None:
            body["permissions"] = rules
        status, _ = await self._request("POST", "/api/session", body)
        return status

    async def set_permission_rules(self, conversation: str, rules: list[dict[str, str]]) -> int:
        """Replace a session's rules. An empty list clears them; `null` changes nothing."""
        status, _ = await self._request(
            "PATCH", f"/api/session/{conversation}", {"permissions": rules}
        )
        return status

    async def set_model(
        self,
        conversation: str,
        model_id: str,
        provider_id: str,
        variant: str | None = None,
    ) -> int:
        """Set this session's model and optional variant (`POST /api/session/<id>/model`).

        Measured on 2.6.7: the route takes the nested `model` envelope and answers 204; the
        flat triple is refused with 400. The next model call carries both model and variant.
        """
        model: dict[str, object] = {"id": model_id, "providerID": provider_id}
        if variant is not None:
            model["variant"] = variant
        status, _ = await self._request(
            "POST", f"/api/session/{conversation}/model", {"model": model}
        )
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

    async def interrupt_family(
        self,
        conversation: str,
        *,
        deadline_seconds: float | None = None,
        quiet_seconds: float | None = None,
        interrupt_again_seconds: float | None = None,
        require_confirmed_interrupts: bool = True,
    ) -> int | None:
        """Interrupt this conversation and every running descendant until nothing runs.

        Returns how many conversations were ended, or None when that could not be confirmed
        (the active map could not be read, or something was still running at the deadline).
        A descendant's interruption wakes its parent, which may start another turn; the loop
        interrupts whatever still runs until two quiet readings in a row.
        """
        deadline = time.monotonic() + (
            END_TURN_SECONDS if deadline_seconds is None else deadline_seconds
        )
        quiet_after = QUIET_SECONDS if quiet_seconds is None else quiet_seconds
        again_after = (
            INTERRUPT_AGAIN_SECONDS if interrupt_again_seconds is None else interrupt_again_seconds
        )
        asked: dict[str, float] = {}
        confirmed: set[str] = set()
        unconfirmed: set[str] = set()
        quiet = False
        while True:
            found = await self.at_work(conversation)
            if found == () and quiet:
                if require_confirmed_interrupts and unconfirmed:
                    return None
                return len(confirmed)
            quiet = found == ()
            for each in found or ():
                if time.monotonic() - asked.get(each, float("-inf")) >= again_after:
                    if await self.interrupt(each):
                        confirmed.add(each)
                        unconfirmed.discard(each)
                    else:
                        unconfirmed.add(each)
                    asked[each] = time.monotonic()
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(quiet_after if quiet else 0.05)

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

    async def prompt(
        self,
        conversation: str,
        text: str,
        *,
        token: str,
        delivery: Literal["queue", "steer"] = "queue",
    ) -> bool:
        """Post one message, and say whether the answer proves this server took it (measured on
        2.6.7: 200 with the item under this id, in this session).

        A used id is answered with the message it was first given to, and the new text never runs.
        A message that meets a running turn waits for its end, or is read in it with `steer`.
        """
        identity = _message_id(token)
        status, document = await self._request(
            "POST",
            f"/api/session/{conversation}/prompt",
            {"id": identity, "text": text, "delivery": delivery},
        )
        item = document.get("data") if isinstance(document, Mapping) else None
        if status != 200 or not isinstance(item, Mapping):
            return False
        payload = item.get("payload")
        held = payload.get("text", text) if isinstance(payload, Mapping) else text
        return (item.get("id"), item.get("sessionID"), held) == (identity, conversation, text)

    async def compact(self, conversation: str) -> bool | None:
        """Ask for a summary in place of the conversation so far (measured on 2.6.7: 200 with a
        `compaction` item, before anything is summarised). False when the server refused, None
        when no answer proves either."""
        status, document = await self._request("POST", f"/api/session/{conversation}/compact", {})
        item = document.get("data") if isinstance(document, Mapping) else None
        if status == 200 and isinstance(item, Mapping):
            taken = (item.get("type"), item.get("sessionID")) == ("compaction", conversation)
            return True if taken else None
        return False if 400 <= status < 500 and status != 408 else None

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
        return data if all(isinstance(row, dict) for row in data) else None

    async def cancel(self, conversation: str, inbox_id: str) -> bool | None:
        status, _ = await self._request("DELETE", f"/api/session/{conversation}/inbox/{inbox_id}")
        if status in (200, 204):
            return True
        return False if 400 <= status < 500 and status != 408 else None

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
    if any(not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in rows):
        return []
    if len({row["id"] for row in rows}) != len(rows):
        return []
    return rows


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects on a request carrying the service password."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, D102
        return None


#: What `GET /api/model` may answer with. 41 models were 30 KB on 2.6.4.
_MAX_MODEL_BYTES = 4 * 1024 * 1024


def model_windows_sync(
    address: AgentServerAddress,
    timeout: float,
    get: Callable[[AgentServerAddress, str, float], tuple[int, object]] | None = None,
) -> dict[tuple[str, str], int] | None:
    """Each listed model's context window, by (provider, model). None when it cannot be read.

    Measured on 2.6.4 (2026-12-21): `{"data": [{"id", "providerID", "limit": {"context"}, ...}]}`,
    and an empty list for a moment after the server starts. A row also carries its provider's
    settings, an `apiKey` among them, so only the ids and the window leave this function.
    """
    if get is None:
        status, document = request_json_sync(
            address, "/api/model", timeout, max_bytes=_MAX_MODEL_BYTES
        )
    else:
        status, document = get(address, "/api/model", timeout)
    rows = document.get("data") if isinstance(document, Mapping) else None
    if status != 200 or not isinstance(rows, list):
        return None
    windows = {}
    for row in rows:
        limit = row.get("limit") if isinstance(row, Mapping) else None
        window = limit.get("context") if isinstance(limit, Mapping) else None
        if type(window) is not int or window < 1:
            continue
        provider, model = row.get("providerID"), row.get("id")
        if isinstance(provider, str) and isinstance(model, str):
            windows[provider, model] = window
    return windows


def request_json_sync(
    address: AgentServerAddress,
    path: str,
    timeout: float,
    *,
    max_bytes: int = 64 * 1024,
) -> tuple[int, object]:
    """One bounded, unredirected GET against the local service, answer as (status, document)."""
    return request_sync(address, "GET", path, None, timeout, max_bytes=max_bytes)


def request_sync(
    address: AgentServerAddress,
    method: str,
    path: str,
    body: Mapping[str, object] | None,
    timeout: float,
    *,
    max_bytes: int = 1024 * 1024,
) -> tuple[int, object]:
    """One authenticated request, answered as (status, parsed body or text)."""
    try:
        url = urlsplit(address.base_url)
        if (
            url.scheme not in ("http", "https")
            or url.hostname not in ("127.0.0.1", "::1", "localhost")
            or url.username is not None
            or url.password is not None
            or not url.port
            or url.query
            or url.fragment
            or url.path not in ("", "/")
            or not path.startswith("/")
        ):
            return 0, None
    except ValueError:
        return 0, None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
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
        with opener.open(request, timeout=timeout) as answer:
            status = answer.status
            raw = answer.read(max_bytes + 1)
            if len(raw) > max_bytes:
                return 0, None
    except urllib.error.HTTPError as error:
        with contextlib.closing(error):
            return error.code, None
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
        # An answer that is not HTTP, or stops short, is an `HTTPException` and no `OSError`.
        return 0, None
    return status, _parsed(raw)


def _parsed(raw: bytes) -> object:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")
