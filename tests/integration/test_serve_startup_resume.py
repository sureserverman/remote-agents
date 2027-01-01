"""`serve` resumes the sessions a lost tmux server interrupted, once, beside polling.

Task 2.5 of the restart-resume plan, as amended at its gate. The snapshot is taken before the
first reconcile ends the lost records; the switch is read after it, toward off; the pass runs as
a task beside polling, and only the worktree cleanup's first pass waits for it (DEC-124); and the
owner is told once.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fake_tmux import FakeTerminal
from owner_channels import bot_boundary, channels_over, served

from remote_agents.adapters.agents.thread_binding import (
    FileThreadBindings,
    consume_nonce,
    mint_nonce,
)
from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileStartedMarks,
    FileTurnMarkers,
)
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.interrupted_resumes import SQLiteInterruptedResumes
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
from remote_agents.adapters.telegram.restart_notifications import restart_message
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.application.interrupted_resume import ResumeReport
from remote_agents.application.reconcile import ReconciliationService, SessionLocks
from remote_agents.application.services import SessionService
from remote_agents.composition.service import (
    ServiceComposition,
    _serve_with_reconciliation,
    build_restart_resume,
)
from remote_agents.config import TelegramSecrets
from remote_agents.domain.conversations import ProfileResumeCapability
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.rollover import RolloverState
from remote_agents.ports.terminal import TerminalObservation

_SECRETS = TelegramSecrets("token", 7, 11)
PROJECT = ProjectId("remote-agents")
CLAUDE = ProfileId("claude")
CODEX = ProfileId("codex")
CREATED = datetime(2026, 10, 16, 9, 0, tzinfo=UTC)


class ListingTerminal(FakeTerminal):
    """The fake terminal, also listing the panes it holds, as `managed_observations` does."""

    def __init__(self) -> None:
        super().__init__()
        self.server_started = None
        self.server_unreadable = False

    async def managed_observations(self) -> tuple[TerminalObservation, ...]:
        return tuple(self._observations.values())

    async def server_started_at(self) -> datetime | None:
        if self.server_unreadable:
            raise RuntimeError("tmux said something unexpected")
        return self.server_started


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.connection = open_database(tmp_path / "sessions.sqlite3")
        self.store = SQLiteSessionStore(self.connection)
        self.worktrees = SQLiteWorktreeStore(self.connection)
        self.outcomes = SQLiteInterruptedResumes(self.connection)
        self.terminal = ListingTerminal()
        self.locks = SessionLocks()
        self.sessions = SessionService(
            self.store, self.terminal, locks=self.locks, worktrees=self.worktrees
        )
        self.activity = tmp_path / "activity"
        self.activity.mkdir()
        self.markers = FileTurnMarkers(self.activity)
        self.marks = FileConversationMarks(self.activity)
        self.started = FileStartedMarks(self.activity)
        self.switch = True
        self.notices: list[tuple[tuple[ResumeReport, ...], int]] = []
        self.events: list[str] = []
        self.snapshots: list[object] = []
        self.marks_during_pass: list[set[str]] = []

    async def running(
        self,
        *,
        mid_turn: bool = False,
        mark: bool = True,
        state: SessionState = SessionState.RUNNING,
        profile: ProfileId = CLAUDE,
        resumed: str | None = None,
    ) -> SessionRecord:
        record = SessionRecord(
            SessionId.new(),
            PROJECT,
            profile,
            SessionDisplayIdentity(str(PROJECT), str(profile), "regular", 1),
            state,
            CREATED,
            None if resumed is None else profile,
            resumed,
        )
        await self.store.save(record)
        if mark:
            self.marks.record(str(record.session_id), f"conv-{record.session_id}")
        if mid_turn:
            self.markers.start(str(record.session_id), owner="claude")
        return record

    def composition(self, *, cleanup: object | None = None) -> ServiceComposition:
        async def enabled() -> bool:
            return self.switch

        async def capabilities() -> tuple[ProfileResumeCapability, ...]:
            return tuple(ProfileResumeCapability(name, True, True) for name in (CLAUDE, CODEX))

        async def notify(reports: tuple[ResumeReport, ...], unchecked: int) -> None:
            self.notices.append((reports, unchecked))

        restart = build_restart_resume(
            store=self.store,
            terminal=self.terminal,
            turn_markers=self.markers,
            conversation_marks=self.marks,
            started_marks=self.started,
            bindings=FileThreadBindings(self.activity),
            bound_by_thread={"codex": "codex"},
            rollovers=SQLiteRolloverStore(self.connection),
            capabilities=capabilities,
            outcomes=self.outcomes,
            resume=self.sessions.resume,
            folder_of=self.worktrees.folder_for,
            enabled=enabled,
            notify=notify,
            stopping=lambda: self.locks.draining,
        )
        run = restart.resume.run

        async def spied(snapshot):
            self.snapshots.append(snapshot)
            self.marks_during_pass.append(set(self.marks.sessions()))
            reports = await run(snapshot)
            self.events.append("resume pass returned")
            return reports

        object.__setattr__(restart.resume, "run", spied)
        return ServiceComposition(
            channels_over(build_private_bot(7, 11)),
            self.terminal,
            ReconciliationService(self.store, locks=self.locks),
            restart_resume=restart,
            worktree_cleanup=cleanup,  # type: ignore[arg-type]
            drain=self.locks.drain,
        )

    async def serve(
        self,
        composition: ServiceComposition,
        *,
        until: asyncio.Event | None = None,
        **intervals: float,
    ) -> None:
        """Serve for 50 ms, or until `until` is set, at most five seconds: a fixed window lost
        the race on a slow CI runner, where the resume pass took most of it and the cleanup
        task never got its turn (2026-10-17)."""

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            if until is None:
                await asyncio.sleep(0.05)
            else:
                await asyncio.wait_for(until.wait(), timeout=5.0)

        await _serve_with_reconciliation(
            served(composition, poll, secrets=_SECRETS), 3600, **intervals
        )

    async def by_state(self, state: SessionState) -> list[SessionRecord]:
        return [record for record in await self.store.list() if record.state is state]


@pytest.fixture
def rig(tmp_path: Path):
    rig = Rig(tmp_path)
    yield rig
    rig.connection.close()


async def test_the_snapshot_is_taken_before_reconcile_ends_the_lost_records(rig: Rig) -> None:
    lost = await rig.running()

    await rig.serve(rig.composition())

    (snapshot,) = rig.snapshots
    (seen,) = snapshot.sessions  # type: ignore[attr-defined]
    assert seen.record.session_id == lost.session_id
    assert seen.record.state is SessionState.RUNNING and not seen.pane_listed
    # Reconcile then ended it, and the pass brought it back as a new session.
    assert (await rig.store.get(lost.session_id)).state is SessionState.ENDED
    (resumed,) = await rig.by_state(SessionState.RUNNING)
    assert resumed.resume_source_id == f"conv-{lost.session_id}"


async def test_each_codex_session_comes_back_on_the_conversation_its_pane_proved(rig: Rig) -> None:
    """BL-210, through the real store: one bound by its pane's line, one resumed by id and one
    that was never proven, all marked last by a `codex` started by hand in their folder."""
    bound = await rig.running(profile=CODEX)
    nonce = mint_nonce(rig.activity, str(bound.session_id))
    assert consume_nonce(rig.activity, str(bound.session_id), nonce, "bound-thread") is None
    resumed = await rig.running(profile=CODEX, resumed="resumed-thread")
    unproven = await rig.running(profile=CODEX)
    claude = await rig.running(resumed="before-clear")
    for record in (bound, resumed, unproven, claude):
        rig.marks.record(str(record.session_id), f"marked-{record.session_id}")

    await rig.serve(rig.composition())

    (snapshot,) = rig.snapshots
    assert dict(snapshot.proven_conversations) == {
        str(bound.session_id): "bound-thread",
        str(resumed.session_id): "resumed-thread",
    }
    back = {record.resume_source_id for record in await rig.by_state(SessionState.RUNNING)}
    assert back == {
        "bound-thread",
        "resumed-thread",
        f"marked-{unproven.session_id}",
        f"marked-{claude.session_id}",
    }


@pytest.mark.parametrize("sign", ["owed", "gave-up", "marked", None])
async def test_a_codex_pane_that_may_have_moved_on_is_not_told_to_carry_on(
    rig: Rig, sign: str | None
) -> None:
    record = await rig.running(profile=CODEX, mid_turn=True, mark=False)
    session = str(record.session_id)
    bindings = FileThreadBindings(rig.activity)
    nonce = mint_nonce(rig.activity, session)
    assert consume_nonce(rig.activity, session, nonce, "bound-thread") is None
    if sign == "owed":
        bindings.ask_again(session)
    elif sign == "gave-up":
        bindings.give_up(session)
    elif sign == "marked":
        rig.marks.record(session, "another-thread")

    await rig.serve(rig.composition())

    (((report,), _unchecked),) = rig.notices
    (back,) = await rig.by_state(SessionState.RUNNING)
    assert back.resume_source_id == "bound-thread"
    if sign is None:
        assert "conversation_in_doubt" not in report.outcome
    else:
        assert rig.terminal.prompts == []
        assert "may have moved to another conversation" in restart_message(
            (report,), unchecked=0, project_name=str
        )


async def test_the_worktree_cleanup_first_pass_starts_after_the_resume_pass_returns(
    rig: Rig,
) -> None:
    await rig.running()

    ran = asyncio.Event()

    class Cleanup:
        async def pass_once(self) -> None:
            rig.events.append("cleanup pass")
            ran.set()

    await rig.serve(rig.composition(cleanup=Cleanup()), until=ran, worktree_interval=0)

    assert rig.events[0] == "resume pass returned"
    assert "cleanup pass" in rig.events


async def test_switch_off_launches_nothing_tells_nothing_and_writes_nothing(rig: Rig) -> None:
    await rig.running(mid_turn=True)
    rig.switch = False

    await rig.serve(rig.composition())

    assert await rig.by_state(SessionState.RUNNING) == []
    assert rig.notices == [] and rig.snapshots == []
    assert await rig.outcomes.outcomes() == {}
    assert rig.terminal.prompts == []


async def test_one_notice_for_n_resumes(rig: Rig) -> None:
    first = await rig.running(mid_turn=True)
    second = await rig.running()
    skipped = await rig.running(mark=False)

    await rig.serve(rig.composition())

    ((reports, unchecked),) = rig.notices
    assert unchecked == 0
    assert {report.record.session_id for report in reports} == {
        first.session_id,
        second.session_id,
        skipped.session_id,
    }
    assert len(await rig.by_state(SessionState.RUNNING)) == 2
    assert len(rig.terminal.prompts) == 1


async def test_nothing_interrupted_sends_nothing(rig: Rig) -> None:
    rig.terminal.server_started = CREATED - timedelta(days=1)  # a service-only restart
    record = await rig.running()
    await rig.terminal.launch(record.session_id, PROJECT, CLAUDE)

    await rig.serve(rig.composition())

    assert rig.notices == []
    assert await rig.outcomes.outcomes() == {}


async def test_an_unreadable_server_resumes_nothing_and_says_so(rig: Rig) -> None:
    rig.terminal.server_unreadable = True
    await rig.running()
    await rig.running()

    await rig.serve(rig.composition())

    assert rig.notices == [((), 2)]
    assert await rig.by_state(SessionState.RUNNING) == []


@pytest.mark.parametrize("directory", ["conversations", "turns"])
async def test_a_marks_directory_that_cannot_be_listed_resumes_nothing_and_says_so(
    rig: Rig, directory: str
) -> None:
    """Unreadable is not empty: listed as empty, every session would be skipped for good as
    `no-conversation` (or resumed without its nudge), where an unknown start writes nothing."""
    await rig.running(mid_turn=True)
    await rig.running(mid_turn=True)
    locked = rig.activity / directory
    locked.chmod(0)
    try:
        await rig.serve(rig.composition())
    finally:
        locked.chmod(0o700)

    assert rig.notices == [((), 2)]
    assert await rig.outcomes.outcomes() == {}
    assert await rig.by_state(SessionState.RUNNING) == []


async def test_a_failed_session_that_took_a_turn_comes_back_and_is_named_in_the_notice(
    rig: Rig,
) -> None:
    """Through the real resume: the first reconcile has to end the failed row before the pass
    runs, or the conversation would still read as held by it."""
    failed = await rig.running(state=SessionState.FAILED)

    await rig.serve(rig.composition())

    assert (await rig.store.get(failed.session_id)).state is SessionState.ENDED
    (resumed,) = await rig.by_state(SessionState.RUNNING)
    assert resumed.resume_source_id == f"conv-{failed.session_id}"
    ((reports, unchecked),) = rig.notices
    assert [report.record.session_id for report in reports] == [failed.session_id]
    assert reports[0].outcome == f"resumed:{resumed.session_id}" and unchecked == 0
    assert rig.marks_during_pass == [{str(failed.session_id)}], "the sweep waits for the pass"
    assert rig.marks.latest(str(failed.session_id)) is None, "and then takes the ended row's mark"


async def test_a_failed_launch_that_never_took_a_turn_clears_with_no_notice(rig: Rig) -> None:
    failed = await rig.running(state=SessionState.FAILED, mark=False)

    await rig.serve(rig.composition())

    assert (await rig.store.get(failed.session_id)).state is SessionState.ENDED
    assert await rig.by_state(SessionState.RUNNING) == []
    assert rig.notices == [] and await rig.outcomes.outcomes() == {}


async def test_with_the_switch_off_a_failed_session_clears_and_nothing_comes_back(
    rig: Rig,
) -> None:
    failed = await rig.running(state=SessionState.FAILED)
    rig.switch = False

    await rig.serve(rig.composition())

    assert (await rig.store.get(failed.session_id)).state is SessionState.ENDED
    assert await rig.by_state(SessionState.RUNNING) == []
    assert rig.notices == [] and await rig.outcomes.outcomes() == {}


async def test_a_failed_session_that_handed_off_is_not_brought_back(rig: Rig) -> None:
    """The snapshot has to read a failed record's rollover too, or the work would run twice."""
    failed = await rig.running(state=SessionState.FAILED)
    successor = await rig.running(mark=False, state=SessionState.ENDED)
    rollovers = SQLiteRolloverStore(rig.connection)
    row = await rollovers.request(
        failed.session_id, project_id=PROJECT, profile_id=CLAUDE, at=CREATED
    )
    assert row is not None
    for state in (
        RolloverState.HANDOFF_READY,
        RolloverState.SUCCESSOR_STARTING,
    ):
        await rollovers.advance(row.id, state, at=CREATED)
    for state in (RolloverState.ADOPTING, RolloverState.SUCCESSOR_ACCEPTED):
        await rollovers.advance(
            row.id, state, at=CREATED, successor_session_id=successor.session_id
        )

    await rig.serve(rig.composition())

    assert await rig.by_state(SessionState.RUNNING) == []
    assert await rig.outcomes.outcomes() == {str(failed.session_id): "skipped:handed-off"}


async def test_an_unreadable_server_counts_a_failed_session_that_took_a_turn_as_unchecked(
    rig: Rig,
) -> None:
    rig.terminal.server_unreadable = True
    await rig.running(state=SessionState.FAILED)
    await rig.running(state=SessionState.FAILED, mark=False)
    await rig.running()

    await rig.serve(rig.composition())

    assert rig.notices == [((), 2)]


async def test_the_marks_of_sessions_no_longer_running_are_forgotten(rig: Rig) -> None:
    lost = await rig.running()
    alive = await rig.running()
    rig.terminal.server_started = CREATED + timedelta(hours=1)  # the console started it
    await rig.terminal.launch(alive.session_id, PROJECT, CLAUDE)

    await rig.serve(rig.composition())

    assert set(rig.marks.sessions()) == {str(alive.session_id)}
    assert rig.marks.latest(str(lost.session_id)) is None


def test_the_notice_names_how_many_came_back_and_why_the_rest_did_not() -> None:
    resumed = _report("resumed:new-1")
    not_nudged = _report("resumed:new-2; not nudged:dialog")
    skipped = _report("skipped:no-conversation", sequence=3)

    text = restart_message(
        (resumed, not_nudged, skipped), unchecked=0, project_name=lambda _: "remote-agents"
    )

    assert text.startswith("♻️ <b>Resumed 2 sessions after restart</b>")
    assert "#3 remote-agents — no conversation was recorded for it" in text
    assert "a dialog was showing" in text


def test_every_reason_the_pass_can_write_has_words_in_the_notice() -> None:
    """Swept from the sources, not listed: a reason missing from a table reaches the owner as a
    bare word (`superseded`, `keys_busy`), which is how the first two gaps went unseen."""
    import re

    from remote_agents.adapters.telegram import restart_notifications
    from remote_agents.application import interrupted_resume
    from remote_agents.application.interrupted_resume import ResumeSkip
    from remote_agents.application.prompt_delivery import DeliveryVerdict
    from remote_agents.ports.terminal import PromptReason

    source = Path(interrupted_resume.__file__).read_text(encoding="utf-8")
    skips = {skip.value for skip in ResumeSkip} | set(re.findall(r"SKIPPED\}:([a-z_-]+)", source))
    assert skips - set(restart_notifications._WHY_SKIPPED) == set()

    nudges = (
        {reason.value for reason in PromptReason}
        # SENT is no failure, and a final WAIT is written as `not_ready`.
        | {verdict.value for verdict in DeliveryVerdict}
        - {DeliveryVerdict.SENT.value, DeliveryVerdict.WAIT.value}
        | set(re.findall(r'return "([a-z_]+)"', source))
        | {interrupted_resume.IN_DOUBT}
    )
    assert nudges - set(restart_notifications._WHY_NOT_NUDGED) == set()

    text = restart_message(
        (_report("skipped:superseded"), _report("resumed:n; not nudged:keys_busy")),
        unchecked=0,
        project_name=str,
    )
    assert "a newer session had already opened its conversation" in text
    assert "someone else was typing into it" in text


def test_the_notice_for_one_session_is_singular_and_unchecked_is_said() -> None:
    assert restart_message(
        (_report("resumed:x"),), unchecked=0, project_name=lambda _: "p"
    ).startswith("♻️ <b>Resumed 1 session after restart</b>")
    assert "Could not tell whether 2 sessions" in restart_message(
        (), unchecked=2, project_name=lambda _: "p"
    )
    assert restart_message((), unchecked=0, project_name=lambda _: "p") == ""


def _report(outcome: str, *, sequence: int = 1) -> ResumeReport:
    record = SessionRecord(
        SessionId.new(),
        PROJECT,
        CLAUDE,
        SessionDisplayIdentity(str(PROJECT), str(CLAUDE), "regular", sequence),
        SessionState.RUNNING,
        CREATED,
    )
    return ResumeReport(record, outcome)


def test_the_bot_composition_wires_the_restart_pass_and_its_notice(tmp_path, monkeypatch) -> None:
    from test_composition_store_wiring import _composition

    composition, _paths, connection, ui = _composition(tmp_path, monkeypatch)
    try:
        assert composition.restart_resume is not None
        assert composition.restart_resume.notify is not None
        # The notice reaches the bot's restart notifier through the channels, arguments intact.
        told: list[tuple[object, int]] = []

        async def notify(reports: object, unchecked: int) -> None:
            told.append((reports, unchecked))

        bot_boundary(composition).restart_notifier.notify = notify
        asyncio.run(composition.restart_resume.notify((), 2))
        assert told == [((), 2)]
    finally:
        connection.close()
        ui.close()


def test_only_the_bot_composition_builds_the_restart_pass() -> None:
    """One process resumes unattended (DEC-030): the local surface never builds or runs it."""
    src = Path(__file__).resolve().parents[2] / "src" / "remote_agents"
    allowed = {
        "build_restart_resume": {"composition/service.py"},
        "InterruptedResumePass(": {"composition/service.py"},
        # `compose_service`, which only `serve` calls; the TUI composes `local_context`.
        "restart_resume=": {"composition/service.py"},
    }
    for needle, files in allowed.items():
        found = {
            str(path.relative_to(src))
            for path in src.rglob("*.py")
            if needle in path.read_text(encoding="utf-8")
            and not path.match("application/interrupted_resume.py")
        }
        assert found <= files, (needle, found - files)


# --- gate round 2: beside polling; one process; marks of live sessions kept ----------------


async def test_the_bot_polls_while_the_pass_is_still_resuming(rig: Rig) -> None:
    await rig.running()
    release = asyncio.Event()
    composition = rig.composition()
    resume = composition.restart_resume.resume._resume  # type: ignore[union-attr]

    async def held(command):
        await release.wait()
        return await resume(command)

    composition.restart_resume.resume._resume = held  # type: ignore[union-attr]
    polled_during_the_pass: list[bool] = []

    async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
        polled_during_the_pass.append(rig.events == [])
        release.set()
        await asyncio.sleep(0.05)

    await _serve_with_reconciliation(served(composition, poll, secrets=_SECRETS), 3600)

    assert polled_during_the_pass == [True]
    assert rig.events == ["resume pass returned"]
    assert len(await rig.by_state(SessionState.RUNNING)) == 1


async def test_a_stop_during_the_pass_drains_it_and_keeps_every_intent(rig: Rig) -> None:
    first = await rig.running()
    second = await rig.running()
    composition = rig.composition()
    resume = composition.restart_resume.resume._resume  # type: ignore[union-attr]
    entered = asyncio.Event()

    async def slow(command):
        entered.set()
        await asyncio.sleep(0.2)
        return await resume(command)

    composition.restart_resume.resume._resume = slow  # type: ignore[union-attr]

    async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
        await entered.wait()  # SIGTERM arrives while the first resume is under way

    await _serve_with_reconciliation(served(composition, poll, secrets=_SECRETS), 3600)

    outcomes = await rig.outcomes.outcomes()
    assert sorted(outcomes) == sorted([str(first.session_id), str(second.session_id)])
    assert list(outcomes.values()).count("resuming") >= 1


async def test_a_second_serve_holding_the_lock_resumes_nothing(rig: Rig, tmp_path: Path) -> None:
    from remote_agents.composition.service import _held_alone

    await rig.running()
    lock = tmp_path / "restart-resume.lock"
    composition = rig.composition()
    object.__setattr__(composition.restart_resume, "exclusive", lambda: _held_alone(lock))

    with _held_alone(lock) as first:
        assert first
        await rig.serve(composition)

    assert await rig.outcomes.outcomes() == {}
    assert await rig.by_state(SessionState.RUNNING) == []


async def test_the_marks_of_live_sessions_that_are_not_running_are_kept(rig: Rig) -> None:
    """Only ENDED sessions lose their marks: one stopping is still live, its mark still needed.

    STOP_REQUESTED because reconcile leaves it as it is over a live pane (it promotes an
    UNTRUSTED or FAILED one to RUNNING here, where no readiness check is wired)."""
    untrusted = replace(_report("x").record, state=SessionState.STOP_REQUESTED)
    await rig.store.save(untrusted)
    rig.marks.record(str(untrusted.session_id), "conv-untrusted")
    await rig.terminal.launch(untrusted.session_id, PROJECT, CLAUDE)
    rig.marks.record(str(SessionId.new()), "orphan-mark")  # a session with no record at all
    lost = await rig.running()

    await rig.serve(rig.composition())

    assert set(rig.marks.sessions()) == {str(untrusted.session_id)}
    assert rig.marks.latest(str(lost.session_id)) is None


async def test_a_started_mark_goes_when_its_session_ends_and_stays_while_it_lives(
    rig: Rig,
) -> None:
    """DEC-051's lesson: a file the hook writes has a sweep, or the directory only ever grows."""
    lost = await rig.running()
    alive = await rig.running()
    rig.started.mark(str(lost.session_id))
    rig.started.mark(str(alive.session_id))
    rig.terminal.server_started = CREATED + timedelta(hours=1)  # the console started it
    await rig.terminal.launch(alive.session_id, PROJECT, CLAUDE)

    await rig.serve(rig.composition())

    assert rig.started.sessions() == (str(alive.session_id),)


async def test_a_notice_still_held_when_the_restart_pass_ends_is_flushed_until_it_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bot attaches moments after the restart pass starts, and a flood hold can outlast the
    pass. Before channels the loop ran while the restart notifier held its notice; it now runs
    while any channel holds one, and needs no other loop to finish its work. Red if the flush
    stops when the pass returns."""
    from types import SimpleNamespace

    from owner_channels import recording_channels

    from remote_agents.composition import service

    monkeypatch.setattr(service, "_RESTART_NOTICE_POLL_SECONDS", 0.0)
    held = 3

    async def flush() -> None:
        nonlocal held
        held -= 1

    composition = SimpleNamespace(
        channels=recording_channels(flush=flush, holding=lambda: held > 0)
    )
    finished = asyncio.create_task(asyncio.sleep(0))
    await finished

    await asyncio.wait_for(service._flush_restart_notice(composition, finished), timeout=5)  # noqa: SLF001

    assert held == 0, "the flush stopped while a notice was still held"
