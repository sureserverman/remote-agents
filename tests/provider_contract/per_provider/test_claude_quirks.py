"""Claude's discriminating behavior, driven from the requirement-built fixtures.

Unlike Codex's, most of these fixtures were *not* rebuilt from a capture document; the
exception is `notification_agent_needs_input.json`, whose field set was captured on 2.1.296
(`docs/acceptance-2026-10-09-claude-agent-needs-input.md`, BL-048). For the rest, the field
vocabulary is the one Claude's hook licence declares -- `_RECORD`'s discriminating and detail
fields and `HOOK_LICENCE` in `src/remote_agents/adapters/agents/claude/hooks.py`, whose own
comment records the
measurement against the installed claude bundle 2.1.227 that corrected `error_type` and
`end_reason` -- together with the claude cases the shared unit suite already exercises.
Values are synthetic per GDEC-SEC-001 and every fixture is deliberately *over-filled*
with the dangerous fields (`transcript_path`, `cwd`, `prompt_id`, the provider's own
`session_id`), so a case fails if the parser widens.

The shared `tests/unit/adapters/agents/test_activity_spool.py` stays by design: it holds
the spool's generic machinery claims (private write, symlink refusal, session-id safety,
malformed and oversized payloads, name collisions) with claude cases mixed in, and
retiring it would leave those shared-machinery claims ownerless. This module owns the
*per-provider* half only: which field each claude event discriminates on, what detail
survives, and what never reaches disk.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path

import pytest

from remote_agents import step_event
from remote_agents.adapters.agents.activity_spool import _observed_event
from remote_agents.adapters.agents.claude.hooks import AGENTS_VIEW, HOOK_LICENCE, STEP_EVENTS
from remote_agents.adapters.agents.current_steps import FileCurrentSteps
from remote_agents.adapters.agents.turn_markers import (
    STEPS_DIRECTORY,
    TURNS_DIRECTORY,
    FileTurnMarkers,
)
from remote_agents.ports.agent_activity import (
    MAXIMUM_DETAIL_CHARACTERS,
    ActivityKind,
    BackgroundWork,
)
from remote_agents.ports.current_step import MAXIMUM_STEP_CHARACTERS
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE, safe_session_id
from remote_agents.production import ProductionPaths

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "claude"


def _fixture(name: str) -> dict:
    return json.loads((_FIXTURES / name).read_text(encoding="utf-8"))


def _claude(payload: dict) -> object:
    return _observed_event(
        BytesIO(json.dumps(payload).encode("utf-8")), "session", datetime.now(UTC), HOOK_LICENCE
    )


def test_a_claude_stop_carries_the_agents_own_last_line() -> None:
    """`last_assistant_message` is the allowance DEC-013 clause (2) has always granted claude."""
    observed = _claude(_fixture("stop.json"))

    assert observed is not None
    assert observed.event == "Stop"
    assert observed.reason is None
    assert observed.detail == "Ran the suite and pushed the branch."


#: One entry as Claude Code 2.1.302 wrote it, measured 2026-10-17 with `sleep 40; echo done`
#: started in the background; the values here are synthetic.
_RUNNING_SHELL = {
    "id": "b-task",
    "type": "shell",
    "status": "running",
    "description": "a secret description",
    "command": "sleep 40 && cat /home/owner/secret",
}


def test_a_stop_that_waits_on_background_work_is_recorded_as_paused() -> None:
    """A turn that ended with a shell or subagent still in flight usually wakes again when it
    reports back, so its record says `paused`, and it is told as a pause."""
    for task in (_RUNNING_SHELL, {"id": "a-task", "type": "subagent", "status": "running"}):
        observed = _claude({**_fixture("stop.json"), "background_tasks": [task]})
        assert observed is not None and observed.background is not None, observed
        assert "secret" not in json.dumps(observed.document()), observed.document()


def test_a_pause_says_how_many_shells_and_helpers_run() -> None:
    """The three kinds measured on 2.1.358 (docs/acceptance-paused-turns-claude.md)."""
    observed = _claude(_fixture("stop_background.json"))
    assert observed is not None
    assert observed.background == BackgroundWork(shells=2, helpers=1)
    assert "secret" not in json.dumps(observed.document()), observed.document()


@pytest.mark.parametrize(
    "entry",
    [
        {**_RUNNING_SHELL, "type": "monitor"},
        {**_RUNNING_SHELL, "type": "some_future_kind"},
        {**_RUNNING_SHELL, "type": ["shell"]},
        {"id": "no-type"},
        "not an entry",
    ],
)
def test_work_of_a_kind_nobody_counts_by_name_is_other_work(entry: object) -> None:
    payload = {**_fixture("stop.json"), "background_tasks": [_RUNNING_SHELL, entry]}
    observed = _claude(payload)
    assert observed is not None
    assert observed.background == BackgroundWork(shells=1, other=1)


def test_a_stop_with_nothing_in_flight_is_finished() -> None:
    observed = _claude({**_fixture("stop.json"), "background_tasks": []})
    assert observed is not None and observed.background is None


@pytest.mark.parametrize("value", [None, "shell", {"id": "b"}])
def test_a_stop_without_a_readable_list_is_finished(value: object) -> None:
    """An older Claude sends no list, so it cannot say it is waiting: its `Stop` is an end.
    A value that is not a list is read the same way."""
    payload = dict(_fixture("stop.json"))
    if value is None:
        del payload["background_tasks"]
    else:
        payload["background_tasks"] = value
    observed = _claude(payload)
    assert observed is not None and observed.background is None


def test_a_scheduled_wakeup_does_not_pause_the_stop() -> None:
    """A looping session waits on its schedule between iterations, and has finished each one."""
    cron = {"id": "c", "schedule": "*/5 * * * *", "recurring": True, "prompt": "check"}
    observed = _claude({**_fixture("stop.json"), "session_crons": [cron]})
    assert observed is not None and observed.background is None


def test_background_work_pauses_only_the_stop() -> None:
    """An ask while a shell runs in the background is still an ask."""
    payload = {
        **_fixture("notification_agent_needs_input.json"),
        "background_tasks": [_RUNNING_SHELL],
    }
    observed = _claude(payload)
    assert observed is not None and observed.background is None


@pytest.mark.parametrize(
    ("name", "event", "reason", "detail"),
    [
        ("stop_failure.json", "StopFailure", "rate_limit", None),
        (
            "notification_agent_needs_input.json",
            "Notification",
            "agent_needs_input",
            f"{AGENTS_VIEW}: {_fixture('notification_agent_needs_input.json')['message']}",
        ),
    ],
)
def test_each_claude_event_discriminates_on_its_own_field(
    name: str, event: str, reason: str, detail: str | None
) -> None:
    """The corrected vocabulary: `error`, `notification_type`, `reason` -- never `error_type`
    or `end_reason`, the two assumed names that once made `limit_reached` unreachable in
    silence (the comment on Claude's `_RECORD` carries the full account).
    """
    observed = _claude(_fixture(name))

    assert observed is not None
    assert (observed.event, observed.reason, observed.detail) == (event, reason, detail)


def test_a_claude_detail_line_is_bounded_and_single_lined() -> None:
    """One line, bounded, or nothing -- the budget both ends of the spool agree on."""
    long_message = "first line\n\tsecond   line " + "x" * MAXIMUM_DETAIL_CHARACTERS
    observed = _claude({**_fixture("stop.json"), "last_assistant_message": long_message})

    assert observed is not None
    assert observed.detail is not None
    assert len(observed.detail) == MAXIMUM_DETAIL_CHARACTERS
    assert observed.detail.startswith("first line second line x")
    assert "\n" not in observed.detail and "\t" not in observed.detail


def test_message_outranks_last_assistant_message_when_both_arrive() -> None:
    """Claude's `detail_fields` are an ordered group: `message` is the event's own wording and wins
    over the trailing assistant line if an upstream payload ever carries both.
    """
    payload = _fixture("notification_agent_needs_input.json")
    observed = _claude({**payload, "last_assistant_message": "trailing"})

    assert observed is not None
    assert observed.detail == f"{AGENTS_VIEW}: {payload['message']}"


def test_a_punctuated_reason_degrades_to_none_rather_than_reaching_disk() -> None:
    """A discriminating field is an enumerated token, not a sentence: anything outside the
    unpunctuated documented form is refused by `_plain_token`. A `Stop` still spools, degraded,
    because its meaning does not turn on its reason; a `StopFailure` whose reason is refused
    names no limit, and only says that a paused session's turn is over.
    """
    observed = _claude({**_fixture("stop.json"), "error": "rate limit: try later!"})

    assert observed is not None and observed.event == "Stop"
    assert observed.reason is None
    failed = _claude({**_fixture("stop_failure.json"), "error": "rate limit: try later!"})
    assert failed is not None and failed.reason is None
    assert (failed.kind, failed.ends_pause) == (ActivityKind.INTERRUPTED, True)


def test_an_event_claude_s_licence_does_not_list_writes_nothing() -> None:
    """Since BL-131 the licence says what an event means, so an event it does not list -- one
    added upstream, or the retired `SessionEnd` from a host that has not re-run
    `install-agent-hooks` (DEC-051) -- has no meaning and writes no record. Until then the
    drain read such records and dropped every one it had no mapping for."""
    assert _claude({**_fixture("stop.json"), "hook_event_name": "SomeFutureEvent"}) is None
    assert _claude(_fixture("session_end.json")) is None


def test_no_claude_payload_field_naming_a_path_prompt_or_foreign_id_reaches_disk() -> None:
    """The retention bound, asserted on the serialized record rather than on a field: the
    transcript path and working directory the payload carries would leak filesystem layout
    into a Telegram message, so they never leave the hook -- and neither does the
    provider's own session id or prompt id. A future field added upstream fails here
    without anyone having to predict its name.
    """
    forbidden = (
        "/home/owner/secret-project",
        "/home/owner/.claude/projects/secret-project/rollout-secret.jsonl",
        "provider-session-not-ours",
        "prompt-not-ours",
        "/home/owner/.claude/scratchpad/secret-project",
    )
    for name in (
        "stop.json",
        "stop_failure.json",
        "notification_agent_needs_input.json",
    ):
        payload = _fixture(name)
        observed = _claude(payload)
        assert observed is not None
        rendered = json.dumps(observed.document())
        for secret in forbidden:
            assert secret not in rendered, (
                f"{secret!r} reached the spool from {payload['hook_event_name']}"
            )


# --- the notification types the spool parses a message out of ------------------------------
#
# Named for what these cases actually check, which is the SPOOL's parsing, not the drain's
# routing. Since DEC-098 (2026-09-19) only `agent_needs_input` still becomes a `needs_answer`:
# `permission_prompt` left the Notification table (now in `claude/hooks.py`) because the
# `PermissionRequest` event now reports the same ask with words. Since BL-131 the spool writes
# no record for a type the table does not map, so these cases pin the mapped one.


def test_a_permission_prompt_carries_the_message_claude_sends_with_it() -> None:
    """The measured half, and the one 59 of the owner's 78 rows came from.

    `permission_prompt`'s `message` was captured live on 2026-09-06 from this project's own
    spool — "Claude needs your permission to use Bash" — four times in one session. Since
    DEC-098 its `PermissionRequest` twin carries the ask, so it means nothing, and since BL-131
    a notice that means nothing writes no record rather than one the drain drops.
    """
    assert _claude(_fixture("notification.json")) is None


def test_a_needs_input_notification_carries_the_message_claude_sends_with_it() -> None:
    """MEASURED on 2026-10-10 (`docs/acceptance-2026-10-09-claude-agent-needs-input.md`, 2.1.296).

    The `claude agents` view fires this when a background session it lists changes to blocked,
    and the payload carries `message`: `"<label> needs your input: <needs>"`. So the record's
    detail is that line. This test used to pin `detail is None`, on a deduction from 19
    detail-less rows that the capture did not bear out for this build (BL-048).
    """
    payload = _fixture("notification_agent_needs_input.json")

    observed = _claude(payload)

    assert observed is not None
    assert observed.reason == "agent_needs_input"
    assert observed.detail == f"{AGENTS_VIEW}: {payload['message']}"
    assert observed.ask is None


def test_a_mapped_notification_without_a_message_is_still_a_needs_answer() -> None:
    """The shape the old fixture pinned, kept as a shape and no longer claimed as what Claude sends.

    The 19 detail-less `needs_answer` rows of 2026-08-20 and 2026-09-06 stay unexplained: the
    measured `agent_needs_input` carries a message. Whatever produced them, a mapped notification
    with no `message` still becomes a record, its detail only the lead that says where it came
    from (BL-131) rather than invented words.
    """
    payload = {
        key: value
        for key, value in _fixture("notification_agent_needs_input.json").items()
        if key != "message"
    }

    observed = _claude(payload)

    assert observed is not None
    assert observed.reason == "agent_needs_input"
    assert observed.detail == AGENTS_VIEW, "nothing invents words the payload did not carry"


# --- what the session does now (docs/acceptance-claude-live-steps.md) ----------------------------

_RECORD = Path(__file__).resolve().parents[3] / "docs" / "acceptance-claude-live-steps.md"
_MANAGED, _CONVERSATION = "s-42", "f4020001-e712-4832-9fc8-dd28d38d5b8a"
_PRIVATE = "zq-private-words"


@pytest.fixture
def activity(tmp_path: Path) -> Path:
    """The service's folder, with a turn of the session's own Claude running."""
    directory = tmp_path / "activity"
    directory.mkdir(mode=0o700)
    FileTurnMarkers(directory).start(_MANAGED, owner=_CONVERSATION)
    return directory


def _tool_hook(activity: Path, event: str, *, session: str | None = _MANAGED, **said: object):
    """The hook as Claude runs it: the payload's measured keys, and a file's text among them."""
    payload = {
        "session_id": _CONVERSATION,
        "transcript_path": f"/home/owner/{_PRIVATE}.jsonl",
        "cwd": f"/home/owner/{_PRIVATE}",
        "prompt_id": "p-1",
        "hook_event_name": event,
    }
    return _raw_hook(activity, json.dumps(payload | said).encode(), event, session=session)


def _raw_hook(
    activity: Path, payload: bytes, event: str, *, session: str | None = _MANAGED
) -> None:
    environment = {k: v for k, v in os.environ.items() if k != SESSION_ID_VARIABLE}
    if session is not None:
        environment[SESSION_ID_VARIABLE] = session
    ran = subprocess.run(
        [
            *(sys.executable, "-I", "-m", "remote_agents.step_event"),
            *(STEP_EVENTS.get(event, event), "--activity-dir", str(activity)),
        ],
        input=payload,
        capture_output=True,
        env=environment,
        timeout=30,
    )
    assert (ran.returncode, ran.stdout, ran.stderr) == (0, b"", b""), "Claude would read this"


def _begins(activity: Path, tool: str, call: str = "toolu_1", **given: object) -> None:
    given = {"description": _PRIVATE, "old_string": _PRIVATE, "new_string": _PRIVATE} | given
    _tool_hook(activity, "PreToolUse", tool_name=tool, tool_input=given, tool_use_id=call)


def _ends(activity: Path, call: str = "toolu_1", event: str = "PostToolUse", **said: object):
    answer = {"stdout": _PRIVATE, "originalFile": _PRIVATE}
    _tool_hook(activity, event, tool_use_id=call, tool_response=answer, **said)


def _doing(activity: Path, session: str = _MANAGED) -> tuple[str, str, str] | None:
    assert _PRIVATE.encode() not in b"".join(
        path.read_bytes() for path in activity.rglob("*") if path.is_file()
    )
    work = FileCurrentSteps(activity).read(session)
    if work is None or work.step is None:
        return None
    assert abs(datetime.now(UTC) - work.step.began_at) < timedelta(minutes=1)
    return work.step.kind.value, work.step.text, work.step.call


def test_the_hooks_are_installed_because_the_record_says_they_are_cheap_enough() -> None:
    (added,) = re.findall(r"^Added per tool call: (\d+) ms$", _RECORD.read_text("utf-8"), re.M)

    assert bool(STEP_EVENTS) is (int(added) < 50)
    for event in STEP_EVENTS:
        assert event in HOOK_LICENCE.events and f"`{event}`" in _RECORD.read_text("utf-8")


@pytest.mark.parametrize(
    ("tool", "given", "step"),
    [
        ("Bash", {"command": "make test"}, ("command", "make test")),
        ("Bash", {"command": "cat <<E\n\x1b[31mred\nE"}, ("command", "cat <<E red E")),
        ("Bash", {"command": "x" * 300_000}, ("command", "x" * 159 + "…")),
        ("Bash", {"command": [_PRIVATE]}, ("command", "")),
        ("Edit", {"file_path": "/work/src/service.py"}, ("file", "service.py")),
        ("Write", {"file_path": "/work/notes.txt", "content": _PRIVATE}, ("file", "notes.txt")),
        ("Edit", {}, ("file", "")),
        ("Read", {"file_path": f"/work/{_PRIVATE}"}, ("tool", "Read")),
        ("mcp__docs__search", {"query": _PRIVATE}, ("tool", "mcp__docs__search")),
    ],
)
@pytest.mark.parametrize("end", ["PostToolUse", "PostToolUseFailure"])
def test_a_tool_is_the_sessions_step_until_it_ends(
    activity: Path, tool: str, given: dict, step: tuple[str, str], end: str
) -> None:
    _begins(activity, tool, **given)
    assert _doing(activity) == (*step, "toolu_1")
    assert (activity / STEPS_DIRECTORY / _MANAGED).stat().st_mode & 0o777 == 0o600
    assert (activity / STEPS_DIRECTORY).stat().st_mode & 0o777 == 0o700

    _ends(activity, event=end)
    assert _doing(activity) is None
    assert [path for path in (activity / STEPS_DIRECTORY).iterdir()] == []


def test_a_tools_end_takes_its_own_step_and_no_newer_one(activity: Path) -> None:
    _begins(activity, "Bash", "toolu_1", command="one")
    _begins(activity, "Bash", "toolu_2", command="two")
    _ends(activity, "toolu_1")
    assert _doing(activity) == ("command", "two", "toolu_2")


@pytest.mark.parametrize("reason", ["stop", "permission_denied"])
def test_an_interrupt_takes_the_step_away(activity: Path, reason: str) -> None:
    """After Escape or a refusal no tool event and no `Stop` comes, only this one."""
    _begins(activity, "Bash", command="sleep 60")
    _tool_hook(activity, "Interrupt", source="user", reason=reason)
    assert _doing(activity) is None


def test_a_helper_is_a_helper_at_work_and_its_own_tools_are_no_step(activity: Path) -> None:
    _begins(activity, "Agent", prompt=_PRIVATE)
    assert _doing(activity) is None, "the call that starts a helper is over at once"

    helper = {"agent_id": "a-1", "agent_type": _PRIVATE}
    _tool_hook(activity, "SubagentStart", **helper)
    assert _doing(activity) == ("helper", "", "a-1")
    tool = {"tool_name": "Bash", "tool_input": {"command": _PRIVATE}, "tool_use_id": "a-1"}
    _tool_hook(activity, "PreToolUse", **helper, **tool)
    _tool_hook(activity, "PostToolUse", **helper, **tool)
    assert _doing(activity) == ("helper", "", "a-1")

    _begins(activity, "Bash", command="make test")
    _tool_hook(activity, "SubagentStop", **helper, last_assistant_message=_PRIVATE)
    assert _doing(activity) == ("command", "make test", "toolu_1"), "a newer step stands"
    _tool_hook(activity, "SubagentStart", **helper)
    _tool_hook(activity, "SubagentStop", **helper, last_assistant_message=_PRIVATE)
    assert _doing(activity) is None


def test_no_step_is_written_once_the_turn_is_over(activity: Path) -> None:
    """A background helper goes on after the session's `Stop`."""
    FileTurnMarkers(activity).end(_MANAGED)
    _begins(activity, "Bash", command="late")
    _tool_hook(activity, "SubagentStart", agent_id="a-1")
    assert not (activity / STEPS_DIRECTORY).exists()


def test_another_claude_the_turn_started_moves_no_step(activity: Path) -> None:
    """It inherits the session's variable, and names a conversation of its own."""
    _begins(activity, "Bash", command="claude -p hello")
    theirs = {"session_id": "another", "tool_use_id": "toolu_1"}
    _tool_hook(activity, "PreToolUse", tool_name="Bash", tool_input={"command": _PRIVATE}, **theirs)
    _tool_hook(activity, "PostToolUse", **theirs)
    _tool_hook(activity, "Interrupt", **theirs)
    assert _doing(activity) == ("command", "claude -p hello", "toolu_1")


def test_grok_which_runs_claudes_hooks_too_writes_nothing(activity: Path) -> None:
    given = {"tool_name": "Bash", "tool_input": {"command": _PRIVATE}, "tool_use_id": "t"}
    _tool_hook(activity, "PreToolUse", hookEventName="pre_tool_use", **given)
    assert _doing(activity) is None


@pytest.mark.parametrize("session", [None, "", "../../elsewhere", "a" * 129, "-x", "a b", "é"])
def test_a_claude_of_nobodys_writes_nothing(activity: Path, session: str | None) -> None:
    before = sorted(activity.rglob("*"))
    given = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_use_id": "t"}
    _tool_hook(activity, "PreToolUse", session=session, **given)
    assert sorted(activity.rglob("*")) == before
    assert safe_session_id(session) is None, "the spool would have taken it"


@pytest.mark.parametrize(
    "payload",
    [b"", b"not json", b"[]", b"{}", b"\xff\xfe", b"[" * 100_000]
    + [
        json.dumps({"session_id": _CONVERSATION} | said).encode()
        for said in ({}, {"tool_name": 7, "tool_input": "x", "tool_use_id": [], "agent_id": {}})
    ],
)
@pytest.mark.parametrize("event", [*STEP_EVENTS, "a word of a later release"])
def test_a_payload_it_cannot_read_never_disturbs_claude(
    activity: Path, payload: bytes, event: str
) -> None:
    _raw_hook(activity, payload, event)


@pytest.mark.parametrize("stands", ["link", "file"])
def test_a_folder_of_steps_that_is_none_of_ours_is_left_alone(
    activity: Path, tmp_path: Path, stands: str
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / _MANAGED).write_text('{"step": {"call": "toolu_1"}}', encoding="utf-8")
    if stands == "link":
        (activity / STEPS_DIRECTORY).symlink_to(elsewhere)
    else:
        (activity / STEPS_DIRECTORY).write_text("a file", encoding="utf-8")

    _begins(activity, "Bash", command="ls")
    _ends(activity)
    _tool_hook(activity, "Interrupt")

    assert [path.name for path in elsewhere.iterdir()] == [_MANAGED]
    assert "toolu_1" in (elsewhere / _MANAGED).read_text(encoding="utf-8")


def test_the_lean_hook_spells_every_name_as_the_rest_of_the_project_does(tmp_path: Path) -> None:
    """It imports none of them: each import is paid for before every tool call."""
    assert step_event.SESSION_VARIABLE == SESSION_ID_VARIABLE
    assert (step_event.STEPS, step_event.TURNS) == (STEPS_DIRECTORY, TURNS_DIRECTORY)
    assert step_event.CHARACTERS == MAXIMUM_STEP_CHARACTERS
    assert set(STEP_EVENTS.values()) == {
        *(step_event.TOOL_BEGINS, step_event.TOOL_ENDS, step_event.INTERRUPTED),
        *(step_event.HELPER_BEGINS, step_event.HELPER_ENDS),
    }
    assert (
        Path(step_event.default_activity_directory(str(tmp_path)))
        == ProductionPaths.for_home(tmp_path).activity_directory
    )


@pytest.mark.parametrize("session", [None, _MANAGED])
@pytest.mark.parametrize("word", ["tool-ends", "a word of a later release"])
def test_it_reads_all_it_is_sent_in_any_session(
    activity: Path, session: str | None, word: str
) -> None:
    """An edit's payload holds the whole file. Claude, writing it, must not meet a closed pipe."""
    environment = {k: v for k, v in os.environ.items() if k != SESSION_ID_VARIABLE}
    if session is not None:
        environment[SESSION_ID_VARIABLE] = session
    hook = subprocess.Popen(
        [sys.executable, "-I", "-m", "remote_agents.step_event", word, "--activity-dir", activity],
        stdin=subprocess.PIPE,
        env=environment,
    )
    hook.stdin.write(b"x" * 5_000_000)  # raises BrokenPipeError if nobody reads to the end
    hook.stdin.close()
    assert hook.wait(30) == 0


def test_it_loads_nothing_that_is_slow_to_load() -> None:
    """The record's 22 ms is of a module that loads `json` and no more."""
    code = (
        "import sys, remote_agents.step_event as hook; hook.main([hook.TOOL_BEGINS]); "
        "print(*sorted(name for name in sys.modules if name.startswith('remote_agents')), "
        "*({'json', 're', 'pathlib', 'datetime', 'dataclasses', 'typing'} & set(sys.modules)))"
    )
    environment = {k: v for k, v in os.environ.items() if k != SESSION_ID_VARIABLE}
    ran = subprocess.run(
        [sys.executable, "-I", "-S", "-c", f"import sys; sys.path[:0] = {sys.path!r}; {code}"],
        input=b"",
        capture_output=True,
        env=environment,
        timeout=30,
        check=True,
    )
    assert ran.stdout.split() == [b"remote_agents", b"remote_agents.step_event"]
