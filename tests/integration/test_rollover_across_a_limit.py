"""A rollover outlives a usage limit.

2026-12-29: a Codex successor was typed its adopt command at 09:56:10, answered with its usage
limit nine seconds later, and the rollover held until the reset at 14:24. Nothing was typed
after it, so thirty minutes later the rollover failed `adoption-timeout`; the handoff was good,
and the owner's own "Resume" finished it. Here the real rollover store and the real pass walk
both kinds of rollover -- a plan's handoff and the owner's note -- through a limit, with stand-in
panes and one clock.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import adopt_templates
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.workflow.handoff_notes import FileHandoffNotes
from remote_agents.application.commands import GracefulStopCommand, LaunchCommand
from remote_agents.application.limit_lifts import LIFT_GRACE
from remote_agents.application.permission_apply import Readiness
from remote_agents.application.rollover import (
    ADOPTION_PATIENCE,
    NOT_IDLE_PATIENCE,
    NOTE_FIRST_MESSAGE,
    NOTE_PATIENCE,
    REQUEST_PATIENCE,
    RolloverPass,
    RolloverReport,
)
from remote_agents.application.rollover_book import RolloverBook
from remote_agents.application.session_views import (
    expiry_label,
    rollover_marks,
    rollover_note,
)
from remote_agents.composition.service import resumed_by_its_rollover
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.rollover import RolloverKind, RolloverState
from remote_agents.ports.agent_activity import LimitHit
from remote_agents.ports.handoff_envelopes import HandoffEnvelope, HandoffEvent
from remote_agents.ports.limit_stop_outcomes import LimitStop, UndatedStop
from remote_agents.ports.rollover_store import (
    LIMIT_HOLD,
    NOT_TYPED_AGAIN,
    NOTE_FIRST_TYPED,
    UNDATED_PATIENCE,
    Rollover,
    limit_hold,
)
from remote_agents.ports.terminal import (
    PaneLook,
    PromptDelivery,
    PromptOutcome,
    PromptReason,
    TerminalObservation,
)

NOW = datetime(2026, 12, 29, 9, 56, tzinfo=UTC)
HANDOFF = "h-0123456789abcdef0123"
PROJECT = ProjectId("anon-pack")
CODEX = ProfileId("codex")
PLAN = "/abs/plan.md"
S = RolloverState
WORKFLOW, NOTE = RolloverKind.WORKFLOW, RolloverKind.NOTE
SENT = PromptDelivery(PromptOutcome.SENT)
BUSY = PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)
DRAFT = PromptDelivery(PromptOutcome.REFUSED, PromptReason.COMPOSING)
DIALOG = PromptDelivery(PromptOutcome.REFUSED, PromptReason.DIALOG)
UNSURE = PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.SUBMIT_NOT_SEEN)
MINUTE = timedelta(minutes=1)


class _Envelopes:
    def __init__(self) -> None:
        self.files: list[HandoffEnvelope] = []
        self.request: str | None = None

    def events(self, _root: Path) -> tuple[HandoffEnvelope, ...]:
        return tuple(self.files)

    def write_request(self, _root: Path, managed_session_id: str) -> bool:
        self.request = managed_session_id
        return True

    def requested(self, _root: Path) -> str | None:
        return self.request

    def discard(self, _root: Path, handoff_id: str) -> None:
        self.files = [e for e in self.files if e.handoff_id != handoff_id]

    def clear_request(self, _root: Path, managed_session_id: str) -> None:
        if self.request == managed_session_id:
            self.request = None


@dataclass(frozen=True)
class _Launched:
    record: SessionRecord


@dataclass
class Rig:
    """The real store and pass; the panes, the limits reading and the clock are the test's."""

    store: SQLiteRolloverStore
    root: Path
    kind: RolloverKind
    predecessor: SessionId = field(default_factory=SessionId.new)
    successor: SessionId = field(default_factory=SessionId.new)
    sessions: dict[SessionId, SessionRecord] = field(default_factory=dict)
    clock: datetime = NOW
    limits: dict[SessionId, object] = field(default_factory=dict)
    """What stops each session: the instant its limit resets, or a stop that names none."""
    limits_broken: bool = False
    lifted: dict[SessionId, datetime] = field(default_factory=dict)
    """When the lift pass judged each session's stop lifted."""
    deliveries: list[PromptDelivery] = field(default_factory=list)
    sends: list[tuple[SessionId, str]] = field(default_factory=list)
    looks: dict[SessionId, str] = field(default_factory=dict)
    """Each pane's state; `idle` where nothing is said."""
    turns: dict[SessionId, datetime] = field(default_factory=dict)
    unready: str | None = None
    launches: SessionState = SessionState.RUNNING
    """What a launch settles as: UNTRUSTED is a successor on its folder question."""
    envelopes: _Envelopes = field(default_factory=_Envelopes)
    told: list[RolloverReport] = field(default_factory=list)
    _pass: RolloverPass | None = None

    def __post_init__(self) -> None:
        self._starts(self.predecessor)

    def _starts(
        self, session: SessionId, state: SessionState = SessionState.RUNNING
    ) -> SessionRecord:
        record = SessionRecord(
            session,
            PROJECT,
            CODEX,
            SessionDisplayIdentity("anon-pack", "codex", "regular", len(self.sessions) + 1),
            state,
            self.clock,
        )
        self.sessions[session] = record
        return record

    async def _list(self) -> tuple[SessionRecord, ...]:
        return tuple(self.sessions.values())

    async def _enabled(self) -> bool:
        return True

    async def _idle(self, session: SessionId) -> bool:
        return self.looks.get(session, "idle") == "idle"

    async def _look(self, session: SessionId) -> PaneLook:
        return PaneLook(self.looks.get(session, "idle"), "")

    async def _launch(self, _command: LaunchCommand) -> _Launched:
        return _Launched(self._starts(self.successor, self.launches))

    async def _send(self, session: SessionId, text: str) -> PromptDelivery:
        self.sends.append((session, text))
        return self.deliveries.pop(0) if self.deliveries else SENT

    async def _stop(self, command: GracefulStopCommand) -> TerminalObservation:
        self.sessions[command.session_id] = replace(
            self.sessions[command.session_id], state=SessionState.ENDED
        )
        return TerminalObservation(command.session_id, False, True)

    async def _finished_turn(self, session: SessionId, since: datetime) -> bool:
        return session in self.turns and self.turns[session] >= since

    async def _ready(self, _session: SessionId, _profile: ProfileId) -> Readiness:
        return Readiness(unapplied=self.unready)

    async def _limit(self, _profile: ProfileId, session: SessionId | None) -> object:
        if self.limits_broken:
            raise RuntimeError("limits read failed")
        until = None if session is None else self.limits.get(session)
        if isinstance(until, datetime) and until <= self.clock:
            return None
        return until

    async def _lifted_at(self, session_id: str) -> datetime | None:
        return self.lifted.get(SessionId.parse(session_id))

    def lifts_early(self, session: SessionId) -> None:
        """The provider reopened the window, and the lift pass saw it (DEC-118)."""
        del self.limits[session]
        self.lifted[session] = self.clock

    async def _sleep(self, seconds: float) -> None:
        self.clock += timedelta(seconds=seconds)

    async def _tell(self, report: RolloverReport) -> None:
        self.told.append(report)

    def restart(self) -> None:
        """A new process: the rows stay, and what the pass held in memory is gone."""
        self._pass = RolloverPass(
            self.store,
            self.envelopes,
            adopt_templates={CODEX: adopt_templates()[CODEX]},
            note_rollable=frozenset({CODEX}),
            notes=FileHandoffNotes(),
            sessions=self._list,
            handoff_root=lambda _project: self.root,
            enabled=self._enabled,
            idle=self._idle,
            look=self._look,
            launch=self._launch,
            send=self._send,
            ready=self._ready,
            finished_turn=self._finished_turn,
            graceful_stop=self._stop,
            limit_reset=self._limit,
            limit_lifted_at=self._lifted_at,
            notify=self._tell,
            now=lambda: self.clock,
            sleep=self._sleep,
        )

    async def run(self, passes: int = 1) -> Rollover:
        if self._pass is None:
            self.restart()
        assert self._pass is not None
        for _ in range(passes):
            await self._pass.run_once()
        return self.row()

    async def run_at(self, moment: datetime) -> Rollover:
        self.clock = moment
        return await self.run()

    def row(self) -> Rollover:
        (row,) = self.store._select("1 = 1", ())
        return row

    async def details(self) -> list[str]:
        return [e.detail or "" for e in await self.store.events(self.row().id)]

    async def marks(self) -> list[str]:
        """The history's words on the second typing."""
        return [d for d in await self.details() if "after the limit" in d and "typing" not in d]

    def writes(self, event: HandoffEvent, session: SessionId) -> None:
        self.envelopes.files.append(
            HandoffEnvelope(event, HANDOFF, str(session), self.clock, PLAN, None)
        )

    async def asked(self) -> Rollover:
        """The owner's press, before any pass has seen it."""
        row = await self.store.request(
            self.predecessor, project_id=PROJECT, profile_id=CODEX, at=self.clock, kind=self.kind
        )
        assert row is not None
        return row

    def answers_request(self) -> None:
        """The predecessor hands over: its `ready`, or its note."""
        if self.kind is WORKFLOW:
            self.writes(HandoffEvent.READY, self.predecessor)
            return
        path = self.root / f".remote-agents-note-{self.row().id}" / "note.md"
        path.write_bytes(b"# Handoff\nDoing X; next Y.\n")

    async def adopting(self) -> Rollover:
        """Walked to ADOPTING, its successor typed its one message."""
        await self.asked()
        await self.run()
        self.answers_request()
        for _ in range(4):
            if (await self.run()).state is S.ADOPTING:
                break
        assert self.row().state is S.ADOPTING, self.row()
        assert len(self.typed()) == 1, self.sends
        return self.row()

    def typed(self) -> list[str]:
        return [text for session, text in self.sends if session == self.successor]

    def successor_answers(self) -> None:
        """The successor takes the work: its `accepted`, or a finished turn."""
        if self.kind is WORKFLOW:
            self.writes(HandoffEvent.ACCEPTED, self.successor)
        else:
            self.turns[self.successor] = self.clock

    async def stopped_by_a_limit(self) -> datetime:
        """ADOPTING, and held: the successor answered its message with a limit. The reset."""
        await self.adopting()
        reset = self.clock + timedelta(hours=4, minutes=28)
        self.limits[self.successor] = reset
        await self.run_at(self.clock + MINUTE)
        assert (await self.run_at(self.clock + 2 * ADOPTION_PATIENCE)).state is S.ADOPTING
        assert len(self.typed()) == 1, "nothing is typed behind the limit"
        return reset

    async def row_note(self) -> str:
        marks = await rollover_marks(
            RolloverBook(self.store), [self.sessions[self.predecessor]], now=self.clock
        )
        return " ".join(rollover_note(mark) or "" for mark in marks.values())


@pytest.fixture(params=[WORKFLOW, NOTE], ids=["workflow", "note"])
def rig(request, tmp_path: Path):
    root = tmp_path / "anon-pack"
    root.mkdir()
    connection = open_database(tmp_path / "sessions.sqlite3")
    yield Rig(SQLiteRolloverStore(connection), root, request.param)
    connection.close()


async def test_the_message_is_typed_again_after_the_reset_and_the_rollover_completes(
    rig: Rig,
) -> None:
    reset = await rig.stopped_by_a_limit()

    row = await rig.run_at(reset + LIFT_GRACE)

    first, second = rig.typed()
    assert first == second, "the successor's one message, word for word"
    expected = HANDOFF if rig.kind is WORKFLOW else NOTE_FIRST_MESSAGE.split("{path}")[0]
    assert expected in second
    assert row.state is S.ADOPTING
    assert await rig.marks() == ["typed again after the limit"]

    rig.clock += MINUTE
    rig.successor_answers()
    assert (await rig.run()).state is S.COMPLETED
    assert rig.sessions[rig.predecessor].state is SessionState.ENDED


async def test_it_is_typed_once_however_many_passes_run_and_waits_from_the_typing(
    rig: Rig,
) -> None:
    reset = await rig.stopped_by_a_limit()
    typed = reset + 2 * ADOPTION_PATIENCE  # the service was down over the reset

    await rig.run_at(typed)
    await rig.run(passes=3)
    rig.restart()
    row = await rig.run_at(typed + ADOPTION_PATIENCE - MINUTE)
    assert row.state is S.ADOPTING, (row.failure_code, row.failure_detail)
    assert len(rig.typed()) == 2

    row = await rig.run_at(typed + ADOPTION_PATIENCE)
    assert row.failure_code == "adoption-timeout"
    assert "not typed again" not in (row.failure_detail or "")
    assert len(rig.typed()) == 2


async def test_nothing_is_typed_in_the_minute_after_the_reset(rig: Rig) -> None:
    """The provider rolls its counters on its own clock: the lift rule's grace is asked."""
    reset = await rig.stopped_by_a_limit()

    await rig.run_at(reset + timedelta(seconds=1))
    assert len(rig.typed()) == 1
    await rig.run_at(reset + LIFT_GRACE)
    assert len(rig.typed()) == 2


async def test_a_limit_that_lifts_early_types_then_and_the_row_stops_naming_it(rig: Rig) -> None:
    reset = await rig.stopped_by_a_limit()
    assert "limit reset" in await rig.row_note()

    early = reset - timedelta(hours=2)
    rig.clock = early
    rig.lifts_early(rig.successor)
    await rig.run()

    assert len(rig.typed()) == 2
    assert "limit reset" not in await rig.row_note()
    row = await rig.run_at(early + ADOPTION_PATIENCE)
    assert row.failure_code == "adoption-timeout", "the wait counts from the typing"


@pytest.mark.parametrize("busy", ["successor", "predecessor"])
async def test_a_working_session_is_left_alone_and_gets_the_full_wait(rig: Rig, busy: str) -> None:
    """A working successor may be adopting already; beside a working predecessor a second
    session would be told to work the same plan."""
    reset = await rig.stopped_by_a_limit()
    rig.looks[getattr(rig, busy)] = "busy"

    await rig.run_at(reset + LIFT_GRACE)
    row = await rig.run_at(reset + ADOPTION_PATIENCE - MINUTE)
    assert row.state is S.ADOPTING
    assert len(rig.typed()) == 1 and await rig.marks() == []

    rig.looks.clear()
    await rig.run()
    assert len(rig.typed()) == 2, "typed once the pane is idle"


async def test_a_successor_that_stays_busy_times_out_and_the_detail_says_so(rig: Rig) -> None:
    reset = await rig.stopped_by_a_limit()
    rig.looks[rig.successor] = "busy"

    await rig.run_at(reset + LIFT_GRACE)
    row = await rig.run_at(reset + LIFT_GRACE + ADOPTION_PATIENCE)

    assert row.failure_code == "adoption-timeout"
    assert "not typed again after the limit: the successor is busy" in (row.failure_detail or "")
    assert len(rig.typed()) == 1


async def test_a_send_that_finds_the_pane_busy_is_tried_again_next_pass(rig: Rig) -> None:
    """The look said idle and the send's own, later look did not: nothing was typed."""
    reset = await rig.stopped_by_a_limit()
    rig.deliveries = [BUSY, BUSY, SENT]

    await rig.run_at(reset + LIFT_GRACE)
    assert await rig.marks() == []
    await rig.run(passes=4)

    assert rig.deliveries == [] and len(rig.typed()) == 4
    assert (await rig.details()).count(NOTE_FIRST_TYPED) == (1 if rig.kind is NOTE else 0)
    assert await rig.marks() == ["typed again after the limit"]


@pytest.mark.parametrize(("refusal", "why"), [(DRAFT, "composing"), (DIALOG, "dialog")])
async def test_a_draft_or_a_dialog_is_left_and_the_timeout_names_it(
    rig: Rig, refusal: PromptDelivery, why: str
) -> None:
    reset = await rig.stopped_by_a_limit()
    rig.deliveries = [refusal]
    asked = reset + LIFT_GRACE

    await rig.run_at(asked)
    await rig.run(passes=3)
    assert len(rig.typed()) == 2, "asked once, refused, and never asked again"
    assert await rig.marks() == [f"not typed again after the limit: {why}"]

    assert (await rig.run_at(asked + ADOPTION_PATIENCE - MINUTE)).state is S.ADOPTING
    row = await rig.run_at(asked + ADOPTION_PATIENCE)
    assert row.failure_code == "adoption-timeout"
    assert f"not typed again after the limit: {why}" in (row.failure_detail or "")
    assert rig.sessions[rig.predecessor].state is SessionState.RUNNING


async def test_a_send_that_may_have_typed_is_never_repeated(rig: Rig) -> None:
    reset = await rig.stopped_by_a_limit()
    rig.deliveries = [UNSURE]

    await rig.run_at(reset + LIFT_GRACE)
    rig.restart()
    await rig.run(passes=3)

    assert len(rig.typed()) == 2
    assert await rig.marks() == ["not typed again after the limit: unconfirmed"]


async def test_a_restart_between_the_intent_and_the_typing_s_record_types_nothing(
    rig: Rig,
) -> None:
    """The process ended inside the send: whether it typed is unknown (DEC-099)."""
    reset = await rig.stopped_by_a_limit()

    class Killed(BaseException):
        pass

    async def killed(session: SessionId, text: str) -> PromptDelivery:
        rig.sends.append((session, text))
        raise Killed

    send, rig._send = rig._send, killed  # type: ignore[method-assign]
    rig.restart()
    with pytest.raises(Killed):
        await rig.run_at(reset + LIFT_GRACE)
    rig._send = send  # type: ignore[method-assign]
    rig.restart()
    await rig.run(passes=3)

    assert len(rig.typed()) == 2
    assert await rig.marks() == ["not typed again after the limit: unconfirmed"]


async def _killed_inside_the_second_typing(rig: Rig) -> datetime:
    """The process ended after the keys of the second typing and before its outcome was noted,
    and the limit reads spent again at the next process's first look. That limit's reset."""
    reset = await rig.stopped_by_a_limit()

    class Killed(BaseException):
        pass

    async def killed(session: SessionId, text: str) -> PromptDelivery:
        rig.sends.append((session, text))
        raise Killed

    send, rig._send = rig._send, killed  # type: ignore[method-assign]
    rig.restart()
    with pytest.raises(Killed):
        await rig.run_at(reset + LIFT_GRACE)
    rig._send = send  # type: ignore[method-assign]
    rig.restart()
    again = rig.clock + timedelta(hours=5)
    rig.limits[rig.successor] = again
    return again


async def test_an_unfinished_typing_is_given_up_before_a_new_limit_is_noted(rig: Rig) -> None:
    """A new hold noted over the unfinished typing hid it, and the message was typed once more
    when that hold ended (BL-240)."""
    again = await _killed_inside_the_second_typing(rig)

    await rig.run_at(rig.clock + MINUTE)
    assert await rig.marks() == ["not typed again after the limit: unconfirmed"]
    assert "limit reset" in await rig.row_note(), "and the new limit is waited for"
    row = await rig.run_at(again - MINUTE)
    assert row.state is S.ADOPTING, (row.failure_code, row.failure_detail)

    await rig.run_at(again + LIFT_GRACE)
    await rig.run(passes=3)
    assert len(rig.typed()) == 2, "never a third time: the second may have landed"

    row = await rig.run_at(again + ADOPTION_PATIENCE + MINUTE)
    await rig.run(passes=3)
    assert row.failure_code == "adoption-timeout"
    assert "not typed again after the limit: unconfirmed" in (row.failure_detail or "")
    assert len(rig.told) == 1, "told once"
    assert await rig.marks() == ["not typed again after the limit: unconfirmed"]


async def test_a_successor_that_got_the_unfinished_typing_still_completes(rig: Rig) -> None:
    again = await _killed_inside_the_second_typing(rig)
    await rig.run_at(rig.clock + MINUTE)
    rig.clock = again + MINUTE
    rig.successor_answers()

    assert (await rig.run()).state is S.COMPLETED
    assert rig.told == []


async def test_the_new_limit_s_stop_is_left_to_the_ordinary_resume(rig: Rig) -> None:
    """The rollover types nothing after that hold, so the stop is not its own to resume."""
    await rig.adopting()
    rig.limits[rig.successor] = rig.clock + timedelta(hours=4)
    await rig.run_at(rig.clock + MINUTE)
    resumes = resumed_by_its_rollover(rig.store, rig._enabled)
    stop = LimitStop(str(rig.successor), rig.clock, LimitHit(None, None), "")
    assert await resumes(stop)

    hold = limit_hold(await rig.store.events(rig.row().id))
    assert hold is not None and not hold.unsure
    await rig.store.note(rig.row().id, NOT_TYPED_AGAIN + "unconfirmed", at=rig.clock)
    rig.limits[rig.successor] = rig.clock + timedelta(hours=8)
    await rig.run_at(rig.clock + MINUTE)
    hold = limit_hold(await rig.store.events(rig.row().id))
    assert hold is not None and hold.unsure and hold.outcome is None
    assert not await resumes(replace(stop, stopped_at=rig.clock))


async def test_a_failed_limits_read_neither_ends_the_hold_nor_types(rig: Rig) -> None:
    reset = await rig.stopped_by_a_limit()
    rig.limits_broken = True

    await rig.run_at(reset - timedelta(hours=1))
    assert len(rig.typed()) == 1
    await rig.run_at(reset + LIFT_GRACE)
    assert len(rig.typed()) == 2, "past the reset it noted, the hold is over without a reading"


async def test_a_limits_reading_that_goes_missing_ends_no_hold(rig: Rig) -> None:
    """A reading that is absent or stale answers as one that shows nothing spent. Taken for a
    lift, it had the message typed into a stopped agent and the wait run out before the reset."""
    reset = await rig.stopped_by_a_limit()
    rig.limits.clear()

    await rig.run_at(rig.clock + MINUTE)
    row = await rig.run_at(rig.clock + 2 * ADOPTION_PATIENCE)
    assert row.state is S.ADOPTING, (row.failure_code, row.failure_detail)
    assert len(rig.typed()) == 1
    assert "limit reset" in await rig.row_note()

    await rig.run_at(reset + LIFT_GRACE)
    assert len(rig.typed()) == 2


async def test_an_earlier_lift_of_the_session_ends_no_later_hold(rig: Rig) -> None:
    rig.lifted[rig.successor] = rig.clock
    await rig.stopped_by_a_limit()
    rig.limits.clear()

    await rig.run_at(rig.clock + MINUTE)
    assert len(rig.typed()) == 1


async def test_a_service_that_was_down_over_the_wait_still_looks_more_than_once(rig: Rig) -> None:
    """Started again long after the reset, its first look can find permissions not yet applied:
    the wait counts from that look, or the rollover would fail on it."""
    reset = await rig.stopped_by_a_limit()
    rig.restart()
    rig.unready = "the daemon did not take the preset"

    row = await rig.run_at(reset + 3 * ADOPTION_PATIENCE)
    assert row.state is S.ADOPTING, (row.failure_code, row.failure_detail)
    rig.unready = None
    await rig.run_at(rig.clock + MINUTE)
    assert len(rig.typed()) == 2


async def test_permissions_not_yet_applied_keep_the_message_back(rig: Rig) -> None:
    """A daemon that restarted meanwhile has forgotten the session's preset (DEC-139)."""
    reset = await rig.stopped_by_a_limit()
    rig.unready = "the daemon did not take the preset"

    await rig.run_at(reset + LIFT_GRACE)
    assert len(rig.typed()) == 1
    rig.unready = None
    await rig.run()
    assert len(rig.typed()) == 2


async def test_a_second_limit_is_a_second_hold_and_ends_at_its_own_reset_only(rig: Rig) -> None:
    """The first lift was called early and was wrong: the message met the limit again. A
    reading that calls the second one lifted early too is not believed, or the pass would type
    into a stopped agent again and again."""
    reset = await rig.stopped_by_a_limit()
    rig.clock = reset - timedelta(hours=2)
    rig.lifts_early(rig.successor)
    await rig.run()
    assert len(rig.typed()) == 2

    rig.limits[rig.successor] = reset  # the same reset: the same window, still spent
    await rig.run_at(rig.clock + MINUTE)
    rig.clock += MINUTE
    rig.lifts_early(rig.successor)
    row = await rig.run_at(rig.clock + 2 * ADOPTION_PATIENCE)
    assert row.state is S.ADOPTING and len(rig.typed()) == 2
    assert "limit reset" in await rig.row_note()

    await rig.run_at(reset + LIFT_GRACE)
    assert len(rig.typed()) == 3
    rig.successor_answers()
    assert (await rig.run()).state is S.COMPLETED


async def test_a_reset_already_noted_before_the_launch_still_holds_the_adoption(rig: Rig) -> None:
    """The launch waited for a reset, the reading went quiet, and the successor then met the
    same limit: the same instant is a hold of this state too, and is noted again."""
    await rig.asked()
    await rig.run()
    rig.answers_request()
    reset = rig.clock + timedelta(hours=3)
    real, spent = rig._limit, True

    async def limit(profile: ProfileId, session: SessionId | None) -> object:
        return reset if spent and rig.clock < reset else await real(profile, session)

    rig._limit = limit  # type: ignore[method-assign]
    rig.restart()
    for _ in range(3):
        await rig.run()
    assert rig.row().state is S.HANDOFF_READY
    spent = False
    for _ in range(3):
        await rig.run()
    assert rig.row().state is S.ADOPTING
    spent = True
    await rig.run_at(rig.clock + MINUTE)
    assert (await rig.run_at(rig.clock + 2 * ADOPTION_PATIENCE)).state is S.ADOPTING

    await rig.run_at(reset + LIFT_GRACE)
    assert len(rig.typed()) == 2


async def _a_week_s_reset_then_a_shorter_one(rig: Rig) -> tuple[datetime, datetime]:
    """Two windows are spent, and the readings name one and then the other."""
    await rig.adopting()
    week, shorter = rig.clock + timedelta(days=4), rig.clock + timedelta(hours=3)
    for until in (week, shorter):
        rig.limits[rig.successor] = until
        await rig.run_at(rig.clock + MINUTE)
    assert "limit reset" in await rig.row_note()
    return week, shorter


def _hold(until: datetime) -> str:
    return f"{LIMIT_HOLD}{until.isoformat()}"


@pytest.mark.parametrize("over", [False, True], ids=["while it holds", "after it"])
async def test_a_week_s_hold_is_noted_again_after_a_shorter_one(rig: Rig, over: bool) -> None:
    """Its reset was noted already, so it was not noted again: the shorter hold stayed the
    newest, the row stopped naming a limit and the wait counted from the shorter reset (BL-238)."""
    week, shorter = await _a_week_s_reset_then_a_shorter_one(rig)

    rig.limits[rig.successor] = week
    await rig.run_at(shorter + MINUTE if over else rig.clock + MINUTE)
    await rig.run(passes=3)
    hold = limit_hold(await rig.store.events(rig.row().id))
    assert hold is not None and hold.until == week, "the newest hold is the one that stands"
    assert expiry_label(week, True) in await rig.row_note()
    assert (await rig.details()).count(_hold(week)) == 2, "and is not noted at every pass"

    rig.limits.clear()  # the reading goes missing: what was noted decides
    row = await rig.run_at(week - MINUTE)
    assert row.state is S.ADOPTING and len(rig.typed()) == 1, (row.state, row.failure_code)
    await rig.run_at(week + LIFT_GRACE)
    assert len(rig.typed()) == 2
    row = await rig.run_at(week + LIFT_GRACE + ADOPTION_PATIENCE)
    assert row.failure_code == "adoption-timeout", "the wait counts from the week's hold"


async def test_two_resets_read_in_turn_are_not_noted_at_every_pass(rig: Rig) -> None:
    week, shorter = await _a_week_s_reset_then_a_shorter_one(rig)

    for until in (week, shorter) * 4:
        rig.limits[rig.successor] = until
        await rig.run_at(rig.clock + MINUTE)

    details = await rig.details()
    assert (details.count(_hold(week)), details.count(_hold(shorter))) == (2, 1)
    assert expiry_label(week, True) in await rig.row_note()


# --- a stop that names no reset --------------------------------------------------------------


async def _stopped_with_no_reset(rig: Rig) -> None:
    """ADOPTING, its successor stopped by a limit that says nothing of its end."""
    await rig.adopting()
    rig.limits[rig.successor] = UndatedStop(rig.clock)
    await rig.run_at(rig.clock + MINUTE)


async def test_a_stop_with_no_reset_holds_past_the_wait_and_the_row_names_no_time(
    rig: Rig,
) -> None:
    await _stopped_with_no_reset(rig)
    row = await rig.run_at(rig.clock + UNDATED_PATIENCE - 2 * MINUTE)

    assert row.state is S.ADOPTING, (row.failure_code, row.failure_detail)
    assert len(rig.typed()) == 1
    assert (await rig.details()).count("waiting: usage limit") == 1, "noted once"
    assert "rollover waits for the usage limit" in await rig.row_note()


async def test_the_message_is_typed_again_once_the_undated_stop_is_decided(rig: Rig) -> None:
    await _stopped_with_no_reset(rig)
    decided = rig.clock + 4 * ADOPTION_PATIENCE
    rig.limits.clear()

    await rig.run_at(decided)
    assert len(rig.typed()) == 2
    assert "usage limit" not in await rig.row_note()
    assert (await rig.run_at(decided + ADOPTION_PATIENCE - MINUTE)).state is S.ADOPTING
    row = await rig.run_at(decided + ADOPTION_PATIENCE)
    assert row.failure_code == "adoption-timeout", "the wait counts from the typing"


async def test_a_failed_read_ends_no_undated_hold(rig: Rig) -> None:
    await _stopped_with_no_reset(rig)
    rig.limits_broken = True

    row = await rig.run_at(rig.clock + 2 * ADOPTION_PATIENCE)
    assert row.state is S.ADOPTING and len(rig.typed()) == 1


async def test_a_reset_learned_later_ends_the_hold_though_the_stop_stays_undecided(
    rig: Rig,
) -> None:
    """The account's reading dates the limit the pane did not. Nothing decides an undated stop
    at a lift, so it still stands behind the reset, and again behind the second typing."""
    await _stopped_with_no_reset(rig)
    stop = rig.limits[rig.successor]
    reset = rig.clock + timedelta(hours=2)
    rig.limits[rig.successor] = reset
    await rig.run_at(rig.clock + MINUTE)
    assert "limit reset" in await rig.row_note(), "a known reset is named"

    rig.limits[rig.successor] = stop  # the reading went stale
    await rig.run_at(rig.clock + MINUTE)
    assert "limit reset" in await rig.row_note(), "and stays named"

    await rig.run_at(reset + LIFT_GRACE)
    assert len(rig.typed()) == 2
    row = await rig.run_at(reset + LIFT_GRACE + ADOPTION_PATIENCE)
    assert row.failure_code == "adoption-timeout", "the old stop is no new limit"


async def test_an_undated_stop_nobody_decides_is_tried_again_after_the_shortest_window(
    rig: Rig,
) -> None:
    """The lift pass never decides a stop with no reset, and a stopped agent reports nothing: held
    until then, the rollover would wait for ever and tell nobody. Typing again is the only way to
    learn whether the limit lifted. Met again, it holds again; answered by silence, it ends."""
    await _stopped_with_no_reset(rig)
    noted = rig.clock
    await rig.run_at(noted + UNDATED_PATIENCE + LIFT_GRACE)
    assert len(rig.typed()) == 2
    assert "usage limit" not in await rig.row_note()

    rig.clock += MINUTE
    rig.limits[rig.successor] = UndatedStop(rig.clock)
    again = (await rig.run()) and rig.clock
    assert (await rig.run_at(again + 2 * ADOPTION_PATIENCE)).state is S.ADOPTING
    assert len(rig.typed()) == 2, "a second limit is a second hold"
    typed = again + UNDATED_PATIENCE + LIFT_GRACE
    await rig.run_at(typed)
    assert len(rig.typed()) == 3

    row = await rig.run_at(typed + ADOPTION_PATIENCE)
    assert row.failure_code == "adoption-timeout", "and the owner is told"


# --- the predecessor's own limit, while it is asked to hand over -----------------------------


def _answer_wait(rig: Rig) -> tuple[timedelta, str]:
    """How long the predecessor has to hand over, and the code its silence ends in."""
    if rig.kind is WORKFLOW:
        return REQUEST_PATIENCE, "request-unanswered"
    return NOTE_PATIENCE, "note-unwritten"


async def _asked_and_stopped(rig: Rig, until: object) -> None:
    """Asked for its handoff or note, the predecessor meets its limit while it writes."""
    await rig.asked()
    await rig.run()
    rig.limits[rig.predecessor] = until
    await rig.run_at(rig.clock + MINUTE)


async def test_a_predecessor_stopped_while_it_writes_keeps_its_request_until_after_the_lift(
    rig: Rig,
) -> None:
    patience, code = _answer_wait(rig)
    reset = rig.clock + 3 * patience
    await _asked_and_stopped(rig, reset)
    asked = list(rig.sends)

    row = await rig.run_at(rig.clock + 2 * patience)
    assert row.state is S.REQUESTED, (row.failure_code, row.failure_detail)
    assert "rollover waits for the limit reset at" in await rig.row_note()

    row = await rig.run_at(reset + patience - MINUTE)
    assert row.state is S.REQUESTED, (row.failure_code, row.failure_detail)
    assert "limit" not in await rig.row_note()
    assert rig.sends == asked, "nothing is typed again: the limit resume restarts it"

    row = await rig.run_at(reset + patience + MINUTE)
    assert row.failure_code == code


async def test_a_handover_written_after_the_lift_goes_on_to_a_successor(rig: Rig) -> None:
    patience, _ = _answer_wait(rig)
    reset = rig.clock + 3 * patience
    await _asked_and_stopped(rig, reset)
    await rig.run_at(reset + MINUTE)
    rig.answers_request()

    await rig.run(passes=4)
    assert rig.row().state is S.ADOPTING, rig.row()
    assert len(rig.typed()) == 1


async def test_a_predecessor_s_undated_stop_holds_its_request_until_it_is_decided(
    rig: Rig,
) -> None:
    patience, code = _answer_wait(rig)
    await _asked_and_stopped(rig, UndatedStop(rig.clock))
    decided = rig.clock + UNDATED_PATIENCE / 2
    assert (await rig.run_at(decided - MINUTE)).state is S.REQUESTED
    assert "rollover waits for the usage limit" in await rig.row_note()

    rig.limits.clear()
    assert (await rig.run_at(decided)).state is S.REQUESTED
    assert (await rig.run_at(decided + patience - MINUTE)).state is S.REQUESTED
    assert (await rig.run_at(decided + patience + MINUTE)).failure_code == code


async def test_a_predecessor_s_undated_stop_that_nobody_decides_ends_its_request(
    rig: Rig,
) -> None:
    """Nothing resumes a session stopped by a limit nobody can date: its request is given up, a
    full patience after the hold, and with it the checkout's one request slot."""
    patience, code = _answer_wait(rig)
    await _asked_and_stopped(rig, UndatedStop(rig.clock))
    noted = rig.clock

    row = await rig.run_at(noted + UNDATED_PATIENCE + patience - MINUTE)
    assert row.state is S.REQUESTED, (row.failure_code, row.failure_detail)
    row = await rig.run_at(noted + UNDATED_PATIENCE + patience + MINUTE)
    assert row.failure_code == code


async def test_a_second_undated_stop_does_not_hold_a_request_again(rig: Rig) -> None:
    """Told to carry on after the hold ran out, the session met a limit again. A second hold was
    taken for the first, already noted, and had no end: the request never failed and its slot was
    never freed."""
    patience, code = _answer_wait(rig)
    await _asked_and_stopped(rig, UndatedStop(rig.clock))
    over = rig.clock + UNDATED_PATIENCE
    rig.limits[rig.predecessor] = UndatedStop(over + MINUTE)

    assert (await rig.run_at(over + 2 * MINUTE)).state is S.REQUESTED
    row = await rig.run_at(over + patience + MINUTE)
    assert row.failure_code == code


async def test_an_undated_stop_after_a_dated_hold_holds_a_request_once(rig: Rig) -> None:
    """The dated hold was taken for this stop's own, so the wait ran out while the second limit
    stood (BL-239). Once: a later stop with no reset holds nothing more (DEC-223)."""
    patience, code = _answer_wait(rig)
    reset = rig.clock + timedelta(hours=3)
    await _asked_and_stopped(rig, reset)
    await rig.run_at(reset + MINUTE)
    rig.limits[rig.predecessor] = UndatedStop(rig.clock)
    noted = rig.clock + MINUTE
    await rig.run_at(noted)

    row = await rig.run_at(noted + UNDATED_PATIENCE - MINUTE)
    assert row.state is S.REQUESTED, (row.failure_code, row.failure_detail)
    assert "rollover waits for the usage limit" in await rig.row_note()
    assert (await rig.details()).count("waiting: usage limit") == 1

    over = noted + UNDATED_PATIENCE
    rig.limits[rig.predecessor] = UndatedStop(over + MINUTE)
    row = await rig.run_at(over + 2 * MINUTE)
    assert row.state is S.REQUESTED, (row.failure_code, row.failure_detail)
    assert (await rig.details()).count("waiting: usage limit") == 1, "once"
    row = await rig.run_at(over + patience + MINUTE)
    assert row.failure_code == code, "the wait counts from the one hold"


async def test_an_undated_stop_from_before_the_reset_holds_nothing_after_it(rig: Rig) -> None:
    """Nothing decides a stop with no reset, so the one the reset ended still stands behind it."""
    patience, code = _answer_wait(rig)
    stop = UndatedStop(rig.clock)
    reset = rig.clock + timedelta(hours=3)
    await _asked_and_stopped(rig, reset)
    rig.limits[rig.predecessor] = stop

    await rig.run_at(reset + MINUTE)
    row = await rig.run_at(reset + patience + MINUTE)
    assert row.failure_code == code


async def test_a_second_undated_stop_holds_nothing_though_a_dated_hold_came_between(
    rig: Rig,
) -> None:
    patience, code = _answer_wait(rig)
    await _asked_and_stopped(rig, UndatedStop(rig.clock))
    rig.lifts_early(rig.predecessor)
    await rig.run_at(rig.clock + MINUTE)
    reset = rig.clock + timedelta(hours=1)
    rig.limits[rig.predecessor] = reset
    await rig.run_at(rig.clock + MINUTE)
    rig.limits[rig.predecessor] = UndatedStop(reset + MINUTE)

    await rig.run_at(reset + 2 * MINUTE)
    row = await rig.run_at(reset + patience + MINUTE)
    assert row.failure_code == code


async def test_a_second_undated_stop_does_not_keep_the_owed_typing_back(rig: Rig) -> None:
    """The same second stop, met while a busy successor kept the message from being typed."""
    await _stopped_with_no_reset(rig)
    over = rig.clock + UNDATED_PATIENCE
    rig.looks[rig.successor] = "busy"
    await rig.run_at(over + LIFT_GRACE)
    rig.limits[rig.successor] = UndatedStop(rig.clock + MINUTE)
    rig.looks.clear()

    await rig.run_at(rig.clock + 2 * MINUTE)
    assert len(rig.typed()) == 2


@pytest.mark.parametrize("rig", [NOTE], indirect=True, ids=["note"])
async def test_a_press_found_days_after_an_undated_stop_is_not_typed(rig: Rig) -> None:
    """The service was down and the stop is gone: the hold did not last until this look."""
    rig.limits[rig.predecessor] = UndatedStop(rig.clock)
    rig.looks[rig.predecessor] = "dialog"
    await rig.asked()
    await rig.run()
    rig.limits.clear()
    rig.looks.clear()
    rig.restart()

    row = await rig.run_at(rig.clock + timedelta(days=3))
    assert row.failure_code == "request-stale"
    assert rig.sends == []


async def test_an_early_lift_starts_the_predecessor_s_wait_then(rig: Rig) -> None:
    patience, code = _answer_wait(rig)
    await _asked_and_stopped(rig, rig.clock + 5 * patience)
    rig.clock += 2 * patience
    rig.lifts_early(rig.predecessor)
    lifted = rig.clock

    assert (await rig.run()).state is S.REQUESTED
    assert "limit" not in await rig.row_note()
    assert (await rig.run_at(lifted + patience + MINUTE)).failure_code == code


@pytest.mark.parametrize("rig", [NOTE], indirect=True, ids=["note"])
async def test_a_press_on_a_stopped_session_is_typed_once_it_is_idle_after_the_lift(
    rig: Rig,
) -> None:
    """The limit's own dialog kept the pane from taking the note request: the press goes stale
    ten minutes after the lift, not ten minutes after itself."""
    reset = rig.clock + timedelta(hours=3)
    rig.limits[rig.predecessor] = reset
    rig.looks[rig.predecessor] = "dialog"
    await rig.asked()
    await rig.run()
    row = await rig.run_at(rig.clock + 2 * NOT_IDLE_PATIENCE)
    assert row.state is S.REQUESTED, (row.failure_code, row.failure_detail)
    assert rig.sends == []

    rig.looks.clear()
    await rig.run_at(reset + MINUTE)
    ((asked, _text),) = rig.sends
    assert asked == rig.predecessor


@pytest.mark.parametrize("rig", [WORKFLOW], indirect=True, ids=["workflow"])
async def test_a_limit_is_not_read_as_a_wait_for_the_checkout_s_request(rig: Rig) -> None:
    """The request could not be written yet, and the only wait noted is the limit's."""
    asked = await rig.asked()
    await rig.store.note(asked.id, LIMIT_HOLD + rig.clock.isoformat(), at=rig.clock)
    rig.clock += MINUTE

    assert "another" not in await rig.row_note()


@pytest.mark.parametrize("rig", [WORKFLOW], indirect=True, ids=["workflow"])
async def test_a_request_queued_behind_a_limited_session_waits_from_its_own_turn(
    rig: Rig,
) -> None:
    """A checkout has one `request.json`. Its holder was stopped for days, and the request behind
    it failed `request-unanswered` 24 hours after its press, never asked (BL-237)."""
    held = await rig.asked()
    await rig.run()
    reset = rig.clock + timedelta(days=4)
    rig.limits[rig.predecessor] = reset
    rig.clock += MINUTE
    queued = SessionId.new()
    rig._starts(queued)
    asked = await rig.store.request(
        queued, project_id=PROJECT, profile_id=CODEX, at=rig.clock, kind=rig.kind
    )
    assert asked is not None

    async def state() -> tuple[RolloverState, str | None]:
        row = await rig.store.get(asked.id)
        return row.state, row.failure_code

    async def at(moment: datetime) -> tuple[RolloverState, str | None]:
        rig.clock = moment
        assert rig._pass is not None
        await rig._pass.run_once()
        return await state()

    for moment in (rig.clock + MINUTE, rig.clock + timedelta(days=2), reset + REQUEST_PATIENCE):
        assert await at(moment) == (S.REQUESTED, None)
        marks = await rollover_marks(RolloverBook(rig.store), [rig.sessions[queued]], now=rig.clock)
        assert [rollover_note(mark) for mark in marks.values()] == [
            "rollover pending · waiting for another session's request"
        ]
    assert rig.envelopes.request == str(rig.predecessor)

    turn = reset + REQUEST_PATIENCE + MINUTE
    assert await at(turn) == (S.REQUESTED, None)
    assert (await rig.store.get(held.id)).failure_code == "request-unanswered"
    assert rig.envelopes.request == str(queued), "asked when the slot is free"
    rig.restart()
    assert await at(turn + REQUEST_PATIENCE - MINUTE) == (S.REQUESTED, None)
    assert await at(turn + REQUEST_PATIENCE + MINUTE) == (S.FAILED, "request-unanswered")


# --- every step that waits, and none that runs out behind a limit ----------------------------


async def _waits_for_the_handover(rig: Rig) -> SessionId:
    await rig.asked()
    await rig.run()
    return rig.predecessor


async def _waits_to_launch(rig: Rig) -> SessionId:
    await rig.asked()
    await rig.run()
    rig.answers_request()
    if rig.kind is WORKFLOW:
        rig.looks[rig.predecessor] = "dialog"
        await rig.run()
    else:  # a note is taken only off an idle pane
        await rig.store.advance(rig.row().id, S.HANDOFF_READY, at=rig.clock)
        rig.looks[rig.predecessor] = "dialog"
        await rig.run()
    return rig.predecessor


async def _waits_after_the_trust(rig: Rig) -> SessionId:
    """The successor asked about its folder; the owner has answered, and the predecessor is no
    longer idle."""
    rig.launches = SessionState.UNTRUSTED
    await rig.asked()
    await rig.run()
    rig.answers_request()
    for _ in range(3):
        await rig.run()
    rig.sessions[rig.successor] = replace(rig.sessions[rig.successor], state=SessionState.RUNNING)
    rig.looks[rig.predecessor] = "dialog"
    await rig.run()
    return rig.predecessor


async def _waits_for_the_successor(rig: Rig) -> SessionId:
    await rig.adopting()
    return rig.successor


async def _waits_to_stop_the_predecessor(rig: Rig) -> SessionId:
    await rig.adopting()
    rig.looks[rig.predecessor] = "dialog"
    rig.successor_answers()
    await rig.run()
    return rig.predecessor


WAITS = {
    S.REQUESTED: _waits_for_the_handover,
    S.HANDOFF_READY: _waits_to_launch,
    S.SUCCESSOR_STARTING: _waits_after_the_trust,
    S.ADOPTING: _waits_for_the_successor,
    S.SUCCESSOR_ACCEPTED: _waits_to_stop_the_predecessor,
}
"""The states that wait on a session's agent, each with a walk to it and the session it is on."""

WAITS_ON_NO_AGENT = {
    S.PREDECESSOR_STOPPING,  # on the stop being recorded, which no agent's limit delays
    S.COMPLETED,
    S.FAILED,
    S.STOP_FAILED,
    S.CANCELLED,
    S.WORKFLOW_FINISHED,
}


def _patience(state: RolloverState, kind: RolloverKind) -> tuple[timedelta, str]:
    if state is S.REQUESTED:
        return (
            (REQUEST_PATIENCE, "request-unanswered")
            if kind is WORKFLOW
            else (NOTE_PATIENCE, "note-unwritten")
        )
    if state is S.ADOPTING:
        return ADOPTION_PATIENCE, "adoption-timeout"
    return NOT_IDLE_PATIENCE, "predecessor-not-idle"


def test_no_wait_runs_out_behind_a_limit_is_asked_of_every_state() -> None:
    """Red when a state is added and nobody has said whether it waits on an agent."""
    assert set(WAITS) | WAITS_ON_NO_AGENT == set(RolloverState)
    assert not set(WAITS) & WAITS_ON_NO_AGENT


@pytest.mark.parametrize("dated", [True, False], ids=["dated", "undated"])
@pytest.mark.parametrize("state", list(WAITS), ids=lambda state: state.value)
async def test_no_wait_runs_out_behind_a_limit(rig: Rig, state: RolloverState, dated: bool) -> None:
    patience, code = _patience(state, rig.kind)
    stopped = await WAITS[state](rig)
    assert rig.row().state is state, rig.row()
    behind = 4 * patience if dated else min(4 * patience, UNDATED_PATIENCE - MINUTE)
    lift = rig.clock + behind
    rig.limits[stopped] = lift if dated else UndatedStop(rig.clock)

    for moment in (rig.clock + MINUTE, lift - behind / 2, lift - MINUTE):
        row = await rig.run_at(moment)
        assert row.state is state, (row.state, row.failure_code, row.failure_detail)
        assert "rollover waits for the" in await rig.row_note()

    rig.limits.clear()
    for moment in (lift + LIFT_GRACE, lift + patience - MINUTE):
        row = await rig.run_at(moment)
        assert row.state is state, (row.state, row.failure_code, row.failure_detail)
    row = await rig.run_at(lift + LIFT_GRACE + patience + MINUTE)
    assert row.failure_code == code, "and a full patience after the lift it does end"


async def test_a_predecessor_that_no_longer_runs_is_handed_over_on_time(rig: Rig) -> None:
    """No agent is left there for a limit to stop, so the account's limit delays nothing."""
    predecessor = await _waits_to_stop_the_predecessor(rig)
    rig.sessions[predecessor] = replace(rig.sessions[predecessor], state=SessionState.ORPHANED)
    rig.limits[predecessor] = rig.clock + timedelta(hours=4)

    row = await rig.run_at(rig.clock + NOT_IDLE_PATIENCE)
    assert row.state is S.STOP_FAILED
