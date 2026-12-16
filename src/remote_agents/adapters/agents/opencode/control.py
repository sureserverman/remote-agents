"""OpenCode's asks, answered over the server this service owns for the session.

The pane is where OpenCode draws an ask; the server is where the answer is accepted. This
adapter reads the pending request at the moment the owner answers -- never earlier, never from
storage -- so a request that moved or vanished is found missing rather than answered blind.

Conversation identity needs nothing recorded: the root this service chooses for a managed
session is derived from its managed id (`opencode_session_id`), exactly as the launch recipe and
the plugin's own marker derive it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import opencode_session_id
from remote_agents.ports.agent_activity import bounded_detail_line
from remote_agents.ports.agent_control import (
    FormField,
    FormOption,
    PendingForm,
    PendingPermission,
    PermissionAnswer,
    QueuedItem,
)
from remote_agents.ports.agent_server import AgentServerAddress, AgentServers

#: The decision tokens the route accepts, measured on 2.5.1.
_DECISIONS = {
    PermissionAnswer.ONCE: "once",
    PermissionAnswer.ALWAYS: "always",
    PermissionAnswer.REJECT: "reject",
}


@dataclass
class OpenCodeControl:
    """One host's OpenCode asks, through the servers it already owns."""

    #: Measured 2.5.1 OpenAPI: DELETE inbox is a no-op for an unavailable item and answers 204
    #: whether it removed the item or the agent had already delivered it.
    affirmative_cancellation = False

    servers: AgentServers
    activity_directory: Path | None = None
    """Where the plugin writes conversation marks, or None when nothing keeps them.

    The mark is the launch's own answer to "which conversation is this session": a resumed
    session's is the source id, not the managed UUID the pane is filed under. Reading it here
    is what stops a resumed session's ask being looked for under a root that never existed.
    """
    #: How an API is built for an address; a test replaces this with one over a fake transport.
    api_factory: Callable[[AgentServerAddress], OpenCodeApi] = OpenCodeApi
    _apis: dict[str, OpenCodeApi] = field(default_factory=dict)

    async def _conversation(self, session_id: SessionId) -> str:
        """The conversation this session's launch used, from the record left by that launch.

        Three sources, in order, and the order is the whole of Task 2.2:

        * **The mark** the plugin writes at a turn -- the authoritative answer once a turn has
          run.
        * **The server record**, which is written at launch and adopted by a resume. A resumed
          session has no mark yet, and deriving its own root would address a conversation that
          never ran anything: measured 2026-12-16, the successor saw no ask while the
          predecessor's engine still held one.
        * **The derived root**, for a fresh session on a host with neither record.
        """
        if self.activity_directory is not None:
            try:
                marked = FileConversationMarks(self.activity_directory).latest(str(session_id))
            except Exception:
                marked = None
            if marked:
                return marked
        try:
            recorded = await self.servers.conversation(session_id)
        except Exception:
            recorded = None
        return recorded or opencode_session_id(str(session_id))

    async def _api(self, session_id: SessionId) -> OpenCodeApi | None:
        address = await self.servers.address(session_id)
        if address is None:
            return None
        cached = self._apis.get(address.base_url)
        if cached is not None and cached.address.password == address.password:
            return cached
        api = self.api_factory(address)
        self._apis[address.base_url] = api
        return api

    async def working(self, session_id: SessionId) -> bool | None:
        """Whether this session's conversation has work running: True, False, or unknown.

        Unknown is a real answer: a timeout, a malformed map or a server this service cannot
        reach must never be read as "nothing is running", because the caller of that question
        is about to decide whether to type.
        """
        api = await self._api(session_id)
        if api is None:
            return None
        status, kind, parsed = await api.active(await self._conversation(session_id))
        if status != 200 or not parsed:
            # A malformed answer is `None`, never `False`: `False` is "no work is running", and
            # it is what lets a sweep stop a server or a replacement remove an item.
            return None
        return kind == "running"

    async def turn_started_at(self, session_id: SessionId) -> datetime | None:
        """The start time the plugin recorded for this session's running turn, or None."""
        if self.activity_directory is None:
            return None
        try:
            return FileTurnMarkers(self.activity_directory).started_at(str(session_id))
        except Exception:
            return None

    async def interrupt(self, session_id: SessionId) -> bool:
        """Interrupt the turn that is running, on the conversation this session launched.

        One API call, one acknowledgement. The measured reply is `{"interrupted":true}` on
        200; anything else is a refusal this method does not dress up as success. The pane and
        the session are untouched: the provider leaves the composer as it was.
        """
        api = await self._api(session_id)
        if api is None:
            return False
        return await api.interrupt(await self._conversation(session_id))

    async def queued(self, session_id: SessionId) -> tuple[QueuedItem, ...] | None:
        """The provider's inbox, read as user prompts in the provider's own order.

        Only the `user` kind is surfaced: a synthetic, compaction or move entry is the agent's
        own machinery, and offering to cancel it would be offering to change work nobody
        queued. A row without an id or text, addressed to another session, or carrying a
        delivery word this project has not measured is dropped rather than bound: a cancel is
        checked against the delivery, so a guessed one would authorise the wrong item.
        """
        api = await self._api(session_id)
        if api is None:
            return None
        conversation = await self._conversation(session_id)
        rows = await api.inbox(conversation)
        if rows is None:
            return None
        items: list[QueuedItem] = []
        for row in rows:
            if row.get("type") != "user":
                continue
            item_id = row.get("id")
            payload = row.get("payload")
            text = payload.get("text") if isinstance(payload, Mapping) else None
            delivery = row.get("delivery")
            addressed = row.get("sessionID")
            if addressed is not None and addressed != conversation:
                continue
            if delivery not in ("queue", "steer"):
                continue
            if not isinstance(item_id, str) or not item_id:
                continue
            if not isinstance(text, str) or not text:
                continue
            items.append(QueuedItem(item_id=item_id, delivery=delivery, text=text))
        return tuple(items)

    async def cancel_queued(self, session_id: SessionId, item_id: str) -> bool:
        api = await self._api(session_id)
        if api is None:
            return False
        return await api.cancel(await self._conversation(session_id), item_id)

    async def enqueue(self, session_id: SessionId, text: str, *, token: str, delivery: str) -> bool:
        api = await self._api(session_id)
        if api is None:
            return False
        return await api.enqueue(
            await self._conversation(session_id), text, token=token, delivery=delivery
        )

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        api = await self._api(session_id)
        if api is None:
            return None
        conversation = await self._conversation(session_id)
        if await api.session_status(conversation) == 404:
            # The question "is anything pending" only means something on a server that holds
            # the conversation. A 404 is "not here", never "nothing to answer".
            return None
        rows = await api.pending_permissions(conversation)
        if not rows:
            return None
        row = rows[0]
        request_id = row.get("id")
        if not isinstance(request_id, str) or not request_id:
            return None
        action = row.get("action")
        resources = _texts(row.get("resources"))
        save = _texts(row.get("save"))
        return PendingPermission(
            request_id=request_id,
            action=action if isinstance(action, str) else None,
            resources=resources,
            save=save,
        )

    async def answer_permission(
        self, session_id: SessionId, request_id: str, answer: PermissionAnswer
    ) -> bool:
        api = await self._api(session_id)
        if api is None:
            return False
        decision = _DECISIONS.get(answer)
        if decision is None:
            return False
        return await api.reply_permission(
            await self._conversation(session_id), request_id, decision
        )

    async def pending_form(self, session_id: SessionId) -> PendingForm | None:
        api = await self._api(session_id)
        if api is None:
            return None
        conversation = await self._conversation(session_id)
        if await api.session_status(conversation) == 404:
            return None
        rows = await api.pending_forms(conversation)
        if not rows:
            return None
        row = rows[0]
        form_id = row.get("id")
        if not isinstance(form_id, str) or not form_id:
            return None
        raw_fields = row.get("fields")
        fields: list[FormField] = []
        for raw in raw_fields if isinstance(raw_fields, list) else ():
            field = _field(raw)
            if field is not None:
                fields.append(field)
        if not fields:
            return None
        title = bounded_detail_line(row.get("title")) or "Question"
        return PendingForm(form_id=form_id, title=title, fields=tuple(fields))

    async def answer_form(
        self, session_id: SessionId, form_id: str, answer: dict[str, str]
    ) -> bool:
        api = await self._api(session_id)
        if api is None:
            return False
        return await api.reply_form(await self._conversation(session_id), form_id, answer)

    async def cancel_form(self, session_id: SessionId, form_id: str) -> bool:
        api = await self._api(session_id)
        if api is None:
            return False
        return await api.cancel_form(await self._conversation(session_id), form_id)


def _field(raw: object) -> FormField | None:
    """One declared field, or None when it carries no key to answer it by."""
    if not isinstance(raw, Mapping):
        return None
    key = raw.get("key")
    if not isinstance(key, str) or not key:
        return None
    kind = raw.get("type")
    options: list[FormOption] = []
    raw_options = raw.get("options")
    for option in raw_options if isinstance(raw_options, list) else ():
        if not isinstance(option, Mapping):
            continue
        value = option.get("value")
        label = option.get("label")
        if isinstance(value, str) and value:
            options.append(
                FormOption(
                    value,
                    label if isinstance(label, str) and label else value,
                    bounded_detail_line(option.get("description")),
                )
            )
    return FormField(
        key=key,
        type=kind if isinstance(kind, str) and kind else "string",
        title=bounded_detail_line(raw.get("title")),
        description=bounded_detail_line(raw.get("description")),
        options=tuple(options),
        multiple=raw.get("multiple") is True,
        custom=raw.get("custom") is True,
    )


def _texts(value: object) -> tuple[str, ...]:
    """The strings of a provider array, unabridged and in order; anything else is dropped."""
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))
