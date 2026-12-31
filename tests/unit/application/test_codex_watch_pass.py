"""One notice per edge, whichever source told it: the hooks, the server, or the pane's title.

The hook's side runs through the real spool, the title through the real watcher, and the pass is
the service's own (`_watch_activity_once`). Only the server and the pane are stand-ins.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from remote_agents.adapters.agents.activity_spool import spool_agent_event
from remote_agents.adapters.agents.codex.hooks import ACTION_REQUIRED_TITLE
from remote_agents.adapters.agents.current_steps import FileCurrentSteps
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.agents.turn_markers import FileFinishedTurns, FileTurnMarkers
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.application.activity import CodexApprovalWatcher
from remote_agents.application.codex_watch import CodexWatchPass
from remote_agents.composition import service
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    AskClass,
    BackgroundWork,
    ask_class,
)
from remote_agents.ports.current_step import CurrentStep, PlanProgress, StepKind
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE
from remote_agents.ports.thread_watch import (
    Doing,
    Lost,
    TurnEnded,
    TurnStarted,
    Waiting,
    WaitKind,
    Working,
)

_SESSION = "01234567-89ab-cdef-0123-456789abcdef"
_THREAD = "019a0000-0000-7000-8000-000000000001"
_AT = datetime(2026, 12, 30, 12, tzinfo=UTC)
_WAITS = "[ ! ] Action Required | atlas"
_CLEAR = "atlas"


class _Watch:
    """A `ThreadWatch` that tells what the test says, and knows whether it still listens."""

    def __init__(self) -> None:
        self.tell = None
        self.sessions: list[str] = []
        self.left = 0
        self.fails: Exception | None = None

    async def listen(self, session_id, tell) -> None:
        self.sessions.append(str(session_id))
        self.tell = tell
        if self.fails is not None:
            raise self.fails
        try:
            await asyncio.Event().wait()
        finally:
            self.left += 1


class _Rig:
    """One session, its hooks, its server and its title, and the service's pass over the three."""

    def __init__(self, directory: Path, profile: str = "codex") -> None:
        self.directory = directory
        self.now = _AT
        self.title = _CLEAR
        self.records = [
            SimpleNamespace(session_id=SessionId(_SESSION), profile_id=ProfileId(profile))
        ]
        self.watch = _Watch()
        self.wakes = 0
        self.meanwhile: Callable[[], object] | None = None
        self.feed: SQLiteActivityStore | None = None
        self.work = BackgroundWork()
        store = SimpleNamespace(list=self._running)
        self.watching = CodexWatchPass(
            store,
            {ProfileId("codex"): self.watch},
            FileFinishedTurns(directory).first,
            self._wake,
            FileCurrentSteps(directory),
            sleep=self._sleep,
        )
        self.titles = CodexApprovalWatcher(
            store,
            self._title,
            watched_profiles={"codex": ACTION_REQUIRED_TITLE},
            now=lambda: self.now,
        )

    async def _running(self, _states):
        return tuple(self.records)

    async def _title(self, _session) -> str:
        return self.title

    async def _sleep(self, _seconds: float) -> None:
        if self.meanwhile is not None:
            await self.meanwhile()
            self.meanwhile = None

    def _wake(self) -> None:
        self.wakes += 1

    async def start(self) -> None:
        await self.watching.run_once()
        await asyncio.sleep(0)

    def hook(self, event: str, **fields: object) -> None:
        payload = {"hook_event_name": event, "session_id": _THREAD, "cwd": "/w", **fields}
        spool_agent_event(
            io.BytesIO(json.dumps(payload).encode()),
            activity_directory=self.directory,
            licence=lambda: hook_licence("codex"),
            hook_name="codex",
            environment={SESSION_ID_VARIABLE: _SESSION},
            now=lambda: self.now,
        )
        if event == "UserPromptSubmit":  # the marker's time is its file's
            os.utime(self.directory / "turns" / _SESSION, (self.now.timestamp(),) * 2)

    async def ended(self, turn: str = "t1", answered: bool = True) -> None:
        await self.watch.tell(TurnEnded(_THREAD, turn, self.now, answered))

    async def waits(self, kind: WaitKind, turn: str = "t1", stood: bool = False) -> None:
        await self.watch.tell(Waiting(_THREAD, turn, self.now, kind, stood))

    async def runs(self, work: BackgroundWork, in_turn: bool = False) -> None:
        self.work = work
        await self.watch.tell(Working(_THREAD, self.now, in_turn, work))

    async def does(self, step: str | None, plan: PlanProgress | None = None) -> None:
        said = None if step is None else CurrentStep(StepKind.COMMAND, step, _AT, f"id of {step}")
        await self.watch.tell(Doing(_THREAD, self.now, said, plan))

    def shown(self) -> tuple[str | None, PlanProgress | None]:
        """What a page would read of the session now."""
        work = FileCurrentSteps(self.directory).read(_SESSION)
        if work is None:
            return None, None
        return (None if work.step is None else work.step.text), work.plan

    async def look(self, after: float = 0.0) -> list[AgentActivity]:
        """One pass of the service, `after` seconds later."""
        self.now += timedelta(seconds=after)
        told: list[AgentActivity] = []

        async def deliver(activities) -> None:
            told.extend(activities)

        await service._watch_activity_once(
            service.ServiceComposition(
                SimpleNamespace(deliver=deliver),
                SimpleNamespace(),
                SimpleNamespace(),
                self.titles,
                self.directory,
                codex_watch=self.watching,
                activity_store=self.feed,
                turn_markers=FileTurnMarkers(self.directory),
            )
        )
        return told


@pytest.fixture
async def rig(tmp_path: Path):
    directory = tmp_path / "activity"
    directory.mkdir(mode=0o700)
    rig = _Rig(directory)
    await rig.start()
    await rig.look()  # the title is seen clear once, as a running service has
    yield rig
    await rig.watching.close()


def _kinds(activities) -> list[ActivityKind]:
    return [each.kind for each in activities]


# --- a finished turn -------------------------------------------------------------------------


async def test_a_turn_no_hook_reports_is_told_as_a_hook_would_tell_it(rig) -> None:
    await rig.ended()

    (told,) = await rig.look()

    assert (told.session_id, told.kind) == (_SESSION, ActivityKind.COMPLETED)
    assert told.confidence is ActivityConfidence.REPORTED
    assert (told.detail, told.ask, told.background) == (None, None, None)
    assert told.exact is True, "the conversation is the one the pane has proven"
    assert told.observed_at == _AT
    assert rig.wakes == 1, "it is told now, and not at the next look"


async def test_a_turn_the_hook_told_is_not_told_again(rig) -> None:
    rig.hook("Stop", turn_id="t1", last_assistant_message="done")
    await rig.ended()

    (told,) = await rig.look()

    assert told.detail == "done", "the hook's has the agent's own words"
    assert await rig.look(30) == []


async def test_a_hook_that_comes_second_is_dropped(rig) -> None:
    await rig.ended()
    rig.hook("Stop", turn_id="t1", last_assistant_message="done")

    assert _kinds(await rig.look()) == [ActivityKind.COMPLETED]
    assert await rig.look(30) == []


async def test_a_turn_that_only_a_hook_saw_is_told(rig) -> None:
    await rig.ended("t1")
    rig.hook("Stop", turn_id="t2", last_assistant_message="done")

    assert _kinds(await rig.look()) == [ActivityKind.COMPLETED] * 2


@pytest.mark.parametrize("turn", [{}, {"turn_id": None}, {"turn_id": 7}, {"turn_id": ""}])
async def test_a_hook_that_names_no_turn_is_told_as_before(rig, turn) -> None:
    rig.hook("Stop", last_assistant_message="done", **turn)
    rig.hook("Stop", last_assistant_message="done", **turn)

    assert _kinds(await rig.look()) == [ActivityKind.COMPLETED] * 2


async def test_a_turn_that_a_stop_hook_sent_on_is_told_each_time_it_stops(rig) -> None:
    """Another `Stop` hook may make Codex go on inside one turn. Each stop was told before."""
    rig.hook("Stop", turn_id="t1", last_assistant_message="first")
    rig.now += timedelta(seconds=1)
    rig.hook("Stop", turn_id="t1", last_assistant_message="second")
    await rig.ended()

    assert [each.detail for each in await rig.look()] == ["first", "second"]


async def test_a_dropped_hook_still_ends_its_turns_marker(rig) -> None:
    rig.hook("UserPromptSubmit", turn_id="t1")
    await rig.ended()
    markers = FileTurnMarkers(rig.directory)
    assert markers.sessions() == (_SESSION,), "the server's word ends no marker (DEC-104)"

    rig.hook("Stop", turn_id="t1")

    assert markers.sessions() == ()


async def test_a_turn_too_long_for_the_hook_to_record_is_told_by_the_server(rig) -> None:
    rig.hook("Stop", turn_id="t1", last_assistant_message="x" * 40_000)
    await rig.ended()

    assert _kinds(await rig.look()) == [ActivityKind.COMPLETED]


async def test_what_is_no_finished_answer_tells_nothing(rig) -> None:
    await rig.watch.tell(TurnStarted(_THREAD, "t1", rig.now))
    await rig.ended("t1", answered=False)
    await rig.watch.tell(Lost(_THREAD, rig.now))

    assert await rig.look() == []
    assert rig.wakes == 0


async def test_a_lost_connection_ends_no_turn(rig) -> None:
    rig.hook("UserPromptSubmit", turn_id="t1")

    await rig.watch.tell(Lost(_THREAD, rig.now))

    assert await rig.look() == []
    assert FileTurnMarkers(rig.directory).sessions() == (_SESSION,)
    rig.hook("Stop", turn_id="t1", last_assistant_message="done")
    assert _kinds(await rig.look()) == [ActivityKind.COMPLETED]


# --- a wait ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "named"),
    [
        (WaitKind.COMMAND, AskClass.SHELL),
        (WaitKind.EDIT, AskClass.EDIT),
        (WaitKind.ACCESS, AskClass.ACCESS),
        (WaitKind.QUESTION, AskClass.QUESTION),
    ],
)
async def test_a_wait_is_told_once_with_its_kind(rig, kind, named) -> None:
    """The pane draws its title a moment after the request, so the next looks find it."""
    await rig.waits(kind)

    (told,) = await rig.look()

    assert (told.kind, ask_class(told.ask)) == (ActivityKind.NEEDS_ANSWER, named)
    assert (told.confidence, told.detail) == (ActivityConfidence.REPORTED, None)
    rig.title = _WAITS
    assert await rig.look(1) == []
    assert await rig.look(30) == []


def test_every_kind_of_wait_has_a_class_a_surface_can_word() -> None:
    from remote_agents.application.codex_watch import _ASKS

    assert set(_ASKS) == set(WaitKind)
    assert AskClass.UNKNOWN not in {ask_class(token) for token in _ASKS.values()}


@pytest.mark.parametrize("kind", [WaitKind.COMMAND, WaitKind.EDIT])
async def test_a_wait_the_hook_reported_is_told_with_the_hooks_words(rig, kind) -> None:
    rig.hook("PermissionRequest", tool_name="Bash", tool_input={"command": "ls"}, turn_id="t1")
    await rig.waits(kind)

    (told,) = await rig.look()

    assert told.detail == "$ ls"
    rig.title = _WAITS
    assert await rig.look(1) == []


async def test_a_report_read_a_look_earlier_is_still_the_same_wait(rig) -> None:
    rig.hook("PermissionRequest", tool_name="Bash", tool_input={"command": "ls"}, turn_id="t1")
    assert len(await rig.look()) == 1

    rig.now += timedelta(seconds=2)
    await rig.waits(WaitKind.COMMAND)
    rig.title = _WAITS

    assert await rig.look() == []


async def test_one_report_stands_for_one_wait(rig) -> None:
    rig.hook("PermissionRequest", tool_name="Bash", tool_input={"command": "ls"}, turn_id="t1")
    await rig.waits(WaitKind.COMMAND)
    await rig.waits(WaitKind.COMMAND)

    assert [each.detail for each in await rig.look()] == ["$ ls", None]


async def test_an_old_report_is_not_the_wait_of_now(rig) -> None:
    rig.hook("PermissionRequest", tool_name="Bash", tool_input={"command": "ls"}, turn_id="t1")
    assert len(await rig.look()) == 1

    rig.now += timedelta(minutes=10)
    await rig.waits(WaitKind.COMMAND)

    assert len(await rig.look()) == 1


@pytest.mark.parametrize("kind", [WaitKind.ACCESS, WaitKind.QUESTION])
async def test_a_report_never_hides_a_wait_that_has_no_hook(rig, kind) -> None:
    rig.hook("PermissionRequest", tool_name="Bash", tool_input={"command": "ls"}, turn_id="t1")
    await rig.waits(kind)

    assert len(await rig.look()) == 2


async def test_a_wait_that_stood_before_the_watch_is_left_to_the_title(rig) -> None:
    await rig.waits(WaitKind.COMMAND, stood=True)
    assert await rig.look() == []

    rig.title = _WAITS
    (told,) = await rig.look(30)

    assert told.confidence is ActivityConfidence.INFERRED


async def test_a_wait_heard_while_the_title_is_read_is_told_once(rig) -> None:
    """The title is up, and the request reaches this pass only after what was heard was taken."""
    rig.title = _WAITS
    rig.meanwhile = lambda: rig.waits(WaitKind.QUESTION)

    assert await rig.look() == []
    (told,) = await rig.look()
    assert ask_class(told.ask) is AskClass.QUESTION
    assert await rig.look(30) == []


async def test_a_wait_the_server_does_not_name_is_told_by_the_title(rig) -> None:
    rig.title = _WAITS

    (told,) = await rig.look()

    assert told.confidence is ActivityConfidence.INFERRED


async def test_a_title_wait_right_after_an_answered_one_is_told(rig) -> None:
    """The server told of the first and the owner answered it. The second is an MCP server's own
    question, which only the title shows (BL-233)."""
    await rig.waits(WaitKind.COMMAND)
    rig.title = _WAITS
    assert len(await rig.look()) == 1
    rig.title = _CLEAR
    assert await rig.look(4) == []
    rig.title = _WAITS

    assert _kinds(await rig.look(2)) == [ActivityKind.NEEDS_ANSWER]
    assert await rig.look(30) == []


async def test_a_title_wait_after_one_that_was_never_seen_drawn_is_told(rig) -> None:
    await rig.waits(WaitKind.COMMAND)
    assert len(await rig.look()) == 1  # answered at once: the title is clear at every look
    assert await rig.look(4) == []
    assert rig.titles.undecided()
    assert await rig.look(7) == []
    assert not rig.titles.undecided()
    rig.title = _WAITS

    assert _kinds(await rig.look(1)) == [ActivityKind.NEEDS_ANSWER]


async def test_a_title_drawn_late_is_still_the_wait_that_was_told(rig) -> None:
    await rig.waits(WaitKind.COMMAND)
    assert len(await rig.look()) == 1
    assert await rig.look(4) == []
    rig.title = _WAITS

    assert await rig.look(3) == []
    assert await rig.look(30) == []


async def test_the_title_tells_the_next_wait_once_it_was_seen_clear(rig) -> None:
    await rig.waits(WaitKind.QUESTION)
    assert len(await rig.look()) == 1
    rig.title = _WAITS
    assert await rig.look(30) == []
    rig.title = _CLEAR
    assert await rig.look(30) == []

    rig.title = _WAITS

    assert len(await rig.look(30)) == 1


# --- who is listened to ----------------------------------------------------------------------


async def test_a_session_is_listened_to_once_and_left_when_it_ends(rig) -> None:
    await rig.start()
    assert rig.watch.sessions == [_SESSION]

    rig.records = []
    await rig.watching.run_once()

    assert rig.watch.left == 1


async def test_close_leaves_no_listener(rig) -> None:
    before = asyncio.all_tasks()
    await rig.watching.close()

    assert rig.watch.left == 1
    assert len(asyncio.all_tasks()) == len(before) - 1


async def test_a_command_asked_while_the_spool_is_read_is_told_once(rig, monkeypatch) -> None:
    """Its report came too late for this look, so the request waits for the next one with it."""
    loop, drain, asked = asyncio.get_running_loop(), service.drain_activity, []

    def drained(directory: Path, *rest):
        found = tuple(drain(directory, *rest))
        if not asked:
            asked.append(True)
            rig.hook("PermissionRequest", tool_name="Bash", tool_input={"command": "ls"})
            asyncio.run_coroutine_threadsafe(rig.waits(WaitKind.COMMAND), loop).result(5)
        return found

    monkeypatch.setattr(service, "drain_activity", drained)

    told = await rig.look() + await rig.look(after=5)

    assert _kinds(told) == [ActivityKind.NEEDS_ANSWER]
    assert told[0].detail is not None, "the hook's, with the command"


async def test_a_listener_that_failed_is_begun_again(rig, caplog) -> None:
    await rig.watching.close()
    rig.watch.fails = RuntimeError("the listener")
    await rig.start()
    rig.watch.fails = None
    await rig.start()

    assert rig.watch.sessions == [_SESSION] * 3
    assert "listening to a session failed" in caplog.text
    await rig.ended()
    assert _kinds(await rig.look()) == [ActivityKind.COMPLETED]


async def test_a_profile_without_a_watch_is_never_listened_to(tmp_path: Path) -> None:
    rig = _Rig(tmp_path, profile="claude")
    await rig.start()

    assert rig.watch.sessions == []


def test_an_agent_that_is_watched_names_its_turns_in_its_hook() -> None:
    """Or each of its turns would be told twice."""
    watched = [each for each in provider_descriptors() if each.thread_watch is not None]

    assert watched
    assert all(each.activity.watched_turn_field for each in watched)


# --- a turn that ends while its own work runs --------------------------------------------------

_NOTHING, _SHELL = BackgroundWork(), BackgroundWork(shells=1)
_FINISHED, _PAUSED = ActivityKind.COMPLETED, ActivityKind.PAUSED


@pytest.fixture
async def paused(rig, tmp_path: Path):
    """The service with its feed, and a turn that ended while a command of it runs."""
    connection = open_database(tmp_path / "state.sqlite3")
    rig.feed = SQLiteActivityStore(connection)
    await rig.runs(_NOTHING)
    assert await rig.look() == []
    rig.hook("UserPromptSubmit", turn_id="t1")
    await rig.runs(_NOTHING, in_turn=True)
    await rig.runs(_SHELL, in_turn=True)
    rig.now += timedelta(seconds=1)
    yield rig
    connection.close()


async def _ends(rig, turn: str = "t1", *, hook: bool = True, answered: bool = True) -> None:
    """In the order it was measured: the hook first, then the turn's end, then what runs on."""
    if hook:
        rig.hook("Stop", turn_id=turn, last_assistant_message="the suite runs")
    await rig.ended(turn, answered)
    await rig.runs(rig.work)


@pytest.mark.parametrize("hook", [True, False], ids=["the hook told it", "the server told it"])
async def test_a_turn_that_leaves_work_running_is_a_pause_and_finishes_once(paused, hook) -> None:
    await _ends(paused, hook=hook)

    (pause,) = await paused.look()

    words = "the suite runs" if hook else None
    assert (pause.kind, pause.background, pause.detail) == (_PAUSED, _SHELL, words)
    assert await paused.look(300) == [], "no time makes it a finish"
    wakes = paused.wakes
    await paused.runs(_NOTHING)
    assert paused.wakes == wakes + 1, "it is told now, and not at the next look"
    (finish,) = await paused.look(1)
    assert (finish.kind, finish.background, finish.detail) == (_FINISHED, None, words)
    assert await paused.look(30) == []
    assert [row.kind for row in await paused.feed.recent(limit=9)] == [_FINISHED, _PAUSED]


@pytest.mark.parametrize("hook", [True, False])
async def test_work_that_is_over_when_the_end_is_read_leaves_a_finish_and_no_pause(
    paused, hook
) -> None:
    await _ends(paused, hook=hook)
    await paused.runs(_NOTHING)

    assert _kinds(await paused.look()) == [_FINISHED]
    assert await paused.look(30) == []


async def test_one_piece_of_two_that_ends_finishes_nothing(paused) -> None:
    await paused.runs(BackgroundWork(shells=1, helpers=1), in_turn=True)
    await _ends(paused)
    assert [each.background for each in await paused.look()] == [BackgroundWork(1, 1)]

    await paused.runs(_SHELL)
    assert await paused.look(5) == []
    await paused.runs(_NOTHING)

    assert _kinds(await paused.look(5)) == [_FINISHED]


async def test_an_end_the_hook_writes_before_the_server_says_what_runs(paused) -> None:
    """The look falls between the hook's record and the last words of the turn."""
    await paused.runs(_NOTHING, in_turn=True)
    paused.hook("Stop", turn_id="t1", last_assistant_message="the suite runs")

    async def heard() -> None:
        await paused.runs(_SHELL, in_turn=True)
        await paused.ended()
        await paused.runs(_SHELL)

    paused.meanwhile = heard

    assert _kinds(await paused.look()) == [_PAUSED]


async def test_work_that_ends_while_the_records_are_read_waits_for_the_pause(
    paused, monkeypatch
) -> None:
    """The turn's record comes too late for this look, and the work is over before the next."""
    await _ends(paused)
    assert _kinds(await paused.look()) == [_PAUSED]
    paused.hook("UserPromptSubmit", turn_id="t2")
    await paused.runs(_SHELL, in_turn=True)
    loop, drain, late = asyncio.get_running_loop(), service.drain_activity, []

    def drained(directory: Path, *rest):
        found = tuple(drain(directory, *rest))
        if not late:
            late.append(True)
            paused.now += timedelta(seconds=1)
            asyncio.run_coroutine_threadsafe(_ends(paused, "t2"), loop).result(5)
            asyncio.run_coroutine_threadsafe(paused.runs(_NOTHING), loop).result(5)
        return found

    monkeypatch.setattr(service, "drain_activity", drained)

    assert await paused.look(5) == [], "the end of the work is not told before the turn's"
    assert _kinds(await paused.look(5)) == [_FINISHED]
    assert await paused.look(30) == []


async def test_a_pause_told_in_the_look_that_hears_the_old_work_end_stays(paused) -> None:
    await _ends(paused)
    await paused.look()
    await paused.runs(_NOTHING)
    drain = service.drain_activity
    paused.hook("Stop", turn_id="t2", last_assistant_message="another")

    async def another() -> None:
        await paused.runs(_SHELL)

    loop = asyncio.get_running_loop()

    def drained(directory: Path, *rest):
        asyncio.run_coroutine_threadsafe(another(), loop).result(5)
        return drain(directory, *rest)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(service, "drain_activity", drained)
        assert _kinds(await paused.look(1)) == [_PAUSED]
    await paused.runs(_NOTHING)
    assert _kinds(await paused.look(1)) == [_FINISHED]


async def test_work_that_ends_inside_the_owners_next_turn_is_not_told(paused) -> None:
    await _ends(paused)
    await paused.look()
    paused.now += timedelta(seconds=5)
    paused.hook("UserPromptSubmit", turn_id="t2")
    await paused.runs(_SHELL, in_turn=True)
    await paused.runs(_NOTHING, in_turn=True)
    assert await paused.look(5) == []

    await _ends(paused, "t2")

    assert _kinds(await paused.look(5)) == [_FINISHED]
    assert await paused.look(30) == []


async def test_a_turns_report_that_is_just_written_is_read_before_the_end_of_the_work(
    paused,
) -> None:
    """Codex does not wake by itself, so its report never waits in the spool for a wake. The end of
    the work would be told first, with the paused turn's words, and the turn's own after it."""
    await _ends(paused)
    await paused.look()
    paused.now = datetime.now(UTC)
    paused.hook("UserPromptSubmit", turn_id="t2")
    await paused.runs(_SHELL, in_turn=True)
    await paused.runs(_NOTHING, in_turn=True)
    paused.hook("Stop", turn_id="t2", last_assistant_message="all tests pass")
    await paused.ended("t2")
    await paused.runs(_NOTHING)

    (finish,) = await paused.look()

    assert (finish.kind, finish.detail) == (_FINISHED, "all tests pass")
    assert await paused.look(30) == []


async def test_a_pause_is_finished_though_the_turn_after_it_was_cut_short(paused) -> None:
    """Escape runs no hook, so the turn's marker stands until a look at the screen removes it."""
    await _ends(paused)
    await paused.look()
    paused.now += timedelta(seconds=5)
    paused.hook("UserPromptSubmit", turn_id="t2")
    await paused.runs(_NOTHING, in_turn=True)
    await _ends(paused, "t2", hook=False, answered=False)
    assert await paused.look(5) == [], "the marker says that a turn started since"

    FileTurnMarkers(paused.directory).end(_SESSION)

    assert _kinds(await paused.look(30)) == [_FINISHED]
    assert await paused.look(30) == []


async def test_a_command_of_the_owners_beside_a_pause_ends_nothing(paused) -> None:
    await _ends(paused)
    await paused.look()
    await paused.runs(_SHELL, in_turn=True)
    await _ends(paused, "t2", hook=False, answered=False)
    assert await paused.look(5) == []

    await paused.runs(_NOTHING)

    assert _kinds(await paused.look(5)) == [_FINISHED]
    assert await paused.look(30) == []


async def test_a_lost_connection_leaves_the_pause_until_the_work_is_asked_for(paused) -> None:
    await _ends(paused)
    await paused.look()

    await paused.watch.tell(Lost(_THREAD, paused.now))
    assert await paused.look(30) == []
    await paused.runs(_SHELL)
    assert await paused.look(30) == []
    await paused.runs(_NOTHING)

    assert _kinds(await paused.look(1)) == [_FINISHED]


@pytest.mark.parametrize("left", [_NOTHING, _SHELL], ids=["ended meanwhile", "still runs"])
async def test_a_pause_from_before_a_restart_is_finished(paused, tmp_path, left) -> None:
    await _ends(paused)
    await paused.look()
    again = _Rig(paused.directory)
    again.feed, again.now = paused.feed, paused.now + timedelta(minutes=5)
    await again.start()
    try:
        assert await again.look() == [], "nobody has said yet what runs"
        await again.runs(left)
        told = await again.look(1)
        assert _kinds(told) == ([] if left.total else [_FINISHED])
        await again.runs(_NOTHING)
        assert _kinds([*told, *await again.look(1)]) == [_FINISHED]
        assert await again.look(30) == []
    finally:
        await again.watching.close()


async def test_an_end_read_before_the_listener_knows_what_runs_waits_for_it(
    paused, tmp_path
) -> None:
    """The turn ended while the service was away, and its command runs on."""
    paused.hook("Stop", turn_id="t1", last_assistant_message="the suite runs")
    again = _Rig(paused.directory)
    again.feed, again.now = paused.feed, paused.now
    await again.start()
    again.meanwhile = lambda: again.runs(_SHELL)
    try:
        assert _kinds(await again.look()) == [_PAUSED]
        await again.runs(_NOTHING)
        assert _kinds(await again.look(1)) == [_FINISHED]
    finally:
        await again.watching.close()


async def test_a_session_nobody_listens_to_reports_each_end_as_before(tmp_path: Path) -> None:
    directory = tmp_path / "activity"
    directory.mkdir(mode=0o700)
    rig = _Rig(directory)
    rig.hook("Stop", turn_id="t1", last_assistant_message="done")

    assert _kinds(await rig.look()) == [_FINISHED]


async def test_a_question_beside_the_work_of_a_paused_turn_leaves_the_pause(paused) -> None:
    await _ends(paused)
    await paused.look()
    await paused.waits(WaitKind.QUESTION)
    assert _kinds(await paused.look(5)) == [ActivityKind.NEEDS_ANSWER]

    await paused.runs(_NOTHING)

    assert _kinds(await paused.look(5)) == [_FINISHED]


# --- what the agent does now ------------------------------------------------------------------


async def test_what_the_agent_does_is_shown_and_told_to_nobody(rig) -> None:
    await rig.does("make test")
    assert rig.shown() == ("make test", None)
    await rig.does("make test", PlanProgress(1, 3))
    assert rig.shown() == ("make test", PlanProgress(1, 3))
    await rig.does(None, PlanProgress(2, 3))
    assert rig.shown() == (None, PlanProgress(2, 3))
    await rig.does("ls", PlanProgress(2, 3))
    assert rig.shown() == ("ls", PlanProgress(2, 3))
    await rig.does("ls")
    assert rig.shown() == ("ls", None), "a plan the agent emptied"
    await rig.does(None)
    assert rig.shown() == (None, None)

    assert rig.wakes == 0
    assert await rig.look() == []


async def test_an_end_with_steps_before_it_is_told_once(rig) -> None:
    rig.hook("UserPromptSubmit", turn_id="t1")
    await rig.does("make test")
    rig.hook("Stop", turn_id="t1", last_assistant_message="done")
    assert rig.shown() == (None, None), "the hook ends the step before the server says anything"
    await rig.does(None)
    await rig.ended()

    assert _kinds(await rig.look()) == [ActivityKind.COMPLETED]
    assert await rig.look(30) == []


async def test_a_plan_a_queued_message_took_away_is_back_with_the_next_step(rig) -> None:
    await rig.does("one", PlanProgress(1, 3))
    FileCurrentSteps(rig.directory).clear(_SESSION)
    await rig.does("two", PlanProgress(1, 3))
    assert rig.shown() == ("two", PlanProgress(1, 3))


async def test_a_step_ends_with_its_listener_and_before_a_new_one(rig) -> None:
    await rig.does("make test")
    rig.records.clear()
    await rig.watching.run_once()
    assert rig.shown() == (None, None)

    left = CurrentStep(StepKind.COMMAND, "from before", _AT, "old")
    FileCurrentSteps(rig.directory).put(_SESSION, left)
    again = _Rig(rig.directory)
    await again.start()
    try:
        assert again.shown() == (None, None), "nobody could have told its end"
    finally:
        await again.watching.close()
