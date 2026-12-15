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

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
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
    #: How an API is built for an address; a test replaces this with one over a fake transport.
    api_factory: Callable[[AgentServerAddress], OpenCodeApi] = OpenCodeApi
    _apis: dict[str, OpenCodeApi] = field(default_factory=dict)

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

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        api = await self._api(session_id)
        if api is None:
            return None
        rows = await api.pending_permissions(opencode_session_id(str(session_id)))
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
            opencode_session_id(str(session_id)), request_id, decision
        )

    async def pending_form(self, session_id: SessionId) -> PendingForm | None:
        api = await self._api(session_id)
        if api is None:
            return None
        rows = await api.pending_forms(opencode_session_id(str(session_id)))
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
        return await api.reply_form(opencode_session_id(str(session_id)), form_id, answer)

    async def cancel_form(self, session_id: SessionId, form_id: str) -> bool:
        api = await self._api(session_id)
        if api is None:
            return False
        return await api.cancel_form(opencode_session_id(str(session_id)), form_id)


def _texts(value: object) -> tuple[str, ...]:
    """The strings of a provider array, unabridged and in order; anything else is dropped."""
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))
