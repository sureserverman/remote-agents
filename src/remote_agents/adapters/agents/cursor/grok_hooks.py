"""What Grok Build's native hook may record: one completed parent turn, and nothing else.

Measured on Grok 2.0.13 signed in (`tests/fixtures/grok_migration/lifecycle.json`, Stage 1 of
the Grok migration plan). A parent turn starts with `UserPromptSubmit` and ends with `Stop`,
`reason: end_turn` and that turn's `promptId`. An idle quit is `Stop` with `reason: shutdown`
and no `promptId`. An interrupt and a rejected permission are `StopCancelled`. A child agent
ends with `SubagentStop`. No payload carries a `status`, so Cursor's licence admits none of
them. Each pane runs its own Grok process, and its hook inherits that pane's environment, so
the session comes from the variable, as Cursor's does.

A nested `grok` that a tool starts in the pane inherits that variable, and its `Stop` looks like
its parent's. So a completion counts only from the session's conversation, the agent whose own
submit recorded it, and once per `promptId` (`once_per_turn_field`). Known limit: a `grok` the
owner starts by hand in the pane while no turn is running would take the conversation over.

The record keeps the event, the session and the time, and no field of the payload: the prompt,
answer, transcript path and tool input never leave the hook (DEC-013).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from remote_agents.ports.agent_activity import ActivityKind, ActivitySource
from remote_agents.ports.provider_descriptor import EventLicence, HookLicence, TurnEdge


def _finished_turn(document: Mapping[str, object]) -> bool:
    """A `Stop` that ended a turn the agent was given, not a quit or a bare `end_turn`."""
    prompt = document.get("promptId")
    return document.get("reason") == "end_turn" and isinstance(prompt, str) and bool(prompt)


HOOK_LICENCE = HookLicence(
    events=MappingProxyType(
        {
            # Starts the marker and names the agent that owns the turn; reads no prompt.
            "UserPromptSubmit": EventLicence(turn=TurnEdge.STARTS),
            "Stop": EventLicence(kind=ActivityKind.COMPLETED, turn=TurnEdge.ENDS),
            # Ends the turn and means nothing else: it is never a completion.
            "StopCancelled": EventLicence(turn=TurnEdge.ENDS),
        }
    ),
    source=ActivitySource.HOOK_EXCLUSIVE,
    reports=frozenset({ActivityKind.COMPLETED}),
    admits=_finished_turn,
    once_per_turn_field="promptId",
)
"""The licence `agent-event --provider grok` records under; no profile descriptor uses it."""
