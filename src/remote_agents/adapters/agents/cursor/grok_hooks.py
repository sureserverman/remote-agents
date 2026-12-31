"""What Grok Build's native hook may record: a parent turn that completed or was cancelled, and a
permission prompt.

Measured on Grok 2.0.13 signed in (`tests/fixtures/grok_migration/lifecycle.json`, Stage 1 of
the Grok migration plan). A parent turn starts with `UserPromptSubmit` and ends with `Stop`,
`reason: end_turn` and that turn's `promptId`. An idle quit is `Stop` with `reason: shutdown`
and no `promptId`. An interrupt and a rejected permission are `StopCancelled`. A child agent
ends with `SubagentStop`. A card that waits for the owner is a `Notification` of the type
`permission_prompt`: a tool's permission (`docs/acceptance-2026-12-21-grok-needs-input.md`), and by
Grok's document a plan or a diff to approve. Since 2.0.31 it is also sent for each permission a
helper agent asks for that always-approve has already approved, with no card (2026-12-29), so the
service looks at the pane before it tells one (`tells_answered_asks`, DEC-213). The other types
say that a turn ended, which `Stop` already does. Each pane runs its own Grok process, and its hook
inherits that pane's environment, so the session comes from the variable.

A nested `grok` that a tool starts in the pane inherits that variable, and its `Stop` looks like
its parent's. So a completion counts only from the session's conversation, which `SessionStart`
names at launch and on `/new` (measured 2026-12-08), and once per `promptId`
(`once_per_turn_field`). On `/new` in the pane's own terminal session, `SessionStart` also ends
a stale marker and records the new conversation (measured 2026-12-26,
`docs/acceptance-hook-terminal-sessions.md`); a helper subagent shares the terminal session but
is dropped by its payload's subagent fields. If that conversation was never recorded (its hook
failed), completions are dropped until the next `SessionStart`: a queued message waits.
Known limit: a `grok` the owner starts by hand in the pane while no turn is running would take
the conversation over.

The record keeps the event, the notification's type, the session, the time and how many pieces of
its own work still run, and no other field of the payload: the prompt, answer, transcript path and
tool input do not reach it (DEC-063).
Beside the records, a `StopFailure` that names a limit leaves the sentences of its error that speak
of one, redacted, in a private folder no notice is read from (`limit_evidence`, DEC-187).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from remote_agents.adapters.agents.background_tasks import counted_tasks
from remote_agents.adapters.agents.cursor.limit_evidence import limit_payload, limit_screen
from remote_agents.ports.agent_activity import ActivityKind, ActivitySource, BackgroundWork
from remote_agents.ports.provider_descriptor import (
    EventLicence,
    HookLicence,
    LimitEvidence,
    TurnEdge,
)


def _finished_turn(document: Mapping[str, object]) -> bool:
    """For a `Stop`: that it ended a turn the agent was given, not a quit or a bare `end_turn`."""
    if document.get("hook_event_name") != "Stop":
        return True
    prompt = document.get("promptId")
    return document.get("reason") == "end_turn" and isinstance(prompt, str) and bool(prompt)


def _paused_on_background_work(document: Mapping[str, object]) -> BackgroundWork | None:
    """What a `Stop` says still runs: Grok wakes by itself when it ends (2.0.31, measured
    2026-12-31, `docs/acceptance-paused-turns-others.md`).

    The wake runs no `UserPromptSubmit`. Its own `Stop`, with another `promptId` and an empty list,
    is the finish. Of an entry only its kind is read. `sessionCrons` is not: a session that waits
    for a schedule has finished what it was doing.
    """
    if document.get("hook_event_name") != "Stop":
        return None
    return counted_tasks(document.get("backgroundTasks"))


def _of_a_subagent(fields: Mapping[str, object]) -> bool:
    """A helper subagent runs its hooks in the pane's terminal session too (measured
    2026-12-26, docs/acceptance-hook-terminal-sessions.md); its prompt is not a new pane
    conversation. It is marked in its own payload and never moves the pane's marker or mark."""
    return any(
        fields.get(key)
        for key in ("subagentType", "subagent_type", "agent_type", "agent_id", "subagentId")
    )


#: Grok's own spelling of each event it is installed for, as `hookEventName` carries it.
_EVENTS_BY_CAMEL = MappingProxyType(
    {
        "session_start": "SessionStart",
        "user_prompt_submit": "UserPromptSubmit",
        "stop": "Stop",
        "stop_failure": "StopFailure",
        "stop_cancelled": "StopCancelled",
        "notification": "Notification",
    }
)


def _from_prefix(fields: Mapping[str, object]) -> Mapping[str, object] | None:
    """A payload past the bound, read from Grok's own names before its answer.

    Measured on 2.0.13 (2026-12-08): a `Stop` sends `hookEventName`, `sessionId`, `promptId` and
    `reason` before `lastAssistantMessage`, and `hook_event_name` and `session_id` after it. A
    `Notification` sends `notificationType` before its `message` (2.0.25, 2026-12-22).
    """
    camel = fields.get("hookEventName")
    event = _EVENTS_BY_CAMEL.get(camel) if isinstance(camel, str) else None
    session = fields.get("sessionId")
    if event is None or not isinstance(session, str):
        return None
    document: dict[str, object] = {"hook_event_name": event, "session_id": session}
    for name in ("promptId", "reason"):
        value = fields.get(name)
        if isinstance(value, str):
            document[name] = value
    notification = fields.get("notificationType")
    if isinstance(notification, str):
        document["notification_type"] = notification
    return document


HOOK_LICENCE = HookLicence(
    events=MappingProxyType(
        {
            # Names the pane's conversation while no turn holds it, at launch and on `/new`.
            "SessionStart": EventLicence(means_nothing=True),
            # Starts the marker; reads no prompt.
            "UserPromptSubmit": EventLicence(turn=TurnEdge.STARTS),
            "Stop": EventLicence(kind=ActivityKind.COMPLETED, turn=TurnEdge.ENDS),
            # Ends the turn and means nothing else: it is never a completion.
            # "No, reject" on a permission card is one too, and a question still on the owner's
            # message is retired by this report.
            "StopCancelled": EventLicence(kind=ActivityKind.INTERRUPTED, turn=TurnEdge.ENDS),
            # Runs instead of `Stop` when an API error ended the turn (Grok's own hook document,
            # 2.0.25). Without it the turn read as running until the screen ended it.
            "StopFailure": EventLicence(
                turn=TurnEdge.ENDS, kind_when_paused=ActivityKind.INTERRUPTED
            ),
            # Moves no turn: the card holds the turn open, so nothing is typed into it.
            "Notification": EventLicence(
                kinds_by_reason=MappingProxyType({"permission_prompt": ActivityKind.NEEDS_ANSWER}),
                discriminating_fields=("notification_type",),
            ),
        }
    ),
    source=ActivitySource.HOOK_EXCLUSIVE,
    reports=frozenset(
        {
            ActivityKind.COMPLETED,
            ActivityKind.PAUSED,
            ActivityKind.INTERRUPTED,
            ActivityKind.NEEDS_ANSWER,
        }
    ),
    paused=_paused_on_background_work,
    admits=_finished_turn,
    tells_answered_asks=True,
    # Its wake sends no `UserPromptSubmit` (docs/acceptance-paused-turns-others.md).
    wakes_unseen=True,
    limit_evidence=LimitEvidence(payload=limit_payload, screen=limit_screen),
    once_per_turn_field="promptId",
    conversation_events=("SessionStart",),
    # Measured 2026-12-26 (docs/acceptance-hook-terminal-sessions.md): the pane's hooks share
    # its terminal session across `/new`; a command-started Grok has another. A helper
    # subagent shares it too and is dropped by `_of_a_subagent` instead.
    keeps_its_terminal=True,
    foreign=_of_a_subagent,
    # A `Stop` names what runs after the answer. One longer than this still reads as an end.
    longest_payload=1024 * 1024,
    oversized=_from_prefix,
    prefix_fields=("sessionId", "promptId", "reason", "notificationType"),
)
"""The licence `agent-event --provider grok` records under, `cursor-agent`'s own."""
