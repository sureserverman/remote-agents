"""OpenCode's asks, answered over the server this service owns for the session.

The pane is where OpenCode draws an ask; the server is where the answer is accepted. This
adapter reads the pending request at the moment the owner answers -- never earlier, never from
storage -- so a request that moved or vanished is found missing rather than answered blind.

The launch record and the hook marker must agree before a request can proceed.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileConversationOwners,
    FileTurnMarkers,
    UntrustedMark,
)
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
from remote_agents.ports.model_default import ModelDefaultOutcome
from remote_agents.ports.session_identity import safe_session_id

#: The decision tokens the route accepts, measured on 2.5.1.
_DECISIONS = {
    PermissionAnswer.ONCE: "once",
    PermissionAnswer.ALWAYS: "always",
    PermissionAnswer.REJECT: "reject",
}


def _generation(api: OpenCodeApi, root: str) -> str:
    """Opaque identity of this conversation on this run of this authenticated engine.

    A restart keeps the address and the password and replaces every pending request, so without
    the run an answer drawn before it could settle a request the owner never saw.
    """
    address = api.address
    return sha256(
        json.dumps((address.base_url, address.password, address.instance, root)).encode()
    ).hexdigest()


def _digest(row: Mapping) -> str:
    return sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


@dataclass
class OpenCodeControl:
    """One host's OpenCode asks, through the servers it already owns."""

    #: Measured 2.5.1 OpenAPI: DELETE inbox is a no-op for an unavailable item and answers 204
    #: whether it removed the item or the agent had already delivered it.
    affirmative_cancellation = False
    interrupts_subagents = True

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

    async def _target(self, session_id: SessionId) -> tuple[OpenCodeApi, str] | None:
        """Use one address and root for the operation. Conflicting evidence holds."""
        address = await self.servers.address(session_id)
        if address is None:
            return None
        marked = None
        if self.activity_directory is not None:
            try:
                marked = FileConversationMarks(self.activity_directory).latest_strict(
                    str(session_id)
                )
            except (OSError, UntrustedMark):
                return None
        recorded = await self.servers.conversation(session_id)
        if marked and recorded and marked != recorded:
            return None
        conversation = recorded or marked or opencode_session_id(str(session_id))
        if safe_session_id(conversation) is None:
            return None
        api = self._apis.get(address.base_url)
        if api is None or api.address != address:
            api = self.api_factory(address)
            self._apis[address.base_url] = api
        return api, conversation

    async def target(self, session_id: SessionId) -> tuple[OpenCodeApi, str] | None:
        """The server and conversation the session was launched on, for this vertical's message
        route. None when there is none, or the evidence disagrees."""
        return await self._target(session_id)

    async def working(self, session_id: SessionId) -> bool | None:
        """Whether this session's conversation has work running: True, False, or unknown.

        Unknown is a real answer: a timeout, a malformed map or a server this service cannot
        reach must never be read as "nothing is running", because the caller of that question
        is about to decide whether to type.
        """
        target = await self._target(session_id)
        if target is None:
            return None
        api, conversation = target
        status, kind, parsed = await api.active(conversation)
        if status != 200 or not parsed:
            # A malformed answer is `None`, never `False`: `False` is "no work is running", and
            # it is what lets a sweep stop a server or a replacement remove an item.
            return None
        return kind == "running"

    async def family_at_work(self, session_id: SessionId) -> tuple[str, ...] | None:
        """The conversation ids currently working in this session's family, or None."""
        target = await self._target(session_id)
        if target is None:
            return None
        api, conversation = target
        found = await api.at_work(conversation)
        if found is None:
            return None
        return tuple(sorted(found))

    async def at_work(self, session_id: SessionId) -> bool | None:
        """Whether this session's conversation or a subagent of it has work running."""
        found = await self.family_at_work(session_id)
        return None if found is None else bool(found)

    async def asking(self, session_id: SessionId) -> bool | None:
        """Whether a request waits that this session's pane may be showing.

        A subagent has a conversation of its own, and its parent's pane draws its requests. A
        pane can also leave the conversation it was opened on, so a request waiting in a running
        conversation that belongs to no session may be what this one draws: that is unknown.
        """
        target = await self._target(session_id)
        if target is None:
            return None
        api, conversation = target
        waiting = await api.waiting(conversation)
        if waiting is not False:
            return waiting
        running = await api.running()
        if running is None or self.activity_directory is None:
            return None
        owners = FileConversationOwners(self.activity_directory)
        for other in running:
            if other == conversation:
                continue
            line = await api.lineage(other) or (other,)
            if any(owners.owner(each) not in (None, str(session_id)) for each in line):
                continue
            waiting = await api.waiting(other)
            if waiting is not False:
                return waiting if conversation in line else None
        return False

    async def turn_started_at(self, session_id: SessionId) -> datetime | None:
        """The start time the plugin recorded for this session's running turn, or None."""
        if self.activity_directory is None:
            return None
        try:
            return FileTurnMarkers(self.activity_directory).started_at(str(session_id))
        except Exception:
            return None

    async def set_model_default(
        self, session_id: SessionId, model: str, effort: str | None = None
    ) -> ModelDefaultOutcome:
        """Give this session its stored default model and variant once, or say why not.

        `model` is the owner's `provider/model` spelling. The route is measured on 2.6.7:
        a nested model envelope with the optional effort as `variant`. A missing server and
        a 5xx/429 refusal are retryable; a malformed name or another 4xx is a permanent
        refusal. A conversation the server does not have is neither: OpenCode creates it at
        its first prompt.
        """
        provider_id, separator, model_id = model.partition("/")
        if not separator or not provider_id or not model_id:
            return ModelDefaultOutcome.refused(
                "its default model name needs provider/model for OpenCode"
            )
        target = await self._target(session_id)
        if target is None:
            return ModelDefaultOutcome.refused(
                "its session server is not available", retryable=True
            )
        api, conversation = target
        status = await api.session_status(conversation)
        if status == 404:
            return ModelDefaultOutcome.no_conversation_yet()
        if status != 200:
            return ModelDefaultOutcome.refused(
                f"its session could not be read (status {status})",
                retryable=status == 0 or status >= 500 or status in (408, 429),
            )
        status = await api.set_model(conversation, model_id, provider_id, variant=effort)
        if status in (200, 204):
            return ModelDefaultOutcome.done()
        return ModelDefaultOutcome.refused(
            f"the session model was refused (status {status})",
            retryable=status == 0 or status >= 500 or status in (408, 429),
        )

    async def interrupt(self, session_id: SessionId) -> bool:
        """Interrupt the turn that is running, on the conversation this session launched.

        One API call, one acknowledgement. The measured reply is `{"interrupted":true}` on
        200; anything else is a refusal this method does not dress up as success. The pane and
        the session are untouched: the provider leaves the composer as it was.
        """
        target = await self._target(session_id)
        if target is None:
            return False
        api, conversation = target
        return await api.interrupt(conversation)

    async def interrupt_all(self, session_id: SessionId) -> int | None:
        """End this session's turn and every running subagent, and say how many ended."""
        target = await self._target(session_id)
        if target is None:
            return None
        api, conversation = target
        return await api.interrupt_family(conversation)

    async def queued(self, session_id: SessionId) -> tuple[QueuedItem, ...] | None:
        """The provider's inbox, read as user prompts in the provider's own order.

        Only the `user` kind is surfaced: a synthetic, compaction or move entry is the agent's
        own machinery, and offering to cancel it would be offering to change work nobody
        queued. A row without an id or text, addressed to another session, or carrying a
        delivery word this project has not measured makes the list unreliable. A partial
        list could falsely confirm that an item was gone.
        """
        target = await self._target(session_id)
        if target is None:
            return None
        api, conversation = target
        rows = await api.inbox(conversation)
        if rows is None:
            # OpenCode creates the conversation at its first prompt. Until then nothing waits.
            return () if await api.session_status(conversation) == 404 else None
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
                return None
            if delivery not in ("queue", "steer"):
                return None
            if safe_session_id(item_id) is None:
                return None
            if not isinstance(text, str) or not text:
                return None
            if any(other.item_id == item_id for other in items):
                return None
            items.append(QueuedItem(item_id=item_id, delivery=delivery, text=text))
        return tuple(items)

    async def cancel_queued(self, session_id: SessionId, item_id: str) -> bool | None:
        target = await self._target(session_id)
        if target is None or safe_session_id(item_id) is None:
            return None
        api, conversation = target
        return await api.cancel(conversation, item_id)

    async def enqueue(self, session_id: SessionId, text: str, *, token: str, delivery: str) -> bool:
        target = await self._target(session_id)
        if target is None:
            return False
        api, conversation = target
        if await api.session_status(conversation) != 200:
            return False
        return await api.enqueue(conversation, text, token=token, delivery=delivery)

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        target = await self._target(session_id)
        if target is None:
            return None
        api, conversation = target
        if await api.session_status(conversation) != 200:
            # The question "is anything pending" only means something on a server that holds
            # the conversation. A 404 is "not here", never "nothing to answer".
            return None
        rows = await api.pending_permissions(conversation)
        if not rows:
            return None
        row = rows[0]
        request_id = row.get("id")
        if safe_session_id(request_id) is None:
            return None
        action = row.get("action")
        resources = _texts(row.get("resources", []))
        save = _texts(row.get("save", []))
        if resources is None or save is None or row.get("sessionID", conversation) != conversation:
            return None
        return PendingPermission(
            request_id=request_id,
            action=action if isinstance(action, str) else None,
            resources=resources,
            save=save,
            generation=_generation(api, conversation),
            payload_digest=_digest(row),
        )

    async def answer_permission(
        self,
        session_id: SessionId,
        request_id: str,
        answer: PermissionAnswer,
        *,
        expected: PendingPermission,
    ) -> bool:
        target = await self._target(session_id)
        if target is None:
            return False
        api, conversation = target
        if expected.request_id != request_id or expected.generation != _generation(
            api, conversation
        ):
            return False
        rows = await api.pending_permissions(conversation)
        if not rows or _digest(rows[0]) != expected.payload_digest:
            return False
        decision = _DECISIONS.get(answer)
        if decision is None:
            return False
        return await api.reply_permission(conversation, request_id, decision)

    async def pending_form(self, session_id: SessionId) -> PendingForm | None:
        target = await self._target(session_id)
        if target is None:
            return None
        api, conversation = target
        if await api.session_status(conversation) != 200:
            return None
        rows = await api.pending_forms(conversation)
        if not rows:
            return None
        row = rows[0]
        form_id = row.get("id")
        if safe_session_id(form_id) is None:
            return None
        raw_fields = row.get("fields")
        fields: list[FormField] = []
        for raw in raw_fields if isinstance(raw_fields, list) else ():
            field = _field(raw)
            if field is None or any(previous.key == field.key for previous in fields):
                return None
            fields.append(field)
        if not fields or row.get("sessionID", conversation) != conversation:
            return None
        title = bounded_detail_line(row.get("title")) or "Question"
        return PendingForm(
            form_id=form_id,
            title=title,
            fields=tuple(fields),
            generation=_generation(api, conversation),
            payload_digest=_digest(row),
        )

    async def answer_form(
        self,
        session_id: SessionId,
        form_id: str,
        answer: dict[str, str],
        *,
        expected: PendingForm,
    ) -> bool:
        target = await self._target(session_id)
        if target is None:
            return False
        api, conversation = target
        if expected.form_id != form_id or expected.generation != _generation(api, conversation):
            return False
        rows = await api.pending_forms(conversation)
        if not rows or _digest(rows[0]) != expected.payload_digest:
            return False
        return await api.reply_form(conversation, form_id, answer)

    async def cancel_form(
        self, session_id: SessionId, form_id: str, *, expected: PendingForm
    ) -> bool:
        target = await self._target(session_id)
        if target is None:
            return False
        api, conversation = target
        if expected.form_id != form_id or expected.generation != _generation(api, conversation):
            return False
        rows = await api.pending_forms(conversation)
        if not rows or _digest(rows[0]) != expected.payload_digest:
            return False
        return await api.cancel_form(conversation, form_id)


def _field(raw: object) -> FormField | None:
    """One declared field, or None when it carries no key to answer it by."""
    if not isinstance(raw, Mapping):
        return None
    key = raw.get("key")
    if not isinstance(key, str) or not key:
        return None
    kind = raw.get("type", "string")
    if not isinstance(kind, str) or not kind:
        return None
    options: list[FormOption] = []
    raw_options = raw.get("options", [])
    if not isinstance(raw_options, list) or any(
        name in raw and not isinstance(raw[name], bool) for name in ("multiple", "custom")
    ):
        return None
    for option in raw_options if isinstance(raw_options, list) else ():
        if not isinstance(option, Mapping):
            return None
        value = option.get("value")
        label = option.get("label")
        if not isinstance(value, str) or not value or any(o.value == value for o in options):
            return None
        if label is not None and (not isinstance(label, str) or not label):
            return None
        options.append(
            FormOption(value, label or value, bounded_detail_line(option.get("description")))
        )
    return FormField(
        key=key,
        type=kind,
        title=bounded_detail_line(raw.get("title")),
        description=bounded_detail_line(raw.get("description")),
        options=tuple(options),
        multiple=raw.get("multiple") is True,
        custom=raw.get("custom") is True,
        whole=all(
            _drawn_whole(text)
            for text in (
                raw.get("title"),
                raw.get("description"),
                *(
                    part
                    for one in raw_options
                    for part in (one.get("label"), one.get("description"))
                ),
                *(option.label for option in options),
            )
        ),
    )


def _drawn_whole(text: object) -> bool:
    """Whether the one line drawn for `text` holds all of it."""
    return text is None or (
        isinstance(text, str) and (bounded_detail_line(text) or "") == " ".join(text.split())
    )


def _texts(value: object) -> tuple[str, ...] | None:
    """A partially valid array must never become a shorter, approvable request."""
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        return None
    return tuple(value)
