"""Antigravity's hooks: the entry the installer owns, and what its events may record."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from remote_agents.adapters.agents.hook_settings import _HookProvider, _NamedEntry
from remote_agents.ports.agent_activity import ActivityKind, ActivitySource
from remote_agents.ports.provider_descriptor import EventLicence, HookLicence, TurnEdge

INSTALLED_EVENTS = ("SessionStart", "PreInvocation", "PreToolUse", "Stop")

#: Antigravity waits for a handler before it goes on, so one that hangs is given up on soon.
_SECONDS = 10

PROVIDER = _HookProvider(
    "agy",
    Path(".gemini") / "config" / "hooks.json",
    INSTALLED_EVENTS,
    named_entry=_NamedEntry("remote-agents", matched_events=("PreToolUse",)),
    timeouts=tuple((event, _SECONDS) for event in INSTALLED_EVENTS),
)

#: What of a payload is kept, and the name the spool reads it under. The owner's words
#: (`lastUserInput`) stand in every payload and are not here.
_NAMES = {
    "hookEventName": "hook_event_name",
    "conversationId": "session_id",
    "rootConversationId": "root_session_id",
}


def _in_standard_names(payload: Mapping[str, object]) -> dict[str, object]:
    return {name: payload[theirs] for theirs, name in _NAMES.items() if theirs in payload}


def _of_a_subagent(fields: Mapping[str, object]) -> bool:
    """A subagent has a conversation of its own, and names the one that started it as the root."""
    root = fields.get("root_session_id")
    return root is not None and root != fields.get("session_id")


HOOK_LICENCE = HookLicence(
    events=MappingProxyType(
        {
            "SessionStart": EventLicence(means_nothing=True),
            "PreInvocation": EventLicence(turn=TurnEdge.STARTS),
            "PreToolUse": EventLicence(means_nothing=True),
            "Stop": EventLicence(kind=ActivityKind.COMPLETED, turn=TurnEdge.ENDS),
        }
    ),
    source=ActivitySource.HOOK_EXCLUSIVE,
    in_standard_names=_in_standard_names,
    foreign=_of_a_subagent,
    conversation_events=("SessionStart", "PreInvocation"),
    reports=frozenset({ActivityKind.COMPLETED}),
)
