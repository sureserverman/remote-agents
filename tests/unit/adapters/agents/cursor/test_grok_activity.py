"""Grok's native hook reports one completion per parent turn, to the pane that ran it (Task 3.2).

The measured lifecycle (`tests/fixtures/grok_migration/lifecycle.json`, Grok 2.0.13 signed in)
is replayed through the real spool and drain in the order Grok sent it. A completion is a
`Stop` with `reason: end_turn` and the turn's `promptId`, sent by the session's conversation
(the agent whose `SessionStart` named it), once per `promptId`. Quit, interrupt, a
rejected permission, a child agent, a duplicate, a first turn's end before its submit and an
unmanaged pane record nothing.
"""

from __future__ import annotations

import io
import json
import uuid
from collections import Counter
from pathlib import Path

import pytest

from remote_agents.adapters.agents.activity_spool import spool_agent_event
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.application.activity import drain_activity
from remote_agents.ports.agent_activity import ActivityKind

_FIXTURE = Path(__file__).resolve().parents[4] / "fixtures" / "grok_migration" / "lifecycle.json"
_NAMESPACE = uuid.UUID("6f1d5c1e-8d0a-4c55-9a51-3f3b8d6f0a01")


def _id(label: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, label))


def _camel(event: str) -> str:
    return event[0].lower() + "".join("_" + c.lower() if c.isupper() else c for c in event[1:])


def _payload(event: str, session: str, *, reason=None, turn=None, **extra) -> bytes:
    document = {
        "hook_event_name": event,
        "hookEventName": _camel(event),
        "sessionId": _id(session),
        "session_id": _id(session),
        "cwd": "/work",
        "workspaceRoot": "/work",
        "timestamp": "2026-12-07T23:10:00Z",
        **extra,
    }
    if reason is not None:
        document["reason"] = reason
    if turn is not None:
        document["promptId"] = _id("prompt-" + turn)
    return json.dumps(document).encode()


def _fire(
    directory: Path, pane: str | None, payload: bytes, *, terminal: int | None = None
) -> None:
    environment = {} if pane is None else {"REMOTE_AGENTS_SESSION_ID": _id("pane-" + pane)}
    if terminal is None:
        terminal = {"A": 1, "B": 2}.get(pane, 3)
    extra = {"terminal": lambda: terminal}
    assert (
        spool_agent_event(
            io.BytesIO(payload),
            activity_directory=directory,
            licence=lambda: hook_licence("grok"),
            hook_name="grok",
            environment=environment,
            **extra,
        )
        == 0
    )


def _completions(directory: Path) -> Counter[str]:
    panes = {_id("pane-" + p): p for p in "ABCDFU"}
    return Counter(
        panes.get(a.session_id, a.session_id)
        for a in drain_activity(directory)
        if a.kind is ActivityKind.COMPLETED
    )


@pytest.fixture
def spool(tmp_path: Path) -> Path:
    directory = tmp_path / "activity"
    directory.mkdir(mode=0o700)
    return directory


@pytest.fixture
def started(spool: Path) -> Path:
    """Panes A and B came up: Grok's `SessionStart` names each one's conversation."""
    for pane in "AB":
        _fire(spool, pane, _payload("SessionStart", pane, source="new"))
    return spool


def test_the_measured_lifecycle_completes_each_parent_turn_once_in_its_own_pane(spool):
    rows = [r for r in json.loads(_FIXTURE.read_text())["events"] if r["source"] == "grok"]
    for row in rows:
        extra = {"subagentType": "general", "agent_type": "general"} if row["subagent"] else {}
        _fire(
            spool,
            row["pane_managed_as"],
            _payload(
                row["event"],
                row["session"],
                reason=None if row["reason"] == "absent" else row["reason"],
                turn=row["turn"] if row["prompt_id"] else None,
                **extra,
            ),
        )
    # A: quoted, auto-review tool, read-only tool, plan approval open, parent with a child.
    # B: one turn before its restart and one after. Not: U (unmanaged), C (quit only),
    # F (interrupted offline), A's interrupt and rejected permission, any quit, the child.
    assert _completions(spool) == Counter({"A": 5, "B": 2})
    assert FileTurnMarkers(spool).sessions() == ()


def test_a_duplicated_stop_completes_once(started):
    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    for _ in range(2):
        _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1"))
    assert _completions(spool) == Counter({"A": 1})


def test_a_stop_before_its_submit_completes_nothing(spool):
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1"))
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    assert _completions(spool) == Counter()


def test_a_nested_grok_in_the_pane_never_completes_its_parents_turn(started):
    spool = started
    """A `grok` a tool starts inside the pane inherits its variable, not its turn."""
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="parent"))
    _fire(spool, "A", _payload("UserPromptSubmit", "nested", turn="child"), terminal=2)
    _fire(spool, "A", _payload("Stop", "nested", reason="end_turn", turn="child"), terminal=2)
    assert _completions(spool) == Counter()
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="parent"))
    assert _completions(spool) == Counter({"A": 1})


@pytest.mark.parametrize(
    "end",
    [
        {"event": "Stop", "reason": "shutdown"},
        {"event": "StopCancelled", "reason": "user_interrupt"},
        {"event": "StopCancelled", "reason": "permission_rejected"},
        {"event": "Stop", "reason": "end_turn"},  # no promptId
        {"event": "Stop", "reason": None, "status": "completed"},  # Cursor's word, not Grok's
        {"event": "SubagentStop", "reason": None},
    ],
)
def test_an_end_that_is_not_a_finished_parent_turn_completes_nothing_and_ends_the_turn(
    started, end
):
    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    extra = {k: v for k, v in end.items() if k not in ("event", "reason")}
    _fire(spool, "A", _payload(end["event"], "A", reason=end["reason"], **extra))
    assert _completions(spool) == Counter()
    if end["event"] != "SubagentStop":
        assert FileTurnMarkers(spool).sessions() == ()


def test_an_unmanaged_pane_records_nothing(spool):
    _fire(spool, None, _payload("UserPromptSubmit", "U", turn="t1"))
    _fire(spool, None, _payload("Stop", "U", reason="end_turn", turn="t1"))
    assert list(spool.iterdir()) == []


def test_two_panes_each_complete_only_their_own_turn(started):
    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="a1"))
    _fire(spool, "B", _payload("UserPromptSubmit", "B", turn="b1"))
    _fire(spool, "B", _payload("Stop", "B", reason="end_turn", turn="b1"))
    assert _completions(spool) == Counter({"B": 1})
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="a1"))
    assert _completions(spool) == Counter({"A": 1})


def test_a_record_drained_after_a_restart_completes_once(started):
    spool = started
    """The spool is files: a drain in a new process reads it once, and a second reads nothing."""
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1"))
    assert _completions(spool) == Counter({"A": 1})
    assert _completions(spool) == Counter()


def test_nothing_stored_carries_the_prompt_transcript_tool_or_credentials(started):
    spool = started
    secrets = {
        "prompt": "SECRET-PROMPT",
        "lastAssistantMessage": "SECRET-ANSWER",
        "last_assistant_message": "SECRET-ANSWER",
        "transcriptPath": "/home/owner/SECRET-TRANSCRIPT.jsonl",
        "transcript_path": "/home/owner/SECRET-TRANSCRIPT.jsonl",
        "toolInput": {"command": "SECRET-COMMAND"},
        "tool_input": {"command": "SECRET-COMMAND"},
        "authorization": "Bearer SECRET-TOKEN",
        "userEmail": "SECRET@example.invalid",
    }
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1", **secrets))
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1", **secrets))
    stored = b"".join(p.read_bytes() for p in spool.rglob("*") if p.is_file())
    assert b"SECRET" not in stored
    assert b"/work" not in stored
    assert _completions(spool) == Counter({"A": 1})


def test_a_turn_whose_marker_the_screen_ended_still_completes(started):
    spool = started
    """A long silent tool call can let the screen read end the marker before `Stop` arrives."""
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    FileTurnMarkers(spool).end(_id("pane-A"))
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1"))
    assert _completions(spool) == Counter({"A": 1})


def test_a_late_duplicate_after_the_next_submit_completes_nothing(started):
    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1"))
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t2"))
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1"))
    assert _completions(spool) == Counter({"A": 1})
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t2"))
    assert _completions(spool) == Counter({"A": 1})


def test_a_turn_grok_dequeued_without_a_new_submit_still_completes(started):
    spool = started
    """Grok's own queue may run a second prompt with no second `UserPromptSubmit` seen."""
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1"))
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t2"))
    assert _completions(spool) == Counter({"A": 2})


def test_a_cancelled_turn_leaves_the_next_one_to_complete(started):
    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    _fire(spool, "A", _payload("StopCancelled", "A", reason="user_interrupt", turn="t1"))
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t2"))
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t2"))
    assert _completions(spool) == Counter({"A": 1})


def test_the_installed_hook_command_records_across_a_process_boundary(started):
    spool = started
    """The real `agent-event --provider grok` process writes; a later reader drains it once."""
    import os
    import subprocess
    import sys

    environment = {**os.environ, "REMOTE_AGENTS_SESSION_ID": _id("pane-A")}
    command = [sys.executable, "-m", "remote_agents", "agent-event", "--provider", "grok"]
    for payload in (
        _payload("UserPromptSubmit", "A", turn="t1"),
        _payload("Stop", "A", reason="end_turn", turn="t1"),
    ):
        result = subprocess.run(
            [*command, "--activity-dir", str(spool)],
            input=payload,
            capture_output=True,
            env=environment,
            timeout=10,
        )
        assert result.returncode == 0 and result.stdout == b"", result.stderr
    assert _completions(spool) == Counter({"A": 1})
    assert _completions(spool) == Counter()


def test_a_child_after_the_screen_ended_the_parents_marker_never_takes_its_turns(started):
    """The screen read may end a marker mid-turn; a child's submit then holds the marker."""
    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    FileTurnMarkers(spool).end(_id("pane-A"))
    _fire(spool, "A", _payload("UserPromptSubmit", "child", turn="c1"), terminal=2)
    _fire(spool, "A", _payload("SubagentStop", "child"), terminal=2)
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1"))
    assert _completions(spool) == Counter({"A": 1})
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t2"))
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t2"))
    assert _completions(spool) == Counter({"A": 1})


def test_a_nested_grok_starting_during_the_parents_turn_does_not_take_the_pane(started):
    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    _fire(spool, "A", _payload("SessionStart", "nested", source="new"), terminal=2)
    _fire(spool, "A", _payload("UserPromptSubmit", "nested", turn="n1"), terminal=2)
    _fire(spool, "A", _payload("Stop", "nested", reason="end_turn", turn="n1"), terminal=2)
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1"))
    assert _completions(spool) == Counter({"A": 1})


def test_slash_new_moves_the_pane_to_its_new_conversation(started):
    """Measured on 2.0.13: `/new` fires `SessionStart` (`source: new`) with a new session id."""
    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1"))
    _fire(spool, "A", _payload("SessionStart", "A-new", source="new"))
    _fire(spool, "A", _payload("UserPromptSubmit", "A-new", turn="t2"))
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t9"))
    _fire(spool, "A", _payload("Stop", "A-new", reason="end_turn", turn="t2"))
    assert _completions(spool) == Counter({"A": 2})


def test_the_next_conversation_takes_the_session_and_a_nested_grok_does_not(started):
    """After an interrupted turn, `/new` moves the conversation on the same terminal."""
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks

    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"), terminal=1)
    # No Stop: the old conversation still holds the marker.
    _fire(spool, "A", _payload("SessionStart", "A-new", source="new"), terminal=1)
    markers = FileTurnMarkers(spool)
    marks = FileConversationMarks(spool)
    assert markers.owner(_id("pane-A")) is None, "the stale marker was ended by /new"
    assert marks.latest(_id("pane-A")) == _id("A-new"), "a restart right after /new resumes it"
    _fire(spool, "A", _payload("UserPromptSubmit", "A-new", turn="t2"), terminal=1)
    assert markers.owner(_id("pane-A")) == _id("A-new")
    assert marks.latest(_id("pane-A")) == _id("A-new")

    # A grok started by a command has another terminal session, so it takes neither.
    _fire(spool, "A", _payload("UserPromptSubmit", "nested", turn="n1"), terminal=2)
    assert markers.owner(_id("pane-A")) == _id("A-new")
    assert marks.latest(_id("pane-A")) == _id("A-new")


def test_a_helper_subagent_in_the_pane_is_ignored(started):
    """Grok's helper subagent shares the pane's terminal session but is marked in its payload."""
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks

    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"), terminal=1)
    marker = _payload(
        "UserPromptSubmit", "A-helper", turn="h1", subagentType="general", agent_type="general"
    )
    _fire(spool, "A", marker, terminal=1)
    assert FileTurnMarkers(spool).owner(_id("pane-A")) == _id("A")
    assert FileConversationMarks(spool).latest(_id("pane-A")) == _id("A")
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1"))
    assert _completions(spool) == Counter({"A": 1})


def test_an_oversized_owner_prompt_keeps_the_marker_terminal_and_new_moves_it(started):
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks

    spool = started
    huge = _payload("UserPromptSubmit", "A", turn="t1", prompt="x" * 40_000)
    assert len(huge) > 32_768
    _fire(spool, "A", huge, terminal=1)
    markers, marks = FileTurnMarkers(spool), FileConversationMarks(spool)
    assert markers.owner(_id("pane-A")) == _id("A")
    assert markers.ran_in(_id("pane-A")) == 1
    _fire(spool, "A", _payload("SessionStart", "A-new", source="new"), terminal=1)
    assert markers.owner(_id("pane-A")) is None
    assert marks.latest(_id("pane-A")) == _id("A-new")


def test_an_oversized_owner_prompt_keeps_last_owner_terminal_without_a_mark(spool):
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks

    # No SessionStart: the normal prompt starts a marker but leaves no conversation mark.
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"), terminal=1)
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t2", prompt="x" * 40_000), terminal=1)
    markers = FileTurnMarkers(spool)
    assert markers.owner(_id("pane-A")) == _id("A")
    assert markers.ran_in(_id("pane-A")) == 1
    assert FileConversationMarks(spool).latest(_id("pane-A")) is None
    _fire(spool, "A", _payload("SessionStart", "A-new", source="new"), terminal=1)
    assert markers.owner(_id("pane-A")) is None
    assert FileConversationMarks(spool).latest(_id("pane-A")) == _id("A-new")


def test_an_oversized_helper_after_marker_ended_cannot_claim_the_marker(started):
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks

    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"), terminal=1)
    FileTurnMarkers(spool).end(_id("pane-A"))
    huge = _payload(
        "UserPromptSubmit",
        "A-helper",
        turn="h1",
        subagentType="general",
        agent_type="general",
        prompt="x" * 40_000,
    )
    _fire(spool, "A", huge, terminal=1)
    assert FileTurnMarkers(spool).owner(_id("pane-A")) is None
    assert FileConversationMarks(spool).latest(_id("pane-A")) == _id("A")


def test_an_oversized_helper_submit_cannot_take_the_parents_marker_or_mark(started):
    """The prefix recovery drops the subagent fields, so a recovered submit never takes over."""
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks

    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"), terminal=1)
    huge = _payload(
        "UserPromptSubmit",
        "A-helper",
        turn="h1",
        subagentType="general",
        agent_type="general",
        prompt="x" * 40_000,
    )
    assert len(huge) > 32_768
    _fire(spool, "A", huge, terminal=1)
    assert FileTurnMarkers(spool).owner(_id("pane-A")) == _id("A")
    assert FileConversationMarks(spool).latest(_id("pane-A")) == _id("A")
    _fire(spool, "A", _payload("Stop", "A", reason="end_turn", turn="t1"))
    assert _completions(spool) == Counter({"A": 1})


def _measured_stop(session: str, turn: str, answer: str) -> bytes:
    """A `Stop` in the key order Grok 2.0.13 sent on 2026-12-08: the long answer comes before
    the snake-case names."""
    sid = _id(session)
    pairs = [
        ("hookEventName", "stop"),
        ("sessionId", sid),
        ("cwd", "/work"),
        ("workspaceRoot", "/work"),
        ("timestamp", "2026-12-08T07:20:00Z"),
        ("transcriptPath", "/home/owner/.grok/sessions/x.jsonl"),
        ("promptId", _id("prompt-" + turn)),
        ("permissionMode", "default"),
        ("reason", "end_turn"),
        ("stopHookActive", False),
        ("lastAssistantMessage", answer),
        ("backgroundTasks", []),
        ("sessionCrons", []),
        ("hook_event_name", "Stop"),
        ("session_id", sid),
        ("transcript_path", "/home/owner/.grok/sessions/x.jsonl"),
        ("permission_mode", "default"),
        ("stop_hook_active", False),
        ("last_assistant_message", answer),
    ]
    return ("{" + ",".join(f"{json.dumps(k)}:{json.dumps(v)}" for k, v in pairs) + "}").encode()


def test_a_stop_whose_answer_passes_the_bound_still_completes_once(started):
    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    huge = _measured_stop("A", "t1", "SECRET-ANSWER " * 4000)
    assert len(huge) > 40_000
    _fire(spool, "A", huge)
    _fire(spool, "A", huge)
    stored = b"".join(p.read_bytes() for p in spool.rglob("*") if p.is_file())
    assert b"SECRET" not in stored
    assert _completions(spool) == Counter({"A": 1})
    assert FileTurnMarkers(spool).sessions() == ()


def test_an_oversized_stop_from_a_child_completes_nothing(started):
    spool = started
    _fire(spool, "A", _payload("UserPromptSubmit", "A", turn="t1"))
    _fire(spool, "A", _measured_stop("child", "c1", "x" * 40_000))
    assert _completions(spool) == Counter()


def test_finished_turns_older_than_a_week_are_pruned_at_most_hourly(tmp_path):
    import os
    import time

    from remote_agents.adapters.agents.turn_markers import FileFinishedTurns

    spool = tmp_path / "activity"
    spool.mkdir(mode=0o700)
    turns = FileFinishedTurns(spool)
    assert turns.first("session-a", "p1")
    old = spool / "finished" / "session-a.old"
    old.touch()
    week = time.time() - 8 * 24 * 3600
    os.utime(old, (week, week))
    assert turns.first("session-a", "p2")
    assert old.exists()  # pruned an instant ago: not again within the hour
    stamp = spool / "finished" / ".pruned"
    os.utime(stamp, (week, week))
    assert turns.first("session-a", "p3")
    assert not old.exists()
    assert not turns.first("session-a", "p3")


def _screen(name: str) -> str:
    return (_FIXTURE.parent / f"{name}.txt").read_text(encoding="utf-8")


def test_a_helpers_card_has_one_mark_while_it_stands() -> None:
    from remote_agents.adapters.agents.cursor.ask_answer import standing_card

    card = _screen("helper_card_100")
    mark = standing_card(card)
    assert mark is not None and len(mark) == 64
    assert "hostname" not in mark
    assert standing_card(_screen("helper_card_later_100")) == mark
    assert standing_card(card.replace("made.txt", "next.txt")) != mark


@pytest.mark.parametrize(
    "name",
    (
        "permission_card_command_100",
        "permission_card_unfocused_100",
        "signed_in_plan_approval_100",
        "signed_in_idle_100",
        "signed_in_busy_100",
    ),
)
def test_no_other_screen_has_a_mark(name: str) -> None:
    from remote_agents.adapters.agents.cursor.ask_answer import standing_card

    assert standing_card(_screen(name)) is None


def test_a_helpers_card_drawn_in_part_has_none() -> None:
    """The rest of a long command is not on the screen, and may be another one."""
    from remote_agents.adapters.agents.cursor.ask_answer import standing_card

    whole = _screen("helper_card_100")
    row = next(row for row in whole.split("\n") if "always-approve leaves" in row)
    assert standing_card(whole.replace(row, "  ┃  … Ctrl+F to expand")) is None
