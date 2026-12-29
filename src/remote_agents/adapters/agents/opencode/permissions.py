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
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, UntrustedMark
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import PermissionPreset, opencode_session_id
from remote_agents.ports.agent_server import AgentServerAddress, AgentServers
from remote_agents.ports.live_permissions import LivePermissionOutcome, LivePermissionsContext
from remote_agents.ports.session_identity import safe_session_id
from remote_agents.ports.turn_interrupt import UNTRUSTED_CONVERSATION_PREFIX

_LOG = logging.getLogger(__name__)
_PROFILE_ID = ProfileId("opencode")

#: "Approve for me" is not a live choice: OpenCode has nothing that reviews a request (BL-176).
_LIVE_CHOICES = (PermissionPreset.ASK, PermissionPreset.FULL_ACCESS)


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
        *,
        create: bool = False,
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
            if status == 404 and create:
                # Measured on 2.6.7 (`docs/acceptance-opencode-first-prompt-model.md`): one made
                # with no rules keeps the owner's own, and can take a model before its first
                # prompt. A create that fails costs only that, so it never holds the launch.
                created = await api.create_session(conversation, folder, None)
                if created != 200:
                    _LOG.warning("the conversation was not created (status %s)", created)
                return True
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


class OpenCodeLivePermissions:
    """OpenCode's live choices and their session-addressed applier over its server.

    Measured on 2.6.7 (`docs/acceptance-opencode-live-permissions.md`): a `PATCH` while the pane
    is attached changes the next tool call, idle, mid-turn and with a question pending. A
    pending question still needs its own answer; all three measured states are safe to change.
    """

    choices = _LIVE_CHOICES
    note = None

    def __init__(
        self,
        context: LivePermissionsContext,
        *,
        api_factory: Callable[[AgentServerAddress], OpenCodeApi] = OpenCodeApi,
    ) -> None:
        self._context = context
        self._api_factory = api_factory

    async def shows(self, session_id: SessionId, preset: PermissionPreset) -> bool | None:
        opened = await self._opened(session_id)
        if isinstance(opened, LivePermissionOutcome) or preset not in self.choices:
            return None
        api, conversation = opened
        status, held = await api.permission_rules(conversation)
        return (held or []) == RULES[preset] if status == 200 else None

    async def apply(self, session_id: SessionId, preset: PermissionPreset) -> LivePermissionOutcome:
        if preset not in self.choices:
            return LivePermissionOutcome.refused(
                "that choice is not a live OpenCode choice", retryable=False
            )
        opened = await self._opened(session_id)
        if isinstance(opened, LivePermissionOutcome):
            return opened
        api, conversation = opened
        wanted = RULES[preset]
        status, held = await api.permission_rules(conversation)
        if status != 200:
            return LivePermissionOutcome.refused(
                f"the session rules could not be read (status {status})",
                retryable=status == 404 or self._retryable(status),
            )
        if (held or []) == wanted:
            return LivePermissionOutcome.done()
        status = await api.set_permission_rules(conversation, wanted)
        if status not in (200, 204):
            return LivePermissionOutcome.refused(
                f"the session rules were refused (status {status})",
                retryable=self._retryable(status),
            )
        status, held = await api.permission_rules(conversation)
        if status != 200:
            return LivePermissionOutcome.refused(
                "the session rules were not taken", retryable=self._retryable(status)
            )
        if (held or []) != wanted:
            return LivePermissionOutcome.refused(
                "the session rules were not taken", retryable=False
            )
        return LivePermissionOutcome.done()

    async def _opened(
        self, session_id: SessionId
    ) -> tuple[OpenCodeApi, str] | LivePermissionOutcome:
        """The session's server and its conversation there, or why it cannot be reached."""
        servers = (self._context.servers or {}).get(_PROFILE_ID)
        if servers is None:
            return LivePermissionOutcome.refused(
                "its session server is not available", retryable=False
            )
        address = await servers.address(session_id)
        if address is None:
            return LivePermissionOutcome.refused("its session server is not running")
        conversation, problem, retryable = await self._conversation(servers, session_id)
        if conversation is None:
            return LivePermissionOutcome.refused(problem, retryable=retryable)
        return self._api_factory(address), conversation

    @staticmethod
    def _retryable(status: int) -> bool:
        return status == 0 or status >= 500 or status in (408, 429)

    async def _conversation(
        self, servers: AgentServers, session_id: SessionId
    ) -> tuple[str | None, str, bool]:
        """The conversation this session runs on its server, with why not when missing."""
        marked = None
        if self._context.activity_directory is not None:
            try:
                marked = FileConversationMarks(self._context.activity_directory).latest_strict(
                    str(session_id)
                )
            except UntrustedMark:
                return (
                    None,
                    f"{UNTRUSTED_CONVERSATION_PREFIX}: the conversation mark is not a private "
                    "regular file",
                    False,
                )
            except OSError:
                return None, "its conversation could not be read", True
        recorded = await servers.conversation(session_id)
        if marked and recorded and marked != recorded:
            return (
                None,
                "its conversation changed since launch; relaunch to change permissions",
                False,
            )
        conversation = recorded or marked or opencode_session_id(str(session_id))
        if safe_session_id(conversation) is None:
            return None, "its conversation could not be read", False
        return conversation, "", True
