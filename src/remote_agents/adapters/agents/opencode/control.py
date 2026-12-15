"""OpenCode's asks, answered over the server this service owns for the session.

The pane is where OpenCode draws an ask; the server is where the answer is accepted. This
adapter reads the pending request at the moment the owner answers -- never earlier, never from
storage -- so a request that moved or vanished is found missing rather than answered blind.

Conversation identity needs nothing recorded: the root this service chooses for a managed
session is derived from its managed id (`opencode_session_id`), exactly as the launch recipe and
the plugin's own marker derive it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.turn_markers import FileConversationMarks
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import opencode_session_id
from remote_agents.ports.agent_activity import bounded_detail_line
from remote_agents.ports.agent_control import (
    PendingForm,
    PendingPermission,
    PermissionAnswer,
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

    def _conversation(self, session_id: SessionId) -> str:
        """The conversation this session's launch used, from the mark it left.

        A fresh launch derives its root from the managed id; a resume uses the source
        conversation. The mark holds whichever it was, written by the plugin at the turn's end,
        so this asks the same record the launch asked rather than re-deriving a guess.
        """
        if self.activity_directory is not None:
            try:
                marked = FileConversationMarks(self.activity_directory).latest(str(session_id))
            except Exception:
                marked = None
            if marked:
                return marked
        return opencode_session_id(str(session_id))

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
        status, kind = await api.active(self._conversation(session_id))
        if status != 200:
            return None
        return kind == "running"

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        api = await self._api(session_id)
        if api is None:
            return None
        conversation = self._conversation(session_id)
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
        return await api.reply_permission(self._conversation(session_id), request_id, decision)

    async def pending_form(self, session_id: SessionId) -> PendingForm | None:
        api = await self._api(session_id)
        if api is None:
            return None
        conversation = self._conversation(session_id)
        if await api.session_status(conversation) == 404:
            return None
        rows = await api.pending_forms(conversation)
        if not rows:
            return None
        row = rows[0]
        form_id = row.get("id")
        if not isinstance(form_id, str) or not form_id:
            return None
        fields = row.get("fields")
        first = fields[0] if isinstance(fields, list) and fields else {}
        if not isinstance(first, dict):
            first = {}
        question = bounded_detail_line(first.get("description")) or bounded_detail_line(
            first.get("title")
        )
        options: list[tuple[str, str]] = []
        raw_options = first.get("options")
        if isinstance(raw_options, list):
            for option in raw_options:
                if not isinstance(option, dict):
                    continue
                value = option.get("value")
                label = option.get("label")
                if not isinstance(value, str) or not value:
                    continue
                options.append((value, label if isinstance(label, str) and label else value))
        title = bounded_detail_line(row.get("title")) or "Question"
        key = first.get("key")
        return PendingForm(
            form_id=form_id,
            title=title,
            question=question,
            field_key=key if isinstance(key, str) and key else None,
            options=tuple(options),
        )

    async def answer_form(
        self, session_id: SessionId, form_id: str, answer: dict[str, str]
    ) -> bool:
        api = await self._api(session_id)
        if api is None:
            return False
        return await api.reply_form(self._conversation(session_id), form_id, answer)

    async def cancel_form(self, session_id: SessionId, form_id: str) -> bool:
        api = await self._api(session_id)
        if api is None:
            return False
        return await api.cancel_form(self._conversation(session_id), form_id)


def _texts(value: object) -> tuple[str, ...]:
    """The strings of a provider array, unabridged and in order; anything else is dropped."""
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))
