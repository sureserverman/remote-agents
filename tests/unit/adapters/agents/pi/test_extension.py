"""The extension Pi loads, run by node on the events Stage 1 saved from the real Pi."""

from __future__ import annotations

import json
import os
import signal
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pi_extension import SECRET, SESSION, Run, run_extension, saved
from process_state import reaped

from remote_agents.adapters.agents.activity_spool import MAXIMUM_PAYLOAD_BYTES
from remote_agents.adapters.agents.current_steps import FileCurrentSteps
from remote_agents.adapters.agents.pi import extension
from remote_agents.adapters.agents.pi.extension import (
    EXTENSION_MARKER,
    EXTENSION_VERSION,
    MESSAGE_BYTES,
    extension_source,
)

pytestmark = pytest.mark.requires_node

ANSWER = "The stand-in model answered."


def _turn(end: str) -> list[dict]:
    return [saved("agent_start"), saved(end), saved("agent_settled")]


def test_it_begins_with_the_line_that_says_whose_it_is() -> None:
    assert extension_source(["python"]).startswith(EXTENSION_MARKER)


def test_it_listens_to_twelve_events_and_no_other(tmp_path: Path) -> None:
    assert run_extension(tmp_path, []).subscribed == [
        "agent_end",
        "agent_settled",
        "agent_start",
        "message_start",
        "model_select",
        "session_compact",
        "session_shutdown",
        "session_start",
        "session_tree",
        "tool_execution_end",
        "tool_execution_start",
        "turn_end",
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
        left = [pid for pid in pids if not reaped(pid, within=2)]
        for pid in left:
            os.kill(pid, signal.SIGKILL)

    assert len(pids) == 2
    assert left == []
    assert ran.returned == ["nothing"] * 3
    assert ran.milliseconds < 1000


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


TOKEN = "0123456789abcdef0123456789abcdef"
STARTED = saved("session_start_startup")
LOOK = {"wait": 700, "look": True}
"""Long enough for a few of the extension's own looks."""


def _shutdown() -> dict:
    return STARTED | {"event": {"type": "session_shutdown", "reason": "quit"}}


def _message(text: str = "hello\nthere", *, token: str = TOKEN, **more: object) -> dict:
    return {"put": {"name": f"{token}.msg", "text": text, **more}}


def _with_inbox(tmp_path: Path, *steps: dict, **options: object) -> Run:
    inbox = tmp_path / "inbox"
    inbox.mkdir(mode=0o700, exist_ok=True)
    return run_extension(tmp_path, list(steps), inbox=inbox, **options)


def test_the_inbox_is_ready_from_the_start_of_a_session_to_its_end(tmp_path: Path) -> None:
    ran = _with_inbox(tmp_path, STARTED, LOOK, _shutdown(), LOOK)

    (name,) = ran.looks[0]
    ready = json.loads(ran.looks[0][name])
    assert name == "ready"
    assert set(ready) == {"pid", "version"} and ready["version"] == EXTENSION_VERSION
    assert ran.looks[1] == {}
    assert ran.returned == ["nothing"] * 2


def test_a_message_is_handed_to_pi_once_and_with_no_options(tmp_path: Path) -> None:
    ran = _with_inbox(tmp_path, STARTED, _message(), LOOK, LOOK)

    assert ran.sent == [["hello\nthere"]]
    assert ran.looks[0].keys() == {"ready", f"{TOKEN}.done"}, "the text is still on the disk"
    assert ran.looks[0][f"{TOKEN}.done"] == "sent"
    assert set(ran.returned) == {"nothing"}


def test_a_message_pi_did_not_take_is_not_called_sent(tmp_path: Path) -> None:
    """Pi's call answers nothing, and a refusal (no login, a compaction) is told to nobody."""
    ran = _with_inbox(tmp_path, STARTED, {"refuses": True}, _message(), LOOK)

    assert ran.sent == [["hello\nthere"]]
    assert ran.looks[0].keys() == {"ready"}


def test_what_the_owner_types_meanwhile_is_not_taken_for_the_message(tmp_path: Path) -> None:
    typed = {"role": "user", "content": [{"type": "text", "text": "another"}]}
    owner = STARTED | {"event": {"type": "message_start", "message": typed}}

    ran = _with_inbox(tmp_path, STARTED, {"refuses": True}, _message(), {"wait": 700}, owner, LOOK)

    assert ran.looks[0].keys() == {"ready"}


def test_a_message_that_finds_pi_at_work_is_answered_busy_and_not_sent(tmp_path: Path) -> None:
    ran = _with_inbox(tmp_path, STARTED, {"idle": False}, _message(), LOOK)

    assert ran.sent == []
    assert ran.looks[0][f"{TOKEN}.done"] == "busy"


def test_a_second_message_waits_for_the_first(tmp_path: Path) -> None:
    """Pi still says it is idle right after it was given one."""
    other = "f" * 32
    first = _message("one", token="0" * 32)

    ran = _with_inbox(
        tmp_path,
        STARTED,
        {"refuses": True},
        first,
        {"wait": 700},
        _message("two", token=other),
        LOOK,
    )

    assert ran.sent == [["one"]]
    assert ran.looks[0][f"{other}.done"] == "busy"


def _steer(text: str = "hello\nthere", *, token: str = TOKEN) -> dict:
    return {"put": {"name": f"{token}.steer", "text": text}}


AS_A_STEER = {"deliverAs": "steer"}


def test_a_message_for_the_running_turn_is_handed_over_as_one(tmp_path: Path) -> None:
    ran = _with_inbox(tmp_path, STARTED, {"turn": True}, _steer(), LOOK, LOOK)

    assert ran.sent == [["hello\nthere", AS_A_STEER]]
    assert ran.looks[0].keys() == {"ready", f"{TOKEN}.done"}, "the text is still on the disk"
    assert ran.looks[0][f"{TOKEN}.done"] == "sent", "it waits in Pi, which may be for minutes"
    assert set(ran.returned) == {"nothing"}


def test_one_the_turn_takes_at_once_is_sent_too(tmp_path: Path) -> None:
    """It never waits, so only Pi's word of it tells."""
    ran = _with_inbox(tmp_path, STARTED, {"turn": True, "atOnce": True}, _steer(), LOOK)

    assert ran.looks[0][f"{TOKEN}.done"] == "sent"


def test_an_idle_pi_is_not_given_a_message_for_a_turn(tmp_path: Path) -> None:
    """Pi would start a turn with it, which nobody asked for here."""
    ran = _with_inbox(tmp_path, STARTED, _steer(), LOOK)

    assert ran.sent == []
    assert ran.looks[0][f"{TOKEN}.done"] == "idle"


@pytest.mark.parametrize("state", [{"idle": False}, {"turn": "aborted"}])
def test_work_that_is_no_running_turn_takes_none(tmp_path: Path, state: dict) -> None:
    """A compaction, which refuses it, and a turn that is being interrupted."""
    ran = _with_inbox(tmp_path, STARTED, state, _steer(), LOOK)

    assert ran.sent == []
    assert ran.looks[0][f"{TOKEN}.done"] == "busy"


def test_a_message_for_the_turn_that_pi_did_not_take_is_not_called_sent(tmp_path: Path) -> None:
    ran = _with_inbox(tmp_path, STARTED, {"turn": True, "refuses": True}, _steer(), LOOK)

    assert ran.sent == [["hello\nthere", AS_A_STEER]]
    assert ran.looks[0].keys() == {"ready"}


@pytest.mark.parametrize(
    "how",
    [
        {"mode": 0o644},
        {"link": True},
        {"folder": True},
        {"text": "x" * (MESSAGE_BYTES + 1)},
        {"age": 60},
    ],
    ids=["others may read it", "a link", "a folder", "too long", "nobody waits for it"],
)
def test_a_file_the_service_would_not_write_is_never_sent(tmp_path: Path, how: dict) -> None:
    if "link" in how:
        how = {"link": str(tmp_path / "elsewhere")}

    ran = _with_inbox(tmp_path, STARTED, _message(**how), LOOK)

    assert ran.sent == []
    assert ran.looks[0] == {"ready": ran.looks[0]["ready"], f"{TOKEN}.done": "failed"}


def test_a_file_of_another_name_is_left_alone(tmp_path: Path) -> None:
    ran = _with_inbox(tmp_path, STARTED, {"put": {"name": "x.msg", "text": "no"}}, LOOK)

    assert ran.sent == [] and ran.looks[0].keys() == {"ready", "x.msg"}


def test_a_message_that_waits_through_a_reload_is_taken_once(tmp_path: Path) -> None:
    ran = _with_inbox(
        tmp_path, STARTED, _shutdown(), _message(), STARTED | {"reload": True}, LOOK, LOOK
    )

    assert ran.sent == [["hello\nthere"]]
    assert ran.looks[1][f"{TOKEN}.done"] == "sent"


@pytest.mark.parametrize(("session", "mode"), [(None, "tui"), ("sess-pi", "print")])
def test_a_pi_that_is_not_the_pane_s_own_opens_no_inbox(
    tmp_path: Path, session: str | None, mode: str
) -> None:
    started = STARTED | {"context": STARTED["context"] | {"mode": mode}}

    ran = _with_inbox(tmp_path, started, _message(), LOOK, session_id=session)

    assert ran.sent == [] and ran.looks[0].keys() == {f"{TOKEN}.msg"}


def test_a_second_pi_in_the_pane_leaves_the_inbox_to_the_first(tmp_path: Path) -> None:
    """One started from inside the session has its variables, and its own conversation."""
    (tmp_path / "inbox").mkdir(mode=0o700)
    first = json.dumps({"pid": os.getpid(), "version": EXTENSION_VERSION})
    (tmp_path / "inbox" / "ready").write_text(first, encoding="utf-8")

    ran = _with_inbox(tmp_path, STARTED, _message(), LOOK, _shutdown(), LOOK)

    assert ran.sent == [] and ran.looks[1]["ready"] == first


def test_the_mark_of_a_pi_that_is_gone_is_replaced(tmp_path: Path) -> None:
    (tmp_path / "inbox").mkdir(mode=0o700)
    (tmp_path / "inbox" / "ready").write_text('{"pid": 4194999, "version": "x"}', encoding="utf-8")

    ran = _with_inbox(tmp_path, STARTED, LOOK)

    assert json.loads(ran.looks[0]["ready"])["version"] == EXTENSION_VERSION


def _uses(tokens: object, window: object = 128_000) -> dict:
    """What Pi 1.12.0 answers of its context from here on, with more than may be written."""
    said = {"tokens": tokens, "contextWindow": window, "percent": 1.0, "model": SECRET}
    return {"usage": said}


def _happens(name: str) -> dict:
    return STARTED | {"event": {"type": name}}


SEEN = {"look": True}


def test_how_full_the_conversation_is_stands_beside_the_mark(tmp_path: Path) -> None:
    ran = _with_inbox(
        tmp_path, _uses(0), STARTED, SEEN, _uses(1280), *_turn("agent_end_stop"), SEEN
    )

    first, settled = ran.looks
    assert first.keys() == settled.keys() == {"ready", "context"}
    assert json.loads(first["context"]) == {"tokens": 0, "window": 128_000}
    assert json.loads(settled["context"]) == {"tokens": 1280, "window": 128_000}
    assert set(ran.returned) == {"nothing"}


@pytest.mark.parametrize("event", ["turn_end", "session_compact", "session_tree", "model_select"])
def test_it_follows_what_changes_the_figure_with_no_turn_ending(tmp_path: Path, event: str) -> None:
    """A long turn's steps, `/compact`, `/tree` and `/model`: Pi's footer moves at each."""
    ran = _with_inbox(tmp_path, _uses(1280), STARTED, _uses(700, 64_000), _happens(event), SEEN)

    assert json.loads(ran.looks[0]["context"]) == {"tokens": 700, "window": 64_000}


@pytest.mark.parametrize(
    "answer",
    [
        {"usage": None},
        {"usage": "throws"},
        _uses(None),
        _uses("1280"),
        _uses(12.5),
        _uses(1280, SECRET),
    ],
    ids=["no model", "an error", "just compacted", "words", "a fraction", "no window"],
)
def test_a_figure_pi_does_not_state_leaves_none_behind(tmp_path: Path, answer: dict) -> None:
    ran = _with_inbox(
        tmp_path, _uses(1280), STARTED, SEEN, answer, _happens("session_compact"), SEEN
    )

    assert ran.looks[0].keys() == {"ready", "context"}
    assert ran.looks[1].keys() == {"ready"}
    assert ran.returned == ["nothing"] * 2


def _used(read: object, written: int, dollars: float, **more: object) -> dict:
    """One request as Pi 1.12.0 accounts for it, with the cache it read and a model's name."""
    cost = {"input": 9, "output": 9, "total": dollars}
    counts = {"input": read, "output": written, "cacheRead": 5_000, "cacheWrite": 0, "cost": cost}
    return counts | {"totalTokens": 9_999, "model": SECRET} | more


def _said(role: str, usage: dict | None = None) -> dict:
    content = [{"type": "text", "text": SECRET}]
    message = {"role": role, "content": content} | ({} if usage is None else {"usage": usage})
    return {"type": "message", "id": SECRET, "message": message}


#: One of each kind that Pi's own `/session` counts, and two that it does not.
ENTRIES = [
    {"type": "model_change", "modelId": SECRET},
    _said("user"),
    _said("assistant", _used(1_000, 100, 0.5, cacheWrite=7)),
    _said("toolResult", _used(200, 20, 0.25)),
    _said("toolResult"),
    {"type": "usage", "usage": _used(30, 3, 0.125)},
    {"type": "compaction", "summary": SECRET, "usage": _used(4, 1, 0.0625)},
    {"type": "branch_summary", "summary": SECRET, "usage": _used(1, 1, 0.0625)},
    {"type": "compaction", "summary": SECRET},
]
SPENT = {"input": 1_242, "output": 125, "cost": 1.0}


def test_what_the_conversation_used_stands_beside_how_full_it_is(tmp_path: Path) -> None:
    ran = _with_inbox(tmp_path, _uses(1280), {"entries": ENTRIES}, STARTED, SEEN)

    assert json.loads(ran.looks[0]["context"]) == {"tokens": 1280, "window": 128_000} | SPENT


def test_the_totals_are_added_up_anew_at_each_step(tmp_path: Path) -> None:
    """A running count would count twice what a reload or an older conversation brings back."""
    again = [_happens("turn_end"), _happens("turn_end"), SEEN]
    more = {"entries": [*ENTRIES, _said("assistant", _used(8, 5, 1.0))]}
    ran = _with_inbox(tmp_path, {"entries": ENTRIES}, STARTED, *again, more, *again)

    assert [json.loads(look["context"]) for look in ran.looks] == [
        SPENT,
        {"input": 1_250, "output": 130, "cost": 2.0},
    ]


def test_what_was_used_stays_when_pi_states_no_context(tmp_path: Path) -> None:
    """After `/compact` Pi states no figure until its next answer, and the use is not undone."""
    compacted = [_uses(None), _happens("session_compact"), SEEN]
    ran = _with_inbox(tmp_path, _uses(1280), {"entries": ENTRIES}, STARTED, *compacted)

    assert json.loads(ran.looks[0]["context"]) == SPENT
    assert set(ran.returned) == {"nothing"}


@pytest.mark.parametrize(
    "entries",
    [
        "throws",
        [],
        [None],
        [_said("assistant", _used(SECRET, 1, 0.5))],
        [_said("assistant", _used(1.5, 1, 0.5))],
        [_said("assistant", {"input": 1})],
        [_said("assistant", _used(0, 0, 0))],
    ],
    ids=["an error", "a new one", "no entry", "words", "a fraction", "parts", "nothing used"],
)
def test_totals_that_are_no_numbers_cost_the_totals_alone(tmp_path: Path, entries: object) -> None:
    ran = _with_inbox(tmp_path, _uses(1280), {"entries": entries}, STARTED, SEEN)

    assert json.loads(ran.looks[0]["context"]) == {"tokens": 1280, "window": 128_000}


def test_the_figure_goes_with_the_session(tmp_path: Path) -> None:
    ran = _with_inbox(tmp_path, _uses(1280), STARTED, _shutdown(), SEEN)

    assert ran.looks == [{}]


def test_a_second_pi_in_the_pane_leaves_the_figure_to_the_first(tmp_path: Path) -> None:
    (tmp_path / "inbox").mkdir(mode=0o700)
    first = json.dumps({"pid": os.getpid(), "version": EXTENSION_VERSION})
    (tmp_path / "inbox" / "ready").write_text(first, encoding="utf-8")

    ran = _with_inbox(tmp_path, _uses(1280), STARTED, *_turn("agent_end_stop"), SEEN)

    assert ran.looks[0].keys() == {"ready"}


def test_without_an_inbox_it_still_reports(tmp_path: Path) -> None:
    ran = run_extension(tmp_path, [STARTED, *_turn("agent_end_stop"), _shutdown()])

    assert [report["hook_event_name"] for report in ran.reports] == ["agent_start", "agent_settled"]


def test_its_version_is_the_same_for_every_command() -> None:
    line = f'const VERSION = "{EXTENSION_VERSION}";'

    assert line in extension_source(["python"]) and line in extension_source(["another"])


@pytest.mark.parametrize("name", ["MESSAGE_BYTES", "MESSAGE_SECONDS", "_SOURCE"])
def test_its_version_changes_with_all_that_the_two_sides_agree_on(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    changed = getattr(extension, name) * 2
    monkeypatch.setattr(extension, name, changed)

    assert extension.extension_version() != EXTENSION_VERSION


# --- what the session does now (docs/acceptance-pi-live-steps.md) -------------------------------

DOING = {"doing": True}
PRIVATE = {"content": "secret-text", "edits": [{"newText": "secret-text"}], "code": "secret-text"}


def _call(tool: str, call: str = "call_0", **args: object) -> dict:
    """A tool as it starts, in its measured shape; `args` is the model's own and unchecked."""
    event = {"type": "tool_execution_start", "toolCallId": call, "toolName": tool}
    return STARTED | {"event": event | {"args": PRIVATE | args}}


def _over(call: str = "call_0", *, error: bool = False) -> dict:
    event = {"type": "tool_execution_end", "toolCallId": call, "toolName": "bash"}
    said = {"result": {"content": [{"type": "text", "text": "secret-text"}]}, "isError": error}
    return STARTED | {"event": event | said}


def _doing(tmp_path: Path, *steps: dict, **options: object) -> list[tuple[str, str, str] | None]:
    """What a page reads at each look: the step's kind, its text and its call."""
    inbox = tmp_path / "activity" / "pi-inbox" / SESSION
    inbox.mkdir(parents=True, mode=0o700, exist_ok=True)
    ran = run_extension(tmp_path, [STARTED, *steps], inbox=inbox, **options)
    assert set(ran.returned) == {"nothing"}
    assert "secret-text" not in json.dumps([ran.reports, ran.steps, ran.looks])
    read: list[tuple[str, str, str] | None] = []
    for number, found in enumerate(ran.steps):
        folder = tmp_path / f"look-{number}" / "steps"
        folder.mkdir(parents=True)
        assert found.keys() <= {SESSION}, "something else was left in the folder"
        for name, (mode, text) in found.items():
            assert mode == 0o600 and len(text) < 2048
            (folder / name).write_text(text, encoding="utf-8")
            (folder / name).chmod(0o600)
        work = FileCurrentSteps(folder.parent).read(SESSION)
        step = None if work is None else work.step
        if step is not None:
            assert abs(datetime.now(UTC) - step.began_at) < timedelta(minutes=2)
        read.append(None if step is None else (step.kind.value, step.text, step.call))
    return read


@pytest.mark.parametrize(
    ("tool", "args", "kind", "text"),
    [
        ("bash", {"command": "make test"}, "command", "make test"),
        ("bash", {"command": "cat <<E\n\x1b[31mred\nE"}, "command", "cat <<E red E"),
        ("bash", {"command": "x" * 300_000}, "command", "x" * 159 + "…"),
        ("bash", {"command": "\x01" * 159 + "y"}, "command", "y"),
        ("bash", {"cmd": "secret-text"}, "command", ""),
        ("bash", {"command": ["secret-text"]}, "command", ""),
        ("edit", {"path": "/work/src/service.py"}, "file", "service.py"),
        ("write", {"path": "notes.txt"}, "file", "notes.txt"),
        ("write", {"path": "/long" * 60 + "/notes.txt"}, "file", "notes.txt"),
        ("write", {"path": ["secret-text"]}, "file", ""),
        ("write", {"file_path": "secret-text"}, "file", ""),
        ("read", {"path": "/work/secret-text"}, "tool", "read"),
        ("codemode", {}, "tool", "codemode"),
    ],
)
def test_a_tool_is_the_sessions_step_until_it_ends(
    tmp_path: Path, tool: str, args: dict, kind: str, text: str
) -> None:
    seen = _doing(tmp_path, _call(tool, **args), DOING, _over(), DOING)

    assert seen == [(kind, text, "call_0"), None]


def test_a_tools_end_takes_its_own_step_and_no_newer_one(tmp_path: Path) -> None:
    one, two = _call("bash", "a", command="one"), _call("bash", "b", command="two")

    seen = _doing(tmp_path, one, two, DOING, _over("a"), DOING, _over("b", error=True), DOING)
    other = _doing(tmp_path / "other", one, two, _over("b"), DOING, _over("a"), DOING)

    assert seen == [("command", "two", "b"), ("command", "two", "b"), None]
    assert other == [("command", "one", "a"), None]


@pytest.mark.parametrize("ends", ["agent_settled", "agent_start", "session_shutdown"])
def test_no_step_outlives_its_turn_or_its_session(tmp_path: Path, ends: str) -> None:
    end = _shutdown() if ends == "session_shutdown" else saved(ends)
    late = _over("another")

    assert _doing(tmp_path, _call("bash", command="sleep 9"), end, DOING, late, DOING) == [
        None,
        None,
    ]


def test_a_session_begins_without_what_a_killed_pi_left(tmp_path: Path) -> None:
    left = tmp_path / "activity" / "steps"
    left.mkdir(parents=True, mode=0o700)
    (left / SESSION).write_text('{"step": 1}', encoding="utf-8")

    assert _doing(tmp_path, DOING) == [None]
    assert not (left / SESSION).exists()


def test_a_pi_that_has_no_inbox_writes_no_step(tmp_path: Path) -> None:
    """One the owner or the model started inside the session has the session's variables too."""
    inbox = tmp_path / "activity" / "pi-inbox" / SESSION
    inbox.mkdir(parents=True, mode=0o700)
    another = json.dumps({"pid": os.getpid(), "version": "x"})
    (inbox / "ready").write_text(another, encoding="utf-8")

    assert _doing(tmp_path, _call("bash", command="ls"), DOING, _over(), DOING) == [None, None]


@pytest.mark.parametrize("stands", ["link", "file"])
def test_a_folder_of_steps_that_is_none_of_ours_costs_the_step_alone(
    tmp_path: Path, stands: str
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / SESSION).write_text("the owner's", encoding="utf-8")
    (tmp_path / "activity").mkdir(mode=0o700)
    folder = tmp_path / "activity" / "steps"
    if stands == "link":
        folder.symlink_to(elsewhere)
    else:
        folder.write_text("a file", encoding="utf-8")

    _doing(tmp_path, _call("bash", command="ls"), _over(), saved("agent_settled"))

    assert [each.name for each in elsewhere.iterdir()] == [SESSION]
    assert (elsewhere / SESSION).read_text(encoding="utf-8") == "the owner's"


@pytest.mark.parametrize(
    "event",
    [
        {"type": "tool_execution_start"},
        {"type": "tool_execution_start", "toolCallId": 7, "toolName": "bash", "args": None},
        {"type": "tool_execution_start", "toolCallId": "c", "toolName": ["bash"], "args": "x"},
        {"type": "tool_execution_end"},
    ],
)
def test_a_tool_it_cannot_read_raises_nothing_and_costs_no_report(
    tmp_path: Path, event: dict
) -> None:
    ran = run_extension(tmp_path, [STARTED, STARTED | {"event": event}, saved("agent_settled")])

    assert set(ran.returned) == {"nothing"}
    assert [report["reason"] for report in ran.reports] == ["finished"]


def test_twenty_tools_do_not_hold_pi_up(tmp_path: Path) -> None:
    """Pi waits for the handler before it runs the tool (0.12 ms a write, measured)."""
    turn = [each for _ in range(20) for each in (_call("bash", command="true"), _over())]
    inbox = tmp_path / "activity" / "pi-inbox" / SESSION
    inbox.mkdir(parents=True, mode=0o700)

    ran = run_extension(tmp_path, [STARTED, *turn], inbox=inbox)

    assert ran.reports == [], "a process was started for a step"
    assert ran.milliseconds < 400
