"""Interrupting a running turn: one call, the provider's own answer, nothing else changed.

The plan's rule is that an interrupt is offered only while a turn is *verified* running, that
the turn is re-checked at press time, and that success is never inferred. These cases are the
use case's whole decision table: each one says which question was asked, how many calls went
out, and what the session record looks like afterwards.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from remote_agents.adapters.tmux.fake import FakeTerminal
from remote_agents.application.services import SessionService
from remote_agents.application.session_actions import (
    InterruptOutcome,
    interrupt_offered,
    interrupt_sentence,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_control import PermissionAnswer

PROFILE = ProfileId("opencode")

#: The running turn's identity in these cases.
TURN_STARTED = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def _record(state: SessionState = SessionState.RUNNING) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-existing"),
        PROFILE,
        SessionDisplayIdentity("existing", "opencode", "regular", 1),
        state,
        datetime.now(UTC),
    )


class _Store:
    def __init__(self, record: SessionRecord) -> None:
        self.record = record
        self.saved: list[SessionRecord] = []

    async def get(self, session_id: SessionId) -> SessionRecord | None:
        return self.record if session_id == self.record.session_id else None

    async def list(self) -> tuple[SessionRecord, ...]:
        return (self.record,)

    async def save(self, item: SessionRecord) -> None:
        self.saved.append(item)
        self.record = item


class _Control:
    def __init__(self, working: bool | None, *, confirmed: bool = True) -> None:
        self._working = working
        self._confirmed = confirmed
        self.working_calls = 0
        self.interrupts = 0
        self.raises: Exception | None = None
        self.interrupt_raises: Exception | None = None

    #: What the running turn's marker records. The press is bound to it.
    started: object | None = TURN_STARTED
    started_raises: Exception | None = None

    async def working(self, _session_id) -> bool | None:
        self.working_calls += 1
        if self.raises is not None:
            raise self.raises
        return self._working

    async def turn_started_at(self, _session_id):
        if self.started_raises is not None:
            raise self.started_raises
        return self.started

    async def interrupt(self, _session_id) -> bool:
        self.interrupts += 1
        if self.interrupt_raises is not None:
            raise self.interrupt_raises
        return self._confirmed

    async def pending_permission(self, _session_id):
        return None

    async def answer_permission(self, _session_id, _request_id, _answer: PermissionAnswer):
        return False

    async def pending_form(self, _session_id):
        return None


def _service(record: SessionRecord, control: _Control) -> SessionService:
    return SessionService(
        _Store(record),  # type: ignore[arg-type]
        FakeTerminal(),
        control={PROFILE: control},  # type: ignore[arg-type]
    )


def test_a_verified_running_turn_is_interrupted_once_and_the_session_survives() -> None:
    record = _record()
    control = _Control(True)
    service = _service(record, control)

    outcome = asyncio.run(service.interrupt(record.session_id, expected_started_at=TURN_STARTED))

    assert outcome is InterruptOutcome.INTERRUPTED
    assert (control.working_calls, control.interrupts) == (1, 1)
    assert record.state is SessionState.RUNNING, "an interrupt is not a stop"
    assert service is not None


def test_a_turn_that_already_ended_is_not_interrupted() -> None:
    record = _record()
    control = _Control(False)

    outcome = asyncio.run(
        _service(record, control).interrupt(record.session_id, expected_started_at=TURN_STARTED)
    )

    assert outcome is InterruptOutcome.ALREADY_DONE
    assert control.interrupts == 0


def test_an_unreadable_turn_state_is_not_interrupted() -> None:
    record = _record()
    control = _Control(None)

    outcome = asyncio.run(
        _service(record, control).interrupt(record.session_id, expected_started_at=TURN_STARTED)
    )

    assert outcome is InterruptOutcome.UNKNOWN
    assert control.interrupts == 0


def test_a_session_that_is_not_running_is_never_asked_about_its_turn() -> None:
    record = _record(SessionState.PRESERVED)
    control = _Control(True)

    outcome = asyncio.run(
        _service(record, control).interrupt(record.session_id, expected_started_at=TURN_STARTED)
    )

    assert outcome is InterruptOutcome.NOT_RUNNING
    assert (control.working_calls, control.interrupts) == (0, 0)


def test_an_unconfirmed_interrupt_is_not_reported_as_an_interrupt() -> None:
    record = _record()
    control = _Control(True, confirmed=False)

    outcome = asyncio.run(
        _service(record, control).interrupt(record.session_id, expected_started_at=TURN_STARTED)
    )

    assert outcome is InterruptOutcome.UNAVAILABLE
    assert control.interrupts == 1


@pytest.mark.parametrize("failure", [RuntimeError("server gone"), TimeoutError()])
def test_a_failed_read_or_call_is_unknown_and_never_success(failure: Exception) -> None:
    record = _record()
    read_failed = _Control(True)
    read_failed.raises = failure
    call_failed = _Control(True)
    call_failed.interrupt_raises = failure

    assert (
        asyncio.run(
            _service(record, read_failed).interrupt(
                record.session_id, expected_started_at=TURN_STARTED
            )
        )
        is InterruptOutcome.UNKNOWN
    )
    assert (
        asyncio.run(
            _service(record, call_failed).interrupt(
                record.session_id, expected_started_at=TURN_STARTED
            )
        )
        is InterruptOutcome.UNKNOWN
    )


def test_a_provider_with_no_server_offers_nothing_to_interrupt() -> None:
    record = _record()
    service = SessionService(_Store(record), FakeTerminal())  # type: ignore[arg-type]

    outcome = asyncio.run(service.interrupt(record.session_id, expected_started_at=TURN_STARTED))

    assert outcome is InterruptOutcome.UNAVAILABLE


def test_interrupt_is_offered_only_for_a_running_turn_with_a_known_identity() -> None:
    started = object()
    assert interrupt_offered(SessionState.RUNNING, True, started) is True
    assert interrupt_offered(SessionState.RUNNING, False, started) is False
    assert interrupt_offered(SessionState.RUNNING, True, None) is False, "no identity, no aim"
    assert interrupt_offered(SessionState.STOP_REQUESTED, True, started) is False
    assert interrupt_offered(SessionState.PRESERVED, True, started) is False
    assert interrupt_offered(SessionState.ENDED, True, started) is False


@pytest.mark.parametrize("started", [None, datetime(2026, 12, 16, 12, 0, 1, tzinfo=UTC)])
def test_a_turn_that_is_not_the_one_shown_is_never_interrupted(started: object) -> None:
    """Turn A shown, A finished and B started: the old control must stop nothing."""
    record = _record()
    control = _Control(True)
    control.started = started

    outcome = asyncio.run(
        _service(record, control).interrupt(record.session_id, expected_started_at=TURN_STARTED)
    )

    assert outcome is InterruptOutcome.STALE
    assert control.interrupts == 0


def test_every_outcome_has_its_own_sentence_that_names_the_cost() -> None:
    sentences = {outcome: interrupt_sentence(outcome) for outcome in InterruptOutcome}
    assert len(set(sentences.values())) == len(InterruptOutcome)
    assert "session is still open" in sentences[InterruptOutcome.INTERRUPTED]
    for outcome, sentence in sentences.items():
        if outcome is InterruptOutcome.INTERRUPTED:
            continue
        assert "nothing was interrupted" in sentence or "did not confirm" in sentence, sentence


def test_a_stale_record_replaced_under_the_interrupt_is_read_again() -> None:
    """The use case reads the record at press time, not the one the row was drawn from."""
    record = _record()
    control = _Control(True)
    store = _Store(replace(record, state=SessionState.STOP_REQUESTED))
    service = SessionService(store, FakeTerminal(), control={PROFILE: control})  # type: ignore[arg-type]

    outcome = asyncio.run(service.interrupt(record.session_id, expected_started_at=TURN_STARTED))

    assert outcome is InterruptOutcome.NOT_RUNNING
    assert control.interrupts == 0
