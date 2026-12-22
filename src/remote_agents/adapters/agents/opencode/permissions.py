"""The permission presets as OpenCode's own session rules.

Measured on 2.6.4 (`docs/acceptance-2026-12-21-opencode-permission-rules.md`): a session's
`permissions` are applied after its agent's and the configuration's, the last match wins, they
survive a server restart, and a subagent's session inherits them. "Approve for me" has no rule:
OpenCode has nothing that reviews a request for the owner.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from pathlib import Path

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.agent_server import AgentServerAddress

_LOG = logging.getLogger(__name__)


def _rules(effect: str, *actions: str) -> list[dict[str, str]]:
    return [{"action": action, "resource": "*", "effect": effect} for action in actions]


RULES: Mapping[PermissionPreset, list[dict[str, str]]] = {
    # Everything that acts, and nothing that only reads the project: a rule here outranks the
    # owner's own, so an `allow` would undo a file they denied. An action they denied is asked
    # about instead, and their answer can allow it: `LIMITS` says so. `*_*` is every MCP tool
    # (`<server>_<tool>`), `external_directory` and `generate_image`.
    PermissionPreset.ASK: _rules("ask", "edit", "shell", "webfetch", "websearch", "*_*"),
    # Outranks denials too, the plan agent's on edits among them.
    PermissionPreset.FULL_ACCESS: _rules("allow", "*"),
}

LIMITS = (
    "Ask me and Full access replace what you denied in OpenCode: Ask me asks about it, Full access "
    "allows it. Either stays with the conversation until it is started here with the agent's own "
    "configuration. A new conversation opened inside the pane has neither."
)


class OpenCodeSessionRules:
    """`ports.server_permissions.ServerPermissions` over the session routes."""

    def __init__(self, api: Callable[[AgentServerAddress], OpenCodeApi] = OpenCodeApi) -> None:
        self._api = api

    @property
    def presets(self) -> Collection[PermissionPreset]:
        return tuple(RULES)

    @property
    def limits(self) -> str:
        return LIMITS

    async def set(
        self,
        address: AgentServerAddress,
        conversation: str,
        folder: Path,
        preset: PermissionPreset,
    ) -> bool:
        wanted = RULES.get(preset)
        if wanted is None and preset is not PermissionPreset.PROVIDER_DEFAULT:
            return False
        api = self._api(address)
        status, held = await api.permission_rules(conversation)
        if status not in (200, 404):
            _LOG.warning("the permission rules could not be read (status %s)", status)
            return False
        if wanted is None:
            if held not in RULES.values():
                return True
            wanted = []
        if status == 404:
            await api.create_session(conversation, folder, wanted)
        elif held != wanted:
            await api.set_permission_rules(conversation, wanted)
        # Read back rather than trusted: a create answers 200 for a session that already exists,
        # and leaves its rules as they were.
        status, held = await api.permission_rules(conversation)
        if status != 200 or (held or []) != wanted:
            _LOG.warning("the permission rules were not taken (status %s)", status)
            return False
        return True
