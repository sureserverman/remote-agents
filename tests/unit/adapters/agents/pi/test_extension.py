"""The extension Pi loads, run by node on the events Stage 1 saved from the real Pi."""

from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path

import pytest
from pi_extension import run_extension, saved

from remote_agents.adapters.agents.activity_spool import MAXIMUM_PAYLOAD_BYTES
from remote_agents.adapters.agents.pi.extension import EXTENSION_MARKER, extension_source

pytestmark = pytest.mark.requires_node

ANSWER = "The stand-in model answered."


def _turn(end: str) -> list[dict]:
    return [saved("agent_start"), saved(end), saved("agent_settled")]


def test_it_begins_with_the_line_that_says_whose_it_is() -> None:
    assert extension_source(["python"]).startswith(EXTENSION_MARKER)


def test_it_listens_to_four_events_and_no_other(tmp_path: Path) -> None:
    assert run_extension(tmp_path, []).subscribed == [
        "agent_end",
        "agent_settled",
        "agent_start",
        "session_start",
    ]


def test_a_turn_is_reported_as_started_and_then_finished_with_its_last_words(
    tmp_path: Path,
) -> None:
    session = saved("agent_settled")["context"]["session_id"]

    assert run_extension(tmp_path, _turn("agent_end_stop")).reports == [
        {"hook_event_name": "agent_start", "session_id": session},
        {
            "hook_event_name": "agent_settled",
            "session_id": session,
            "reason": "finished",
            "detail": ANSWER,
        },
    ]


@pytest.mark.parametrize(
    ("end", "reason"),
    [
        ("agent_end_after_a_command", "finished"),
        ("agent_end_with_queued_messages", "finished"),
        ("agent_end_length", "finished"),
        ("agent_end_error", "failed"),
        ("agent_end_aborted", "interrupted"),
        ("agent_end_command_aborted", "interrupted"),
    ],
)
def test_how_a_turn_ended_is_told_with_its_end(tmp_path: Path, end: str, reason: str) -> None:
    _, settled = run_extension(tmp_path, _turn(end)).reports

    assert settled["reason"] == reason
    assert ("detail" in settled) == (reason == "finished"), "only an answer has last words"


def test_a_turn_that_failed_and_was_tried_again_ends_as_its_last_try_did(tmp_path: Path) -> None:
    steps = [
        saved("agent_start"),
        saved("agent_end_error"),
        saved("agent_start"),
        saved("agent_end_stop"),
        saved("agent_settled"),
    ]

    reports = run_extension(tmp_path, steps).reports

    assert [report.get("reason") for report in reports] == [None, None, "finished"]


def test_the_end_of_one_turn_is_not_told_again_for_the_next(tmp_path: Path) -> None:
    steps = [*_turn("agent_end_aborted"), saved("agent_start"), saved("agent_settled")]

    assert run_extension(tmp_path, steps).reports[-1]["reason"] == "finished"


def test_a_conversation_is_named_at_its_start_only_once_pi_can_resume_it(tmp_path: Path) -> None:
    written = tmp_path / "session.jsonl"
    written.touch()
    steps = [
        saved("session_start_new", session_file=tmp_path / "not-yet.jsonl"),
        saved("session_start_startup"),
        saved("session_start_resume", session_file=written),
    ]

    assert run_extension(tmp_path, steps).reports == [
        {"hook_event_name": "session_start", "session_id": steps[2]["context"]["session_id"]}
    ]


@pytest.mark.parametrize("mode", ["print", "json", "rpc"])
def test_a_pi_that_a_command_started_inside_the_session_reports_nothing(
    tmp_path: Path, mode: str
) -> None:
    steps = _turn("agent_end_stop")
    for step in steps:
        step["context"]["mode"] = mode

    ran = run_extension(tmp_path, steps)

    assert ran.reports == []
    assert ran.returned == ["nothing"] * 3


@pytest.mark.parametrize("session_id", [None, ""])
def test_a_pi_this_service_did_not_start_reports_nothing(
    tmp_path: Path, session_id: str | None
) -> None:
    ran = run_extension(tmp_path, _turn("agent_end_stop"), session_id=session_id)

    assert ran.reports == []
    assert ran.returned == ["nothing"] * 3


def test_reports_arrive_in_order_though_the_first_is_slow_and_pi_loads_the_file_again(
    tmp_path: Path,
) -> None:
    steps = [*_turn("agent_end_stop"), saved("agent_start") | {"reload": True}]

    ran = run_extension(tmp_path, steps, first_takes=1)

    assert [report["hook_event_name"] for report in ran.reports] == [
        "agent_start",
        "agent_settled",
        "agent_start",
    ]
    assert ran.milliseconds < 900, "Pi waited for a reporting command"


@pytest.mark.parametrize(
    "command",
    [[sys.executable, "-c", "raise SystemExit(3)"], ["/nowhere/python"], [""]],
    ids=["fails", "is missing", "cannot be started"],
)
def test_a_command_that_does_not_work_costs_its_report_and_nothing_else(
    tmp_path: Path, command: list[str]
) -> None:
    ran = run_extension(tmp_path, _turn("agent_end_stop"), command=command, timeout=30)

    assert ran.returned == ["nothing"] * 3
    assert ran.milliseconds < 250


def test_a_command_that_never_ends_is_killed_and_the_next_report_is_still_tried(
    tmp_path: Path,
) -> None:
    started = tmp_path / "started"
    never = (
        "import os, signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "open(sys.argv[1], 'a').write(f'{os.getpid()}\\n'); time.sleep(300)"
    )

    try:
        ran = run_extension(
            tmp_path,
            _turn("agent_end_stop"),
            command=[sys.executable, "-c", never, str(started)],
            wait_milliseconds=2000,
            timeout=60,
        )
    finally:
        pids = [int(line) for line in started.read_text().split()] if started.exists() else []
        left = [pid for pid in pids if _runs(pid)]
        for pid in left:
            os.kill(pid, signal.SIGKILL)

    assert len(pids) == 2
    assert left == []
    assert ran.returned == ["nothing"] * 3
    assert ran.milliseconds < 1000


def _runs(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize(
    "context",
    [None, {}, {"mode": "tui"}, {"mode": "tui", "sessionManager": {}}],
)
def test_an_event_of_another_shape_raises_nothing_into_pi(
    tmp_path: Path, context: dict | None
) -> None:
    steps = [
        {"event": event, "context": context, "raw": True}
        for event in (None, {"type": "agent_end"}, {"type": "agent_settled"})
    ]

    ran = run_extension(tmp_path, steps)

    assert ran.reports == []
    assert ran.returned == ["nothing"] * 3


@pytest.mark.parametrize("messages", [None, [], [None], [{"role": "assistant", "content": 7}]])
def test_a_turn_whose_end_cannot_be_read_still_ends(tmp_path: Path, messages: object) -> None:
    steps = _turn("agent_end_stop")
    steps[1]["event"]["messages"] = messages

    ran = run_extension(tmp_path, steps)

    assert ran.returned == ["nothing"] * 3
    assert ran.reports[-1]["reason"] == "finished"
    assert "detail" not in ran.reports[-1]


@pytest.mark.parametrize("words", ["\0" * 40_000, "🥧" * 20_000], ids=["escapes", "wide"])
def test_a_long_answer_is_cut_to_what_the_spool_takes(tmp_path: Path, words: str) -> None:
    steps = _turn("agent_end_stop")
    steps[1]["event"]["messages"][-1]["content"][0]["text"] = "Done. " + words

    settled = run_extension(tmp_path, steps).reports[-1]

    assert settled["detail"].startswith("Done. ")
    assert len(json.dumps(settled)) < MAXIMUM_PAYLOAD_BYTES
