"""A session's turns and waits are heard from Codex's daemon, by a client that only listens."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import dataclasses
import inspect
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from codex_daemon import THREAD, TURN, ListenedDaemon, _client

from remote_agents.adapters.agents.codex import thread_watch
from remote_agents.adapters.agents.codex.thread_watch import CodexThreadWatch
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_activity import BackgroundWork
from remote_agents.ports.current_step import CurrentStep, PlanProgress, StepKind
from remote_agents.ports.thread_watch import (
    Doing,
    Lost,
    TurnEnded,
    TurnStarted,
    Waiting,
    WaitKind,
    Working,
)

SESSION = SessionId.new()
AT = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
OTHER = "01a2c795-b4d3-7822-aac4-da5ea224c412"
IDLE, ACTIVE = {"type": "idle"}, {"type": "active", "activeFlags": []}
WAITS = {"type": "active", "activeFlags": ["waitingOnApproval"]}
SECRET = "the agent's own words"
#: Every request the daemon can make of a client (0.180.0, `ServerRequest.json`).
REQUESTS = {
    "item/commandExecution/requestApproval": WaitKind.COMMAND,
    "item/fileChange/requestApproval": WaitKind.EDIT,
    "item/permissions/requestApproval": WaitKind.ACCESS,
    "item/tool/requestUserInput": WaitKind.QUESTION,
    "mcpServer/elicitation/request": None,
    "item/tool/call": None,
    "account/chatgptAuthTokens/refresh": None,
    "attestation/generate": None,
    "applyPatchApproval": None,
    "execCommandApproval": None,
}


def started(turn: str = TURN, thread: str = THREAD) -> dict:
    about = {"id": turn, "status": "inProgress", "items": []}
    return {"method": "turn/started", "params": {"threadId": thread, "turn": about}}


def ended(
    turn: str = TURN, thread: str = THREAD, status: str = "completed", items=("agentMessage",)
) -> dict:
    said = [{"type": kind, "id": "i", "text": SECRET} for kind in items]
    about = {"id": turn, "status": status, "items": said}
    return {"method": "turn/completed", "params": {"threadId": thread, "turn": about}}


def status(what: dict, thread: str = THREAD) -> dict:
    return {"method": "thread/status/changed", "params": {"threadId": thread, "status": what}}


def request(method: str, thread: str = THREAD, turn: str = TURN) -> dict:
    params = {"threadId": thread, "turnId": turn, "itemId": "call_1", "command": SECRET}
    return {"method": method, "id": 7, "params": params}


COMMAND = "item/commandExecution/requestApproval"


class Heard:
    """What one listening watch told, and the conversation its session shows."""

    def __init__(self, daemon: ListenedDaemon) -> None:
        self.events: list[object] = []
        """All it told but what runs, and what the agent does."""
        self.working: list[Working] = []
        self.doing: list[Doing] = []
        self.present: str | None | Exception = THREAD
        self.pauses: list[float] = []
        self.refuses: tuple[type, ...] = ()
        client, self.runner = _client(daemon.path, timeout=2.0)
        self.watch = CodexThreadWatch(client, self._present, now=lambda: AT, sleep=self._sleep)

    async def _present(self, session_id: SessionId) -> str | None:
        assert session_id == SESSION
        if isinstance(self.present, Exception):
            raise self.present
        return self.present

    async def _sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        await asyncio.sleep(0.005)

    async def tell(self, event: object) -> None:
        if isinstance(event, self.refuses):
            raise OSError("the disk is full")
        if isinstance(event, Doing):
            self.doing.append(event)
            return
        (self.working if isinstance(event, Working) else self.events).append(event)

    @property
    def does(self) -> tuple[CurrentStep | None, PlanProgress | None]:
        """What the agent does now, by the last word of it."""
        return self.doing[-1].step, self.doing[-1].plan

    @property
    def runs(self) -> tuple[bool, BackgroundWork] | None:
        """Whether a turn runs, and what else, by the last word of it."""
        return (self.working[-1].in_turn, self.working[-1].work) if self.working else None

    async def until(self, check, what: str = "it is told") -> None:
        async with asyncio.timeout(5):
            while not check():
                await asyncio.sleep(0.005)


@contextlib.asynccontextmanager
async def listening(daemon: ListenedDaemon, **known) -> AsyncIterator[Heard]:
    heard = Heard(daemon)
    for name, value in known.items():
        setattr(heard, name, value)
    task = asyncio.create_task(heard.watch.listen(SESSION, heard.tell))
    try:
        yield heard
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.fixture(autouse=True)
def _soon(monkeypatch) -> None:
    monkeypatch.setattr(thread_watch, "_LOOK_AGAIN_SECONDS", 0.02)


async def test_each_turn_and_each_wait_of_the_proven_conversation_is_told() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: daemon.resumed)
        await daemon.say(status(ACTIVE), started(), status(WAITS), request(COMMAND))
        await daemon.say(status(ACTIVE), status(IDLE), ended())
        await heard.until(lambda: len(heard.events) == 3)
        assert heard.events == [
            TurnStarted(THREAD, TURN, AT),
            Waiting(THREAD, TURN, AT, WaitKind.COMMAND),
            TurnEnded(THREAD, TURN, AT, answered=True),
        ]
        assert daemon.resumed == [THREAD]


@pytest.mark.parametrize(
    "end",
    (
        ended(status="interrupted"),
        ended(status="failed", items=()),
        ended(items=()),
        ended(status="interrupted", items=()),
    ),
    ids=("interrupted", "failed", "a command or a compaction", "interrupted at once"),
)
async def test_a_turn_the_agent_did_not_answer_is_over_and_not_answered(end) -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: daemon.resumed)
        await daemon.say(end)
        await heard.until(lambda: heard.events)
        assert heard.events == [TurnEnded(THREAD, TURN, AT, answered=False)]


async def test_no_request_the_daemon_can_make_is_answered() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: daemon.resumed)
        for method in REQUESTS:
            await daemon.say(request(method))
        await daemon.say(ended())
        await heard.until(lambda: any(isinstance(each, TurnEnded) for each in heard.events))
        told = [each.kind for each in heard.events if isinstance(each, Waiting)]
        assert told == [kind for kind in REQUESTS.values() if kind is not None]
        assert [message for message in daemon.received if "method" not in message] == []


def test_the_module_has_no_way_to_answer() -> None:
    calls = {
        node.func.attr
        for node in ast.walk(ast.parse(inspect.getsource(thread_watch)))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "call" in calls and "reply" not in calls


async def test_another_threads_news_is_not_the_sessions() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: daemon.resumed)
        await daemon.say(started(thread=OTHER), request(COMMAND, thread=OTHER), ended(thread=OTHER))
        await daemon.say({"method": "turn/started"}, {"method": "turn/completed", "params": []})
        await daemon.say(started())
        await heard.until(lambda: heard.events)
        assert heard.events == [TurnStarted(THREAD, TURN, AT)]


async def test_nothing_the_agent_says_or_does_leaves_the_watch() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: daemon.resumed)
        await daemon.say(started(), *(request(method) for method in REQUESTS), ended())
        await heard.until(lambda: any(isinstance(each, TurnEnded) for each in heard.events))
        kept = {
            type(value)
            for event in heard.events
            for value in (getattr(event, field.name) for field in dataclasses.fields(event))
        }
        assert kept == {str, datetime, bool, WaitKind}
        assert SECRET not in repr(heard.events)
        (hello,) = [m["params"] for m in daemon.received if m.get("method") == "initialize"]
        unheard = set(hello["capabilities"]["optOutNotificationMethods"])
        assert {"item/commandExecution/outputDelta", "item/agentMessage/delta"} <= unheard
        assert unheard.isdisjoint({"turn/started", "turn/completed", "thread/status/changed"})
        assert unheard.isdisjoint({"item/started", "item/completed"})


async def test_a_question_that_stood_already_is_told_apart_from_a_new_one() -> None:
    async with ListenedDaemon() as daemon:
        daemon.state, daemon.asks = WAITS, [request(COMMAND)]
        daemon.turns = [{"id": TURN, "status": "inProgress"}]
        async with listening(daemon) as heard:
            await heard.until(lambda: heard.events)
            await daemon.say(status(ACTIVE), status(WAITS), request(COMMAND))
            await heard.until(lambda: len(heard.events) == 2)
            assert [each.stood for each in heard.events] == [True, False]


async def test_a_lost_connection_ends_no_turn_and_is_opened_again() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: daemon.resumed)
        await daemon.say(started())
        await heard.until(lambda: heard.events)
        daemon.state, daemon.turns = ACTIVE, [{"id": TURN, "status": "inProgress"}]
        await daemon.hang_up()
        await heard.until(lambda: len(daemon.resumed) == 2 and daemon.lines)
        assert heard.events == [TurnStarted(THREAD, TURN, AT), Lost(THREAD, AT)]
        await daemon.say(ended())
        await heard.until(lambda: len(heard.events) == 3)
        assert heard.events[-1] == TurnEnded(THREAD, TURN, AT, answered=True)


@pytest.mark.parametrize("last", (TURN, OTHER), ids=("its end was missed", "a later turn stands"))
async def test_an_end_nobody_heard_is_told_only_where_the_daemon_says_that_turn_ended(last) -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: daemon.resumed)
        await daemon.say(started())
        await heard.until(lambda: heard.events)
        daemon.turns = [{"id": last, "status": "completed", "items": [{"type": "agentMessage"}]}]
        await daemon.hang_up()
        await heard.until(lambda: len(daemon.resumed) == 2 and daemon.lines)
        await daemon.say(started("after"))
        await heard.until(lambda: TurnStarted(THREAD, "after", AT) in heard.events)
        missed = [TurnEnded(THREAD, TURN, AT, answered=True)] if last == TURN else []
        assert heard.events[1:-1] == [Lost(THREAD, AT), *missed]


async def test_the_wait_before_the_next_try_grows_to_a_bound() -> None:
    async with ListenedDaemon() as daemon:
        daemon.state = {"type": "notLoaded"}
        async with listening(daemon) as heard:
            await heard.until(lambda: len(heard.pauses) >= 9)
            assert heard.pauses[:9] == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0, 60.0]
            assert heard.events == [], "nothing was lost: nothing was ever heard"
            assert daemon.resumed == [], "resuming a thread that is not loaded would load it"


async def test_a_daemon_that_drops_each_connection_is_not_tried_every_second() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        for _ in range(3):
            await heard.until(lambda: daemon.lines and len(daemon.resumed) > len(heard.pauses))
            count = len(heard.pauses)
            await daemon.hang_up()
            await heard.until(lambda count=count: len(heard.pauses) > count)
        assert heard.pauses[:3] == [1.0, 2.0, 4.0]


async def test_a_session_that_shows_another_conversation_is_followed_there() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: daemon.resumed)
        daemon.closed.clear()
        heard.present = OTHER
        await heard.until(lambda: daemon.resumed == [THREAD, OTHER])
        assert daemon.closed.is_set(), "the one it left is let go"
        await heard.until(lambda: len(daemon.lines) == 1)
        await daemon.say(ended(), started(thread=OTHER))
        await heard.until(lambda: heard.events)
        assert heard.events == [TurnStarted(OTHER, TURN, AT)]


async def test_a_session_with_no_proven_conversation_is_not_listened_to() -> None:
    async with ListenedDaemon() as daemon, listening(daemon, present=None) as heard:
        await heard.until(lambda: len(heard.pauses) > 3)
        assert daemon.connections == 0 and heard.runner.calls == []
        heard.present = THREAD
        await heard.until(lambda: daemon.resumed)
        daemon.closed.clear()
        heard.present = None
        await heard.until(daemon.closed.is_set)


async def test_a_conversation_that_could_not_be_read_is_not_left() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: daemon.resumed)
        heard.present = OSError("the store is busy")
        await asyncio.sleep(0.1)
        await daemon.say(started())
        await heard.until(lambda: heard.events)
        assert daemon.connections == 1


async def test_a_session_that_ends_is_let_go() -> None:
    async with ListenedDaemon() as daemon:
        async with listening(daemon):
            async with asyncio.timeout(5):
                while not daemon.resumed:
                    await asyncio.sleep(0.005)
            assert not daemon.closed.is_set()
        async with asyncio.timeout(5):
            await daemon.closed.wait()


async def test_a_listener_outlives_the_deadline_of_a_question() -> None:
    async with ListenedDaemon() as daemon:
        heard = Heard(daemon)
        client, _ = _client(daemon.path, timeout=0.2)
        heard.watch = CodexThreadWatch(client, heard._present, now=lambda: AT)
        task = asyncio.create_task(heard.watch.listen(SESSION, heard.tell))
        await heard.until(lambda: daemon.resumed)
        await asyncio.sleep(0.4)
        await daemon.say(started())
        await heard.until(lambda: heard.events)
        assert heard.events == [TurnStarted(THREAD, TURN, AT)]
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _missed(daemon: ListenedDaemon, heard: Heard) -> None:
    """A turn is heard to start, and ends while the connection is away."""
    await heard.until(lambda: daemon.resumed)
    await daemon.say(started())
    await heard.until(lambda: heard.events)
    daemon.turns = [{"id": TURN, "status": "completed", "items": [{"type": "agentMessage"}]}]


async def test_an_end_that_is_both_listed_and_heard_is_told_once() -> None:
    """The turn ends between the two questions a listener begins with."""
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await _missed(daemon, heard)
        daemon.asks = [ended()]
        await daemon.hang_up()
        await heard.until(lambda: len(daemon.resumed) == 2 and daemon.lines)
        await daemon.say(started("after"))
        await heard.until(lambda: TurnStarted(THREAD, "after", AT) in heard.events)
        assert heard.events[1:-1] == [
            Lost(THREAD, AT),
            TurnEnded(THREAD, TURN, AT, answered=True),
        ]


async def test_a_missed_end_leaves_the_next_turns_question_one_that_stood() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await _missed(daemon, heard)
        daemon.turns.insert(0, {"id": "after", "status": "inProgress"})
        daemon.state, daemon.asks = WAITS, [request(COMMAND, turn="after")]
        await daemon.hang_up()
        await heard.until(lambda: any(isinstance(each, Waiting) for each in heard.events))
        assert heard.events[-1] == Waiting(THREAD, "after", AT, WaitKind.COMMAND, stood=True)


async def test_an_event_nobody_could_take_is_logged_and_the_next_is_told(caplog) -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        heard.refuses = (TurnStarted, Lost)
        await heard.until(lambda: daemon.resumed)
        await daemon.say(started(), ended())
        await heard.until(lambda: heard.events)
        assert daemon.connections == 1, "it is not the daemon that failed"
        await daemon.hang_up()
        await heard.until(lambda: len(daemon.resumed) == 2 and daemon.lines)
        await daemon.say(ended("after"))
        await heard.until(lambda: len(heard.events) == 2)
        assert [each.turn for each in heard.events] == [TURN, "after"]
        assert len([each for each in caplog.records if each.exc_info]) == 2


async def test_turns_that_cannot_be_listed_do_not_keep_the_next_ones_unheard() -> None:
    """A message over the client's bound ends the connection each time it is asked for."""
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await _missed(daemon, heard)
        daemon.turns = [{"id": TURN, "status": "inProgress", "items": ["x" * (2 << 20)]}]
        daemon.state = ACTIVE
        await daemon.hang_up()
        await heard.until(lambda: len(daemon.resumed) == 3 and daemon.lines)
        await daemon.say(ended())
        await heard.until(lambda: any(isinstance(each, TurnEnded) for each in heard.events))


async def test_a_connection_that_stood_long_is_opened_again_at_once(monkeypatch) -> None:
    monkeypatch.setattr(thread_watch, "_STEADY_SECONDS", 0.0)
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        for _ in range(3):
            await heard.until(lambda: daemon.lines and len(daemon.resumed) > len(heard.pauses))
            count = len(heard.pauses)
            await asyncio.sleep(0.02)
            await daemon.hang_up()
            await heard.until(lambda count=count: len(heard.pauses) > count)
        assert heard.pauses[:3] == [1.0, 1.0, 1.0]


async def test_the_daemon_says_whether_it_tells_a_listener_and_resumes_nothing() -> None:
    """What `doctor` asks, which runs apart from the service."""
    async with ListenedDaemon() as daemon:
        client, _ = _client(daemon.path)

        assert await client.offers(thread_watch.RESUME) is True
        (asked,) = [m for m in daemon.received if m.get("method") == thread_watch.RESUME]
        assert asked["params"] == {}, "it names no thread"

    assert await client.offers(thread_watch.RESUME) is None, "no daemon says nothing"


# --- what still runs -------------------------------------------------------------------------

HELPER, NESTED = "01a2cd8a-2ffe-7a42-85c1-a08fe08067a0", "01a2cd8a-2ffe-7a42-85c1-a08fe08067a1"
NOTHING, SHELL, HELPS = BackgroundWork(), BackgroundWork(shells=1), BackgroundWork(helpers=1)


def item(
    what: str,
    identity: str = "call_1",
    thread: str = THREAD,
    *,
    kind: str = "commandExecution",
    source: str = "unifiedExecStartup",
    output: str = SECRET,
    how: str | None = None,
) -> dict:
    """In the daemon's own order: what was heard of 0.180.0 on 2026-12-31."""
    about = {
        "type": kind,
        "id": identity,
        "command": SECRET,
        "source": source,
        "status": how or ("inProgress" if what == "started" else "completed"),
        "aggregatedOutput": output,
    }
    return {
        "method": f"item/{what}",
        "params": {"item": about, "threadId": thread, "turnId": TURN},
    }


class WorkingDaemon(ListenedDaemon):
    """One that says of each loaded thread its status and its parent, and which commands run."""

    def __init__(self) -> None:
        super().__init__()
        self.others: dict[str, tuple[dict, str | None]] = {}
        self.commands: dict[str, list[str]] = {}
        self.offers_commands = True

    def _answered(self, message):
        method, params = message.get("method"), message.get("params", {})
        result: dict | None = None
        if method == "thread/loaded/list":
            result = {"data": [self.thread, *self.others], "nextCursor": None}
        elif method == "thread/read" and params["threadId"] != self.thread:
            if params["threadId"] not in self.others:
                return ({"id": message["id"], "error": {"code": -32600, "message": "no"}},)
            what, parent = self.others[params["threadId"]]
            result = {"thread": {"status": what, "parentThreadId": parent, "preview": SECRET}}
        elif method == "thread/backgroundTerminals/list":
            if not self.offers_commands:
                return ({"id": message["id"], "error": {"code": -32601, "message": "no"}},)
            rows = self.commands.get(params["threadId"], [])
            result = {"data": [{"itemId": each, "command": SECRET} for each in rows]}
        if result is None:
            return super()._answered(message)
        return ({"id": message["id"], "result": result},)


@contextlib.asynccontextmanager
async def working(daemon: WorkingDaemon, **known) -> AsyncIterator[Heard]:
    async with daemon, listening(daemon, **known) as heard:
        await heard.until(lambda: heard.working)
        yield heard


async def test_a_command_that_outlives_its_turn_is_counted_until_it_ends() -> None:
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        assert heard.runs == (False, NOTHING)
        await daemon.say(started(), item("started"), item("completed", "m", kind="agentMessage"))
        await daemon.say(ended())
        await heard.until(lambda: heard.runs == (False, SHELL))
        assert isinstance(heard.events[-1], TurnEnded)
        await daemon.say(item("completed"))
        await heard.until(lambda: heard.runs == (False, NOTHING))
        assert SECRET not in repr(heard.working)


@pytest.mark.parametrize("how", ["completed", "failed", "declined"])
async def test_a_command_that_ends_inside_its_turn_leaves_nothing(how) -> None:
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        await daemon.say(started(), item("started"), item("completed", how=how), ended())
        await heard.until(lambda: heard.events and heard.runs == (False, NOTHING))


async def test_a_command_the_owner_runs_himself_is_no_work_of_the_agents() -> None:
    """A `!` command is a turn while it runs, and the line that binds a session is one."""
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        await daemon.say(started(), item("started", source="userShell"), ended(items=()))
        await heard.until(lambda: len(heard.events) == 2 and heard.runs == (False, NOTHING))
        assert all(each.work == NOTHING for each in heard.working)


async def test_an_interrupted_turn_leaves_what_really_runs() -> None:
    """Measured on 0.180.0, 2026-12-31: Escape ends the turn and no command of it, and `/stop` is
    told as the end of each."""
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        await daemon.say(started(), item("started"), ended(status="interrupted", items=()))
        await heard.until(lambda: heard.runs == (False, SHELL))
        await daemon.say(item("completed", how="failed"))
        await heard.until(lambda: heard.runs == (False, NOTHING))


async def test_a_helper_is_counted_while_its_thread_is_active() -> None:
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        daemon.others[HELPER] = (ACTIVE, THREAD)
        await daemon.say(started(), status(IDLE, HELPER), status(ACTIVE, HELPER))
        await daemon.say(started(thread=HELPER), ended())
        await heard.until(lambda: heard.runs == (False, HELPS))
        await daemon.say(status(IDLE, HELPER), ended(thread=HELPER))
        await heard.until(lambda: heard.runs == (False, NOTHING))
        assert [type(each) for each in heard.events] == [TurnStarted, TurnEnded]
        await daemon.say(status(ACTIVE, HELPER))
        await heard.until(lambda: heard.runs == (False, HELPS))
        asked = [m for m in daemon.received if m.get("params", {}).get("threadId") == HELPER]
        assert len([m for m in asked if m["method"] == "thread/read"]) == 1


async def test_a_helpers_own_helper_and_command_are_work_of_the_session() -> None:
    """The helper's command was heard under the helper's thread, after that was idle."""
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        daemon.others = {HELPER: (IDLE, THREAD), NESTED: (ACTIVE, HELPER)}
        await daemon.say(status(ACTIVE, NESTED), item("started", thread=HELPER))
        await heard.until(lambda: heard.runs == (False, BackgroundWork(shells=1, helpers=1)))
        await daemon.say(status({"type": "notLoaded"}, HELPER), status(IDLE, NESTED))
        await heard.until(lambda: heard.runs == (False, NOTHING))


@pytest.mark.parametrize("parent", [None, OTHER, "unknown"])
async def test_another_threads_work_is_not_the_sessions(parent) -> None:
    """Codex's own thread, which names a session, and another session's helper."""
    daemon = WorkingDaemon()
    daemon.others = {HELPER: (ACTIVE, parent), OTHER: (ACTIVE, None)}
    daemon.commands = {HELPER: ["call_9"], OTHER: ["call_8"]}
    async with working(daemon) as heard:
        await daemon.say(status(ACTIVE, HELPER), item("started", thread=HELPER))
        await daemon.say(status(ACTIVE, OTHER), item("started", "call_2", thread=OTHER))
        await daemon.say(started(), ended())
        await heard.until(lambda: len(heard.events) == 2 and heard.runs == (False, NOTHING))
        assert all(each.work == NOTHING for each in heard.working)


async def test_a_listener_that_begins_asks_what_runs_already() -> None:
    daemon = WorkingDaemon()
    daemon.others = {HELPER: (ACTIVE, THREAD), NESTED: (IDLE, HELPER), OTHER: (ACTIVE, None)}
    daemon.commands = {THREAD: ["call_1"], NESTED: ["call_2"], OTHER: ["call_3"]}
    async with working(daemon) as heard:
        assert heard.runs == (False, BackgroundWork(shells=2, helpers=1))
        await daemon.say(status(IDLE, HELPER), item("completed"))
        await daemon.say(item("completed", "call_2", NESTED))
        await heard.until(lambda: heard.runs == (False, NOTHING))


async def test_what_a_daemon_cannot_say_is_taken_as_over() -> None:
    """After a restart the owner is told a finish too early rather than never."""
    daemon = WorkingDaemon()
    daemon.offers_commands, daemon.commands = False, {THREAD: ["call_1"]}
    async with working(daemon) as heard:
        assert heard.runs == (False, NOTHING)


async def test_work_that_ends_while_the_connection_is_away_is_found_over() -> None:
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        await daemon.say(started(), item("started"), item("started", "call_2"), ended())
        await heard.until(lambda: heard.runs == (False, BackgroundWork(shells=2)))
        daemon.commands = {THREAD: ["call_2"]}
        await daemon.hang_up()
        await heard.until(lambda: heard.runs == (False, SHELL))
        daemon.commands = {}
        await daemon.hang_up()
        await heard.until(lambda: heard.runs == (False, NOTHING))


async def test_work_is_over_for_a_session_that_shows_another_conversation() -> None:
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        await daemon.say(item("started"))
        await heard.until(lambda: heard.runs == (False, SHELL))
        daemon.others = {OTHER: (IDLE, None)}
        heard.present = OTHER
        await heard.until(lambda: heard.working[-1].conversation == OTHER)
        told = [(each.conversation, each.work) for each in heard.working[-3:]]
        assert told == [(THREAD, SHELL), (THREAD, NOTHING), (OTHER, NOTHING)]


@pytest.mark.parametrize("gone", ["unloaded", "no conversation", "no daemon"])
async def test_work_nobody_can_ask_about_is_over_after_a_while(gone, monkeypatch) -> None:
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        await daemon.say(item("started"))
        await heard.until(lambda: heard.runs == (False, SHELL))
        if gone == "unloaded":
            daemon.state = {"type": "notLoaded"}
        elif gone == "no conversation":
            heard.present = None
        else:
            daemon.path.unlink()
        await daemon.hang_up()
        await heard.until(lambda: any(isinstance(each, Lost) for each in heard.events))
        await asyncio.sleep(0.05)
        assert heard.runs == (False, SHELL), "a lost connection says nothing of the work"
        monkeypatch.setattr(thread_watch, "_GIVE_UP_SECONDS", 0.1)
        await heard.until(lambda: heard.runs == (False, NOTHING))


async def test_a_session_nobody_ever_listened_to_is_told_to_have_no_work(monkeypatch) -> None:
    """Or a pause from before a restart would stand for ever."""
    monkeypatch.setattr(thread_watch, "_GIVE_UP_SECONDS", 0.05)
    async with WorkingDaemon() as daemon, listening(daemon, present=None) as heard:
        await heard.until(lambda: heard.working)
        await asyncio.sleep(0.1)
        assert heard.working == [Working(None, AT, False, NOTHING)], "and once"


@pytest.mark.parametrize("what", ["agentMessage", "commandExecution"])
async def test_an_item_too_long_to_take_costs_nothing_else(what) -> None:
    """One of 2.1 MB was sent when a command had printed 3 MB (0.180.0, 2026-12-31)."""
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        await daemon.say(started(), item("started"))
        await daemon.say(item("completed", kind=what, output='"' * (3 << 19)), ended())
        await heard.until(lambda: heard.runs is not None and len(heard.events) == 2)
        left = NOTHING if what == "commandExecution" else SHELL
        await heard.until(lambda: heard.runs == (False, left))
        assert heard.events == [
            TurnStarted(THREAD, TURN, AT),
            TurnEnded(THREAD, TURN, AT, answered=True),
        ]
        assert daemon.connections == 1


async def test_a_turns_end_too_long_to_take_is_asked_for_again() -> None:
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        await daemon.say(started())
        await heard.until(lambda: heard.events)
        long = ended()
        long["params"]["turn"]["items"][0]["text"] = "x" * (2 << 20)
        daemon.turns = [{"id": TURN, "status": "completed", "items": [{"type": "agentMessage"}]}]
        with contextlib.suppress(ConnectionError):  # it is hung up on while it sends
            await daemon.say(long)
        await heard.until(lambda: any(isinstance(each, TurnEnded) for each in heard.events))
        assert heard.events[1:] == [Lost(THREAD, AT), TurnEnded(THREAD, TURN, AT, answered=True)]


async def test_work_that_seems_to_run_for_long_is_asked_about_again(monkeypatch) -> None:
    """No end of a command was seen to go untold, but one would keep the session paused."""
    monkeypatch.setattr(thread_watch, "_ASK_AGAIN_SECONDS", 0.05)
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        await daemon.say(item("started"))
        await heard.until(lambda: heard.runs == (False, SHELL))
        await heard.until(lambda: heard.runs == (False, NOTHING))
        assert heard.events == [], "it left by itself, and lost nothing"
        assert heard.pauses == []


async def test_a_turn_that_runs_long_is_not_left(monkeypatch) -> None:
    monkeypatch.setattr(thread_watch, "_ASK_AGAIN_SECONDS", 0.02)
    daemon = WorkingDaemon()
    async with working(daemon) as heard:
        await daemon.say(started(), item("started"))
        await asyncio.sleep(0.15)
        assert daemon.connections == 1
        assert heard.runs == (True, SHELL)


async def test_a_thread_whose_answer_ends_the_connection_is_asked_about_once() -> None:
    daemon = WorkingDaemon()
    daemon.others = {HELPER: (ACTIVE, "x" * (2 << 20))}
    async with working(daemon) as heard:
        assert daemon.connections == 2
        assert heard.runs == (False, NOTHING)


async def test_every_page_of_what_runs_already_is_read() -> None:
    class Paging(WorkingDaemon):
        def _answered(self, message):
            answers = super()._answered(message)
            if message.get("method") in ("thread/loaded/list", "thread/backgroundTerminals/list"):
                rows = answers[0]["result"]["data"]
                at = int(message["params"].get("cursor", 0))
                more = str(at + 1) if at + 1 < len(rows) else None
                answers[0]["result"] = {"data": rows[at : at + 1], "nextCursor": more}
            return answers

    daemon = Paging()
    daemon.others = {OTHER: (ACTIVE, None), HELPER: (ACTIVE, THREAD)}
    daemon.commands = {THREAD: ["call_1", "call_2"]}
    async with working(daemon) as heard:
        assert heard.runs == (False, BackgroundWork(shells=2, helpers=1))


async def test_a_helper_whose_parent_was_not_told_in_time_is_asked_about_again(monkeypatch) -> None:
    class Slow(WorkingDaemon):
        silent = 1

        def _answered(self, message):
            asked = message.get("params", {}).get("threadId")
            if message.get("method") == "thread/read" and asked == HELPER and self.silent:
                self.silent -= 1
                return ()
            return super()._answered(message)

    monkeypatch.setattr(thread_watch, "_ANSWER_SECONDS", 0.05)
    daemon = Slow()
    daemon.others = {HELPER: (ACTIVE, THREAD)}
    async with working(daemon) as heard:
        assert heard.runs == (False, HELPS)


# --- what the agent does now ------------------------------------------------------------------

RECORD = Path(__file__).parents[5] / "docs" / "acceptance-codex-live-items.md"
BEGAN_MS = 1798718400250
BEGAN = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=BEGAN_MS)


def step(what: str, identity: str = "c1", thread: str = THREAD, ms: int = 0, **about) -> dict:
    """An item with the keys docs/acceptance-codex-live-items.md names."""
    about = {"type": "commandExecution", "status": "inProgress", "source": "agent", **about}
    when = {"startedAtMs": BEGAN_MS + ms} if what == "started" else {"completedAtMs": BEGAN_MS}
    params = {"item": {"id": identity, **about}, "threadId": thread, "turnId": TURN, **when}
    return {"method": f"item/{what}", "params": params}


def runs(command: str, identity: str = "c1", **about) -> dict:
    return step("started", identity, command=command, **about)


def plan(*statuses: str, thread: str = THREAD) -> dict:
    steps = [{"step": SECRET, "status": each} for each in statuses]
    params = {"threadId": thread, "turnId": TURN, "explanation": SECRET, "plan": steps}
    return {"method": "turn/plan/updated", "params": params}


def command(text: str, identity: str = "c1", ms: int = 0) -> CurrentStep:
    return CurrentStep(StepKind.COMMAND, text, BEGAN + timedelta(milliseconds=ms), identity)


def test_the_plan_is_heard_only_while_the_record_says_the_pane_does_not_change() -> None:
    (verdict,) = re.findall(r"^Verdict \(pane unchanged\): (\w+)", RECORD.read_text(), re.M)
    assert ("turn/plan/updated" not in thread_watch._UNHEARD) is (verdict == "yes")
    assert {"item/commandExecution/outputDelta", "item/fileChange/outputDelta"} <= set(
        thread_watch._UNHEARD
    ), "what a command prints is not asked for"


@pytest.mark.parametrize(
    ("said", "text"),
    [
        ("/bin/bash -lc 'make test'", "make test"),
        ("/bin/bash -c 'make test'", "make test"),
        ('/usr/bin/zsh -lc "echo \\"a b\\""', 'echo "a b"'),
        ("/bin/bash -lc 'echo '\\''it'\\'' | wc'", "echo 'it' | wc"),
        ("/bin/bash -lc 'cat <<E\nsome text\nE'", "cat <<E\nsome text\nE"),
        ("make test", "make test"),
        ("python -c 'print(1)' again", "python -c 'print(1)' again"),
        ("echo 'never closed", "echo 'never closed"),
        ("", ""),
    ],
)
async def test_a_command_is_a_step_with_the_text_the_agent_wrote(said: str, text: str) -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: heard.doing)
        assert heard.does == (None, None), "what an earlier listener left is over"
        await daemon.say(started(), runs(said))
        await heard.until(lambda: heard.does[0])
        assert heard.does == (command(text), None)
        assert heard.doing[-1].conversation == THREAD


async def test_a_command_that_holds_a_whole_file_is_cut_and_not_split_whole() -> None:
    long = "cat > notes.txt <<E " + "word " * 40_000
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: heard.doing)
        await daemon.say(started(), runs(f"/bin/bash -lc '{long}'"))
        await heard.until(lambda: heard.does[0])
        text = heard.does[0].text
        assert long.startswith(text) and 160 < len(text) < 5000


@pytest.mark.parametrize(
    ("paths", "text"),
    [
        (["/w/src/service.py"], "service.py"),
        (["/w/a.py", "/w/b.py", "/w/c.py"], "a.py and 2 more"),
        ([], ""),
        ([None], ""),
    ],
)
async def test_a_change_of_files_names_the_first_and_counts_the_rest(paths, text) -> None:
    changes = [{"path": each, "kind": {"type": "update"}, "diff": SECRET} for each in paths]
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: heard.doing)
        await daemon.say(started(), step("started", type="fileChange", changes=changes))
        await heard.until(lambda: heard.does[0])
        assert heard.does == (CurrentStep(StepKind.FILE, text, BEGAN, "c1"), None)
        assert SECRET not in f"{heard.doing}{heard.does[0].text}"


async def test_a_helper_is_a_step_while_the_agent_waits_for_it_and_not_as_it_is_started() -> None:
    call = {"type": "collabAgentToolCall", "prompt": SECRET}
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: heard.doing)
        await daemon.say(started(), step("started", "c0", **call, tool="spawnAgent"))
        await daemon.say(step("started", "c1", **call, tool="wait"))
        await heard.until(lambda: heard.does[0])
        assert [each.step for each in heard.doing if each.step] == [
            CurrentStep(StepKind.HELPER, "", BEGAN, "c1")
        ]
        await daemon.say(step("completed", "c1", **call, tool="wait"))
        await heard.until(lambda: heard.does == (None, None))


async def test_an_end_clears_its_own_step_and_no_newer_one() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: heard.doing)
        await daemon.say(started(), runs("one", "c1"), step("started", "c2", ms=5, command="two"))
        await heard.until(lambda: heard.does[0] == command("two", "c2", 5))
        told = len(heard.doing)
        await daemon.say(step("completed", "c1"), plan("pending"))
        await heard.until(lambda: heard.does[1])
        assert heard.does[0] == command("two", "c2", 5) and len(heard.doing) == told + 1
        await daemon.say(runs("three", "c3"), step("completed", "c3"), step("completed", "c2"))
        await heard.until(lambda: heard.does[0] is None)


async def test_the_older_of_two_steps_stands_again_when_the_newer_ends() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: heard.doing)
        await daemon.say(started(), runs("one", "c1"), step("started", "c2", ms=5, command="two"))
        await daemon.say(step("completed", "c2"))
        await heard.until(lambda: len(heard.doing) == 4)
        assert heard.does[0] == command("one")


async def test_a_plan_is_how_much_of_it_is_done() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: heard.doing)
        await daemon.say(started(), plan("completed", "completed", "inProgress", "pending"))
        await heard.until(lambda: heard.does == (None, PlanProgress(2, 4)))
        await daemon.say(plan())
        await heard.until(lambda: heard.does == (None, None))
        assert SECRET not in repr(heard.doing)


@pytest.mark.parametrize("how", ["completed", "interrupted"])
async def test_a_turns_end_ends_its_step_and_its_plan(how: str) -> None:
    """Escape sends the end of the turn, and the command's own end much later or never."""
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: heard.doing)
        await daemon.say(started(), runs("sleep 20"), plan("pending"))
        await heard.until(lambda: heard.does == (command("sleep 20"), PlanProgress(0, 1)))
        await daemon.say(ended(status=how))
        await heard.until(lambda: heard.does == (None, None))
        await daemon.say(started("next"), step("completed", "c1"))
        await heard.until(lambda: len(heard.events) == 3)
        assert heard.does == (None, None)
        assert [type(each) for each in heard.events] == [TurnStarted, TurnEnded, TurnStarted]


@pytest.mark.parametrize(
    "said",
    [
        step("started", thread=OTHER, command="theirs"),
        plan("completed", thread=OTHER),
        runs("theirs", source="userShell"),
        step("started", type="agentMessage", text=SECRET),
        step("started", type="reasoning"),
        step("started", type="subAgentActivity", kind="started"),
        {"method": "item/started", "params": {"item": SECRET, "threadId": THREAD}},
        {"method": "item/started", "params": {"item": {"type": "fileChange", "id": "c9"}}},
        {"method": "turn/plan/updated", "params": {"threadId": THREAD, "plan": SECRET}},
    ],
)
async def test_what_is_no_step_of_the_agents_is_told_as_none(said: dict) -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: heard.doing)
        await daemon.say(started(), said, runs("make test", "own"))
        await heard.until(lambda: heard.does[0])
        assert heard.does == (command("make test", "own"), None)
        assert len(heard.doing) == 2


async def test_a_lost_connection_leaves_no_step_and_what_still_runs_is_told_again() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: heard.doing)
        await daemon.say(started(), runs("sleep 20"), plan("completed", "pending"))
        await heard.until(lambda: heard.does[1])
        daemon.state, daemon.turns = ACTIVE, [{"id": TURN, "status": "inProgress"}]
        daemon.asks = [runs("sleep 20")]
        told = len(heard.doing)
        await daemon.hang_up()
        await heard.until(lambda: len(heard.doing) == told + 2)
        assert [(each.step, each.plan) for each in heard.doing[told:]] == [
            (None, None),
            (command("sleep 20"), None),
        ], "the plan is not told again, so it is unknown"


async def test_a_session_that_shows_another_conversation_does_nothing_of_the_first() -> None:
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: heard.doing)
        await daemon.say(started(), runs("sleep 20"))
        await heard.until(lambda: heard.does[0])
        heard.present = None
        await heard.until(lambda: heard.does == (None, None))


async def test_a_step_with_no_time_of_its_own_begins_when_it_is_heard() -> None:
    said = runs("make test")
    said["params"]["startedAtMs"] = 10**30
    async with ListenedDaemon() as daemon, listening(daemon) as heard:
        await heard.until(lambda: heard.doing)
        await daemon.say(started(), said)
        await heard.until(lambda: heard.does[0])
        assert heard.does[0].began_at == AT
