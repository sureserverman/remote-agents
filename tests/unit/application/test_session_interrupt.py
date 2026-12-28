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
from fake_tmux import FakeTerminal

from remote_agents.application.services import SessionService
from remote_agents.application.session_actions import (
    InterruptOutcome,
    interrupt_offered,
    interrupt_sentence,
)
from remote_agents.application.stops import execute_stop
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.state_machine import transition
from remote_agents.ports.agent_control import PermissionAnswer
from remote_agents.ports.terminal import TURN_MAY_CONTINUE, PaneLook, TerminalObservation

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
        said = ("nothing was interrupted", "did not confirm", "The interrupt was not sent")
        assert any(words in sentence for words in said), sentence
    assert "Nothing is running" in sentences[InterruptOutcome.ALREADY_DONE]


def test_a_stale_record_replaced_under_the_interrupt_is_read_again() -> None:
    """The use case reads the record at press time, not the one the row was drawn from."""
    record = _record()
    control = _Control(True)
    store = _Store(replace(record, state=SessionState.STOP_REQUESTED))
    service = SessionService(store, FakeTerminal(), control={PROFILE: control})  # type: ignore[arg-type]

    outcome = asyncio.run(service.interrupt(record.session_id, expected_started_at=TURN_STARTED))

    assert outcome is InterruptOutcome.NOT_RUNNING
    assert control.interrupts == 0


@pytest.mark.parametrize("action", ("graceful", "cleanup", "force"))
@pytest.mark.parametrize("left", ("", TURN_MAY_CONTINUE))
async def test_every_stop_says_when_the_turn_may_still_be_running(action: str, left: str) -> None:
    """The session ends either way: the owner asked for it, and the pane is closed."""

    class Terminal(FakeTerminal):
        async def graceful_stop(self, session_id, profile_id):  # noqa: ANN001
            return TerminalObservation(session_id, live=False, preserved=True)

        async def cleanup(self, session_id):  # noqa: ANN001
            return left

        async def force_stop(self, session_id):  # noqa: ANN001
            return TerminalObservation(session_id, live=False, preserved=False, detail=left)

    class Store(_Store):
        async def record_event(self, _session_id, event, *, error_code=None) -> None:  # noqa: ANN001
            self.record = replace(self.record, state=transition(self.record.state, event).to_state)

    state = SessionState.PRESERVED if action == "cleanup" else SessionState.RUNNING
    store = Store(_record(state))
    service = SessionService(store, Terminal())  # type: ignore[arg-type]

    outcome = await execute_stop(
        action,
        store.record.session_id,
        sessions=service,
        read_record=lambda: store.get(store.record.session_id),
    )

    assert store.record.state is SessionState.ENDED
    assert (outcome.failure is not None) is bool(left)
    if outcome.failure is not None:
        assert outcome.failure.ended
        assert "may still be working" in outcome.failure.summary


class _Interrupts:
    """An agent with no server control: `ports.turn_interrupt.TurnInterrupt`."""

    def __init__(self, started: datetime | Exception | None = TURN_STARTED) -> None:
        self.started = started
        self.asked: list[datetime] = []

    async def running_turn(self, _session_id) -> datetime | None:
        if isinstance(self.started, Exception):
            raise self.started
        return self.started

    async def interrupt_turn(self, _session_id, started: datetime) -> InterruptOutcome:
        if isinstance(self.started, Exception):
            raise self.started
        self.asked.append(started)
        return InterruptOutcome.INTERRUPTED


class _PaneTerminal(FakeTerminal):
    def __init__(self, state: str | None = "busy") -> None:
        self.state = state

    async def pane_look(self, _session_id):
        return None if self.state is None else PaneLook(self.state, "")


def _without_control(
    interrupts: _Interrupts | None,
    record: SessionRecord,
    *,
    pane: str | None = "busy",
) -> SessionService:
    declared = {} if interrupts is None else {PROFILE: interrupts}
    return SessionService(_Store(record), _PaneTerminal(pane), interrupts=declared)  # type: ignore[arg-type]


async def test_an_agent_without_a_control_is_interrupted_by_what_it_declares() -> None:
    record, interrupts = _record(), _Interrupts()
    service = _without_control(interrupts, record)
    assert await service.running_turn(record.session_id) == TURN_STARTED
    # The screen still decides whether text may be typed: an interrupt is no word on that.
    assert await service.working(record.session_id) is False
    said = await service.interrupt(record.session_id, expected_started_at=TURN_STARTED)
    assert said is InterruptOutcome.INTERRUPTED
    assert interrupts.asked == [TURN_STARTED]


async def test_a_press_that_names_no_turn_asks_nothing() -> None:
    record, interrupts = _record(), _Interrupts()
    service = _without_control(interrupts, record)
    assert await service.interrupt(record.session_id) is InterruptOutcome.STALE
    assert interrupts.asked == []


async def test_a_failed_read_offers_nothing_and_a_failed_press_says_so() -> None:
    record = _record()
    service = _without_control(_Interrupts(RuntimeError("no answer")), record)
    assert await service.running_turn(record.session_id) is None
    said = await service.interrupt(record.session_id, expected_started_at=TURN_STARTED)
    assert said is InterruptOutcome.UNKNOWN


async def test_nothing_is_offered_without_a_declaration_or_a_running_session() -> None:
    record = _record()
    service = _without_control(None, record)
    assert await service.running_turn(record.session_id) is None
    said = await service.interrupt(record.session_id, expected_started_at=TURN_STARTED)
    assert said is InterruptOutcome.UNAVAILABLE

    stopped, interrupts = _record(SessionState.STOP_REQUESTED), _Interrupts()
    service = _without_control(interrupts, stopped)
    assert await service.running_turn(stopped.session_id) is None
    said = await service.interrupt(stopped.session_id, expected_started_at=TURN_STARTED)
    assert said is InterruptOutcome.NOT_RUNNING
    assert interrupts.asked == []


@pytest.mark.parametrize(
    "pane", ["idle", "composing", "dialog", "unknown", None], ids=lambda s: str(s)
)
async def test_an_interrupt_is_only_offered_while_the_pane_reads_busy(pane) -> None:
    record, interrupts = _record(), _Interrupts()
    service = _without_control(interrupts, record, pane=pane)
    assert await service.running_turn(record.session_id) is None


@pytest.mark.parametrize(
    ("pane", "outcome"),
    [
        ("busy", InterruptOutcome.INTERRUPTED),
        ("dialog", InterruptOutcome.ASKING),
        ("idle", InterruptOutcome.ALREADY_DONE),
        ("composing", InterruptOutcome.ALREADY_DONE),
        ("unknown", InterruptOutcome.UNKNOWN),
        (None, InterruptOutcome.UNKNOWN),
    ],
)
async def test_an_interrupt_is_held_by_the_pane_as_the_keyed_paths_are(pane, outcome) -> None:
    record, interrupts = _record(), _Interrupts()
    service = _without_control(interrupts, record, pane=pane)
    said = await service.interrupt(record.session_id, expected_started_at=TURN_STARTED)
    assert said is outcome
    assert interrupts.asked == ([TURN_STARTED] if outcome is InterruptOutcome.INTERRUPTED else [])


class _FamilyControl(_Control):
    """A control that declares it can end a session with its subagents."""

    interrupts_subagents = True

    def __init__(self, working: bool | None, *, confirmed: bool = True) -> None:
        super().__init__(working, confirmed=confirmed)
        self.family_calls = 0
        self.at_work_calls = 0
        self.family_count = 3
        self.family_value: tuple[str, ...] | None = ("ses_parent", "ses_child")
        self.at_work_value: bool | None = True
        self.interrupt_all_raises: Exception | None = None
        self.at_work_raises: Exception | None = None

    async def interrupt_all(self, _session_id) -> int | None:
        self.family_calls += 1
        if self.interrupt_all_raises is not None:
            raise self.interrupt_all_raises
        return self.family_count

    async def at_work(self, _session_id) -> bool | None:
        self.at_work_calls += 1
        if self.at_work_raises is not None:
            raise self.at_work_raises
        return self.at_work_value

    async def family_at_work(self, _session_id) -> tuple[str, ...] | None:
        if self.at_work_raises is not None:
            raise self.at_work_raises
        return self.family_value


class _UndeclaredFamilyControl:
    """Has the method but declares no `interrupts_subagents`; nothing may call it."""

    def __init__(self) -> None:
        self.family_calls = 0
        self.at_work_calls = 0

    async def interrupt_all(self, _session_id) -> int | None:
        self.family_calls += 1
        return 3

    async def at_work(self, _session_id) -> bool | None:
        self.at_work_calls += 1
        return True


async def test_interrupt_all_returns_the_count_when_the_agent_declares_it() -> None:
    record, control = _record(), _FamilyControl(True)
    service = _service(record, control)

    assert await service.interrupt_all(record.session_id) == 3
    assert control.family_calls == 1
    assert record.state is SessionState.RUNNING


async def test_interrupt_all_refuses_without_the_declaration_and_calls_nothing() -> None:
    record, control = _record(), _UndeclaredFamilyControl()
    service = SessionService(_Store(record), FakeTerminal(), control={PROFILE: control})  # type: ignore[arg-type]

    assert await service.interrupt_all(record.session_id) is None
    assert control.family_calls == 0
    assert await service.at_work(record.session_id) is None
    assert control.at_work_calls == 0


async def test_family_at_work_reads_the_control_only_when_declared() -> None:
    record, control = _record(), _FamilyControl(True)
    service = _service(record, control)

    control.at_work_value = True
    assert await service.at_work(record.session_id) is True
    control.at_work_value = False
    assert await service.at_work(record.session_id) is False
    control.at_work_value = None
    assert await service.at_work(record.session_id) is None
    assert control.at_work_calls == 3
    control.at_work_raises = RuntimeError("server gone")
    assert await service.at_work(record.session_id) is None


async def test_interrupt_all_failure_or_absence_or_a_stopped_session_is_refused() -> None:
    record = _record()
    control = _FamilyControl(True)
    control.interrupt_all_raises = RuntimeError("server gone")
    assert await _service(record, control).interrupt_all(record.session_id) is None
    assert control.family_calls == 1

    bare = SessionService(_Store(record), FakeTerminal())
    assert await bare.interrupt_all(record.session_id) is None
    assert await bare.at_work(record.session_id) is None

    stopped, quiet = _record(SessionState.STOP_REQUESTED), _FamilyControl(True)
    assert await _service(stopped, quiet).interrupt_all(stopped.session_id) is None
    assert await _service(stopped, quiet).at_work(stopped.session_id) is None
    assert quiet.family_calls == 0
    assert quiet.at_work_calls == 0


async def test_interrupt_all_refuses_a_family_that_changed_since_the_row_was_drawn() -> None:
    record, control = _record(), _FamilyControl(True)
    service = _service(record, control)

    control.family_value = ("ses_other", "ses_child")
    assert (
        await service.interrupt_all(record.session_id, expected=("ses_parent", "ses_child")) is None
    )
    assert control.family_calls == 0

    control.family_value = ("ses_child", "ses_parent")
    assert await service.interrupt_all(record.session_id, expected=("ses_parent", "ses_child")) == 3
    assert control.family_calls == 1


async def test_interrupt_all_when_the_drawn_family_has_ended_says_nothing_was_running() -> None:
    record, control = _record(), _FamilyControl(True)
    service = _service(record, control)

    control.family_value = ()
    assert await service.interrupt_all(record.session_id, expected=("ses_parent", "ses_child")) == 0
    assert control.family_calls == 0, "nothing was running, so nothing was interrupted"
