"""Claude's permission hook waits for the owner, and prints nothing for anybody else (Task 2.2)."""

from __future__ import annotations

import json
import os
import select
import signal
import stat
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from ask_rule import ask_rule
from claude_ask import BASH, ClaudePane, ended, run_hook, until

from remote_agents.adapters.agents.claude import ask_hook
from remote_agents.adapters.agents.claude.ask_answer import (
    ClaudeAskAnswers,
    acknowledge_helper_asks,
    ask_answers,
)
from remote_agents.adapters.agents.claude.ask_hook import (
    HELPER_ACK_SECONDS,
    HELPER_WAIT_SECONDS,
    WaitingHook,
    asked_for,
    asker_name,
)
from remote_agents.adapters.agents.current_steps import FileCurrentSteps
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers
from remote_agents.application.ask_answers import AskOutcome
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import PermissionAnswer
from remote_agents.ports.ask_answer import AskAnswerContext, AskDelivery, AskUnreadable
from remote_agents.ports.current_step import CurrentStep, StepKind

SESSION = SessionId.new()


@pytest.fixture
def activity(tmp_path: Path) -> Path:
    """The spool of a session whose Claude, `agent-1`, runs a turn."""
    directory = tmp_path / "activity"
    FileTurnMarkers(directory).start(str(SESSION), owner="agent-1")
    return directory


@pytest.fixture
def hook(activity: Path):
    """Start a hook and wait until it holds its ask; whatever is left is ended at the end."""
    started = []

    def start(payload=BASH):
        before = _ask(activity)
        started.append(run_hook(activity, SESSION, payload))
        until(lambda: _ask(activity) not in (None, before))
        return started[-1]

    yield start
    for process in started:
        if process.poll() is None:
            process.kill()
        process.communicate()


def _ask(activity: Path) -> int | None:
    return _inode(activity / "asks" / f"{SESSION}.ask")


def _inode(path: Path) -> int | None:
    """None while a newer ask is taking the place of an older one, too."""
    try:
        return path.stat().st_ino
    except OSError:
        return None


def _files(activity: Path) -> list[str]:
    return sorted(path.name for path in (activity / "asks").iterdir())


def _service(activity: Path, pane: ClaudePane | None = None) -> ClaudeAskAnswers:
    return ClaudeAskAnswers(activity, pane or ClaudePane(), closed_within=0.4)


class _Closing(ClaudePane):
    """A pane whose question closes once it has been read, as Claude's does on an answer."""

    async def shows_dialog(self, _session_id) -> bool:
        shown, self.asks = self.asks, False
        return bool(shown)


@pytest.mark.parametrize(
    ("answer", "behaviour"), ((PermissionAnswer.ONCE, "allow"), (PermissionAnswer.REJECT, "deny"))
)
async def test_the_owners_press_reaches_the_hook_and_it_prints_that_decision(
    activity, hook, answer, behaviour
) -> None:
    process = hook()
    pane = _Closing()
    service = _service(activity, pane)
    ask = await service.pending_permission(SESSION)
    assert ask is not None and (ask.action, ask.resources) == ("Bash", ("cp a b",))

    said = await service.answer_permission(SESSION, ask.request_id, answer, expected=ask)

    assert said is AskDelivery.TAKEN
    printed = json.loads(ended(process))["hookSpecificOutput"]
    assert printed["hookEventName"] == "PermissionRequest"
    assert printed["decision"]["behavior"] == behaviour
    assert _files(activity) == [], "the ask and the answer are removed once read"


@pytest.mark.parametrize("answer", (PermissionAnswer.ONCE, PermissionAnswer.REJECT))
async def test_a_command_the_owner_refused_is_not_what_claude_does_now(
    activity, hook, answer
) -> None:
    """Claude names the command before it asks. After a refusal from the bot the turn goes on,
    and no event of Claude's ever says that the command is over."""
    steps = FileCurrentSteps(activity)
    process = hook()
    steps.put(str(SESSION), CurrentStep(StepKind.COMMAND, "cp a b", datetime.now(UTC), "toolu_1"))
    service = _service(activity, _Closing())
    ask = await service.pending_permission(SESSION)
    await service.answer_permission(SESSION, ask.request_id, answer, expected=ask)
    ended(process)
    assert (steps.read(str(SESSION)) is None) is (answer is PermissionAnswer.REJECT)


async def test_the_ask_is_reported_while_the_hook_still_waits(activity, hook) -> None:
    process = hook()
    until(lambda: list(activity.glob("*.json")))
    record = json.loads(next(activity.glob("*.json")).read_text())
    assert (record["event"], record["detail"]) == ("PermissionRequest", "Copy a file — $ cp a b")
    assert process.poll() is None


async def test_the_files_are_the_owners_alone(activity, hook) -> None:
    hook()
    modes = []

    class Looking(ClaudeAskAnswers):
        def _leave(self, *args):
            left = super()._leave(*args)
            modes.append(stat.S_IMODE(left.stat().st_mode))
            return left

    service = Looking(activity, ClaudePane(), closed_within=0.2)
    asks = activity / "asks"
    assert stat.S_IMODE(asks.stat().st_mode) == 0o700
    assert stat.S_IMODE((asks / f"{SESSION}.ask").stat().st_mode) == 0o600
    ask = await service.pending_permission(SESSION)
    await service.answer_permission(SESSION, ask.request_id, PermissionAnswer.REJECT, expected=ask)
    assert modes == [0o600]


def _bad(token: str) -> dict[str, bytes]:
    allow = {"ask": token, "decision": "allow"}
    return {
        "empty": b"",
        "not-json": b"allow",
        "a-word": b'"allow"',
        "a-list": json.dumps([token, "allow"]).encode(),
        "no-ask": json.dumps({"decision": "allow"}).encode(),
        "an-empty-ask": json.dumps({**allow, "ask": None}).encode(),
        "a-list-for-an-ask": json.dumps({**allow, "ask": [token]}).encode(),
        "another-word": json.dumps({**allow, "decision": "yes"}).encode(),
        "a-truth": json.dumps({**allow, "decision": True}).encode(),
        "one-field-more": json.dumps({**allow, "updatedInput": {}}).encode(),
        "too-long": json.dumps(allow).encode() + b" " * 70_000,
    }


@pytest.mark.parametrize("name", sorted(_bad("")))
def test_a_malformed_answer_prints_nothing(activity, hook, name) -> None:
    process = hook()
    token = json.loads((activity / "asks" / f"{SESSION}.ask").read_text())["ask"]
    answer = activity / "asks" / f"{SESSION}.answer"
    pending = answer.with_suffix(".tmp")
    pending.write_bytes(_bad(token)[name])
    pending.chmod(0o600)
    pending.replace(answer)
    until(lambda: not answer.exists())
    assert process.poll() is None, "it goes on waiting for a real answer"
    process.terminate()
    assert ended(process) == b""


@pytest.mark.parametrize("how", ("a-link", "readable-by-others", "a-directory"))
def test_an_answer_that_is_not_the_owners_private_file_prints_nothing(
    activity, hook, tmp_path, how
) -> None:
    process = hook()
    asks = activity / "asks"
    token = json.loads((asks / f"{SESSION}.ask").read_text())["ask"]
    answer, elsewhere = asks / f"{SESSION}.answer", tmp_path / "elsewhere"
    elsewhere.write_text(json.dumps({"ask": token, "decision": "allow"}))
    elsewhere.chmod(0o600)
    if how == "a-link":
        answer.symlink_to(elsewhere)
    elif how == "readable-by-others":
        elsewhere.chmod(0o644)
        elsewhere.replace(answer)
    else:
        answer.mkdir()
    if how == "a-directory":
        with pytest.raises(Exception, match="timed out"):
            process.communicate(timeout=1)
    else:
        until(lambda: not os.path.lexists(answer))
    process.terminate()
    assert ended(process) == b""


def test_a_wait_nobody_answers_prints_nothing_and_leaves_nothing(activity, monkeypatch) -> None:
    monkeypatch.setattr(ask_hook, "_POLL_SECONDS", 0.01)
    waiting = WaitingHook.open(activity, str(SESSION), BASH)
    assert waiting is not None
    assert waiting.wait(0.1) is None
    assert _files(activity) == []


def test_the_hook_leaves_before_claude_would_end_it() -> None:
    from remote_agents.adapters.agents.claude.hooks import ASK_TIMEOUT_SECONDS, PROVIDER

    assert dict(PROVIDER.timeouts)["PermissionRequest"] == ASK_TIMEOUT_SECONDS
    (seconds,) = WaitingHook.wait.__defaults__
    assert 600 < seconds < ASK_TIMEOUT_SECONDS


@pytest.mark.parametrize("end", ("signal", "turn-over", "next-turn", "claude-gone", "newer-ask"))
def test_an_ask_that_ended_elsewhere_ends_the_hook_in_silence(activity, hook, end) -> None:
    turns = FileTurnMarkers(activity)
    process = hook()
    if end == "signal":
        process.terminate()
    elif end == "turn-over":
        turns.end(str(SESSION))
    elif end == "next-turn":
        marker = next(path for path in activity.rglob(str(SESSION)) if path.is_file())
        os.utime(marker, (1, 1))
    elif end == "claude-gone":
        process.stdout.close()
        process.stdout = None
        until(lambda: process.poll() is not None)
    else:
        newer = hook({**BASH, "tool_input": {"command": "cp c d"}})
        assert ended(process) == b""
        assert newer.poll() is None and _files(activity) == [f"{SESSION}.ask"]
        return
    if end != "claude-gone":
        assert ended(process) == b""
    assert process.returncode == 0
    assert _files(activity) == []


def test_a_hang_up_is_asked_for_because_macos_tells_of_nothing_else(monkeypatch) -> None:
    """Linux reports a closed pipe unasked. macOS 26.6 did not, measured on 2026-12-23."""

    class OnlyWhatWasAsked:
        def __init__(self) -> None:
            self.asked = 0

        def register(self, _descriptor, events) -> None:
            self.asked = events

        def poll(self, _timeout):
            return [(1, select.POLLHUP)] if self.asked & select.POLLHUP else []

    monkeypatch.setattr(ask_hook.select, "poll", OnlyWhatWasAsked)
    assert ask_hook._reader_gone()


@pytest.mark.parametrize(
    "asked",
    (
        {"tool_name": "AskUserQuestion"},
        {"tool_name": "ExitPlanMode"},
    ),
    ids=("choices", "plan"),
)
async def test_a_question_is_reported_and_not_waited_on(activity, hook, asked) -> None:
    earlier = hook()
    question = run_hook(activity, SESSION, {**BASH, **asked})
    assert ended(question) == b""
    assert ended(earlier) == b"", "the older ask is no longer the newest question"
    assert len(list(activity.glob("*.json"))) == 2
    assert await _service(activity).pending_permission(SESSION) is None


def test_a_spool_that_cannot_be_written_prints_nothing(tmp_path) -> None:
    blocked = tmp_path / "activity"
    blocked.write_text("a file where the folder belongs")
    assert ended(run_hook(blocked, SESSION)) == b""


def test_an_ask_that_cannot_be_held_is_still_reported(activity) -> None:
    (activity / "asks").write_text("a file where the folder belongs")
    assert ended(run_hook(activity, SESSION)) == b""
    assert len(list(activity.glob("*.json"))) == 1


async def test_what_the_pane_says_decides_whether_the_ask_still_waits(activity, hook) -> None:
    """A Yes in the pane does not end the hook (measured), so its question's going does."""
    hook()
    pane = ClaudePane()
    service = _service(activity, pane)
    assert await service.pending_permission(SESSION) is not None
    pane.asks = False
    assert await service.pending_permission(SESSION) is None
    pane.asks = None
    with pytest.raises(AskUnreadable):
        await service.pending_permission(SESSION)


async def test_an_ask_whose_hook_died_is_no_ask_and_its_text_is_not_kept(activity, hook) -> None:
    process = hook()
    service = _service(activity)
    ask = await service.pending_permission(SESSION)
    process.kill()
    process.wait()
    assert await service.pending_permission(SESSION) is None
    assert (activity / "asks" / f"{SESSION}.ask").read_bytes() == b""
    quick = ClaudeAskAnswers(activity, ClaudePane(), taken_within=0.3)
    said = await quick.answer_permission(
        SESSION, ask.request_id, PermissionAnswer.ONCE, expected=ask
    )
    assert said is AskDelivery.NOT_SENT
    assert not (activity / "asks" / f"{SESSION}.answer").exists(), "taken back, not left behind"


async def test_an_answer_left_for_another_ask_is_not_taken_and_not_called_taken(
    activity, hook
) -> None:
    """A newer ask's hook came between the service's comparison and its answer."""
    process = hook()
    service = ClaudeAskAnswers(activity, ClaudePane(), taken_within=0.6)
    older = replace(await service.pending_permission(SESSION), request_id="f" * 32)
    said = await service.answer_permission(
        SESSION, older.request_id, PermissionAnswer.ONCE, expected=older
    )
    assert said is AskDelivery.NOT_SENT
    assert not (activity / "asks" / f"{SESSION}.answer").exists()
    assert process.poll() is None


@pytest.mark.parametrize("ending", (signal.SIGTERM, signal.SIGHUP))
def test_a_hook_that_is_ended_takes_what_was_asked_off_the_disk(activity, hook, ending) -> None:
    process = hook()
    process.send_signal(ending)
    assert ended(process) == b""
    assert not list((activity / "asks").iterdir())


async def test_what_a_killed_hook_left_is_cleared_whichever_session_is_read(activity, hook) -> None:
    process = hook()
    process.kill()
    process.wait()
    asks = activity / "asks"
    old, young = asks / ".pending-old", asks / ".pending-young"
    for path in (old, young):
        path.write_text("rm -rf build")
    os.utime(old, (1, 1))

    assert await _service(activity).pending_permission(SessionId.new()) is None

    assert (asks / f"{SESSION}.ask").read_bytes() == b""
    assert not old.exists() and young.exists(), "a young one may still be being written"


def test_what_a_killed_hook_left_is_cleared_when_the_service_starts(activity, hook) -> None:
    process = hook()
    process.kill()
    process.wait()
    ask_answers(AskAnswerContext(activity, lambda _: None, ClaudePane(), lambda _: None))
    assert (activity / "asks" / f"{SESSION}.ask").read_bytes() == b""


async def test_an_answer_claude_did_not_act_on_is_not_called_taken(activity, hook) -> None:
    """The hook read it, and the question stayed: what became of it is not known."""
    hook()
    service = _service(activity)
    ask = await service.pending_permission(SESSION)
    said = await service.answer_permission(
        SESSION, ask.request_id, PermissionAnswer.ONCE, expected=ask
    )
    assert said is AskDelivery.UNCONFIRMED


async def test_always_is_not_an_answer_this_hook_gives(activity, hook) -> None:
    process = hook()
    service = _service(activity)
    ask = await service.pending_permission(SESSION)
    said = await service.answer_permission(
        SESSION, ask.request_id, PermissionAnswer.ALWAYS, expected=ask
    )
    assert said is AskDelivery.NOT_SENT and process.poll() is None


async def test_two_asks_of_the_same_words_are_two_asks(activity, hook) -> None:
    service = _service(activity)
    hook()
    first = await service.pending_permission(SESSION)
    hook()
    second = await service.pending_permission(SESSION)
    assert first.resources == second.resources
    assert (first.generation, first.request_id) != (second.generation, second.request_id)


async def test_an_ask_whose_question_left_the_pane_cannot_come_back(activity, hook) -> None:
    """Otherwise a long command keeps the hook, and the next dialog of any kind offers it again."""
    process = hook()
    pane, clock = ClaudePane(), [time.time()]
    service = ClaudeAskAnswers(activity, pane, now=lambda: clock[0])
    pane.asks = False
    assert await service.pending_permission(SESSION) is None
    assert process.poll() is None, "it may only not have been drawn yet"
    clock[0] += 6
    assert await service.pending_permission(SESSION) is None
    assert ended(process) == b""
    pane.asks = True
    assert await service.pending_permission(SESSION) is None


@pytest.mark.parametrize(
    "given",
    (
        {"file_path": "/a", "content": "x" * 40_000},
        {"command": "\ud800"},
    ),
    ids=("past the bound", "not text"),
)
def test_a_newer_ask_that_cannot_be_held_still_ends_the_older_one(activity, hook, given) -> None:
    earlier = hook()
    newer = run_hook(activity, SESSION, {**BASH, "tool_input": given})
    until(lambda: earlier.poll() is not None)
    assert ended(earlier) == b""
    newer.terminate()
    newer.communicate()


async def test_a_claude_started_inside_the_pane_waits_for_nobody(activity, hook) -> None:
    """It inherits the session and draws no question here; the pane's own ask stays."""
    outer = hook()
    nested = run_hook(activity, SESSION, {**BASH, "session_id": "agent-2"})
    assert ended(nested) == b""
    assert outer.poll() is None
    assert await _service(activity).pending_permission(SESSION) is not None


def test_with_no_turn_marked_the_sessions_own_conversation_is_waited_for(activity, hook) -> None:
    FileTurnMarkers(activity).end(str(SESSION))
    FileConversationMarks(activity).record(str(SESSION), "agent-1")
    assert hook().poll() is None


def test_the_whole_of_what_is_asked_is_shown() -> None:
    assert asked_for("Bash", {"command": "ls", "description": "x", "timeout": 5}) == ("ls",)
    unsafe = {"command": "ls", "dangerouslyDisableSandbox": True}
    assert "dangerouslyDisableSandbox" in asked_for("Bash", unsafe)[0]
    write = {"file_path": "/a", "content": 'x\n "file_path": "/b"'}
    (shown,) = asked_for("Write", write)
    assert json.loads(shown) == write and "\\n" in shown
    for nothing in (None, "ls", [], {}):
        assert asked_for("Bash", nothing) is None
    assert asked_for(None, {"command": "ls"}) is None


# --- a helper agent's question: its own asker's name, and a wait only the service can open -----

HELPER = {**BASH, "agent_id": "helper-1"}


def _helper_ask(activity: Path, agent_id: str) -> Path:
    return activity / "asks" / f"{SESSION}.{asker_name(agent_id)}.ask"


def _write_private(path: Path, document: object) -> None:
    """Write as the service does: whole, owner-only, atomic (no 0644 window for the hook)."""
    pending = path.with_name(f".pending-test-{os.getpid()}-{path.name}")
    pending.write_text(json.dumps(document))
    pending.chmod(0o600)
    pending.replace(path)


def _ack(activity: Path, agent_id: str) -> str:
    path = _helper_ask(activity, agent_id)
    token = json.loads(path.read_text())["ask"]
    _write_private(path.with_suffix(".ack"), {"ask": token})
    return token


@pytest.fixture
def helper_hook(activity: Path):
    started = []

    def start(agent_id: str = "helper-1"):
        path = _helper_ask(activity, agent_id)
        before = _inode(path)
        started.append(run_hook(activity, SESSION, {**BASH, "agent_id": agent_id}))
        until(lambda: _inode(path) not in (None, before))
        return started[-1]

    yield start
    for process in started:
        if process.poll() is None:
            process.kill()
        process.communicate()


def test_a_helper_writes_its_question_under_its_own_name(activity, helper_hook) -> None:
    process = helper_hook("helper-1")
    path = _helper_ask(activity, "helper-1")
    assert path.exists()
    assert asker_name("helper-1") in path.name
    assert "helper-1" not in path.name
    assert "helper-1" not in path.read_text()
    _ack(activity, "helper-1")
    time.sleep(0.3)
    assert process.poll() is None, "with the service's acknowledgement it goes on waiting"


def test_two_helpers_ask_under_two_names_and_neither_replaces_the_other(
    activity, helper_hook
) -> None:
    first = helper_hook("helper-1")
    _ack(activity, "helper-1")
    second = helper_hook("helper-2")
    _ack(activity, "helper-2")
    asks = sorted(path.name for path in (activity / "asks").glob("*.ask"))
    assert asks == sorted(
        (
            f"{SESSION}.{asker_name('helper-1')}.ask",
            f"{SESSION}.{asker_name('helper-2')}.ask",
        )
    )
    time.sleep(0.3)
    assert first.poll() is None and second.poll() is None


def test_a_helper_leaves_silently_without_the_services_acknowledgement(
    activity, monkeypatch
) -> None:
    assert HELPER_WAIT_SECONDS == 30
    assert HELPER_ACK_SECONDS == 3.0
    monkeypatch.setattr(ask_hook, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(ask_hook, "HELPER_ACK_SECONDS", 0.2)
    waiting = WaitingHook.open(activity, str(SESSION), HELPER)
    assert waiting is not None
    begin = time.monotonic()
    assert waiting.wait(5.0) is None
    elapsed = time.monotonic() - begin
    assert 0.15 <= elapsed < 1.0, f"it waited {elapsed:.2f} s for no acknowledgement"
    assert _files(activity) == []


def test_a_helper_reads_only_an_answer_under_its_own_name(activity, helper_hook) -> None:
    process = helper_hook("helper-1")
    token = _ack(activity, "helper-1")
    foreign = (
        activity / "asks" / f"{SESSION}.answer",
        _helper_ask(activity, "helper-2").with_suffix(".answer"),
    )
    for answer in foreign:
        _write_private(answer, {"ask": token, "decision": "allow"})
    time.sleep(0.5)
    assert process.poll() is None, "an answer written for another asker is never read"
    own = _helper_ask(activity, "helper-1").with_suffix(".answer")
    _write_private(own, {"ask": token, "decision": "deny"})
    printed = json.loads(ended(process))["hookSpecificOutput"]["decision"]
    assert printed["behavior"] == "deny"


def test_a_helper_removes_its_files_when_the_wait_ends(activity, monkeypatch) -> None:
    monkeypatch.setattr(ask_hook, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(ask_hook, "HELPER_WAIT_SECONDS", 0.2)
    waiting = WaitingHook.open(activity, str(SESSION), HELPER)
    assert waiting is not None
    path = _helper_ask(activity, "helper-1")
    token = json.loads(path.read_text())["ask"]
    ack = path.with_suffix(".ack")
    ack.write_text(json.dumps({"ask": token}))
    ack.chmod(0o600)
    begin = time.monotonic()
    assert waiting.wait() is None
    assert time.monotonic() - begin < 1.0
    assert _files(activity) == []


async def test_the_services_answer_to_a_helper_is_written_under_the_askers_own_name(
    activity, helper_hook
) -> None:
    process = helper_hook("helper-1")
    _ack(activity, "helper-1")
    seen: list[str] = []

    class Looking(ClaudeAskAnswers):
        def _leave(self, *args):
            left = super()._leave(*args)
            seen.append(left.name)
            return left

    service = Looking(activity, ClaudePane(), closed_within=1.0)
    ask = await service.pending_permission(SESSION)
    assert ask is not None and ask.resources == ("cp a b",)
    said = await service.answer_permission(
        SESSION, ask.request_id, PermissionAnswer.ONCE, expected=ask
    )
    assert said is AskDelivery.TAKEN
    assert seen == [f"{SESSION}.{asker_name('helper-1')}.answer"]
    printed = json.loads(ended(process))["hookSpecificOutput"]["decision"]
    assert printed["behavior"] == "allow"
    assert _files(activity) == []


async def test_a_helpers_ask_is_read_while_the_pane_draws_no_question(
    activity, helper_hook
) -> None:
    process = helper_hook("helper-1")
    _ack(activity, "helper-1")
    pane = ClaudePane()
    pane.asks = False
    ask = await _service(activity, pane).pending_permission(SESSION)
    assert ask is not None and ask.resources == ("cp a b",)
    assert process.poll() is None


def test_the_service_acknowledges_each_live_helper_ask_under_its_own_name(
    activity, helper_hook
) -> None:
    first = helper_hook("helper-1")
    second = helper_hook("helper-2")
    paths = acknowledge_helper_asks(activity)
    assert sorted(path.name for path in paths) == sorted(
        (
            _helper_ask(activity, "helper-1").name,
            _helper_ask(activity, "helper-2").name,
        )
    )
    for agent_id in ("helper-1", "helper-2"):
        ask = _helper_ask(activity, agent_id)
        ack = ask.with_suffix(".ack")
        assert stat.S_IMODE(ack.stat().st_mode) == 0o600
        assert json.loads(ack.read_text()) == {"ask": json.loads(ask.read_text())["ask"]}
    time.sleep(0.3)
    assert first.poll() is None and second.poll() is None


def test_a_helpers_wait_is_not_ended_by_the_main_turn_marker(activity, helper_hook) -> None:
    process = helper_hook("helper-1")
    _ack(activity, "helper-1")
    FileTurnMarkers(activity).end(str(SESSION))
    time.sleep(0.3)
    assert process.poll() is None


# --- two helpers ask at once: an answer finds the question it was pressed on (BL-206) ----------


async def _two_helpers(activity, helper_hook):
    """Helper 1's question as it was shown, then helper 2's beside it. Both still wait."""
    rule = ask_rule(_service(activity))
    first = helper_hook("helper-1")
    _ack(activity, "helper-1")
    shown = (await rule.read(SESSION)).pending
    second = helper_hook("helper-2")
    _ack(activity, "helper-2")
    newest = (await rule.read(SESSION)).pending
    assert newest.request_id != shown.request_id, "the newest is what a reader is told of"
    return rule, first, shown, second, newest


@pytest.mark.parametrize(
    ("answer", "behaviour"), ((PermissionAnswer.ONCE, "allow"), (PermissionAnswer.REJECT, "deny"))
)
async def test_a_press_on_the_first_helpers_question_answers_the_first(
    activity, helper_hook, answer, behaviour
) -> None:
    rule, first, shown, second, newest = await _two_helpers(activity, helper_hook)

    assert await rule.answer(SESSION, shown, answer) is AskOutcome.ANSWERED

    printed = json.loads(ended(first))["hookSpecificOutput"]["decision"]
    assert printed["behavior"] == behaviour
    time.sleep(0.4)
    assert second.poll() is None, "the second helper was told nothing"
    assert (await rule.read(SESSION)).pending == newest
    assert await rule.answer(SESSION, newest, PermissionAnswer.ONCE) is AskOutcome.ANSWERED
    assert json.loads(ended(second))["hookSpecificOutput"]["decision"]["behavior"] == "allow"


async def test_a_press_on_a_helpers_question_that_is_over_answers_no_other(
    activity, helper_hook
) -> None:
    rule, first, shown, second, _ = await _two_helpers(activity, helper_hook)
    first.terminate()
    assert ended(first) == b""

    assert await rule.answer(SESSION, shown, PermissionAnswer.ONCE) is AskOutcome.GONE

    time.sleep(0.4)
    assert second.poll() is None
    assert not list((activity / "asks").glob("*.answer"))


async def test_a_press_on_a_helpers_question_it_has_since_replaced_answers_neither(
    activity, helper_hook
) -> None:
    rule, first, shown, second, _ = await _two_helpers(activity, helper_hook)
    again = helper_hook("helper-1")
    _ack(activity, "helper-1")
    assert ended(first) == b""

    assert await rule.answer(SESSION, shown, PermissionAnswer.ONCE) is AskOutcome.GONE

    time.sleep(0.4)
    assert again.poll() is None and second.poll() is None


async def test_a_press_whose_words_are_not_the_ones_asked_is_refused(activity, helper_hook) -> None:
    rule, first, shown, second, _ = await _two_helpers(activity, helper_hook)
    other = replace(shown, resources=("rm -r c",))

    assert await rule.answer(SESSION, other, PermissionAnswer.ONCE) is AskOutcome.GONE

    time.sleep(0.4)
    assert first.poll() is None and second.poll() is None


async def test_a_helpers_question_is_answered_while_the_main_conversation_asks_too(
    activity, hook, helper_hook
) -> None:
    rule = ask_rule(_service(activity))
    helper = helper_hook("helper-1")
    _ack(activity, "helper-1")
    shown = (await rule.read(SESSION)).pending
    main = hook({**BASH, "tool_input": {"command": "rm -r c"}})
    assert (await rule.read(SESSION)).pending.resources == ("rm -r c",)

    assert await rule.answer(SESSION, shown, PermissionAnswer.ONCE) is AskOutcome.ANSWERED

    assert json.loads(ended(helper))["hookSpecificOutput"]["decision"]["behavior"] == "allow"
    time.sleep(0.4)
    assert main.poll() is None
