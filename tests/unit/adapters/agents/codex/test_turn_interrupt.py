"""Codex's running turn is ended by its own id, over the daemon, and nothing else is tried."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
from codex_daemon import THREAD, FakeDaemon, _client, _cooperative

from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions
from remote_agents.adapters.agents.codex.turn_interrupt import CodexTurnInterrupt
from remote_agents.domain.models import SessionId
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.turn_interrupt import InterruptOutcome

SESSION = SessionId.new()
TURN = "01a29f78-1ea2-7cd2-96ea-5cb1e402fe8f"
STARTED = datetime.fromtimestamp(1797971779, UTC)
RUNNING = {"id": TURN, "items": [], "status": "inProgress", "startedAt": 1797971779}


def _daemon(turns, *, interrupt=None, status="active") -> FakeDaemon:
    """`turns` is what `thread/turns/list` answers: turns, or a JSON-RPC error."""

    def answer(message):
        method = message.get("method")
        if method == "thread/read":
            if isinstance(status, dict):
                return ({"id": message["id"], "error": status},)
            return ({"id": message["id"], "result": {"thread": {"status": {"type": status}}}},)
        if method == "thread/turns/list":
            kind = "error" if isinstance(turns, dict) else "result"
            return ({"id": message["id"], kind: turns if kind == "error" else {"data": turns}},)
        if method == "turn/interrupt" and interrupt is not None:
            return interrupt(message)
        return _cooperative(message)

    return FakeDaemon(answer)


def _present(source: str | None = None):
    asked: list[str] = []

    async def present_conversation(session) -> str | None:
        asked.append(str(session))
        return source

    return present_conversation, asked


def _interrupt(
    daemon: FakeDaemon,
    present: str | None = THREAD,
    timeout: float = 5.0,
):
    client, _ = _client(daemon.path, timeout=timeout)
    present_conversation, asked = _present(present)
    return CodexTurnInterrupt(client, present_conversation), asked


def _sent(daemon: FakeDaemon, method: str) -> list[dict]:
    return [m["params"] for m in daemon.received if m.get("method") == method]


async def test_the_running_turn_is_ended_by_its_thread_and_its_id() -> None:
    async with _daemon([RUNNING]) as daemon:
        codex, asked = _interrupt(daemon)
        assert await codex.running_turn(SESSION) == STARTED
        assert daemon.connections == 1, "both questions share one connection and one deadline"
        assert _sent(daemon, "turn/interrupt") == [], "a look ends nothing"
        assert await codex.interrupt_turn(SESSION, STARTED) is InterruptOutcome.INTERRUPTED
        assert _sent(daemon, "turn/interrupt") == [{"threadId": THREAD, "turnId": TURN}]
        assert set(asked) == {str(SESSION)}


async def test_a_resumed_session_s_turn_is_the_one_in_the_thread_it_resumed() -> None:
    """With no mark, the present conversation is the thread it resumed."""
    async with _daemon([RUNNING]) as daemon:
        codex, _ = _interrupt(daemon, present=THREAD)
        assert await codex.running_turn(SESSION) == STARTED
        assert await codex.interrupt_turn(SESSION, STARTED) is InterruptOutcome.INTERRUPTED
        assert _sent(daemon, "turn/interrupt") == [{"threadId": THREAD, "turnId": TURN}]


async def test_a_trusted_mark_addresses_the_marked_thread_not_the_resumed_id() -> None:
    marked = "01a2a19e-0000-7000-8000-000000000001"
    async with _daemon([RUNNING]) as daemon:
        codex, _ = _interrupt(daemon, present=marked)
        assert await codex.running_turn(SESSION) == STARTED
        assert await codex.interrupt_turn(SESSION, STARTED) is InterruptOutcome.INTERRUPTED
        assert _sent(daemon, "turn/interrupt") == [{"threadId": marked, "turnId": TURN}]


@pytest.mark.parametrize(
    ("status", "turns"),
    [
        # Before its first message Codex refuses to list a thread's turns (0.179.0).
        ("idle", {"code": -32600, "message": f"thread {THREAD} is not materialized yet"}),
        ("active", []),
        ("active", [{**RUNNING, "status": "completed"}]),
        ("active", [{**RUNNING, "status": "interrupted"}]),
        # A session started off the shared daemon, or one whose thread it let go.
        ({"code": -32600, "message": f"thread not loaded: {THREAD}"}, []),
        ("notLoaded", []),
    ],
    ids=["never written to", "none", "completed", "interrupted", "off the daemon", "let go"],
)
async def test_with_no_running_turn_nothing_is_offered_or_sent(status, turns) -> None:
    async with _daemon(turns, status=status) as daemon:
        codex, _ = _interrupt(daemon)
        assert await codex.running_turn(SESSION) is None
        assert await codex.interrupt_turn(SESSION, STARTED) is InterruptOutcome.ALREADY_DONE
        assert _sent(daemon, "turn/interrupt") == []


async def test_a_session_bound_to_no_thread_asks_the_daemon_nothing() -> None:
    async with _daemon([RUNNING]) as daemon:
        codex, _ = _interrupt(daemon, present=None)
        assert await codex.running_turn(SESSION) is None
        assert await codex.interrupt_turn(SESSION, STARTED) is InterruptOutcome.ALREADY_DONE
        assert daemon.connections == 0


async def test_another_turn_than_the_one_offered_is_left_running() -> None:
    async with _daemon([{**RUNNING, "startedAt": RUNNING["startedAt"] + 9}]) as daemon:
        codex, _ = _interrupt(daemon)
        assert await codex.interrupt_turn(SESSION, STARTED) is InterruptOutcome.STALE
        assert _sent(daemon, "turn/interrupt") == []


def _silent(_message):
    return ()


def _refused(message):
    error = {"code": -32600, "message": "expected active turn id 01a2 but found 01a3"}
    return ({"id": message["id"], "error": error},)


@pytest.mark.parametrize("interrupt", [_silent, _refused])
async def test_an_unconfirmed_request_is_reported_and_not_repeated(interrupt) -> None:
    async with _daemon([RUNNING], interrupt=interrupt) as daemon:
        codex, _ = _interrupt(daemon, timeout=0.5)
        assert await codex.interrupt_turn(SESSION, STARTED) is InterruptOutcome.UNAVAILABLE
        assert len(_sent(daemon, "turn/interrupt")) == 1


@pytest.mark.parametrize(
    "turns",
    [
        {"code": -32601, "message": "no such method"},
        ["not a turn"],
        [{**RUNNING, "startedAt": None}],
        [{**RUNNING, "id": 5}],
    ],
)
async def test_an_answer_that_names_no_turn_is_a_failed_read(turns) -> None:
    async with _daemon(turns) as daemon:
        codex, _ = _interrupt(daemon)
        with pytest.raises(ThreadPermissionsError):
            await codex.running_turn(SESSION)
        with pytest.raises(ThreadPermissionsError):
            await codex.interrupt_turn(SESSION, STARTED)
        assert _sent(daemon, "turn/interrupt") == []


async def test_a_daemon_that_never_answers_is_given_up_on(tmp_path: Path) -> None:
    async def silent(_reader, _writer):
        await asyncio.sleep(5)

    async with _daemon([RUNNING]) as daemon:
        client = CodexThreadPermissions(runner=_client(daemon.path)[1], timeout=0.2)
        daemon.server.close()
        daemon.path.unlink(missing_ok=True)
        hung = await asyncio.start_unix_server(silent, path=str(daemon.path))
        with pytest.raises(ThreadPermissionsError, match="timed out"):
            await CodexTurnInterrupt(client, _present(THREAD)[0]).running_turn(SESSION)
        hung.close()
