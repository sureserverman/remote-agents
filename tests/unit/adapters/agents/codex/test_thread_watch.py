"""A session's turns and waits are heard from Codex's daemon, by a client that only listens."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import dataclasses
import inspect
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from codex_daemon import THREAD, TURN, ListenedDaemon, _client

from remote_agents.adapters.agents.codex import thread_watch
from remote_agents.adapters.agents.codex.thread_watch import CodexThreadWatch
from remote_agents.domain.models import SessionId
from remote_agents.ports.thread_watch import Lost, TurnEnded, TurnStarted, Waiting, WaitKind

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
        self.events.append(event)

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
        assert {"item/completed", "item/agentMessage/delta", "turn/diff/updated"} <= unheard
        assert unheard.isdisjoint({"turn/started", "turn/completed", "thread/status/changed"})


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
