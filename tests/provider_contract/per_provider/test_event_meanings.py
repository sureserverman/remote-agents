"""What each provider's events mean, as its licence declares it (BL-131).

The drain used to decide this from the event's name, in shared code. These are the meanings it
gave each event then, now read from the licence: a change here is a change in what the owner is
told, so each one is pinned by name.
"""

from __future__ import annotations

from remote_agents.adapters.agents.claude.hooks import AGENTS_VIEW
from remote_agents.adapters.agents.claude.hooks import HOOK_LICENCE as CLAUDE
from remote_agents.adapters.agents.codex.hooks import HOOK_LICENCE as CODEX
from remote_agents.adapters.agents.cursor.grok_hooks import HOOK_LICENCE as GROK
from remote_agents.adapters.agents.opencode.hooks import HOOK_LICENCE as OPENCODE
from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.ports.provider_descriptor import TurnEdge


def test_claude_events_mean_what_the_drain_said_they_meant() -> None:
    events = CLAUDE.events

    assert events["Stop"].kind is ActivityKind.COMPLETED
    assert events["Stop"].turn is TurnEdge.ENDS
    assert events["StopFailure"].kind is None
    assert dict(events["StopFailure"].kinds_by_reason) == {
        "rate_limit": ActivityKind.LIMIT_REACHED,
        "max_output_tokens": ActivityKind.OUTPUT_LIMIT,
    }
    assert events["StopFailure"].turn is TurnEdge.ENDS
    assert dict(events["Notification"].kinds_by_reason) == {
        "agent_needs_input": ActivityKind.NEEDS_ANSWER
    }
    assert dict(events["Notification"].detail_lead_by_reason) == {"agent_needs_input": AGENTS_VIEW}
    assert events["Notification"].turn is None
    assert events["PermissionRequest"].kind is ActivityKind.NEEDS_ANSWER
    assert events["UserPromptSubmit"].turn is TurnEdge.STARTS
    assert events["UserPromptSubmit"].kind is None
    assert CLAUDE.starts_turn_marker


def test_codex_events_mean_what_the_drain_said_they_meant() -> None:
    events = CODEX.events

    assert events["Stop"].kind is ActivityKind.COMPLETED
    assert events["Stop"].turn is TurnEdge.ENDS
    assert events["PermissionRequest"].kind is ActivityKind.NEEDS_ANSWER
    assert events["UserPromptSubmit"].turn is TurnEdge.STARTS
    assert CODEX.starts_turn_marker


def test_opencode_events_mean_what_the_drain_said_they_meant() -> None:
    assert OPENCODE.events["session.idle"].kind is ActivityKind.COMPLETED
    assert OPENCODE.events["session.execution.succeeded"].kind is ActivityKind.COMPLETED
    assert OPENCODE.events["permission.asked"].kind is ActivityKind.NEEDS_ANSWER
    assert OPENCODE.events["form.created"].kind is ActivityKind.NEEDS_ANSWER
    # OpenCode marks turns since 2026-12-14: its v2 stream has both edges.
    assert OPENCODE.starts_turn_marker
    assert OPENCODE.events["session.execution.started"].turn is TurnEdge.STARTS
    assert OPENCODE.events["session.execution.interrupted"].turn is TurnEdge.ENDS
    assert OPENCODE.events["session.execution.failed"].turn is TurnEdge.ENDS


def test_grok_events_mean_what_was_measured() -> None:
    """A cancelled turn ends the marker and is never told as a completion."""
    assert GROK.events["Stop"].kind is ActivityKind.COMPLETED
    assert GROK.events["Stop"].turn is TurnEdge.ENDS
    assert GROK.events["StopCancelled"].turn is TurnEdge.ENDS
    assert GROK.events["UserPromptSubmit"].turn is TurnEdge.STARTS
    assert GROK.events["StopCancelled"].kind is ActivityKind.INTERRUPTED
    assert GROK.events["StopFailure"].kind is None
    assert GROK.events["StopFailure"].turn is TurnEdge.ENDS
    assert dict(GROK.events["Notification"].kinds_by_reason) == {
        "permission_prompt": ActivityKind.NEEDS_ANSWER
    }
    assert GROK.events["Notification"].turn is None
    assert GROK.events["SessionStart"].kind is None
    assert GROK.starts_turn_marker


def test_codex_and_antigravity_draw_an_approval_title() -> None:
    drawn = {
        str(descriptor.profile_id)
        for descriptor in provider_descriptors()
        if descriptor.action_required_title is not None
    }

    assert drawn == {"codex", "agy"}
    pattern = next(
        d.action_required_title for d in provider_descriptors() if str(d.profile_id) == "codex"
    )
    assert pattern.match("[ ! ] Action Required | remote-agents")
    assert pattern.match("[ . ] Action Required | remote-agents")
    assert not pattern.match("remote-agents [ ! ] Action Required | x")
