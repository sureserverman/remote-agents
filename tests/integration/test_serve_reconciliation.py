"""The service keeps durable records agreeing with observed panes while it polls."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from owner_channels import bot_boundary, channels_over, recording_channels, served

from remote_agents.adapters.agents.registry import (
    activity_source_of,
    profile_reported_kinds,
    profiles_watched_by_title,
)
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.adapters.tmux.codec import parse_pane
from remote_agents.application.activity import CodexApprovalWatcher
from remote_agents.application.reconcile import ReconciliationService, SessionLocks
from remote_agents.application.session_actions import pane_is_attachable
from remote_agents.application.worktree_cleanup import WorktreeCleanupPass
from remote_agents.composition.service import ServiceComposition, _serve_with_reconciliation
from remote_agents.config import TelegramSecrets
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.state_machine import LifecycleEvent
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    ActivitySource,
)
from remote_agents.ports.terminal import TerminalObservation
from remote_agents.ports.worktree_store import Worktree

#: The profiles whose licence says they report alone, derived from the verticals (BL-050).
HOOK_SOURCED_PROFILES = frozenset(
    name
    for name in profile_reported_kinds()
    if activity_source_of(name) is ActivitySource.HOOK_EXCLUSIVE
)

_SECRETS = TelegramSecrets("token", 7, 11)


class StubTerminal:
    """Report exactly the panes a test says the tmux server currently holds."""

    def __init__(self, observations: tuple[TerminalObservation, ...] = ()) -> None:
        self.observations = observations
        self.passes = 0

    async def managed_observations(self) -> tuple[TerminalObservation, ...]:
        self.passes += 1
        return self.observations


class FailingTerminal(StubTerminal):
    async def managed_observations(self) -> tuple[TerminalObservation, ...]:
        self.passes += 1
        raise RuntimeError("tmux command failed")


def _stuck_record(session_id: SessionId, *, age: timedelta = timedelta(hours=1)) -> SessionRecord:
    """A launch that raised after its record was saved leaves exactly this behind."""
    return SessionRecord(
        session_id,
        ProjectId("opaque-project"),
        ProfileId("claude"),
        SessionDisplayIdentity("opaque-project", "claude", "regular", 1),
        SessionState.STARTING,
        datetime.now(UTC) - age,
    )


def _bot_with(**notifiers: object) -> PrivateBotBoundary:
    """A real bot boundary with the named optional notifiers swapped in for the channel."""
    boundary = build_private_bot(7, 11)
    for name, notifier in notifiers.items():
        object.__setattr__(boundary, name, notifier)
    return boundary


def _composition(store: SQLiteSessionStore, terminal: StubTerminal) -> ServiceComposition:
    return ServiceComposition(
        channels_over(build_private_bot(7, 11)), terminal, ReconciliationService(store)
    )


async def test_a_record_stuck_in_starting_is_resolved_before_polling_begins(
    tmp_path: Path,
) -> None:
    """No owner action can resolve STARTING, so the service must resolve it itself."""
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        session_id = SessionId.new()
        await store.save(_stuck_record(session_id))
        terminal = StubTerminal()

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            assert (await store.get(session_id)).state is SessionState.FAILED

        await _serve_with_reconciliation(
            served(_composition(store, terminal), poll, secrets=_SECRETS), 3600
        )

        assert (await store.get(session_id)).state is SessionState.FAILED
    finally:
        connection.close()


async def test_a_starting_record_whose_pane_is_live_becomes_running(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        session_id = SessionId.new()
        await store.save(_stuck_record(session_id))
        terminal = StubTerminal(
            (
                TerminalObservation(
                    session_id,
                    live=True,
                    preserved=False,
                    project_id=ProjectId("opaque-project"),
                    profile_id=ProfileId("claude"),
                ),
            )
        )

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            return None

        await _serve_with_reconciliation(
            served(_composition(store, terminal), poll, secrets=_SECRETS), 3600
        )

        assert (await store.get(session_id)).state is SessionState.RUNNING
    finally:
        connection.close()


async def test_reconciliation_keeps_running_beside_the_poll(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        terminal = StubTerminal()

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            while terminal.passes < 3:
                await asyncio.sleep(0)

        await _serve_with_reconciliation(
            served(_composition(store, terminal), poll, secrets=_SECRETS), 0
        )

        assert terminal.passes >= 3
    finally:
        connection.close()


async def test_the_periodic_pass_stops_when_polling_returns(tmp_path: Path) -> None:
    """A cancelled reconciliation must not outlive the service or swallow its shutdown."""
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        terminal = StubTerminal()

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            await asyncio.sleep(0)

        await _serve_with_reconciliation(
            served(_composition(store, terminal), poll, secrets=_SECRETS), 0
        )
        settled = terminal.passes
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        assert terminal.passes == settled
    finally:
        connection.close()


async def test_a_failing_reconciliation_never_takes_the_service_down(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        terminal = FailingTerminal()
        polled = []

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            polled.append(secrets)

        await _serve_with_reconciliation(
            served(_composition(store, terminal), poll, secrets=_SECRETS), 3600
        )

        assert polled == [_SECRETS]
    finally:
        connection.close()


async def test_a_failing_poll_still_stops_the_periodic_pass(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        terminal = StubTerminal()

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            raise RuntimeError("polling failed")

        with pytest.raises(RuntimeError):
            await _serve_with_reconciliation(
                served(_composition(store, terminal), poll, secrets=_SECRETS), 0
            )

        settled = terminal.passes
        await asyncio.sleep(0)
        assert terminal.passes == settled
    finally:
        connection.close()


class _EmptyOnAbsentServer:
    """Model the adapter's real contract: an absent server is empty, a failure raises."""

    def __init__(self, *, absent: bool) -> None:
        self.absent = absent

    async def managed_observations(self) -> tuple[TerminalObservation, ...]:
        if self.absent:
            return ()
        raise RuntimeError("tmux command failed: connection refused")


async def test_a_launch_still_in_flight_is_left_to_the_call_that_started_it(
    tmp_path: Path,
) -> None:
    """A pane exists before its agent reports ready; promoting it crashes the launcher."""
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        session_id = SessionId.new()
        await store.save(_stuck_record(session_id, age=timedelta(seconds=1)))
        terminal = StubTerminal(
            (
                TerminalObservation(
                    session_id,
                    live=True,
                    preserved=False,
                    project_id=ProjectId("opaque-project"),
                    profile_id=ProfileId("claude"),
                ),
            )
        )

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            return None

        await _serve_with_reconciliation(
            served(_composition(store, terminal), poll, secrets=_SECRETS), 3600
        )

        assert (await store.get(session_id)).state is SessionState.STARTING
    finally:
        connection.close()


async def test_a_query_failure_never_ends_a_live_session_record(tmp_path: Path) -> None:
    """An empty result means every session is gone, so a failed query must not look empty."""
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        session_id = SessionId.new()
        await store.save(_stuck_record(session_id))
        await store.record_event(session_id, LifecycleEvent.READY)
        assert (await store.get(session_id)).state is SessionState.RUNNING

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            return None

        await _serve_with_reconciliation(
            served(_composition(store, _EmptyOnAbsentServer(absent=False)), poll, secrets=_SECRETS),
            3600,
        )

        assert (await store.get(session_id)).state is SessionState.RUNNING
    finally:
        connection.close()


async def test_an_absent_server_does_end_a_record_it_no_longer_holds(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        session_id = SessionId.new()
        await store.save(_stuck_record(session_id))
        await store.record_event(session_id, LifecycleEvent.READY)

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            return None

        await _serve_with_reconciliation(
            served(_composition(store, _EmptyOnAbsentServer(absent=True)), poll, secrets=_SECRETS),
            3600,
        )

        assert (await store.get(session_id)).state is SessionState.ENDED
    finally:
        connection.close()


class CapturingTerminal(StubTerminal):
    """A terminal whose pane titles a test scripts, and which records what was asked for.

    It scripted pane *captures* until 2026-08-30, when the digest watch was retired: the
    watcher reads a title and nothing else now, so `asked` records title reads and a test that
    wants a pane read to have happened would be asserting on a call that no longer exists.
    """

    def __init__(self, titles: dict[str, list[str]] | None = None) -> None:
        super().__init__(())
        self.titles = titles or {}
        self.asked: list[str] = []

    async def pane_title(self, session_id: SessionId) -> str:
        self.asked.append(str(session_id))
        scripted = self.titles.get(str(session_id), ["opaque-project"])
        return scripted.pop(0) if len(scripted) > 1 else scripted[0]


async def _running(store: SQLiteSessionStore, profile: str) -> SessionId:
    session_id = SessionId.new()
    await store.save(
        SessionRecord(
            session_id,
            ProjectId("opaque-project"),
            ProfileId(profile),
            SessionDisplayIdentity("opaque-project", profile, "regular", 1),
            SessionState.STARTING,
            datetime.now(UTC),
        )
    )
    await store.record_event(session_id, LifecycleEvent.READY)
    return session_id


async def test_activity_watching_skips_the_profiles_that_report_for_themselves(
    tmp_path: Path,
) -> None:
    """A session with a hook is already telling us; watching it too would say it twice.

    **Every** member of `HOOK_SOURCED_PROFILES` is enrolled, derived from the frozenset rather
    than named here, and that indirection is the point rather than tidiness. This subtraction
    is now the whole of the rule that a pane read reaches only the profile that needs one —
    Codex, whose native approval escalates past its own hook. `opencode` and `cursor-agent` had
    only pane evidence until the digest watch was retired and now have none. A hook-exclusive
    session watched as well would tell the owner the same thing twice, once as a report and
    once as a guess. Written as a
    hand-copied pair, this test would keep passing for `claude` and `claude-remote` while a
    profile added to the frozenset later went unwatched *and* unasserted.
    """
    with open_database(tmp_path / "state.db") as connection:
        store = SQLiteSessionStore(connection)
        assert HOOK_SOURCED_PROFILES, "a frozenset that emptied would make this test vacuous"
        hooked = {profile: str(await _running(store, profile)) for profile in HOOK_SOURCED_PROFILES}
        watched = await _running(store, "codex")
        terminal = CapturingTerminal()
        watcher = CodexApprovalWatcher(
            store, terminal.pane_title, watched_profiles=profiles_watched_by_title()
        )

        await watcher.poll()

        assert terminal.asked == [str(watched)]
        for profile, session_id in hooked.items():
            assert session_id not in terminal.asked, f"{profile} reports for itself"


async def test_activity_watching_survives_a_capture_that_raises(tmp_path: Path) -> None:
    """A title that cannot be read is not a title carrying the approval marker."""
    with open_database(tmp_path / "state.db") as connection:
        store = SQLiteSessionStore(connection)
        await _running(store, "codex")

        async def refuse(session_id: SessionId) -> str:
            raise RuntimeError("tmux command failed")

        watcher = CodexApprovalWatcher(store, refuse, watched_profiles=profiles_watched_by_title())

        assert await watcher.poll() == ()
        assert await watcher.poll() == ()


async def test_activity_watching_reports_a_codex_pane_that_opened_an_approval(
    tmp_path: Path,
) -> None:
    """The integration shape of DEC-063's title edge, over a real store.

    Replaced the pane-digest version on 2026-08-30. The first read is a baseline -- a marker
    already present at start-up is a restart baseline rather than news, since nothing here can
    tell an approval that just opened from one that has been waiting since Tuesday.
    """
    with open_database(tmp_path / "state.db") as connection:
        store = SQLiteSessionStore(connection)
        session_id = await _running(store, "codex")
        terminal = CapturingTerminal(
            {
                str(session_id): [
                    "opaque-project",
                    "[ ! ] Action Required | opaque-project",
                    "[ ! ] Action Required | opaque-project",
                ]
            }
        )
        watcher = CodexApprovalWatcher(
            store, terminal.pane_title, watched_profiles=profiles_watched_by_title()
        )

        assert await watcher.poll() == ()
        (activity,) = await watcher.poll()
        assert await watcher.poll() == (), "a marker still present is not news again"

        assert activity.kind is ActivityKind.NEEDS_ANSWER
        assert activity.confidence is ActivityConfidence.INFERRED
        assert activity.session_id == str(session_id)


async def test_activity_watching_forgets_a_session_that_is_no_longer_running(
    tmp_path: Path,
) -> None:
    """The marker state is per-session, and a service runs for weeks."""
    with open_database(tmp_path / "state.db") as connection:
        store = SQLiteSessionStore(connection)
        session_id = await _running(store, "codex")
        terminal = CapturingTerminal()
        watcher = CodexApprovalWatcher(
            store, terminal.pane_title, watched_profiles=profiles_watched_by_title()
        )
        await watcher.poll()
        assert watcher._action_required
        assert watcher._title_observed

        await store.record_event(session_id, LifecycleEvent.RECONCILED_PANE_DEAD)

        await watcher.poll()

        assert watcher._action_required == {}
        assert watcher._title_observed == set()


async def test_activity_watching_runs_beside_the_poll_and_stops_with_it(tmp_path: Path) -> None:
    """The watcher is a second periodic task, and shutdown must not leave it pending.

    Cancelling one loop and forgetting the other is the shape of bug that leaves a task
    holding a database connection open past the connection's own lifetime.
    """
    with open_database(tmp_path / "state.db") as connection:
        store = SQLiteSessionStore(connection)
        session_id = await _running(store, "codex")
        terminal = CapturingTerminal()
        # Reconciliation runs first and ends any record whose pane the terminal does not
        # report, so a stub with no observations would delete the very session under watch.
        terminal.observations = (TerminalObservation(session_id, live=True, preserved=False),)
        watcher = CodexApprovalWatcher(
            store, terminal.pane_title, watched_profiles=profiles_watched_by_title()
        )
        composition = ServiceComposition(
            channels_over(build_private_bot(7, 11)), terminal, ReconciliationService(store), watcher
        )

        async def poll_briefly(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            await asyncio.sleep(0.05)

        before = len(asyncio.all_tasks())
        await _serve_with_reconciliation(
            served(composition, poll_briefly, secrets=_SECRETS), 0.01, activity_interval=0.01
        )

        assert terminal.asked, "the watcher never polled while the service was serving"
        await asyncio.sleep(0)
        assert len(asyncio.all_tasks()) <= before


async def test_activity_watching_never_takes_the_service_down(tmp_path: Path) -> None:
    """A watch pass that raises is logged and the next one still happens."""
    with open_database(tmp_path / "state.db") as connection:
        store = SQLiteSessionStore(connection)
        passes = 0

        class ExplodingWatcher(CodexApprovalWatcher):
            async def poll(self):  # type: ignore[override]
                nonlocal passes
                passes += 1
                raise RuntimeError("the watcher itself failed")

        terminal = CapturingTerminal()
        composition = ServiceComposition(
            channels_over(build_private_bot(7, 11)),
            terminal,
            ReconciliationService(store),
            ExplodingWatcher(
                store, terminal.pane_title, watched_profiles=profiles_watched_by_title()
            ),
        )

        async def poll_briefly(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            await asyncio.sleep(0.06)

        await _serve_with_reconciliation(
            served(composition, poll_briefly, secrets=_SECRETS), 0.01, activity_interval=0.01
        )

        assert passes >= 2, f"the loop did not survive its own failure: {passes} pass(es)"


async def test_activity_watching_gives_up_on_a_capture_that_never_returns(
    tmp_path: Path,
) -> None:
    """A hang is the one capture failure the existing guard cannot catch.

    `except Exception` only fires on something raised. Before v0.70.5 the tmux runner awaited
    `communicate()` with no timeout, so a wedged server left the capture awaiting forever: the
    watch loop stopped for the life of the process, every watched session frozen, and nothing
    logged. The runner now gives up after 30 s; this bound still turns a long silent stall into
    one quickly skipped pass.
    """
    with open_database(tmp_path / "state.db") as connection:
        store = SQLiteSessionStore(connection)
        await _running(store, "codex")

        async def never_returns(session_id: SessionId) -> str:
            await asyncio.sleep(3600)
            raise AssertionError("unreachable")

        watcher = CodexApprovalWatcher(
            store, never_returns, watched_profiles=profiles_watched_by_title()
        )
        watcher._title_timeout = 0.05

        assert await asyncio.wait_for(watcher.poll(), timeout=5) == ()


async def test_the_trust_pass_runs_on_its_own_clock_and_a_failure_costs_one_pass() -> None:
    """The loop's two guarantees, and the second is why it exists as a separate task.

    A trust question that could not be asked this time is asked next time; a loop that dies
    takes every later question with it — and it runs beside the loop that serves the owner, so
    a failure here must never reach that one.
    """
    from remote_agents.application.owner_channel import ChannelWatch
    from remote_agents.composition.service import _tick_watch_periodically

    class _Failing:
        def __init__(self) -> None:
            self.passes = 0

        async def pass_once(self) -> None:
            self.passes += 1
            if self.passes == 1:
                raise RuntimeError("Telegram is having a moment")

    notifier = _Failing()
    task = asyncio.create_task(
        _tick_watch_periodically(ChannelWatch("trust", 0.01, notifier.pass_once))
    )
    try:
        # Bounded, because the failure this asserts is a loop that *stops* — an unbounded
        # wait for a counter that will never move again does not fail, it hangs, and a test
        # that hangs on the bug it is testing is worse than no test.
        async with asyncio.timeout(5):
            while notifier.passes < 3:
                await asyncio.sleep(0.01)
    except TimeoutError:
        pass
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert notifier.passes >= 3, "the loop stopped after a pass raised"


async def test_the_serve_loop_actually_schedules_the_trust_pass(tmp_path: Path) -> None:
    """The wiring, not the loop. Mutating the schedule guard past the loop's own test is easy.

    `_tick_watch_periodically` is tested above by calling it directly, which says nothing
    about whether `_serve_with_reconciliation` ever starts it — and removing the branch that
    does left every other test in this file green.
    """
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        terminal = StubTerminal()

        class _Counting:
            def __init__(self) -> None:
                self.passes = 0

            async def pass_once(self) -> None:
                self.passes += 1

        notifier = _Counting()
        composition = ServiceComposition(
            channels_over(_bot_with(trust_notifier=notifier)),
            terminal,
            ReconciliationService(store),
        )

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            del secrets, boundary
            async with asyncio.timeout(5):
                while notifier.passes == 0:
                    await asyncio.sleep(0.01)

        await _serve_with_reconciliation(
            served(composition, poll, secrets=_SECRETS, trust_interval=0.01), 3600
        )

        assert notifier.passes >= 1, "the serve loop never started the trust pass"
    finally:
        connection.close()


async def test_a_legacy_marked_pane_still_owns_its_migrated_record(tmp_path: Path) -> None:
    """The deploy's survival case, end to end: pane mark -> codec -> reconcile -> ownership.

    A session launched under the retired `claude-remote` id is still running when the deploy
    lands. Migration 13 has rewritten its record to `claude`; its pane still carries
    `@remote_agents_profile=claude-remote`, stamped pane-scoped where nothing can rewrite it.

    Two assertions, and the second is the one that depends on the codec's legacy read.
    Reconciliation matches on session id alone, so the record stays RUNNING whichever id the
    pane reports -- that arm would pass against unfixed code. Ownership does not:
    `pane_is_attachable` compares the observed profile with the record's, and a pane that
    disagrees with its own record is refused by `copy_attach`. Untranslated, the owner's live
    sessions would all still be listed and none of them reachable.

    The observation is built from a real pane line through `parse_pane` rather than
    hand-constructed, because a hand-built observation is where the translation would be
    silently skipped -- the bug lives in the decode, so the decode has to be in the test.
    """
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        session_id = SessionId.parse("01234567-89ab-cdef-0123-456789abcdef")
        # The record as migration 13 leaves it: launched under the retired id, now reading
        # `claude`, and still carrying the display identity it was created with.
        migrated = SessionRecord(
            session_id,
            ProjectId("proj"),
            ProfileId("claude"),
            SessionDisplayIdentity("proj", "claude-remote", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC) - timedelta(hours=3),
        )
        await store.save(migrated)
        pane = parse_pane(
            "|".join(
                (
                    f"ra-{session_id}",
                    "$1",
                    "%3",
                    "4242",
                    "0",
                    "",
                    "2",
                    str(session_id),
                    "proj",
                    "claude-remote",
                )
            )
        )
        observation = TerminalObservation(
            pane.session_id,
            pane.live,
            pane.preserved,
            project_id=pane.project_id,
            profile_id=pane.profile_id,
            host_session=pane.session_name,
        )
        terminal = StubTerminal((observation,))

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            return None

        await _serve_with_reconciliation(
            served(_composition(store, terminal), poll, secrets=_SECRETS), 3600
        )

        assert (await store.get(session_id)).state is SessionState.RUNNING
        assert pane_is_attachable(observation, migrated), (
            "the pane disagrees with the record migration 13 just wrote, so `copy_attach` "
            "refuses it -- every session launched under the retired id would be listed as "
            "running and be unreachable"
        )
    finally:
        connection.close()


# --- the fourth periodic loop: an early limits reset, reported once (DEC-097) ----------------
#
# Three loops ran here before this one — reconcile, activity, trust — and each has its own task
# and its own clock because they wait on different things and one that hangs must not stop the
# others. This adds a fourth on the same terms. What is new is that its subject is the account
# rather than a session, which DEC-031 forbade until DEC-097 amended it.


class _RecordingView:
    """The one method a notifier of this shape reaches for, and a record of what it sent."""

    chat_id = 11

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_apart(self, bot: object, arguments: dict[str, object]) -> int:
        self.sent.append(str(arguments["text"]))
        return 900 + len(self.sent)


def _limits_reading(percent: float, at: datetime):
    from remote_agents.ports.agent_usage import AgentLimits, UsageWindow

    return (
        AgentLimits(
            ProfileId("claude"),
            (UsageWindow("5h", percent, at + timedelta(hours=4)),),
            observed_at=at,
            stale_source="usage API",
        ),
    )


def _limits_notifier(view: _RecordingView, readings: list):
    """A real `LimitResetNotifier` over scripted readings; only the reader is a double."""
    from remote_agents.adapters.telegram.limit_reset_notifications import LimitResetNotifier

    ticks = iter(readings)

    async def limits():
        try:
            return next(ticks)
        except StopIteration:
            return readings[-1] if readings else ()

    notifier = LimitResetNotifier(
        limits=limits,
        view=view,
        name_for=lambda profile_id: profile_id.title(),
    )
    notifier.attach(object())
    return notifier


async def test_the_limits_watch_reports_one_early_reset_and_then_stops_talking(
    tmp_path: Path,
) -> None:
    """End to end through the real serving loop: one message, and no second one after it."""
    moment = datetime.now(UTC)
    view = _RecordingView()
    notifier = _limits_notifier(
        view,
        [
            _limits_reading(91, moment),
            _limits_reading(2, moment + timedelta(minutes=10)),
            _limits_reading(2, moment + timedelta(minutes=20)),
            _limits_reading(2, moment + timedelta(minutes=30)),
        ],
    )
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        composition = ServiceComposition(
            channels_over(_bot_with(limit_reset_notifier=notifier)),
            StubTerminal(),
            ReconciliationService(store),
        )

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            # Long enough for several ticks of a zero-interval watch, short enough to be a test.
            await asyncio.sleep(0.2)

        await _serve_with_reconciliation(
            served(composition, poll, secrets=_SECRETS, limits_interval=0), 3600
        )

    finally:
        connection.close()

    assert view.sent == ["Claude limits were reset early — 5h 91% → 2%"], (
        f"the watch said {view.sent}"
    )


async def test_the_limits_watch_is_not_created_when_no_notifier_is_wired(
    tmp_path: Path, caplog
) -> None:
    """A composition that wires no Telegram wires no watch — and still serves.

    The local surface never sends notifications (DEC-047), and every test constructing a
    composition directly predates this field. Both get the behaviour they had before it existed.

    **Asserted through the journal, because the obvious assertion does not hold the property.**
    An earlier version checked only that the field was `None` and that serving still happened —
    and it passed with the guard deleted, because a loop ticking on a `None` notifier raises
    `AttributeError` straight into the watch's own `except`, which logs and carries on. So what
    is asserted is the behaviour that actually distinguishes "no loop" from "a loop failing
    quietly": with no notifier, a zero-interval watch says nothing at all. Found by a mutant
    that survived the first battery.
    """
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        composition = _composition(store, StubTerminal())
        assert bot_boundary(composition).limit_reset_notifier is None

        polled = False

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            nonlocal polled
            polled = True
            # Long enough that a zero-interval watch would tick many times if one existed.
            await asyncio.sleep(0.1)

        with caplog.at_level(logging.DEBUG, logger="remote_agents.composition.service"):
            await _serve_with_reconciliation(
                served(composition, poll, secrets=_SECRETS, limits_interval=0), 3600
            )
    finally:
        connection.close()

    assert polled, "the service never polled"
    assert not [r for r in caplog.records if "limits watch" in r.getMessage()], (
        "a limits watch ran without a notifier to drive it"
    )


async def test_the_limits_watch_survives_a_pass_that_raises(tmp_path: Path) -> None:
    """Never into the serving loop — the contract every one of the four passes carries.

    A watch that let an exception out would take reconciliation, activity and trust down with
    it on a timer, which is worse than any limits figure being stale.
    """

    class _Exploding:
        passes = 0

        async def pass_once(self) -> None:
            _Exploding.passes += 1
            raise RuntimeError("the provider's reader fell over")

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        composition = ServiceComposition(
            channels_over(_bot_with(limit_reset_notifier=_Exploding())),
            StubTerminal(),
            ReconciliationService(store),
        )

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            await asyncio.sleep(0.15)

        await _serve_with_reconciliation(
            served(composition, poll, secrets=_SECRETS, limits_interval=0), 3600
        )

    finally:
        connection.close()

    assert _Exploding.passes > 1, (
        f"the watch stopped after its first failure ({_Exploding.passes} passes)"
    )


async def test_the_limits_watch_is_cancelled_with_the_other_periodic_tasks(
    tmp_path: Path,
) -> None:
    """On the way out, or the process does not go out: the task must not outlive serving."""
    view = _RecordingView()
    notifier = _limits_notifier(view, [_limits_reading(91, datetime.now(UTC))])
    before = len(asyncio.all_tasks())
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        composition = ServiceComposition(
            channels_over(_bot_with(limit_reset_notifier=notifier)),
            StubTerminal(),
            ReconciliationService(store),
        )

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            await asyncio.sleep(0.05)

        await _serve_with_reconciliation(
            served(composition, poll, secrets=_SECRETS, limits_interval=3600), 3600
        )

    finally:
        connection.close()

    await asyncio.sleep(0)
    assert len(asyncio.all_tasks()) <= before, "a periodic task outlived the serving loop"


async def test_the_limit_stop_watch_survives_a_pass_that_raises(tmp_path: Path) -> None:
    """The fifth loop on the four's terms: a pass that raises costs one tick (sub-plan 2)."""

    class _Exploding:
        passes = 0

        async def pass_once(self) -> int:
            _Exploding.passes += 1
            raise RuntimeError("the outcome store is locked")

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        composition = ServiceComposition(
            channels_over(build_private_bot(7, 11)),
            StubTerminal(),
            ReconciliationService(SQLiteSessionStore(connection)),
            limit_lift_watcher=_Exploding(),  # type: ignore[arg-type]
        )

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            await asyncio.sleep(0.15)

        await _serve_with_reconciliation(
            served(composition, poll, secrets=_SECRETS), 3600, limit_stop_interval=0
        )
    finally:
        connection.close()

    assert _Exploding.passes > 1, f"the watch stopped after its first failure ({_Exploding.passes})"


async def test_the_limit_stop_watch_is_cancelled_with_the_other_periodic_tasks(
    tmp_path: Path,
) -> None:
    class _Idle:
        passes = 0

        async def pass_once(self) -> int:
            _Idle.passes += 1
            return 0

    before = len(asyncio.all_tasks())
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        composition = ServiceComposition(
            channels_over(build_private_bot(7, 11)),
            StubTerminal(),
            ReconciliationService(SQLiteSessionStore(connection)),
            limit_lift_watcher=_Idle(),  # type: ignore[arg-type]
        )

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            await asyncio.sleep(0.1)

        await _serve_with_reconciliation(
            served(composition, poll, secrets=_SECRETS), 3600, limit_stop_interval=0.01
        )
    finally:
        connection.close()

    await asyncio.sleep(0)
    assert _Idle.passes >= 1, "the serve loop never scheduled the limit-stop watch"
    assert len(asyncio.all_tasks()) <= before, "a periodic task outlived the serving loop"


# -- the worktree cleanup watch (BL-116) -------------------------------------------------------


class _Candidates:
    """Worktree rows holding one removable folder, recording what the pass asks of them."""

    def __init__(self, tick: asyncio.Event) -> None:
        self.tick = tick
        self.hold = asyncio.Event()
        self.fail_first = False
        self.reads = 0
        self.claims = 0
        self.judged = 0
        self.row = Worktree(
            path=Path("/state/worktrees/editor/s"),
            project_id=ProjectId("editor"),
            branch="ra/12345678",
            base_branch="main",
            base_commit="a" * 40,
            copied={},
            created_at=datetime(2026, 10, 10, tzinfo=UTC),
            removed_at=None,
        )

    async def release_stale_claims(self) -> int:
        return 0

    async def removable_candidates(self) -> tuple[Worktree, ...]:
        if self.reads:
            # A later pass: wait to be let through, so a test counts exactly what it allowed.
            self.tick.set()
            await self.hold.wait()
        self.reads += 1
        if self.fail_first and self.reads == 1:
            raise RuntimeError("the domain store is locked")
        return (self.row, replace(self.row, path=self.row.path.with_name("t")))

    async def bound_sessions(self, path: Path) -> tuple[SessionId, ...]:
        # Judged before any claim (`WorktreeCleanupPass._remove`): no binding reads as in use,
        # so the pass keeps the folder having written nothing.
        self.judged += 1
        return ()

    async def claim_for_removal(self, path: Path, *, at: datetime) -> bool:
        self.claims += 1
        return False


def _cleanup_pass(store: _Candidates, gate: list[str]) -> WorktreeCleanupPass:
    @contextlib.asynccontextmanager
    async def operation():
        gate.append("enter")
        yield
        gate.append("exit")

    return WorktreeCleanupPass(
        git=None,  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
        sessions=None,  # type: ignore[arg-type]
        rollovers=None,  # type: ignore[arg-type]
        resumes=None,  # type: ignore[arg-type]
        repository=None,  # type: ignore[arg-type]
        operation=operation,
    )


async def test_the_serve_loop_runs_the_worktree_pass_once_a_tick_inside_the_operation_gate(
    tmp_path: Path,
) -> None:
    tick = asyncio.Event()
    store, gate = _Candidates(tick), []
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        composition = ServiceComposition(
            channels_over(build_private_bot(7, 11)),
            StubTerminal(),
            ReconciliationService(SQLiteSessionStore(connection)),
            worktree_cleanup=_cleanup_pass(store, gate),
        )

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            await asyncio.wait_for(tick.wait(), timeout=5)

        await _serve_with_reconciliation(
            served(composition, poll, secrets=_SECRETS), 3600, worktree_interval=0
        )
    finally:
        connection.close()

    assert store.reads == 1, "one tick reads the candidates once"
    assert store.judged == 2, "one tick judges each candidate once"
    assert store.claims == 0, "a folder judged in use is never claimed"
    assert gate == ["enter", "exit"] * 2, "a removal did not run inside the operation gate"


async def test_a_worktree_pass_that_raises_costs_one_tick(tmp_path: Path) -> None:
    tick = asyncio.Event()
    store = _Candidates(tick)
    store.fail_first = True
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        composition = ServiceComposition(
            channels_over(build_private_bot(7, 11)),
            StubTerminal(),
            ReconciliationService(SQLiteSessionStore(connection)),
            worktree_cleanup=_cleanup_pass(store, []),
        )

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            await asyncio.wait_for(tick.wait(), timeout=5)

        await _serve_with_reconciliation(
            served(composition, poll, secrets=_SECRETS), 3600, worktree_interval=0
        )
    finally:
        connection.close()

    assert store.reads == 1 and tick.is_set(), "the watch stopped after its first failure"


async def test_the_worktree_watch_is_cancelled_with_the_other_periodic_tasks(
    tmp_path: Path,
) -> None:
    store = _Candidates(asyncio.Event())
    before = len(asyncio.all_tasks())
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        composition = ServiceComposition(
            channels_over(build_private_bot(7, 11)),
            StubTerminal(),
            ReconciliationService(SQLiteSessionStore(connection)),
            worktree_cleanup=_cleanup_pass(store, []),
        )

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            await asyncio.sleep(0.1)

        await _serve_with_reconciliation(
            served(composition, poll, secrets=_SECRETS), 3600, worktree_interval=0.01
        )
    finally:
        connection.close()

    await asyncio.sleep(0)
    assert store.reads >= 1, "the serve loop never scheduled the worktree watch"
    assert len(asyncio.all_tasks()) <= before, "a periodic task outlived the serving loop"


async def test_a_worktree_pass_that_wakes_after_the_drain_shut_the_gate_removes_nothing() -> None:
    store = _Candidates(asyncio.Event())
    locks = SessionLocks()
    cleanup = WorktreeCleanupPass(
        git=None,  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
        sessions=None,  # type: ignore[arg-type]
        rollovers=None,  # type: ignore[arg-type]
        resumes=None,  # type: ignore[arg-type]
        repository=None,  # type: ignore[arg-type]
        operation=locks.operation,
    )
    await locks.drain()

    report = await cleanup.pass_once()

    assert store.claims == 0 and report.removed == () and report.kept == {}
    assert store.reads == 1, "the pass went on asking after the gate shut"


def test_the_bot_composition_wires_the_worktree_pass_through_the_shared_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_composition_store_wiring import _composition

    composition, _paths, connection, ui = _composition(tmp_path, monkeypatch)
    try:
        cleanup = composition.worktree_cleanup
        assert isinstance(cleanup, WorktreeCleanupPass)
        # The same `SessionLocks` the drain shuts (DEC-046), so shutdown counts a removal.
        assert cleanup._operation.__self__ is composition.drain.__self__
    finally:
        connection.close()
        ui.close()


def test_only_the_bot_composition_builds_or_runs_the_worktree_pass() -> None:
    """The TUI never removes folders: one process per host does, and gives back its claims."""
    src = Path(__file__).resolve().parents[2] / "src" / "remote_agents"
    allowed = {
        "WorktreeCleanupPass(": {"composition/service.py"},
        "build_worktree_cleanup": {"composition/service.py"},
        # `compose_service`, which only `serve` calls; the TUI composes `local_context`.
        "worktree_cleanup=": {"composition/service.py"},
        "_watch_worktrees_periodically": {"composition/service.py"},
    }
    found: dict[str, set[str]] = {name: set() for name in allowed}
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for name in allowed:
            if name in text:
                found[name].add(str(path.relative_to(src)))
    found["WorktreeCleanupPass("].discard("application/worktree_cleanup.py")
    assert found["worktree_cleanup="], "the sweep found nothing to mean anything"
    for name, modules in found.items():
        assert modules <= allowed[name], (name, modules - allowed[name])


async def test_the_screen_check_pass_waits_then_repeats_and_survives_a_failure() -> None:
    """First after `first` seconds, then on its interval; a pass that raises costs one pass, and
    the notifier's held alert is retried after each."""
    from remote_agents.composition.service import _check_screens_periodically

    class _Pass:
        def __init__(self) -> None:
            self.passes = 0

        async def run_once(self) -> None:
            self.passes += 1
            if self.passes == 1:
                raise RuntimeError("tmux is having a moment")

    class _Notifier:
        def __init__(self) -> None:
            self.flushes = 0

        async def pass_once(self) -> None:
            self.flushes += 1

    checks, notifier = _Pass(), _Notifier()
    composition = SimpleNamespace(
        screen_check_pass=checks, channels=recording_channels(flush=notifier.pass_once)
    )
    task = asyncio.create_task(_check_screens_periodically(composition, 0.2, 0.01))
    try:
        await asyncio.sleep(0.1)
        assert checks.passes == 0, "the first check must wait for `first`"
        async with asyncio.timeout(5):
            while checks.passes < 3:
                await asyncio.sleep(0.01)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert checks.passes >= 3, "the loop stopped after a pass raised"
    assert notifier.flushes >= 2


async def test_the_serve_loop_starts_the_screen_check_pass() -> None:
    """Read from the loop's own source, as the binding and permission passes are."""
    import inspect
    import re

    from remote_agents.composition import service

    source = inspect.getsource(service._serve_with_reconciliation)
    assert re.search(r"_check_screens_periodically\(\s*composition", source)


async def test_a_stopping_service_cancels_the_running_screen_check() -> None:
    """A check runs in a thread that cancelling the task cannot stop; the pass is told to end it,
    so the service's 30 s stop budget is not spent waiting a minute-long check out."""
    from remote_agents.composition.service import _check_screens_periodically

    class _Pass:
        def __init__(self) -> None:
            self.running = asyncio.Event()
            self.cancelled = False

        async def run_once(self) -> None:
            self.running.set()
            await asyncio.sleep(3600)

        def cancel(self) -> None:
            self.cancelled = True

    checks = _Pass()
    composition = SimpleNamespace(screen_check_pass=checks, channels=recording_channels())
    task = asyncio.create_task(_check_screens_periodically(composition, 0, 3600))
    async with asyncio.timeout(5):
        await checks.running.wait()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert checks.cancelled
