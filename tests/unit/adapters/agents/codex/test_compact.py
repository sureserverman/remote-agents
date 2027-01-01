"""Compacting a Codex session: one call to its daemon, for the conversation its pane shows.

The daemon here answers as the real one was measured to (`docs/acceptance-compact.md`). Above all,
the real one ends a running turn to compact, and says nothing of it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from codex_daemon import NOT_OFFERED, THREAD, ThreadsDaemon, _client, refused

from remote_agents.adapters.agents.codex.compact import CodexCompact
from remote_agents.domain.models import SessionId
from remote_agents.ports.session_compact import CompactOutcome, CompactResult

SESSION = SessionId.new()
OTHER = "01a2c474-ad9c-7b23-8448-0c935c535e88"
BUSY = CompactResult(CompactOutcome.BUSY)
UNCONFIRMED = CompactResult(CompactOutcome.UNCONFIRMED)


class _Pane:
    def __init__(self) -> None:
        self.proven: str | None = THREAD
        self.title = "Fix the tabs | project"

    async def present_conversation(self, session_id: SessionId) -> str | None:
        assert session_id == SESSION
        return self.proven

    async def pane_title(self, session_id: SessionId) -> str:
        assert session_id == SESSION
        return self.title


@pytest.fixture
def pane() -> _Pane:
    return _Pane()


@pytest.fixture
async def daemon() -> AsyncIterator[ThreadsDaemon]:
    async with ThreadsDaemon() as daemon:
        daemon.thread()
        yield daemon


async def _compact(daemon: ThreadsDaemon, pane: _Pane) -> CompactResult:
    client, _ = _client(daemon.path, timeout=2.0)
    return await CodexCompact(client, pane.present_conversation, pane.pane_title).compact(SESSION)


async def test_the_proven_conversation_is_compacted_once(daemon, pane) -> None:
    daemon.thread(OTHER, name="Another task")
    assert await _compact(daemon, pane) == CompactResult(CompactOutcome.STARTED)
    assert daemon.compacted == [{"threadId": THREAD}]


async def test_a_conversation_the_pane_has_not_proven_is_left_alone(daemon, pane) -> None:
    pane.proven = None
    assert await _compact(daemon, pane) == CompactResult.unavailable("no_conversation")
    assert daemon.connections == 0


@pytest.mark.parametrize("title", ["project", "Another task | project", ""])
async def test_a_pane_that_left_its_proven_conversation_compacts_nothing(
    daemon, pane, title
) -> None:
    """After `/new` or `/resume`, before that is proven. Nobody would see it, and it is lost for
    good."""
    pane.title = title
    assert await _compact(daemon, pane) == CompactResult.unavailable("another_conversation")
    assert daemon.compacted == []


async def test_two_conversations_that_read_the_same_are_not_told_apart(daemon, pane) -> None:
    daemon.thread(OTHER)
    assert await _compact(daemon, pane) == CompactResult.unavailable("ambiguous_title")
    assert daemon.compacted == []


@pytest.mark.parametrize("flags", [[], ["waitingOnApproval"]])
async def test_a_session_at_work_is_not_asked(daemon, pane, flags) -> None:
    """A turn, a question, a `!` command, another compaction: the daemon would end each."""
    daemon.thread(status={"type": "active", "activeFlags": flags})
    assert await _compact(daemon, pane) == BUSY
    assert daemon.compacted == []


HELPER, ITS_OWN = "01a2d0d7-bc6d-7592-8162-40f3c7da7282", "01a2d0d9-9711-7583-b778-ffe499d36f45"
WORKING = {"type": "active", "activeFlags": []}


async def test_a_session_whose_sub_agent_works_is_not_asked(daemon, pane) -> None:
    """The conversation itself reads idle then (`docs/acceptance-codex-compact-subagent.md`)."""
    daemon.thread(HELPER, parentThreadId=THREAD, name=None, status=WORKING)
    assert await _compact(daemon, pane) == BUSY
    assert daemon.compacted == []

    daemon.threads[HELPER]["status"] = {"type": "idle"}
    assert await _compact(daemon, pane) == CompactResult(CompactOutcome.STARTED)


async def test_a_sub_agent_s_own_sub_agent_counts(daemon, pane) -> None:
    daemon.thread(ITS_OWN, parentThreadId=HELPER, name=None, status=WORKING)
    daemon.thread(HELPER, parentThreadId=THREAD, name=None)
    assert await _compact(daemon, pane) == BUSY
    assert daemon.compacted == []


async def test_what_works_for_another_conversation_does_not_count(daemon, pane) -> None:
    daemon.thread(OTHER, name="Another task", status=WORKING)
    daemon.thread(HELPER, parentThreadId=OTHER, name=None, status=WORKING)
    assert await _compact(daemon, pane) == CompactResult(CompactOutcome.STARTED)


async def test_a_pane_that_left_the_conversation_is_named_first(daemon, pane) -> None:
    """Busy would say that waiting helps."""
    daemon.thread(HELPER, parentThreadId=THREAD, name=None, status=WORKING)
    pane.title = "Another task | project"
    assert await _compact(daemon, pane) == CompactResult.unavailable("another_conversation")


async def test_the_thread_is_read_last_right_before_the_call(daemon, pane) -> None:
    daemon.thread(OTHER, name="Another task")
    await _compact(daemon, pane)
    *_, read, asked = [m for m in daemon.received if "id" in m]
    assert (read["method"], read["params"]["threadId"]) == ("thread/read", THREAD)
    assert asked["method"] == "thread/compact/start"


@pytest.mark.parametrize("error", [NOT_OFFERED, refused("no")])
async def test_a_daemon_that_refuses_compacted_nothing(daemon, pane, error) -> None:
    daemon.how = error
    assert (await _compact(daemon, pane)).outcome is CompactOutcome.UNAVAILABLE
    assert len(daemon.compacted) == 1


@pytest.mark.parametrize("how", ["lost", "other"])
async def test_a_call_with_no_clear_answer_is_unconfirmed_and_not_repeated(
    daemon, pane, how
) -> None:
    daemon.how = how
    assert await _compact(daemon, pane) == UNCONFIRMED
    assert len(daemon.compacted) == 1


async def test_with_no_daemon_nothing_is_compacted(daemon, pane) -> None:
    daemon.path.unlink()
    assert await _compact(daemon, pane) == CompactResult.unavailable("no_daemon")


async def test_a_conversation_the_daemon_has_let_go_is_not_compacted(daemon, pane) -> None:
    del daemon.threads[THREAD]
    assert await _compact(daemon, pane) == CompactResult.unavailable("not_loaded")


async def test_a_proof_or_a_title_that_cannot_be_read_compacts_nothing(daemon, pane) -> None:
    async def unread(session_id: SessionId) -> str:
        raise OSError("no")

    client, _ = _client(daemon.path, timeout=2.0)
    for found in (
        CodexCompact(client, unread, pane.pane_title),
        CodexCompact(client, pane.present_conversation, unread),
    ):
        assert (await found.compact(SESSION)).outcome is CompactOutcome.UNAVAILABLE
    assert daemon.compacted == []
