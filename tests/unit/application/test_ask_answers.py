"""The one rule for answering a permission ask, whichever agent asked (Task 2.1)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

import pytest

from remote_agents.application.ask_answers import AskAnswering, AskOutcome, AskReading
from remote_agents.application.reconcile import SessionLocks
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_control import PendingPermission, PermissionAnswer
from remote_agents.ports.ask_answer import AskDelivery, AskUnreadable

SESSION = SessionId(UUID(int=1))
AGENT = ProfileId("some-agent")
ASK = PendingPermission("r1", "Bash", ("cp a b",), generation="g1", payload_digest="d1")


class _Store:
    def __init__(self, state: SessionState = SessionState.RUNNING) -> None:
        self.state = state
        self.claimed: set[str] = set()

    async def get(self, session_id):
        return SessionRecord(
            session_id,
            ProjectId("p" * 24),
            AGENT,
            SessionDisplayIdentity("Demo", "Agent", "regular", 1),
            self.state,
            datetime(2026, 12, 23, tzinfo=UTC),
        )

    async def claim_idempotency_key(self, key: str) -> bool:
        if key in self.claimed:
            return False
        self.claimed.add(key)
        return True


class _Agent:
    """An agent whose one ask can be moved, lost or refused under the caller."""

    def __init__(self, pending=ASK, *, takes=AskDelivery.TAKEN, settles=True) -> None:
        self.pending = pending
        self.takes = takes
        self.settles = settles
        self.unreadable = False
        self.sent: list[tuple[str, PermissionAnswer]] = []

    async def pending_permission(self, _session_id):
        if self.unreadable:
            raise AskUnreadable("no daemon")
        return self.pending

    async def answer_permission(self, _session_id, request_id, answer, *, expected):
        self.sent.append((request_id, answer))
        if self.settles:
            self.pending = None
        return self.takes


def _rule(agent: _Agent | None, store: _Store | None = None) -> AskAnswering:
    asks = {} if agent is None else {AGENT: agent}
    return AskAnswering(store or _Store(), SessionLocks(), {}, asks)


@pytest.mark.parametrize("answer", (PermissionAnswer.ONCE, PermissionAnswer.REJECT))
async def test_an_answer_reaches_the_ask_that_was_shown(answer) -> None:
    agent = _Agent()
    assert await _rule(agent).answer(SESSION, ASK, answer) is AskOutcome.ANSWERED
    assert agent.sent == [("r1", answer)]


async def test_an_agent_that_declares_nothing_is_offered_nothing() -> None:
    rule = _rule(None)
    assert await rule.read(SESSION) == AskReading(None)
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.GONE


async def test_a_session_that_is_not_running_is_asked_nothing() -> None:
    agent = _Agent()
    rule = _rule(agent, _Store(SessionState.PRESERVED))
    assert (await rule.read(SESSION)).pending is None
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.GONE
    assert not agent.sent


@pytest.mark.parametrize(
    "now",
    (
        None,
        replace(ASK, request_id="r2"),
        replace(ASK, resources=("rm -r b",)),
        replace(ASK, generation="g2"),
        replace(ASK, payload_digest="d2"),
    ),
    ids=("gone", "another-ask", "another-command", "another-run", "another-payload"),
)
async def test_a_stale_ask_sends_nothing(now) -> None:
    agent = _Agent(now)
    assert await _rule(agent).answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.GONE
    assert not agent.sent


async def test_a_repeat_is_dropped_and_never_reaches_the_agent_twice() -> None:
    agent = _Agent(takes=AskDelivery.UNCONFIRMED, settles=False)
    rule = _rule(agent)
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.UNCONFIRMED
    assert await rule.answer(SESSION, ASK, PermissionAnswer.REJECT) is AskOutcome.REPEATED
    assert agent.sent == [("r1", PermissionAnswer.ONCE)]


async def test_an_answer_never_sent_because_the_pane_settled_the_ask_says_gone() -> None:
    agent = _Agent(takes=AskDelivery.NOT_SENT, settles=True)
    assert await _rule(agent).answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.GONE


@pytest.mark.parametrize("lost", (AskDelivery.UNCONFIRMED, False), ids=("agent", "server"))
async def test_a_lost_reply_is_never_told_as_nothing_sent(lost) -> None:
    """The agent may have taken it: the ask is gone, and what became of it is not known."""
    agent = _Agent(takes=lost, settles=True)
    assert await _rule(agent).answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.UNCONFIRMED


@pytest.mark.parametrize("raises", (True, False), ids=("unreachable", "refused"))
async def test_the_one_try_that_never_left_says_so_and_is_not_repeated(raises) -> None:
    class Away(_Agent):
        async def answer_permission(self, *_args, **_kwargs):
            if raises:
                raise AskUnreadable("gone since")
            return AskDelivery.NOT_SENT

    rule = _rule(Away())
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.NOT_SENT
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.REPEATED


async def test_a_claim_that_cannot_be_written_sends_nothing() -> None:
    class Locked(_Store):
        async def claim_idempotency_key(self, key):
            raise RuntimeError("database is locked")

    agent = _Agent()
    outcome = await _rule(agent, Locked()).answer(SESSION, ASK, PermissionAnswer.ONCE)
    assert outcome is AskOutcome.UNREACHABLE and not agent.sent


async def test_an_agent_that_cannot_be_reached_is_not_an_ask_that_is_gone() -> None:
    agent = _Agent()
    agent.unreadable = True
    rule = _rule(agent)
    assert await rule.read(SESSION) == AskReading(None, readable=False)
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.UNREACHABLE
    agent.unreadable = False
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.ANSWERED


@pytest.mark.parametrize(
    "ask",
    (
        replace(ASK, resources=("x" * 1501,)),
        replace(ASK, resources=("cp a\x1b[2K b",)),
        replace(ASK, resources=()),
        replace(ASK, generation=""),
    ),
    ids=("too-long", "hidden-bytes", "nothing-shown", "no-identity"),
)
async def test_an_ask_that_cannot_be_shown_whole_is_never_answered(ask) -> None:
    agent = _Agent(ask)
    assert await _rule(agent).answer(SESSION, ask, PermissionAnswer.ONCE) is AskOutcome.REFUSED
    assert not agent.sent


async def test_always_needs_the_rule_it_would_save_to_be_shown() -> None:
    agent = _Agent()
    outcome = await _rule(agent).answer(SESSION, ASK, PermissionAnswer.ALWAYS)
    assert outcome is AskOutcome.REFUSED and not agent.sent


async def test_a_crash_while_answering_is_never_reported_as_answered() -> None:
    class Crashing(_Agent):
        async def answer_permission(self, *_args, **_kwargs):
            raise RuntimeError("lost")

    assert (
        await _rule(Crashing()).answer(SESSION, ASK, PermissionAnswer.ONCE)
        is AskOutcome.UNCONFIRMED
    )


async def test_a_server_control_answers_through_the_same_rule() -> None:
    """OpenCode's control: it says None for "nothing" and for "unreadable", and `asking` tells."""

    class Control(_Agent):
        said: bool | None = False

        async def asking(self, _session_id):
            return self.said

    control = Control(takes=True)
    rule = AskAnswering(_Store(), SessionLocks(), {AGENT: control}, {})
    assert await rule.read(SESSION) == AskReading(ASK)
    assert await rule.answer(SESSION, ASK, PermissionAnswer.REJECT) is AskOutcome.ANSWERED
    assert await rule.read(SESSION) == AskReading(None)
    control.said = True  # a form, or a subagent's ask: this one is gone all the same
    assert await rule.read(SESSION) == AskReading(None)
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.GONE
    control.said = None
    assert await rule.read(SESSION) == AskReading(None, readable=False)
