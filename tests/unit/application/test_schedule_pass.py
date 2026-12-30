"""The fire pass: rules 4, 5, 6 and 8, then the first prompt's delivery (rules 2 and 7)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from schedule_fakes import MemoryScheduleStore

from remote_agents.application.commands import LaunchCommand
from remote_agents.application.errors import DuplicateCommandError, MutationsDraining
from remote_agents.application.permission_apply import PERMISSIONS_HELD, READY, Readiness
from remote_agents.application.schedules import (
    MISSED_GRACE,
    STARTUP_PATIENCE,
    FireOutcome,
    FireReport,
    SchedulePass,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.agent_control import guarded_send
from remote_agents.ports.agent_server import ServerHold
from remote_agents.ports.schedules import Once, Repeat, Schedule
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

from .routed_sessions import RoutedSessions

BERLIN = ZoneInfo("Europe/Berlin")
FIRE = datetime(2026, 10, 2, 7, 0, tzinfo=UTC)  # 09:00 Berlin, a Friday
SENT = PromptDelivery(PromptOutcome.SENT)


def _schedule(schedule_id: str = "s1", *, when=None, fire: datetime = FIRE, last=None) -> Schedule:
    return Schedule(
        id=schedule_id,
        project_id=ProjectId("remote-agents"),
        profile_id=ProfileId("claude"),
        prompt="reply with OK",
        when=when if when is not None else Repeat.daily(time(9, 0)),
        paused=False,
        next_fire_at=fire,
        created_at=FIRE - timedelta(days=3),
        last_session_id=last,
    )


@dataclass
class Rig:
    """Fakes for everything the pass is handed, recording what it asked of each."""

    launches: list[LaunchCommand] = field(default_factory=list)
    sends: list[tuple[SessionId, str]] = field(default_factory=list)
    reports: list[FireReport] = field(default_factory=list)
    deliveries: list[PromptDelivery] = field(default_factory=list)
    stopped: set[str] = field(default_factory=set)
    working: set[str] = field(default_factory=set)
    launch_error: Exception | None = None
    launched_state: SessionState = SessionState.RUNNING
    refused: dict[str, object] = field(default_factory=dict)
    """What the launch outcome says about why it started no pane."""
    clock: list[datetime] = field(default_factory=list)
    ready: object | None = None
    """What the pass waits on before it types, when a test hands one in."""
    server: object = False
    """What the new session's provider control answers to "is a turn running" (BL-166)."""

    async def turn_running(self, session_id: SessionId) -> bool | None:
        if isinstance(self.server, Exception):
            raise self.server
        return self.server  # type: ignore[return-value]

    async def launch(self, command: LaunchCommand):
        self.launches.append(command)
        if self.launch_error is not None:
            raise self.launch_error
        record = SessionRecord(
            SessionId.new(),
            command.project_id,
            command.profile_id,
            SessionDisplayIdentity("remote-agents", "claude", "regular", 1, command.label),
            self.launched_state,
            FIRE,
        )
        return _Launched(record, **self.refused)

    async def send(self, session_id: SessionId, text: str) -> PromptDelivery:
        self.sends.append((session_id, text))
        return self.deliveries.pop(0) if self.deliveries else SENT

    async def limit_stopped(self, profile_id: ProfileId) -> bool:
        return str(profile_id) in self.stopped

    async def is_working(self, session_id: str) -> bool:
        return session_id in self.working

    async def notify(self, report: FireReport) -> None:
        self.reports.append(report)

    async def sleep(self, seconds: float) -> None:
        self.clock[0] += timedelta(seconds=seconds)
        # Yield, as a real sleep does, so deliveries running side by side can interleave.
        await asyncio.sleep(0)

    def pass_for(self, store: MemoryScheduleStore, now: datetime) -> SchedulePass:
        self.clock[:] = [now]
        return SchedulePass(
            store,
            launch=self.launch,
            # As the composition wires it (BL-166): the provider's word on a running turn.
            send=guarded_send(self.send, self.turn_running),
            ready=self.ready,
            limit_stopped=self.limit_stopped,
            working=self.is_working,
            notify=self.notify,
            zone=lambda: BERLIN,
            now=lambda: self.clock[0],
            sleep=self.sleep,
        )


@dataclass(frozen=True)
class _Launched:
    record: SessionRecord
    folder_unavailable: bool = False
    server_hold: ServerHold | None = None
    remote_control: bool = False


async def _run(store: MemoryScheduleStore, rig: Rig, now: datetime) -> tuple[FireReport, ...]:
    return await rig.pass_for(store, now).run()


async def test_a_due_schedule_launches_once_with_its_fire_key() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig()

    reports = await _run(store, rig, FIRE + timedelta(seconds=20))

    assert [report.outcome for report in reports] == [FireOutcome.STARTED]
    (command,) = rig.launches
    assert command.idempotency_key == f"sched:s1:{FIRE.isoformat()}"
    assert command.project_id == ProjectId("remote-agents")
    assert command.profile_id == ProfileId("claude")
    assert rig.reports == list(reports)


async def test_a_schedule_not_yet_due_is_left_alone() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig()

    assert await _run(store, rig, FIRE - timedelta(seconds=1)) == ()
    assert rig.launches == [] and rig.reports == []


async def test_fourteen_minutes_late_still_fires() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig()

    (report,) = await _run(store, rig, FIRE + timedelta(minutes=14))

    assert report.outcome is FireOutcome.STARTED
    assert len(rig.launches) == 1


async def test_sixteen_minutes_late_is_missed_and_says_how_late() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig()

    (report,) = await _run(store, rig, FIRE + timedelta(minutes=16))

    assert report.outcome is FireOutcome.MISSED
    assert report.late_by == timedelta(minutes=16)
    assert rig.launches == []
    assert MISSED_GRACE == timedelta(minutes=15)


async def test_an_agent_with_an_active_limit_stop_is_skipped() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig(stopped={"claude"})

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.SKIPPED_LIMIT
    assert rig.launches == []


async def test_a_previous_run_still_working_is_skipped() -> None:
    store, rig = MemoryScheduleStore(_schedule(last="prev")), Rig(working={"prev"})

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.SKIPPED_PREVIOUS
    assert rig.launches == []


async def test_a_previous_run_that_is_idle_does_not_block_the_next() -> None:
    store, rig = MemoryScheduleStore(_schedule(last="prev")), Rig()

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.STARTED


async def test_a_duplicate_key_launches_nothing_and_is_recorded() -> None:
    store = MemoryScheduleStore(_schedule())
    rig = Rig(launch_error=DuplicateCommandError("launch callback was already handled"))

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.DUPLICATE
    assert rig.sends == []
    advanced = await store.get("s1")
    assert advanced is not None and advanced.next_fire_at > FIRE


async def test_a_launch_that_raises_is_reported_with_its_error() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig(launch_error=RuntimeError("tmux gone"))

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.LAUNCH_FAILED
    assert rig.sends == []


async def test_a_fire_refused_by_the_shutdown_drain_stays_due() -> None:
    """BL-130: a launch refused at the shut gate never started, so it is not a failed fire.

    Recorded as LAUNCH_FAILED it would be told to the owner and never retried, spending a fire
    on a shutdown. The pass stops at the gate instead: the refused schedule stays due, and one
    it fired before meeting the gate is still typed and told rather than dropped.
    """
    store = MemoryScheduleStore(_schedule("s1"), _schedule("s2"))
    rig = Rig()
    plain = rig.launch

    async def gate_shuts_after_the_first(command):
        if rig.launches:
            rig.launches.append(command)
            raise MutationsDraining("mutations are draining")
        return await plain(command)

    rig.launch = gate_shuts_after_the_first  # type: ignore[method-assign]

    reports = await _run(store, rig, FIRE)

    assert [report.outcome for report in reports] == [FireOutcome.STARTED]
    (fired,) = reports
    assert rig.reports == [fired], "the fire before the gate was dropped untold"
    refused = "s2" if fired.schedule.id == "s1" else "s1"
    still = await store.get(refused)
    assert still is not None and still.next_fire_at == FIRE


async def test_a_fire_refused_by_a_codex_remote_control_change_stays_due() -> None:
    """BL-037: a launch that waited out its whole unattended bound for a Remote Control change
    was refused before its key was claimed, so the fire is not spent. The other schedules in
    the pass still fire; this one is tried again on the next pass."""
    from remote_agents.application.commands import UNATTENDED_LAUNCH_WAIT_SECONDS
    from remote_agents.ports.host_remote_control import CodexRemoteControlBusy

    store = MemoryScheduleStore(_schedule("s1"), _schedule("s2"))
    rig = Rig()
    plain = rig.launch

    async def busy_for_the_first(command):
        if not rig.launches:
            rig.launches.append(command)
            raise CodexRemoteControlBusy("held")
        return await plain(command)

    rig.launch = busy_for_the_first  # type: ignore[method-assign]

    reports = await _run(store, rig, FIRE)

    assert [report.outcome for report in reports] == [FireOutcome.STARTED]
    refused = rig.launches[0]
    assert refused.guard_wait == UNATTENDED_LAUNCH_WAIT_SECONDS
    still = await store.get("s1" if reports[0].schedule.id == "s2" else "s2")
    assert still is not None and still.next_fire_at == FIRE


async def test_a_launch_error_is_carried_to_the_report() -> None:
    store = MemoryScheduleStore(_schedule())
    rig = Rig(launch_error=RuntimeError("tmux:\n  server   gone"))

    (report,) = await _run(store, rig, FIRE)

    assert report.detail == "RuntimeError: tmux: server gone"


async def test_a_launch_that_answers_no_record_is_a_failed_launch() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig()

    async def nothing(command):
        rig.launches.append(command)
        return None

    rig.launch = nothing  # type: ignore[method-assign]
    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.LAUNCH_FAILED
    assert rig.sends == []


async def test_a_schedule_paused_or_deleted_during_the_pass_is_not_fired() -> None:
    """The other process may pause or delete one while an earlier one is launching."""
    store = MemoryScheduleStore(_schedule("a"), _schedule("b"), _schedule("c"))
    rig = Rig()
    asked: list[str] = []

    async def stopped(profile_id):
        asked.append(str(profile_id))
        if len(asked) == 1:
            await store.set_paused("b", True, next_fire_at=None)
            await store.delete("c")
        return False

    rig.limit_stopped = stopped  # type: ignore[method-assign]
    reports = await _run(store, rig, FIRE)

    assert [report.schedule.id for report in reports] == ["a"]
    assert len(rig.launches) == 1
    paused = await store.get("b")
    assert paused is not None and paused.paused and paused.next_fire_at is None


async def test_a_one_shot_is_done_after_its_fire_whatever_the_zone_says_now() -> None:
    """A host zone moved west would put the one-shot's instant ahead again."""
    from zoneinfo import ZoneInfo

    store = MemoryScheduleStore(_schedule(when=Once(datetime(2026, 10, 2, 9, 0))))
    rig = Rig()
    schedule_pass = rig.pass_for(store, FIRE + timedelta(seconds=20))
    schedule_pass._zone = lambda: ZoneInfo("America/Los_Angeles")  # noqa: SLF001

    await schedule_pass.run()

    assert await store.get("s1") is None


async def test_a_launch_recorded_failed_is_reported_and_types_nothing() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig(launched_state=SessionState.FAILED)

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.LAUNCH_FAILED
    assert rig.sends == []


@pytest.mark.parametrize(
    ("refused", "reason"),
    [
        ({}, "not_ready"),
        ({"folder_unavailable": True}, "folder_unavailable"),
        *(({"server_hold": hold}, f"server_{hold.name.lower()}") for hold in ServerHold),
    ],
)
async def test_a_launch_that_started_no_pane_is_reported_with_why(
    refused: dict[str, object], reason: str
) -> None:
    store = MemoryScheduleStore(_schedule())
    rig = Rig(launched_state=SessionState.FAILED, refused=refused)

    (report,) = await _run(store, rig, FIRE)

    assert (report.outcome, report.reason) == (FireOutcome.LAUNCH_FAILED, reason)


def _branches() -> dict[str, tuple[Rig, timedelta, str | None]]:
    return {
        "started": (Rig(), timedelta(0), None),
        "missed": (Rig(), timedelta(minutes=16), None),
        "limit": (Rig(stopped={"claude"}), timedelta(0), None),
        "previous": (Rig(working={"prev"}), timedelta(0), "prev"),
        "duplicate": (Rig(launch_error=DuplicateCommandError("x")), timedelta(0), None),
        "failed": (Rig(launch_error=RuntimeError("x")), timedelta(0), None),
    }


@pytest.mark.parametrize("branch", list(_branches()))
async def test_a_recurring_schedule_advances_to_its_next_time_on_every_branch(
    branch: str,
) -> None:
    rig, late, last = _branches()[branch]
    store = MemoryScheduleStore(_schedule(last=last))

    await _run(store, rig, FIRE + late)

    advanced = await store.get("s1")
    assert advanced is not None
    # Tomorrow 09:00 Berlin, never a backlog of the run that was missed or skipped.
    assert advanced.next_fire_at == FIRE + timedelta(days=1)
    assert len(rig.reports) == 1


@pytest.mark.parametrize("branch", list(_branches()))
async def test_a_one_shot_is_gone_after_any_branch(branch: str) -> None:
    rig, late, last = _branches()[branch]
    store = MemoryScheduleStore(_schedule(when=Once(datetime(2026, 10, 2, 9, 0)), last=last))

    await _run(store, rig, FIRE + late)

    assert await store.get("s1") is None
    assert len(rig.reports) == 1


async def test_a_started_fire_records_its_session() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig()

    (report,) = await _run(store, rig, FIRE)

    advanced = await store.get("s1")
    assert advanced is not None
    assert report.session_id is not None
    assert advanced.last_session_id == report.session_id
    assert advanced.last_fire_at == FIRE


async def test_a_second_pass_over_the_same_tick_fires_nothing_more() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig()

    await _run(store, rig, FIRE)
    await _run(store, rig, FIRE + timedelta(seconds=30))

    assert len(rig.launches) == 1
    assert len(rig.reports) == 1


async def test_a_report_names_the_schedule_it_is_about() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig()

    (report,) = await _run(store, rig, FIRE)

    assert report.schedule.id == "s1"
    assert report.schedule.profile_id == ProfileId("claude")


# --- first-prompt delivery (Task 2.2) ----------------------------------------------------------


def _refused(reason: PromptReason) -> PromptDelivery:
    return PromptDelivery(PromptOutcome.REFUSED, reason)


async def test_deliver_types_the_prompt_into_the_new_session() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig()

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.STARTED
    ((session_id, text),) = rig.sends
    assert str(session_id) == report.session_id
    assert text == "reply with OK"


async def test_deliver_busy_twice_then_sent_is_started() -> None:
    busy = _refused(PromptReason.BUSY)
    store, rig = MemoryScheduleStore(_schedule()), Rig(deliveries=[busy, busy, SENT])

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.STARTED
    assert len(rig.sends) == 3


@pytest.mark.parametrize(
    "reason", [PromptReason.NOT_RUNNING, PromptReason.UNRECOGNISED, PromptReason.KEYS_BUSY]
)
async def test_deliver_retries_what_a_booting_agent_shows(reason: PromptReason) -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig(deliveries=[_refused(reason), SENT])

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.STARTED
    assert len(rig.sends) == 2


@pytest.mark.parametrize(
    ("delivery", "reason"),
    [
        (_refused(PromptReason.DIALOG), "dialog"),
        (_refused(PromptReason.COMPOSING), "composing"),
        (_refused(PromptReason.SHELL), "shell"),
        (_refused(PromptReason.MENU), "menu"),
        (_refused(PromptReason.NO_COMPOSER), "no_composer"),
    ],
    ids=["dialog", "composing", "shell", "menu", "no-composer"],
)
async def test_deliver_gives_up_at_once_where_waiting_cannot_help(
    delivery: PromptDelivery, reason: str
) -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig(deliveries=[delivery, SENT])

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.NOT_TYPED
    assert report.reason == reason
    assert report.session_id is not None
    assert len(rig.sends) == 1


async def test_deliver_unconfirmed_is_attempted_once_only() -> None:
    unconfirmed = PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.SUBMIT_NOT_SEEN)
    store, rig = MemoryScheduleStore(_schedule()), Rig(deliveries=[unconfirmed, SENT])

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.NOT_TYPED
    assert report.reason == "unconfirmed"
    assert len(rig.sends) == 1


async def test_deliver_a_send_that_raises_is_not_retried() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig()

    async def raising(session_id, text):
        rig.sends.append((session_id, text))
        raise RuntimeError("tmux went away")

    rig.send = raising  # type: ignore[method-assign]
    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.NOT_TYPED
    assert report.reason == "unconfirmed"
    assert len(rig.sends) == 1


async def test_deliver_patience_exhausted_is_not_typed() -> None:
    busy = _refused(PromptReason.BUSY)
    store, rig = MemoryScheduleStore(_schedule()), Rig(deliveries=[busy] * 1000)

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.NOT_TYPED
    assert report.reason == "not_ready"
    assert rig.clock[0] - FIRE >= STARTUP_PATIENCE
    assert rig.clock[0] - FIRE < STARTUP_PATIENCE + timedelta(seconds=10)
    assert STARTUP_PATIENCE == timedelta(seconds=90)


async def test_deliver_an_untrusted_launch_types_nothing() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig(launched_state=SessionState.UNTRUSTED)

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.NOT_TYPED
    assert report.reason == "dialog"
    assert rig.sends == []


async def test_deliver_happens_after_the_fire_is_recorded() -> None:
    """A crash while typing must find the fire already recorded, never launch it again."""
    store, rig = MemoryScheduleStore(_schedule()), Rig()
    seen: list[datetime | None] = []

    async def watching(session_id, text):
        advanced = await store.get("s1")
        seen.append(advanced.next_fire_at if advanced else None)
        return SENT

    rig.send = watching  # type: ignore[method-assign]
    await _run(store, rig, FIRE)

    assert seen == [FIRE + timedelta(days=1)]


async def test_deliver_two_due_schedules_are_typed_side_by_side() -> None:
    """Each busy reply sends its schedule to sleep, and the other is tried meanwhile."""
    busy = _refused(PromptReason.BUSY)
    store = MemoryScheduleStore(_schedule("a"), _schedule("b"))
    rig = Rig(deliveries=[busy, busy, SENT, SENT])
    sessions: dict[str, str] = {}

    reports = await _run(store, rig, FIRE)

    for report in reports:
        sessions[str(report.session_id)] = report.schedule.id
    assert [report.outcome for report in reports] == [FireOutcome.STARTED] * 2
    assert [sessions[str(session_id)] for session_id, _ in rig.sends] == ["a", "b", "a", "b"]


async def test_deliver_a_fire_that_typed_nothing_is_told_before_any_typing_ends() -> None:
    """A missed or skipped fire is not held behind another schedule's slow first prompt."""
    busy = _refused(PromptReason.BUSY)
    store = MemoryScheduleStore(_schedule("slow"), _schedule("held", last="prev"))
    rig = Rig(deliveries=[busy, busy, SENT], working={"prev"})
    told_before_typed: list[tuple[str, int]] = []
    notify = rig.notify

    async def recording(report):
        told_before_typed.append((report.schedule.id, len(rig.sends)))
        await notify(report)

    rig.notify = recording  # type: ignore[method-assign]
    await _run(store, rig, FIRE)

    # Told while the slow one is still trying (it lands on its third send).
    assert told_before_typed[0][0] == "held" and told_before_typed[0][1] < 3
    assert [schedule_id for schedule_id, _ in told_before_typed] == ["held", "slow"]


async def test_deliver_a_fault_while_typing_is_reported_not_raised() -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig()

    async def faulty(session_id, text):
        rig.sends.append((session_id, text))
        raise SystemError("unexpected")

    rig.send = faulty  # type: ignore[method-assign]
    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.NOT_TYPED
    assert report.reason == "unconfirmed"
    assert rig.reports == [report]


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        (PromptReason.BUSY, "not_ready"),
        (PromptReason.NOT_RUNNING, "not_running"),
        (PromptReason.UNRECOGNISED, "unrecognised"),
    ],
)
async def test_deliver_patience_exhausted_says_what_the_last_look_found(
    reason: PromptReason, said: str
) -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig(deliveries=[_refused(reason)] * 1000)

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.NOT_TYPED
    assert report.reason == said


async def test_deliver_typing_goes_on_while_another_fires_notice_is_held() -> None:
    """A notice stuck on Telegram must not hold back a booting agent's first message."""
    store = MemoryScheduleStore(_schedule("slow"), _schedule("held", last="prev"))
    rig = Rig(working={"prev"})
    typed = asyncio.Event()
    send = rig.send
    notify = rig.notify

    async def sending(session_id, text):
        typed.set()
        return await send(session_id, text)

    async def blocking(report):
        if report.schedule.id == "held":
            await typed.wait()  # released only by the other schedule's typing
        await notify(report)

    rig.send = sending  # type: ignore[method-assign]
    rig.notify = blocking  # type: ignore[method-assign]

    reports = await asyncio.wait_for(_run(store, rig, FIRE), timeout=2)

    assert {report.schedule.id: report.outcome for report in reports} == {
        "slow": FireOutcome.STARTED,
        "held": FireOutcome.SKIPPED_PREVIOUS,
    }


@pytest.mark.parametrize("answer", [True, False])
async def test_the_first_prompt_waits_for_the_binding_and_is_typed_whatever_it_answers(
    answer,
) -> None:
    """A wait that raises is no longer typed through: it cannot say whether the session's
    permissions are applied (the tests below). A binder that fails is read as unbound before
    it gets here (`PermissionApplyPass.wait_ready`)."""
    store, rig = MemoryScheduleStore(_schedule()), Rig()
    fire_pass = rig.pass_for(store, FIRE + timedelta(seconds=20))
    asked = []

    async def ready(session_id, profile_id):
        asked.append(list(rig.sends))
        return Readiness(bound=answer)

    fire_pass._ready = ready
    await fire_pass.run()
    assert asked == [[]], "asked once, before anything was typed"
    assert len(rig.sends) == 1


# --- The first prompt waits for the session's permissions (OD-2). ---


def _readiness(answer, asked: list | None = None):
    async def ready(session_id, profile_id):
        if asked is not None:
            asked.append((session_id, profile_id))
        if isinstance(answer, Exception):
            raise answer
        return answer

    return ready


@pytest.mark.parametrize(
    "answer",
    [
        Readiness(unapplied="timed out"),
        Readiness(bound=False, unapplied="its thread could not be bound"),
        RuntimeError("the store went away"),
    ],
)
async def test_a_prompt_is_not_typed_while_permissions_are_not_applied_and_is_reported(
    answer,
) -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig(ready=_readiness(answer))

    (report,) = await _run(store, rig, FIRE)

    assert rig.sends == []
    assert report.outcome is FireOutcome.NOT_TYPED
    assert report.reason == PERMISSIONS_HELD
    assert rig.reports == [report], "the owner is told, once"
    assert len(rig.launches) == 1


async def test_applied_permissions_let_the_prompt_be_typed_after_the_wait() -> None:
    asked: list = []
    store, rig = MemoryScheduleStore(_schedule()), Rig(ready=_readiness(READY, asked))

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.STARTED
    assert [text for _, text in rig.sends] == ["reply with OK"]
    assert [profile for _, profile in asked] == [ProfileId("claude")]


@pytest.mark.parametrize("refused", [False, True])
async def test_a_routed_first_prompt_waits_for_the_binding_and_the_preset(refused: bool) -> None:
    """DEC-139: a route needs no idle screen, so nothing but this wait keeps the prompt from
    running under the agent's own default."""
    store, rig, launched = MemoryScheduleStore(_schedule()), Rig(), []
    launch = rig.launch

    async def kept(command: LaunchCommand):
        answer = await launch(command)
        launched.append(answer.record)
        return answer

    rig.launch = kept
    routed = RoutedSessions(ProfileId("claude"), lambda: tuple(launched), rig.sleep)
    routed.server.failures = ["timed out"] * 2 if refused else []
    rig.ready, rig.send = routed.ready, routed.delivery.send

    (report,) = await _run(store, rig, FIRE)

    assert routed.pasted == []
    if refused:
        assert routed.received == [] and report.reason == PERMISSIONS_HELD
    else:
        assert routed.received == [("reply with OK", True, PermissionPreset.ASK)]
        assert report.outcome is FireOutcome.STARTED


async def test_an_unbound_session_owed_no_permissions_is_still_typed_its_prompt() -> None:
    """As before: it can do the owner's work, and the owner was told its handoffs will refuse."""
    store, rig = MemoryScheduleStore(_schedule()), Rig(ready=_readiness(Readiness(bound=False)))

    (report,) = await _run(store, rig, FIRE)

    assert report.outcome is FireOutcome.STARTED
    assert len(rig.sends) == 1


async def test_a_first_prompt_is_not_typed_while_the_server_says_a_turn_runs() -> None:
    """BL-166 (1): the screen would take the prompt, the provider's control says a turn runs.
    Nothing is typed; the prompt waits like a booting agent's and is then given up."""
    store, rig = MemoryScheduleStore(_schedule()), Rig(server=True)

    (report,) = await _run(store, rig, FIRE + timedelta(seconds=20))

    assert rig.sends == []
    assert report.reason == "not_ready"


@pytest.mark.parametrize("answer", [None, OSError("the server went away")])
async def test_a_first_prompt_is_typed_when_the_server_cannot_say(answer) -> None:
    store, rig = MemoryScheduleStore(_schedule()), Rig(server=answer)

    await _run(store, rig, FIRE + timedelta(seconds=20))

    assert len(rig.sends) == 1
