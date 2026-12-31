"""OpenCode's spool branch: two events admitted, one field read, everything else refused.

The same shape `test_codex_quirks.py` established, for the same reason — every fixture here is
deliberately over-filled with the fields
`docs/acceptance-2026-09-06-opencode-activity.md` refuses, so a case fails the day the parser
widens rather than the day somebody notices a command in a notification.

**Why the spool refuses fields the plugin already refused.** The plugin narrows at the source
and never emits them; this is the far end of a pipe, reading a file some other process wrote. It
is a different process, a different language and a different trust boundary, and a hand-edited
plugin in an operator's config directory is exactly the writer that would make the two disagree.

One asymmetry with Codex worth naming, because it is permanent rather than pending:
`session.idle` carries **no agent text and no field that could carry any**, so an OpenCode
`completed` never has a detail to expand. That is a property of the event, not a parser waiting
to be widened, and OpenCode's licence admits no detail field because there is nothing to put
in one.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

from remote_agents.adapters.agents.activity_spool import _observed_event
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.opencode.hooks import HOOK_LICENCE, INSTALLED_EVENTS
from remote_agents.ports.agent_activity import ActivityKind, BackgroundWork

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "opencode"

#: Every synthetic string the over-filled fixture carries that names a command, a path, a prompt
#: or a provider identifier. None of them may reach the record that lands on disk.
_FORBIDDEN = (
    "rm -rf /home/owner/secret-project",
    "rm *",
    "/home/owner/secret-project",
    "/home/owner/.local/share/opencode/opencode.db",
    "Do you want to allow deleting",
    "I am about to delete",
    "ses_synthetic000000000000000",
    "per_synthetic000000000000000",
    "msg_synthetic000000000000000",
    "call_synthetic00000000000000",
)


def _fixture(name: str) -> dict:
    document = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    return {key: value for key, value in document.items() if not key.startswith("_")}


def _opencode(payload: dict) -> object:
    return _observed_event(
        BytesIO(json.dumps(payload).encode("utf-8")), "session", datetime.now(UTC), HOOK_LICENCE
    )


def test_a_session_idle_is_a_completion_with_nothing_to_expand() -> None:
    """The event's occurrence is the whole signal, and always will be from this source."""
    observed = _opencode({"hook_event_name": "session.idle"})

    assert observed is not None
    assert observed.event == "session.idle"
    assert observed.detail is None
    assert observed.ask is None
    assert observed.reason is None


def test_a_permission_asked_names_the_ask_and_carries_no_agent_words() -> None:
    """`permission` is a tool class, so it lands in `ask` and never in `detail` (DEC-074)."""
    observed = _opencode(_fixture("overfilled_spool_payload.json"))

    assert observed is not None
    assert observed.event == "permission.asked"
    assert observed.ask == "bash"
    assert observed.detail is None


def test_no_overfilled_field_naming_a_command_path_or_prompt_reaches_disk() -> None:
    """Asserted on the serialized record, so a field added upstream fails without being named."""
    observed = _opencode(_fixture("overfilled_spool_payload.json"))

    assert observed is not None
    rendered = json.dumps(observed.document())
    for secret in _FORBIDDEN:
        assert secret not in rendered, f"{secret!r} reached the spool from permission.asked"


def test_an_overfilled_session_idle_still_contributes_nothing_but_its_occurrence() -> None:
    """The detail fields Claude and Codex read are refused here, by event as well as by name."""
    overfilled = {**_fixture("overfilled_spool_payload.json"), "hook_event_name": "session.idle"}

    observed = _opencode(overfilled)

    assert observed is not None
    assert observed.detail is None
    assert observed.ask is None, "an ask on a finished session would be a claim nothing made"
    rendered = json.dumps(observed.document())
    for secret in _FORBIDDEN:
        assert secret not in rendered


def test_the_opencode_field_allow_lists_are_exactly_what_the_measurement_licensed() -> None:
    """The allow-lists are pinned, not merely their consequences.

    The same pin `test_codex_quirks.py` carries, and for the reason a surviving mutant taught
    there: a field added to an allow-list can pass every behavioral test in a file, because
    `_first` stops at the first field that reads and `_plain_token` rejects most dangerous
    values anyway. Both are real defences and neither is the decision. The decision is what the
    measurement licensed, and a decision nothing asserts is one the next edit makes silently.
    """
    events = HOOK_LICENCE.events
    assert set(events) == {
        "session.execution.started",
        "session.execution.succeeded",
        "session.execution.interrupted",
        "session.execution.failed",
        "session.idle",
        "permission.asked",
        "form.created",
        "session.model.selected",
        "remote-agents.work.ended",
    }
    assert all(not f.detail_from_tool_input for f in events.values())
    assert {event: f.detail_fields for event, f in events.items() if f.detail_fields} == {
        "permission.asked": ("detail",),
        "form.created": ("detail",),
        "session.execution.succeeded": ("detail",),
        "session.model.selected": ("detail",),
    }
    assert all(f.discriminating_fields == () for f in events.values())
    assert {event: f.ask_fields for event, f in events.items() if f.ask_fields} == {
        "permission.asked": ("permission",)
    }

    licensed = {name for f in events.values() for name in f.ask_fields}
    for refused in (
        "patterns",
        "metadata",
        "always",
        "tool",
        "id",
        "sessionID",
        "message",
        "save",
        "resources",
    ):
        assert refused not in licensed, f"{refused} is not licensed by the measurement"


def test_an_ask_carries_the_command_the_owner_is_approving() -> None:
    """OD-3 (2026-12-13) amends DEC-076: the command is the ask's detail, as for Claude/Codex."""
    observed = _opencode(
        {
            "hook_event_name": "permission.asked",
            "permission": "shell",
            "detail": "echo proof",
        }
    )

    assert observed is not None
    assert observed.ask == "shell"
    assert observed.detail == "echo proof"


def test_an_ask_detail_that_is_not_text_is_dropped_rather_than_rendered() -> None:
    for value in (7, ["echo proof"], {"command": "echo proof"}, None):
        observed = _opencode(
            {"hook_event_name": "permission.asked", "permission": "shell", "detail": value}
        )
        assert observed is not None, "an unreadable detail must not cost the notification"
        assert observed.detail is None


def test_a_long_ask_detail_is_bounded_on_the_way_to_disk() -> None:
    observed = _opencode(
        {"hook_event_name": "permission.asked", "permission": "shell", "detail": "x" * 5000}
    )

    assert observed is not None and observed.detail is not None
    assert len(observed.detail) < 5000


def test_a_form_ask_carries_its_question_and_no_answer_menu() -> None:
    observed = _opencode(
        {"hook_event_name": "form.created", "detail": "Which target should the drill use?"}
    )

    assert observed is not None
    assert observed.event == "form.created"
    assert observed.detail == "Which target should the drill use?"
    assert observed.ask is None, "a form is not one of the tool classes this table names"


def test_a_start_writes_no_record_and_a_failure_only_ends_a_pause() -> None:
    """A start is not a result. A failure is told of a paused session alone, whose pause would
    stand for ever otherwise."""
    assert _opencode({"hook_event_name": "session.execution.started"}) is None
    failed = _opencode({"hook_event_name": "session.execution.failed"})
    assert failed is not None and failed.detail is None
    assert (failed.kind, failed.ends_pause) == (ActivityKind.INTERRUPTED, True)


def test_an_interrupt_is_an_observation_with_no_words() -> None:
    """The owner is told the turn stopped, and nothing is attributed to it."""
    observed = _opencode(
        {"hook_event_name": "session.execution.interrupted", "detail": "never read"}
    )

    assert observed is not None
    assert observed.kind is ActivityKind.INTERRUPTED
    assert observed.detail is None


def test_the_admitted_events_are_exactly_the_ones_the_provider_declares() -> None:
    """Every subscription is admitted under its own wire name, and nothing else is admitted.

    Pinned rather than derived from `INSTALLED_EVENTS` alone: a subscription whose record name
    drifts out of the licence is admitted by neither and fails open -- silently.
    """
    assert frozenset(HOOK_LICENCE.events) == frozenset(INSTALLED_EVENTS)
    assert set(HOOK_LICENCE.events) == {
        "session.idle",
        "session.execution.started",
        "session.execution.succeeded",
        "session.execution.interrupted",
        "session.execution.failed",
        "permission.asked",
        "form.created",
        "session.model.selected",
        "remote-agents.work.ended",
    }


def test_every_other_event_type_is_refused_at_the_spool_too() -> None:
    """The stream carried 14 types; the plugin drops 12 and the spool must not re-admit them."""
    for event in (
        "permission.replied",
        "plugin.added",
        "message.part.updated",
        "session.updated",
        "experimental.job.updated",
        "Stop",
        "PermissionRequest",
        "Notification",
    ):
        assert _opencode({"hook_event_name": event, "permission": "bash"}) is None


def test_an_ask_that_is_not_a_plain_token_is_dropped_rather_than_rendered() -> None:
    """One sample, one value: the value space is unverified, so the narrow reader is the guard."""
    for value in ("rm -rf /tmp", "a quoted 'thing'", "bash; echo", 7, None, ["bash"]):
        observed = _opencode({"hook_event_name": "permission.asked", "permission": value})
        assert observed is not None, "an unreadable class must not cost the notification"
        assert observed.ask is None


def test_a_permission_asked_without_the_field_is_still_spooled() -> None:
    """A payload shape this build has not seen degrades to no ask, never to no record."""
    observed = _opencode({"hook_event_name": "permission.asked"})

    assert observed is not None and observed.event == "permission.asked"
    assert observed.ask is None


def test_claude_and_codex_parsing_are_untouched_by_the_opencode_branch() -> None:
    """Three providers share this function; adding the third changed neither of the first two."""
    claude = _observed_event(
        BytesIO(json.dumps({"hook_event_name": "Stop", "message": "claude words"}).encode()),
        "session",
        datetime.now(UTC),
        hook_licence("claude"),
    )
    assert claude is not None and claude.detail == "claude words"

    codex = _observed_event(
        BytesIO(json.dumps({"hook_event_name": "PermissionRequest", "tool_name": "Bash"}).encode()),
        "session",
        datetime.now(UTC),
        hook_licence("codex"),
    )
    assert codex is not None and codex.ask == "Bash"

    # And the opencode names are not admitted for the other two, which share the parser -- by
    # codex's real licence, since a None one would refuse everything and prove nothing.
    assert hook_licence("codex") is not None
    assert (
        _observed_event(
            BytesIO(json.dumps({"hook_event_name": "session.idle"}).encode()),
            "session",
            datetime.now(UTC),
            hook_licence("codex"),
        )
        is None
    )


def test_a_succeeded_turn_carries_the_agents_final_words() -> None:
    """Measured 2026-12-16: the plugin resolves the last assistant text of its own root."""
    observed = _opencode(
        {
            "hook_event_name": "session.execution.succeeded",
            "session_id": "ses_root",
            "detail": "verified",
        }
    )

    assert observed is not None
    assert observed.kind is ActivityKind.COMPLETED
    assert observed.detail == "verified"


def test_a_turn_with_jobs_running_keeps_three_counts_and_nothing_of_the_jobs() -> None:
    payload = _fixture("stop_background.json")
    payload["background"] |= {"title": "secret-title", "command": "secret-command"}
    payload["jobs"] = [{"command": "secret-command"}]

    observed = _opencode(payload)

    assert observed is not None
    assert observed.background == BackgroundWork(shells=1, helpers=1)
    assert observed.detail == payload["detail"]
    document = observed.document()
    assert document["paused"] is True
    assert document["background"] == {"shells": 1, "helpers": 1, "other": 0}
    assert "secret" not in json.dumps(document)


def test_a_turn_with_nothing_running_is_an_end() -> None:
    observed = _opencode(_fixture("stop_after_background.json"))

    assert observed is not None and observed.background is None
    assert observed.document()["paused"] is False


def test_counts_that_do_not_read_leave_the_end_an_end() -> None:
    """A finish too many is the lesser failure: a pause nothing runs behind never finishes."""
    for counts in (
        None,
        [],
        3,
        {},
        {"shells": 1},
        {"shells": True, "helpers": 0, "other": 0},
        {"shells": -1, "helpers": 1, "other": 0},
        {"shells": "1", "helpers": 0, "other": 0},
        {"shells": 0, "helpers": 0, "other": 0},
    ):
        observed = _opencode(
            {"hook_event_name": "session.execution.succeeded", "background": counts}
        )
        assert observed is not None and observed.background is None, counts


def test_only_a_succeeded_turn_can_pause() -> None:
    running = {"shells": 1, "helpers": 0, "other": 0}
    for event in ("session.execution.interrupted", "session.idle", "remote-agents.work.ended"):
        observed = _opencode({"hook_event_name": event, "background": running})
        assert observed is not None and observed.background is None, event


def test_the_end_of_the_work_is_a_finish_that_moves_no_turn_and_has_no_words() -> None:
    """The plugin's own event, for a pause that no turn follows. The service tells it only while
    the session is paused."""
    observed = _opencode({"hook_event_name": "remote-agents.work.ended", "detail": "never read"})

    assert observed is not None
    assert observed.kind is ActivityKind.COMPLETED
    assert observed.ends_pause is True
    assert observed.detail is None
    assert HOOK_LICENCE.events["remote-agents.work.ended"].turn is None
    assert "remote-agents.work.ended" in HOOK_LICENCE.identity_events
