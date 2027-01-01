"""Codex's last answer is the newest finished turn's, of the conversation its pane shows.

The daemon here answers `thread/turns/list` as the real one was measured to
(`docs/acceptance-last-answer.md`).
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from codex_daemon import NOT_OFFERED, THREAD, AnsweringDaemon, _client, refused, said, turn

from remote_agents.adapters.agents.codex.last_answer import CodexLastAnswer
from remote_agents.domain.models import SessionId
from remote_agents.ports.last_answer import AnswerState, LastAnswer

SESSION = SessionId.new()
OTHER = "01a2c474-ad9c-7b23-8448-0c935c535e88"


class _Pane:
    def __init__(self) -> None:
        self.proven: str | None = THREAD
        self.title = "Fix the tabs | project"

    async def present_conversation(self, session_id: SessionId) -> str | None:
        assert session_id == SESSION
        return self.proven

    async def pane_title(self, session_id: SessionId) -> str:
        return self.title


@pytest.fixture
def pane() -> _Pane:
    return _Pane()


@pytest.fixture
async def daemon() -> AsyncIterator[AnsweringDaemon]:
    async with AnsweringDaemon() as daemon:
        daemon.thread()
        yield daemon


async def _read(daemon: AnsweringDaemon, pane: _Pane, *, timeout: float = 5.0) -> LastAnswer:
    client, _ = _client(daemon.path, timeout=timeout)
    return await CodexLastAnswer(client, pane.present_conversation, pane.pane_title).read(SESSION)


@pytest.mark.parametrize("phase", ["final_answer", None])
async def test_the_answer_is_the_newest_turns(daemon, pane, phase) -> None:
    daemon.turns[THREAD] = [turn(said("The newest.", phase)), turn(said("An older one."))]
    assert await _read(daemon, pane) == LastAnswer.of("The newest.")
    assert daemon.listed == [{"threadId": THREAD, "limit": 1, "itemsView": "summary"}]
    assert daemon.started == [], "reading an answer started a turn"


@pytest.mark.parametrize(
    "newest",
    [
        turn(said("Half of"), status="inProgress"),
        turn(said("Half of"), status="interrupted"),
        turn(said("Half of"), status="failed"),
        turn(),  # no word, or `/compact`
    ],
)
async def test_a_turn_without_a_finished_answer_is_passed_over(daemon, pane, newest) -> None:
    daemon.threads[THREAD]["status"] = {"type": "active", "activeFlags": []}
    daemon.turns[THREAD] = [newest, turn(said("The last finished."))]
    assert await _read(daemon, pane) == LastAnswer.of("The last finished.")


async def test_commentary_is_no_answer_and_does_not_hide_the_one_beside_it(daemon, pane) -> None:
    """A conversation an older Codex wrote: its summary holds the last message of any phase."""
    talk = said("I will look.", "commentary")
    daemon.turns[THREAD] = [
        turn(talk, full=[said("The answer."), talk]),
        turn(said("An older one.")),
    ]
    assert await _read(daemon, pane) == LastAnswer.of("The answer.")

    daemon.turns[THREAD][0] = turn(talk)
    assert await _read(daemon, pane) == LastAnswer.of("An older one.")


async def test_before_any_answer_there_is_none(daemon, pane) -> None:
    assert await _read(daemon, pane) == LastAnswer.without(AnswerState.NONE)
    daemon.refusal = refused(
        f"thread {THREAD} is not materialized yet; thread/turns/list is unavailable before first"
        " user message"
    )
    assert await _read(daemon, pane) == LastAnswer.without(AnswerState.NONE)


async def test_a_conversation_the_pane_has_not_proven_is_not_read(daemon, pane) -> None:
    daemon.turns[THREAD] = [turn(said("Somebody else's."))]
    pane.proven = None
    assert await _read(daemon, pane) == LastAnswer.without(AnswerState.UNPROVEN)
    assert daemon.connections == 0


@pytest.mark.parametrize("title", ["project", "Another task | project", "user@host"])
async def test_a_pane_that_shows_another_conversation_is_not_answered_for(
    daemon, pane, title
) -> None:
    """Just after `/new` or `/resume`: the proven one is the one it left."""
    daemon.turns[THREAD] = [turn(said("Of the one it left."))]
    pane.title = title
    assert await _read(daemon, pane) == LastAnswer.without(AnswerState.UNPROVEN)
    assert daemon.listed == []


async def test_a_pane_that_could_show_either_of_two_is_not_answered_for(daemon, pane) -> None:
    daemon.thread(OTHER)
    daemon.turns[THREAD] = [turn(said("Of one of them."))]
    assert await _read(daemon, pane) == LastAnswer.without(AnswerState.UNPROVEN)


async def test_with_no_daemon_it_is_unreachable(daemon, pane) -> None:
    daemon.path.unlink()
    assert await _read(daemon, pane) == LastAnswer.without(AnswerState.UNREACHABLE)


@pytest.mark.parametrize("refusal", [NOT_OFFERED, refused("something else")])
async def test_a_daemon_that_refuses_is_unreachable(daemon, pane, refusal) -> None:
    daemon.refusal = refusal
    assert await _read(daemon, pane) == LastAnswer.without(AnswerState.UNREACHABLE)


async def test_an_answer_over_a_megabyte_is_read(daemon, pane) -> None:
    long = "a line of a long answer\n" * 50_000
    assert len(long) > 1 << 20
    daemon.turns[THREAD] = [turn(said(long))]
    assert await _read(daemon, pane) == LastAnswer.of(long)
