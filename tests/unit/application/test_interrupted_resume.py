"""Which sessions a restart that lost the tmux server resumes, and why the rest are skipped."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.application.interrupted_resume import (
    DEFERRED,
    InterruptedResumePass,
    RestartSnapshot,
    ResumeSkip,
    SessionAtRestart,
    plan_resumes,
)
from remote_agents.application.limit_resume import NUDGE
from remote_agents.application.services import ResumeOutcome
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.rollover import RolloverState
from remote_agents.ports.interrupted_resumes import RESUMING
from remote_agents.ports.rollover_store import Rollover
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

PROJECT = ProjectId("remote-agents")
CLAUDE = ProfileId("claude")
CODEX = ProfileId("codex")
CURSOR = ProfileId("cursor")
CREATED = datetime(2026, 10, 16, 9, 0, tzinfo=UTC)
REBOOTED = CREATED + timedelta(hours=3)


def _record(
    *,
    state: SessionState = SessionState.RUNNING,
    profile: ProfileId = CLAUDE,
    created: datetime = CREATED,
    resume_source_id: str | None = None,
) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        PROJECT,
        profile,
        SessionDisplayIdentity(str(PROJECT), str(profile), "regular", 1, None),
        state,
        created,
        None if resume_source_id is None else profile,
        resume_source_id,
    )


def _snapshot(
    *sessions: SessionAtRestart,
    server_started_at: datetime | None = None,
    server_known: bool = True,
    markers: tuple[SessionRecord, ...] = (),
    marks: dict[SessionRecord, str] | None = None,
    proven: dict[SessionRecord, str] | None = None,
    rollovers: tuple[Rollover, ...] = (),
    resumable: frozenset[ProfileId] = frozenset({CLAUDE, CODEX}),
) -> RestartSnapshot:
    return RestartSnapshot(
        sessions=sessions,
        server_started_at=server_started_at,
        server_known=server_known,
        turn_marker_sessions=frozenset(str(record.session_id) for record in markers),
        conversation_marks={str(record.session_id): mark for record, mark in (marks or {}).items()},
        proven_conversations={
            str(record.session_id): thread for record, thread in (proven or {}).items()
        },
        rollovers=rollovers,
        resumable_profiles=resumable,
    )


def _lost(record: SessionRecord) -> SessionAtRestart:
    return SessionAtRestart(record, pane_listed=False)


def _live(record: SessionRecord) -> SessionAtRestart:
    return SessionAtRestart(record, pane_listed=True)


def _rollover(
    predecessor: SessionRecord, state: RolloverState, successor: SessionRecord | None = None
) -> Rollover:
    return Rollover(
        id="r-1",
        handoff_id="h-0123456789abcdef0123",
        predecessor_session_id=predecessor.session_id,
        successor_session_id=None if successor is None else successor.session_id,
        project_id=PROJECT,
        profile_id=predecessor.profile_id,
        reason="workflow",
        plan=None,
        state=state,
        failure_code=None,
        failure_detail=None,
        requested_at=CREATED,
        updated_at=CREATED,
    )


def test_a_session_lost_with_an_absent_server_resumes_in_its_marked_conversation() -> None:
    record = _record()

    (decision,) = plan_resumes(_snapshot(_lost(record), marks={record: "conv-a"}))

    assert decision.record == record
    assert decision.skip is None
    assert decision.conversation_id == ProviderConversationId("conv-a")
    assert decision.nudge is False


def test_a_server_started_after_the_record_counts_as_lost() -> None:
    """The console can start a fresh server before `serve`: present, and every old pane gone."""
    record = _record()

    (decision,) = plan_resumes(
        _snapshot(_lost(record), server_started_at=REBOOTED, marks={record: "conv-a"})
    )

    assert decision.skip is None


@pytest.mark.parametrize(
    "started", [CREATED - timedelta(hours=1), CREATED, CREATED + timedelta(seconds=1)]
)
def test_nothing_is_resumed_when_the_server_was_present(started: datetime) -> None:
    """A service-only restart leaves panes alive; one pane killed under a live server is not ours.

    One second of slack: tmux reports its start time in whole seconds, and the first launch on
    a host starts the server itself, a moment after its record was written.
    """
    killed = _record()
    alive = _record()

    assert (
        plan_resumes(
            _snapshot(
                _lost(killed),
                _live(alive),
                server_started_at=started,
                marks={killed: "conv-a", alive: "conv-b"},
            )
        )
        == ()
    )


def test_a_pane_still_listed_is_never_resumed() -> None:
    record = _record()

    assert plan_resumes(_snapshot(_live(record), marks={record: "conv-a"})) == ()


def test_an_unknown_server_resumes_nothing() -> None:
    """`server_started_at` raised: no reading of the server, so no unattended launch."""
    record = _record()

    assert plan_resumes(_snapshot(_lost(record), server_known=False, marks={record: "c"})) == ()


@pytest.mark.parametrize(
    "state",
    [
        SessionState.PRESERVED,
        SessionState.STOP_REQUESTED,
        SessionState.UNTRUSTED,
        SessionState.STARTING,
        SessionState.ORPHANED,
        SessionState.ENDED,
    ],
)
def test_no_other_state_is_resumed_even_with_a_mark(state: SessionState) -> None:
    """DEC-020: an ORPHANED record is cleared by acting, never by an unattended relaunch."""
    record = _record(state=state)

    assert plan_resumes(_snapshot(_lost(record), marks={record: "conv-a"})) == ()


def test_a_failed_record_that_took_a_turn_is_resumed_once_after_a_lost_server() -> None:
    """The incident: recorded failed at launch + 20 s, worked for three hours, lost at a reboot."""
    record = _record(state=SessionState.FAILED)

    (decision,) = plan_resumes(_snapshot(_lost(record), marks={record: "conv-a"}))

    assert decision.record == record
    assert decision.conversation_id == ProviderConversationId("conv-a")
    assert decision.skip is None


def test_a_failed_record_that_never_took_a_turn_is_not_considered() -> None:
    """Absent rather than skipped: a skip is named in the notice as work that did not come back."""
    record = _record(state=SessionState.FAILED)

    assert plan_resumes(_snapshot(_lost(record))) == ()


def test_a_failed_resume_with_only_its_source_is_not_considered() -> None:
    """A resume that failed never proved a turn, so its source says nothing about this record."""
    record = _record(state=SessionState.FAILED, resume_source_id="conv-a")

    assert plan_resumes(_snapshot(_lost(record))) == ()


def test_a_failed_record_whose_mark_is_not_an_identifier_is_not_considered() -> None:
    """The source must not stand in for a mark that cannot be read as one."""
    record = _record(state=SessionState.FAILED, resume_source_id="conv-a")

    assert plan_resumes(_snapshot(_lost(record), marks={record: "not an id"})) == ()


def test_a_failed_record_with_a_mark_and_a_listed_pane_is_not_resumed() -> None:
    record = _record(state=SessionState.FAILED)

    assert plan_resumes(_snapshot(_live(record), marks={record: "conv-a"})) == ()


def test_a_failed_record_is_not_resumed_when_the_server_outlived_it() -> None:
    """One pane killed under a live server is the owner's doing, for a failed row as for any."""
    record = _record(state=SessionState.FAILED)
    snapshot = _snapshot(
        _lost(record), server_started_at=CREATED - timedelta(days=1), marks={record: "conv-a"}
    )

    assert plan_resumes(snapshot) == ()


def test_a_failed_record_whose_conversation_another_live_record_holds_is_already_open() -> None:
    record = _record(state=SessionState.FAILED)
    other = _record(created=CREATED + timedelta(hours=1))

    decisions = plan_resumes(
        _snapshot(_lost(record), _live(other), marks={record: "conv-a", other: "conv-a"})
    )

    assert [(item.record, item.skip) for item in decisions] == [(record, ResumeSkip.ALREADY_OPEN)]


def test_the_conversation_mark_wins_over_the_resume_source() -> None:
    record = _record(resume_source_id="older")

    (decision,) = plan_resumes(_snapshot(_lost(record), marks={record: "newer"}))

    assert decision.conversation_id == ProviderConversationId("newer")


def test_the_conversation_its_pane_proved_wins_over_a_mark_filed_by_folder() -> None:
    """BL-210: a `codex` started by hand in the same folder wrote the mark last."""
    bound = _record(profile=CODEX)
    other = _record(profile=CODEX, created=CREATED + timedelta(minutes=1))

    decisions = plan_resumes(
        _snapshot(
            _lost(bound),
            _lost(other),
            marks={bound: "by-hand", other: "proven-a"},
            proven={bound: "proven-a", other: "proven-b"},
        )
    )

    assert [(str(item.conversation_id.value), item.skip) for item in decisions] == [
        ("proven-a", None),
        ("proven-b", None),
    ]


def test_a_conversation_a_live_pane_proved_is_already_open() -> None:
    lost, live = _record(profile=CODEX), _record(profile=CODEX)

    (decision,) = plan_resumes(
        _snapshot(_lost(lost), _live(live), marks={lost: "shared"}, proven={live: "shared"})
    )

    assert decision.skip is ResumeSkip.ALREADY_OPEN


def test_without_a_mark_the_resume_source_is_the_conversation() -> None:
    record = _record(resume_source_id="from-resume")

    (decision,) = plan_resumes(_snapshot(_lost(record)))

    assert decision.skip is None
    assert decision.conversation_id == ProviderConversationId("from-resume")


@pytest.mark.parametrize("flag", ["-x", "--help"])
def test_a_resume_source_that_is_a_flag_is_no_conversation(flag: str) -> None:
    """It would reach `codex resume <id>` as an option (BL-138 item 5)."""
    record = _record(resume_source_id=flag)

    (decision,) = plan_resumes(_snapshot(_lost(record), markers=(record,)))

    assert decision.skip is ResumeSkip.NO_CONVERSATION
    assert decision.conversation_id is None


@pytest.mark.parametrize("flag", ["-x", "--help", "-"])
def test_a_provider_conversation_id_never_starts_with_a_dash(flag: str) -> None:
    with pytest.raises(ValueError):
        ProviderConversationId(flag)


def test_without_a_mark_or_a_resume_source_the_session_is_skipped() -> None:
    record = _record()

    (decision,) = plan_resumes(_snapshot(_lost(record), markers=(record,)))

    assert decision.skip is ResumeSkip.NO_CONVERSATION
    assert decision.conversation_id is None
    assert decision.nudge is False


def test_a_mark_that_is_not_an_identifier_falls_to_the_resume_source() -> None:
    """DEC-067: identifiers only. A mark with a space is not one, whoever wrote it."""
    record = _record(resume_source_id="from-resume")

    (decision,) = plan_resumes(_snapshot(_lost(record), marks={record: "two words"}))

    assert decision.conversation_id == ProviderConversationId("from-resume")


def test_a_profile_without_resume_is_skipped_as_not_resumable() -> None:
    record = _record(profile=CURSOR)

    (decision,) = plan_resumes(_snapshot(_lost(record), marks={record: "conv-a"}))

    assert decision.skip is ResumeSkip.NOT_RESUMABLE


@pytest.mark.parametrize(
    "state",
    [
        RolloverState.SUCCESSOR_ACCEPTED,
        RolloverState.PREDECESSOR_STOPPING,
        RolloverState.COMPLETED,
        RolloverState.STOP_FAILED,
    ],
)
def test_rollover_predecessor_handed_off_is_skipped(state: RolloverState) -> None:
    predecessor = _record()
    successor = _record(created=CREATED + timedelta(minutes=5))

    decisions = plan_resumes(
        _snapshot(
            _lost(predecessor),
            _lost(successor),
            marks={predecessor: "conv-old", successor: "conv-new"},
            rollovers=(_rollover(predecessor, state, successor),),
        )
    )

    by_record = {decision.record: decision for decision in decisions}
    assert by_record[predecessor].skip is ResumeSkip.HANDED_OFF
    assert by_record[successor].skip is None
    assert by_record[successor].conversation_id == ProviderConversationId("conv-new")


@pytest.mark.parametrize(
    "state",
    [
        RolloverState.REQUESTED,
        RolloverState.HANDOFF_READY,
        RolloverState.SUCCESSOR_STARTING,
        RolloverState.ADOPTING,
        RolloverState.FAILED,
        RolloverState.CANCELLED,
    ],
)
def test_rollover_predecessor_not_yet_handed_off_is_resumed(state: RolloverState) -> None:
    """Before acceptance the predecessor still holds the work, so it comes back."""
    predecessor = _record()

    (decision,) = plan_resumes(
        _snapshot(
            _lost(predecessor),
            marks={predecessor: "conv-old"},
            rollovers=(_rollover(predecessor, state),),
        )
    )

    assert decision.skip is None


@pytest.mark.parametrize("state", [RolloverState.SUCCESSOR_STARTING, RolloverState.ADOPTING])
def test_a_successor_whose_rollover_was_not_yet_accepted_is_not_resumed(
    state: RolloverState,
) -> None:
    """Cut off before acceptance, the predecessor still holds the work (DEC-115): it comes back,
    and the successor does not, so one session -- not two -- carries the plan. The rollover pass
    then fails the rollover and says so."""
    predecessor = _record()
    successor = _record(created=CREATED + timedelta(minutes=5))

    decisions = plan_resumes(
        _snapshot(
            _lost(predecessor),
            _lost(successor),
            marks={predecessor: "conv-old", successor: "conv-new"},
            rollovers=(_rollover(predecessor, state, successor),),
        )
    )

    by_record = {decision.record: decision for decision in decisions}
    assert by_record[predecessor].skip is None
    assert by_record[successor].skip is ResumeSkip.NOT_ADOPTED
    assert not by_record[successor].nudge


def test_a_conversation_another_live_record_holds_is_already_open() -> None:
    """A live pane resumed the same conversation (say, from the console) after a fresh server."""
    lost = _record()
    holder = _record(created=REBOOTED + timedelta(minutes=1), resume_source_id="conv-a")

    (decision,) = plan_resumes(
        _snapshot(_lost(lost), _live(holder), server_started_at=REBOOTED, marks={lost: "conv-a"})
    )

    assert decision.record == lost
    assert decision.skip is ResumeSkip.ALREADY_OPEN


def test_two_lost_records_on_one_conversation_resume_it_once() -> None:
    """Codex marks inherit DEC-126's roster heuristic, so two sessions can name one thread."""
    first = _record(profile=CODEX)
    second = _record(profile=CODEX, created=CREATED + timedelta(minutes=1))

    decisions = plan_resumes(
        _snapshot(_lost(second), _lost(first), marks={first: "thread", second: "thread"})
    )

    assert [(d.record, d.skip) for d in decisions] == [
        (first, None),
        (second, ResumeSkip.ALREADY_OPEN),
    ]


def test_only_a_session_with_a_turn_marker_is_nudged() -> None:
    """Owner ruling: nudge only the sessions that were mid-turn."""
    marked = _record()
    idle = _record(created=CREATED + timedelta(minutes=1))

    decisions = plan_resumes(
        _snapshot(_lost(marked), _lost(idle), markers=(marked,), marks={marked: "a", idle: "b"})
    )

    assert [(d.record, d.nudge) for d in decisions] == [(marked, True), (idle, False)]


def test_a_skipped_session_is_never_nudged() -> None:
    record = _record(profile=CURSOR)

    (decision,) = plan_resumes(_snapshot(_lost(record), markers=(record,), marks={record: "a"}))

    assert decision.skip is ResumeSkip.NOT_RESUMABLE
    assert decision.nudge is False


def test_there_is_no_age_limit() -> None:
    """Owner ruling: a session lost a year ago is resumed like one lost a minute ago."""
    record = _record(created=CREATED - timedelta(days=365))

    (decision,) = plan_resumes(
        _snapshot(_lost(record), server_started_at=REBOOTED, marks={record: "conv-a"})
    )

    assert decision.skip is None


def test_decisions_come_oldest_first_and_say_nothing_twice() -> None:
    old = _record()
    new = _record(created=CREATED + timedelta(minutes=2))

    decisions = plan_resumes(_snapshot(_lost(new), _lost(old), marks={old: "a", new: "b"}))

    assert [decision.record for decision in decisions] == [old, new]
    assert len({decision.record.session_id for decision in decisions}) == 2


def test_the_snapshot_is_not_mutated() -> None:
    record = _record()
    snapshot = _snapshot(_lost(record), marks={record: "conv-a"})
    before = replace(snapshot)

    plan_resumes(snapshot)

    assert snapshot == before


def test_a_session_an_earlier_start_left_resuming_counts_whatever_its_state() -> None:
    """Reconcile ended it after the earlier start; the intent is what says it was interrupted."""
    record = _record(state=SessionState.ENDED)
    snapshot = replace(
        _snapshot(_lost(record), server_started_at=CREATED, marks={record: "conv-a"}),
        pending=frozenset({str(record.session_id)}),
    )

    (decision,) = plan_resumes(snapshot)

    assert decision.skip is None


def test_a_pending_session_whose_pane_is_listed_is_left_alone() -> None:
    record = _record()
    snapshot = replace(
        _snapshot(_live(record), marks={record: "conv-a"}),
        pending=frozenset({str(record.session_id)}),
    )

    assert plan_resumes(snapshot) == ()


def test_a_pending_session_whose_conversation_was_opened_since_is_superseded() -> None:
    """The owner resumed it by hand after a deferral, and finished: never relaunched."""
    pending = _record(state=SessionState.ENDED)
    later = _record(
        state=SessionState.ENDED, created=CREATED + timedelta(days=2), resume_source_id="conv-a"
    )
    snapshot = replace(
        _snapshot(_lost(pending), _lost(later), marks={pending: "conv-a"}),
        pending=frozenset({str(pending.session_id)}),
    )

    (decision,) = plan_resumes(snapshot)

    assert decision.record == pending
    assert decision.skip is ResumeSkip.SUPERSEDED


def test_a_pending_session_with_no_newer_holder_is_still_resumed() -> None:
    pending = _record(state=SessionState.ENDED)
    older = _record(
        state=SessionState.ENDED, created=CREATED - timedelta(days=2), resume_source_id="conv-a"
    )
    snapshot = replace(
        _snapshot(_lost(pending), _lost(older), marks={pending: "conv-a"}),
        pending=frozenset({str(pending.session_id)}),
    )

    (decision,) = plan_resumes(snapshot)

    assert decision.skip is None


class _Outcomes:
    """`InterruptedResumes` in memory, as the SQLite store rules: the first outcome stands,
    except over an intent -- `RESUMING` yields to anything, `nudging:` only to a final one."""

    def __init__(self) -> None:
        self.rows: dict[str, str] = {}

    async def outcomes(self) -> dict[str, str]:
        return dict(self.rows)

    async def record(self, session_id: str, outcome: str, *, decided_at: datetime) -> bool:
        current = self.rows.get(session_id, RESUMING)
        final = outcome != RESUMING and not outcome.startswith("nudging:")
        if current != RESUMING and not (current.startswith("nudging:") and final):
            return False
        self.rows[session_id] = outcome
        return True


def _resume_pass(outcomes: _Outcomes, answer: ResumeOutcome) -> InterruptedResumePass:
    async def resume(_command: object) -> ResumeOutcome:
        return answer

    async def no_folder(_session: SessionId) -> None:
        return None

    async def unclaimed(_key: str) -> bool:
        return False

    async def send(_session: SessionId, _text: str) -> object:
        raise AssertionError("nothing is typed into a resume that started nothing")

    return InterruptedResumePass(
        outcomes,  # type: ignore[arg-type]
        resume=resume,
        folder_of=no_folder,
        key_claimed=unclaimed,
        send=send,  # type: ignore[arg-type]
        now=lambda: REBOOTED,
    )


@pytest.mark.parametrize("pane_unavailable", [False, True])
async def test_a_resume_that_finds_only_its_own_record_is_deferred(pane_unavailable: bool) -> None:
    """The reconcile before the pass failed, so the interrupted record is still RUNNING and owns
    its own conversation: no other session holds it (BL-138 item 4)."""
    record = _record(resume_source_id="conv-a")
    outcomes = _Outcomes()
    answer = ResumeOutcome(record, created=False, pane_unavailable=pane_unavailable)

    (report,) = await _resume_pass(outcomes, answer).run(_snapshot(_lost(record)))

    assert report.outcome == DEFERRED
    assert outcomes.rows[str(record.session_id)] == RESUMING


async def test_a_resume_another_live_session_holds_is_still_already_open() -> None:
    record = _record(resume_source_id="conv-a")
    holder = _record(created=REBOOTED + timedelta(minutes=1), resume_source_id="conv-a")
    outcomes = _Outcomes()

    (report,) = await _resume_pass(outcomes, ResumeOutcome(holder, created=False)).run(
        _snapshot(_lost(record))
    )

    assert report.outcome == "skipped:already-open"
    assert outcomes.rows[str(record.session_id)] == "skipped:already-open"


# --- BL-137: a turn that survived the lost server is never nudged ---------------------------


def _nudging_pass(
    outcomes: _Outcomes,
    resumed: SessionRecord,
    deliveries: list[PromptDelivery],
    *,
    working=None,
    owned_profiles=frozenset(),
) -> tuple[InterruptedResumePass, list[tuple[SessionId, str]], list[float]]:
    """A pass whose resume starts `resumed` and whose send answers `deliveries` in turn, then
    SENT; every send and every wait is recorded."""
    sends: list[tuple[SessionId, str]] = []
    sleeps: list[float] = []

    async def resume(_command: object) -> ResumeOutcome:
        return ResumeOutcome(resumed, created=True)

    async def no_folder(_session: SessionId) -> None:
        return None

    async def unclaimed(_key: str) -> bool:
        return False

    async def send(session_id: SessionId, text: str) -> PromptDelivery:
        sends.append((session_id, text))
        return deliveries.pop(0) if deliveries else PromptDelivery(PromptOutcome.SENT)

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    resume_pass = InterruptedResumePass(
        outcomes,  # type: ignore[arg-type]
        resume=resume,
        folder_of=no_folder,
        key_claimed=unclaimed,
        send=send,
        working=working,
        owned_profiles=owned_profiles,
        sleep=sleep,
        now=lambda: REBOOTED,
    )
    return resume_pass, sends, sleeps


def _cut_off() -> tuple[SessionRecord, SessionRecord, RestartSnapshot]:
    """A Codex session lost mid-turn, the session its resume starts, and the pass's snapshot."""
    record = _record(profile=CODEX)
    resumed = _record(profile=CODEX, created=REBOOTED, resume_source_id="conv-a")
    snapshot = _snapshot(_lost(record), markers=(record,), marks={record: "conv-a"})
    return record, resumed, snapshot


def _refused(reason: PromptReason) -> PromptDelivery:
    return PromptDelivery(PromptOutcome.REFUSED, reason)


@pytest.mark.parametrize("reason", [PromptReason.BUSY_ON_SCREEN, PromptReason.TURN_RUNNING])
async def test_a_running_turn_at_the_first_look_is_never_nudged(reason: PromptReason) -> None:
    """A turn that survived in the agent's daemon was not cut off: nothing is typed, and the
    send is never tried again once the screen goes idle."""
    record, resumed, snapshot = _cut_off()
    outcomes = _Outcomes()
    resume_pass, sends, sleeps = _nudging_pass(outcomes, resumed, [_refused(reason)])

    (report,) = await resume_pass.run(snapshot)

    expected = f"resumed:{resumed.session_id}; not nudged:turn_survived"
    assert report.outcome == expected
    assert outcomes.rows[str(record.session_id)] == expected
    assert len(sends) == 1 and sleeps == []


async def test_a_running_turn_seen_after_an_unrecognised_first_look_is_not_nudged() -> None:
    """Nothing typed yet can have started it, so a busy line at any look before the nudge lands
    is a turn the restart did not cut off."""
    _record_, resumed, snapshot = _cut_off()
    resume_pass, sends, _sleeps = _nudging_pass(
        _Outcomes(),
        resumed,
        [_refused(PromptReason.UNRECOGNISED), _refused(PromptReason.BUSY_ON_SCREEN)],
    )

    (report,) = await resume_pass.run(snapshot)

    assert report.outcome == f"resumed:{resumed.session_id}; not nudged:turn_survived"
    assert len(sends) == 2


async def test_a_title_only_busy_first_look_is_a_boot_and_is_nudged_once() -> None:
    """Codex's title spins while a slow MCP server starts, with no busy line on screen: waited
    out, then the nudge is typed once."""
    _record_, resumed, snapshot = _cut_off()
    resume_pass, sends, sleeps = _nudging_pass(
        _Outcomes(), resumed, [_refused(PromptReason.BUSY), _refused(PromptReason.BUSY)]
    )

    (report,) = await resume_pass.run(snapshot)

    assert report.outcome == f"resumed:{resumed.session_id}"
    assert len(sends) == 3 and len(sleeps) == 2
    assert {text for _session, text in sends} == {NUDGE}


async def test_an_unconfirmed_send_is_never_read_as_a_survived_turn() -> None:
    """Something may have been typed: whatever reason it carries, it is `unconfirmed`, never
    `turn_survived`, which would hide it (DEC-099)."""
    _record_, resumed, snapshot = _cut_off()
    unconfirmed = PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.BUSY_ON_SCREEN)
    resume_pass, sends, _sleeps = _nudging_pass(_Outcomes(), resumed, [unconfirmed])

    (report,) = await resume_pass.run(snapshot)

    assert report.outcome == f"resumed:{resumed.session_id}; not nudged:unconfirmed"
    assert len(sends) == 1


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        (PromptReason.DIALOG, "dialog"),
        (PromptReason.COMPOSING, "composing"),
        (PromptReason.MENU, "menu"),
    ],
)
async def test_a_refusal_other_than_busy_is_unchanged(reason: PromptReason, said: str) -> None:
    _record_, resumed, snapshot = _cut_off()
    resume_pass, sends, _sleeps = _nudging_pass(_Outcomes(), resumed, [_refused(reason)])

    (report,) = await resume_pass.run(snapshot)

    assert report.outcome == f"resumed:{resumed.session_id}; not nudged:{said}"
    assert len(sends) == 1


# --- Task 4.2: a provider may confirm it still holds the conversation for that folder ------


def _confirming_pass(
    outcomes: _Outcomes,
    confirm: object,
    *,
    folder: Path | None = None,
) -> tuple[InterruptedResumePass, list[object]]:
    commands: list[object] = []

    async def resume(command: object) -> ResumeOutcome:
        commands.append(command)
        raise AssertionError("stop after the command was built")

    async def no_worktree(_session: SessionId) -> None:
        return None

    async def bound(_session: SessionId) -> Path | None:
        return folder

    async def unclaimed(_key: str) -> bool:
        return False

    async def send(_session: SessionId, _text: str) -> object:
        raise AssertionError("nothing is typed")

    return (
        InterruptedResumePass(
            outcomes,  # type: ignore[arg-type]
            resume=resume,
            folder_of=no_worktree,
            bound_folder_of=bound,
            key_claimed=unclaimed,
            send=send,  # type: ignore[arg-type]
            confirm=confirm,  # type: ignore[arg-type]
            now=lambda: REBOOTED,
        ),
        commands,
    )


async def test_a_conversation_its_provider_no_longer_holds_is_skipped_and_never_launched(
    tmp_path: Path,
) -> None:
    record = _record(profile=CURSOR, resume_source_id="conv-a")
    asked: list[tuple[object, ...]] = []

    async def confirm(rec: SessionRecord, conversation: object, folder: Path | None) -> bool:
        asked.append((rec.session_id, conversation, folder))
        return False

    outcomes = _Outcomes()
    resume_pass, commands = _confirming_pass(outcomes, confirm, folder=tmp_path)

    (report,) = await resume_pass.run(_snapshot(_lost(record), resumable=frozenset({CURSOR})))

    assert report.outcome == "skipped:not-held"
    assert commands == []
    assert asked == [(record.session_id, ProviderConversationId("conv-a"), tmp_path)]


async def test_a_confirmed_conversation_goes_on_to_its_resume(tmp_path: Path) -> None:
    record = _record(profile=CURSOR, resume_source_id="conv-a")

    async def confirm(_rec: SessionRecord, _conversation: object, _folder: Path | None) -> bool:
        return True

    resume_pass, commands = _confirming_pass(_Outcomes(), confirm, folder=tmp_path)

    await resume_pass.run(_snapshot(_lost(record), resumable=frozenset({CURSOR})))

    assert len(commands) == 1


async def test_a_confirmation_that_fails_is_deferred_not_decided(tmp_path: Path) -> None:
    record = _record(profile=CURSOR, resume_source_id="conv-a")

    async def confirm(_rec: SessionRecord, _conversation: object, _folder: Path | None) -> bool:
        raise OSError("the provider's records could not be read")

    outcomes = _Outcomes()
    resume_pass, commands = _confirming_pass(outcomes, confirm, folder=tmp_path)

    (report,) = await resume_pass.run(_snapshot(_lost(record), resumable=frozenset({CURSOR})))

    assert report.outcome == DEFERRED
    assert commands == []


async def test_a_session_with_no_folder_to_confirm_is_skipped_once_not_deferred(
    tmp_path: Path,
) -> None:
    """`SessionFolders.folder_for` raises `KeyError` for an unavailable outside folder. Before
    the confirm, the resume refused that as `folder_unavailable`, once; it must not now defer
    it to every start (Stage 4 review, 2026-12-08)."""
    record = _record(profile=CURSOR, resume_source_id="conv-a")

    async def confirm(_rec: SessionRecord, _conversation: object, _folder: Path | None) -> bool:
        raise KeyError("saved folder unavailable")

    resume_pass, commands = _confirming_pass(_Outcomes(), confirm, folder=tmp_path)

    (report,) = await resume_pass.run(_snapshot(_lost(record), resumable=frozenset({CURSOR})))

    assert report.outcome == "skipped:folder_unavailable"
    assert commands == []


async def test_resume_checks_ask_only_profiles_that_declare_one(tmp_path: Path) -> None:
    from remote_agents.application.interrupted_resume import resume_checks

    root = tmp_path / "root"
    asked: list[tuple[str, Path]] = []

    def grok_check(conversation: str, folder: Path) -> bool:
        asked.append((conversation, folder))
        return conversation == "conv-a"

    async def folder_of(_session: SessionId, project: ProjectId) -> Path | None:
        return {PROJECT: root}.get(project)

    async def nowhere(_session: SessionId, _project: ProjectId) -> Path | None:
        return None

    confirm = resume_checks({str(CURSOR): grok_check}, folder_of)
    cursor_record = _record(profile=CURSOR)
    claude_record = _record(profile=CLAUDE)

    assert await confirm(claude_record, ProviderConversationId("anything"), None) is True
    assert await confirm(cursor_record, ProviderConversationId("conv-a"), tmp_path) is True
    assert await confirm(cursor_record, ProviderConversationId("conv-b"), tmp_path) is False
    assert await confirm(cursor_record, ProviderConversationId("conv-a"), None) is True
    assert asked[-1] == ("conv-a", root), "no recorded folder: the session-folder lookup's"

    no_root = resume_checks({str(CURSOR): grok_check}, nowhere)
    with pytest.raises(KeyError):
        await no_root(cursor_record, ProviderConversationId("conv-a"), None)


def test_a_restart_resume_needs_reopening_and_not_a_catalogue() -> None:
    """The pass reopens the session's own marked conversation; listing is for pickers."""
    from remote_agents.application.resume_flow import restart_resumable
    from remote_agents.domain.conversations import ProfileResumeCapability

    grok = ProfileResumeCapability(CURSOR, False, True, "structured_catalogue_unavailable")
    legacy = ProfileResumeCapability(CURSOR, False, False, "structured_catalogue_unavailable")
    claude = ProfileResumeCapability(CLAUDE, True, True)

    assert restart_resumable(grok)
    assert not restart_resumable(legacy)
    assert restart_resumable(claude)


async def test_a_turn_that_survived_in_the_agents_server_is_not_nudged() -> None:
    """The measured defect: the pane was gone, the turn was not, and the nudge started a second."""
    record, resumed, snapshot = _cut_off()

    async def still_working(_session):  # noqa: ANN001 - test double
        return True

    outcomes = _Outcomes()
    resume_pass, sends, _sleeps = _nudging_pass(outcomes, resumed, [], working=still_working)

    (report,) = await resume_pass.run(snapshot)

    expected = f"resumed:{resumed.session_id}; not nudged:work survived"
    assert report.outcome == expected
    assert sends == [], "nothing is typed into a turn that never stopped"


async def test_an_unknown_work_answer_holds_instead_of_nudging() -> None:
    """A timeout or a malformed map is not "idle": the safe reading types nothing."""
    _record_, resumed, snapshot = _cut_off()

    async def unknown(_session):  # noqa: ANN001 - test double
        return None

    resume_pass, sends, _sleeps = _nudging_pass(_Outcomes(), resumed, [], working=unknown)

    (report,) = await resume_pass.run(snapshot)

    assert report.outcome.endswith("not nudged:work survived")
    assert sends == []


async def test_a_provably_idle_session_is_still_nudged_once() -> None:
    _record_, resumed, snapshot = _cut_off()

    async def idle(_session):  # noqa: ANN001 - test double
        return False

    resume_pass, sends, _sleeps = _nudging_pass(_Outcomes(), resumed, [], working=idle)

    (report,) = await resume_pass.run(snapshot)

    assert report.outcome == f"resumed:{resumed.session_id}"
    assert len(sends) == 1


@pytest.mark.parametrize("owned", [True, False])
@pytest.mark.parametrize("running", [True, False, None])
async def test_restart_asks_the_session_that_still_controls_the_work(owned, running):
    profile = ProfileId("opencode") if owned else CODEX
    original = _record(profile=profile)
    successor = _record(profile=profile, created=REBOOTED, resume_source_id="conv-a")
    snapshot = _snapshot(
        _lost(original),
        markers=(original,),
        marks={original: "conv-a"},
        resumable=frozenset({profile}),
    )
    asked = []

    async def probe(sid):
        asked.append(sid)
        return running

    recovery, sends, _ = _nudging_pass(
        _Outcomes(), successor, [], working=probe, owned_profiles=frozenset({"opencode"})
    )
    await recovery.run(snapshot)
    assert asked == [successor.session_id if owned else original.session_id]
    assert [session for session, _ in sends] == ([successor.session_id] if running is False else [])
