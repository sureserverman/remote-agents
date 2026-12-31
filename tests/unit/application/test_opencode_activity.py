"""The drain's OpenCode vocabulary: two event names, two kinds, and a detail that never comes.

The spool admits `session.idle` and `permission.asked`; this is the other half — the mapping
that turns a spooled record into the kind a surface renders. Without it the records land, are
read, and are dropped as events nothing can interpret, which is the exact silent failure
the comment on Claude's `_RECORD` (`claude/hooks.py`) records this project losing months to.
"""

from __future__ import annotations

from datetime import UTC, datetime

from remote_agents.adapters.agents.opencode.hooks import HOOK_LICENCE
from remote_agents.application.activity import _activity
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    BackgroundWork,
)


def _record(event: str, **overrides: object) -> dict:
    """A record as OpenCode's hook writes it: the meaning its licence declares (BL-131)."""
    licensed = HOOK_LICENCE.events.get(event)
    kind = None if licensed is None or licensed.kind is None else licensed.kind.value
    return {
        "session_id": "opencode-session",
        "event": event,
        "reason": None,
        "detail": None,
        "observed_at": datetime.now(UTC).isoformat(),
        "kind": kind,
        "confidence": "reported",
        **overrides,
    }


def test_session_idle_is_a_completion_the_agent_reported() -> None:
    """Not inferred: OpenCode's own plugin said the session went idle."""
    activity = _activity(_record("session.idle"))

    assert activity is not None
    assert activity.kind is ActivityKind.COMPLETED
    assert activity.confidence is ActivityConfidence.REPORTED
    assert activity.detail is None
    assert activity.ask is None


def test_permission_asked_needs_an_answer_and_names_the_class_of_ask() -> None:
    """The token survives the spool round trip and reaches the surfaces as `ask` (DEC-074)."""
    activity = _activity(_record("permission.asked", ask="bash"))

    assert activity is not None
    assert activity.kind is ActivityKind.NEEDS_ANSWER
    assert activity.confidence is ActivityConfidence.REPORTED
    assert activity.detail is None
    assert activity.ask == "bash"


def test_a_completion_carrying_a_detail_from_somewhere_else_still_renders_it() -> None:
    """The drain is provider-blind on purpose; the *spool* is where OpenCode's detail is refused.

    Asserted rather than assumed, because it is the reason the "OpenCode never has a detail"
    claim is made about the spool and never about this function. A rule enforced in two places
    is a rule that can disagree with itself, so it is enforced in one.
    """
    activity = _activity(_record("session.idle", detail="words from a foreign writer"))

    assert activity is not None
    assert activity.detail == "words from a foreign writer"


def test_permission_replied_is_not_a_kind_this_project_has() -> None:
    """It fired and was captured; nothing here needs to know how the owner answered. The licence
    does not list it, so the hook writes nothing, and a record of it carries no meaning."""
    assert "permission.replied" not in HOOK_LICENCE.events
    assert not isinstance(_activity(_record("permission.replied")), AgentActivity)


def test_a_turn_with_jobs_running_is_a_pause_with_its_counts_and_its_words() -> None:
    activity = _activity(
        _record(
            "session.execution.succeeded",
            detail="It builds.",
            paused=True,
            background={"shells": 0, "helpers": 1, "other": 0},
        )
    )

    assert isinstance(activity, AgentActivity)
    assert activity.kind is ActivityKind.PAUSED
    assert activity.background == BackgroundWork(helpers=1)
    assert activity.detail == "It builds."


def test_the_end_of_the_work_is_a_completion_that_ends_a_pause() -> None:
    activity = _activity(_record("remote-agents.work.ended", ends_pause=True))

    assert isinstance(activity, AgentActivity)
    assert activity.kind is ActivityKind.COMPLETED
    assert activity.ends_pause
