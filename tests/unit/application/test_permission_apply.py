"""The pass that sets each launched session's preset on its provider's shared server.

A preset is no longer a launch flag, so a session's pane comes up with the provider's own default
and the service owes it the preset it was launched with. These tests pin what the pass may act on
(the reserved id, the binding, or the one the pane itself said it shows, DEC-207, never an
unbounded folder-or-time guess), when it gives up, and what a caller about to type automatic work
is told.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from remote_agents.application.model_defaults import ModelDefault
from remote_agents.application.permission_apply import (
    APPLY_PATIENCE_SECONDS,
    ENDED_REASON,
    LOAD_GRACE_SECONDS,
    MODEL_DEFAULT_FAILURE_PREFIX,
    NOT_IN_TIME_REASON,
    PERMISSIONS_HELD,
    READY,
    RETRY_SECONDS,
    UNBOUND_REASON,
    PermissionApplyPass,
    PermissionFailureWatch,
    Readiness,
    permission_state_line,
    permissions_notice,
    preset_owed,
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
from remote_agents.ports.live_permissions import LivePermissionOutcome
from remote_agents.ports.model_default import ModelDefaultOutcome
from remote_agents.ports.permission_bindings import PermissionState
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.turn_interrupt import (
    CONVERSATION_PENDING,
    CONVERSATION_REFUSALS,
    UNTRUSTED_CONVERSATION_PREFIX,
    ConversationResolution,
)

PROVIDER = ProfileId("shared-server-provider")
LIVE_PROVIDER = ProfileId("session-addressed-provider")
OTHER = ProfileId("no-capability-provider")
SESSION = SessionId(UUID("6f1c2a52-3b7e-4c1d-9a57-0d2f6f1b8e01"))
SECOND = SessionId(UUID("6f1c2a52-3b7e-4c1d-9a57-0d2f6f1b8e02"))
THREAD = "01a1c7a4-4e84-7fb2-b3d2-e60831188225"
DECOY = "01a1c7a4-0000-7000-8000-000000000001"
START = datetime(2026, 11, 12, 9, 0, tzinfo=UTC)


def _record(
    session_id: SessionId = SESSION,
    *,
    profile: ProfileId = PROVIDER,
    state: SessionState = SessionState.RUNNING,
    resumed_from: str | None = None,
) -> SessionRecord:
    return SessionRecord(
        session_id,
        ProjectId("opaque-editor"),
        profile,
        SessionDisplayIdentity("opaque-editor", str(profile), "regular", 1),
        state,
        START,
        resume_profile_id=profile if resumed_from else None,
        resume_source_id=resumed_from,
    )


class FakeServer:
    """A shared server: the threads loaded on it, by folder, and every `apply` it was sent."""

    def __init__(self) -> None:
        self.identity: str | None = "daemon-A"
        self.loaded: dict[str, str] = {THREAD: "/srv/project", DECOY: "/srv/project"}
        self.calls: list[tuple[str, PermissionPreset]] = []
        self.model_calls: list[tuple[str, str, str | None]] = []
        self.roots: list[tuple] = []
        """The writable roots each apply was given (BL-144)."""
        self.failures: list[str] = []
        """Reasons the next applies fail with, first first."""
        self.model_failures: list[str] = []
        """Reasons the next default-model applies fail with, first first."""
        self.during_apply: list = []
        """Awaited one per apply, while it is in flight: what else happens meanwhile."""

    async def apply(
        self,
        thread_id: str,
        preset: PermissionPreset,
        *,
        writable_roots: tuple = (),
    ) -> None:
        self.calls.append((thread_id, preset))
        self.roots.append(writable_roots)
        if self.during_apply:
            await self.during_apply.pop(0)()
        if self.failures:
            raise ThreadPermissionsError(self.failures.pop(0))
        if thread_id not in self.loaded:
            raise ThreadPermissionsError(
                f"thread {thread_id} is not loaded on the daemon", not_loaded=True
            )

    async def apply_model(self, thread_id: str, model: str, effort: str | None = None) -> None:
        self.model_calls.append((thread_id, model, effort))
        if self.model_failures:
            raise ThreadPermissionsError(self.model_failures.pop(0))
        if thread_id not in self.loaded:
            raise ThreadPermissionsError(
                f"thread {thread_id} is not loaded on the daemon", not_loaded=True
            )

    async def server_identity(self) -> str | None:
        return self.identity


class FakeLive:
    """A session-addressed live applier, in memory."""

    note = None

    def __init__(self) -> None:
        self.choices = (PermissionPreset.ASK, PermissionPreset.FULL_ACCESS)
        self.calls: list[tuple[SessionId, PermissionPreset]] = []
        self.failures: list[str] = []
        self.retryable: list[bool] = []

    async def apply(self, session_id: SessionId, preset: PermissionPreset) -> LivePermissionOutcome:
        self.calls.append((session_id, preset))
        if self.failures:
            retryable = self.retryable.pop(0) if self.retryable else True
            return LivePermissionOutcome.refused(self.failures.pop(0), retryable=retryable)
        return LivePermissionOutcome.done()


class FakeBindings:
    """The state half of `PermissionBindings`, in memory, with every write counted."""

    def __init__(self) -> None:
        self.states: dict[SessionId, PermissionState] = {}
        self.writes: list[tuple[str, SessionId]] = []
        self.model_failures: list[tuple[SessionId, str]] = []
        self.applied_times: dict[SessionId, datetime] = {}

    async def applied_at(self, session_id: SessionId) -> datetime | None:
        return self.applied_times.get(session_id)

    def pending(self, session_id: SessionId, preset: PermissionPreset) -> None:
        self.states[session_id] = PermissionState(preset, None, None, None)

    async def state(self, session_id: SessionId) -> PermissionState | None:
        return self.states.get(session_id)

    async def mark_applied(
        self, session_id: SessionId, preset: PermissionPreset, daemon: str
    ) -> bool:
        if self.states[session_id].requested is not preset:
            return False
        self.writes.append(("applied", session_id))
        self.states[session_id] = replace(
            self.states[session_id], applied=preset, daemon=daemon, failure=None
        )
        return True

    async def mark_failed(
        self,
        session_id: SessionId,
        reason: str,
        *,
        requested: PermissionPreset,
        daemon: str | None = None,
    ) -> bool:
        if self.states[session_id].requested is not requested:
            return False
        self.writes.append(("failed", session_id))
        self.states[session_id] = replace(
            self.states[session_id], failure=reason, applied=None, daemon=daemon
        )
        return True

    async def mark_model_failed(
        self, session_id: SessionId, reason: str, *, requested: PermissionPreset
    ) -> bool:
        if session_id not in self.states or self.states[session_id].requested is not requested:
            return False
        self.model_failures.append((session_id, reason))
        self.states[session_id] = replace(
            self.states[session_id], model_decided=True, model_failure=reason
        )
        return True

    async def mark_model_applied(
        self, session_id: SessionId, *, requested: PermissionPreset
    ) -> bool:
        if session_id not in self.states or self.states[session_id].requested is not requested:
            return False
        self.states[session_id] = replace(
            self.states[session_id], model_decided=True, model_failure=None
        )
        return True

    async def mark_model_decided(
        self, session_id: SessionId, *, requested: PermissionPreset
    ) -> bool:
        if session_id not in self.states or self.states[session_id].requested is not requested:
            return False
        self.states[session_id] = replace(self.states[session_id], model_decided=True)
        return True

    async def seed_requested(self, session_id: SessionId, preset: PermissionPreset) -> None:
        self.states[session_id] = PermissionState(preset, None, None, None, model_decided=True)

    async def set_requested(self, session_id: SessionId, preset: PermissionPreset) -> None:
        self.states[session_id] = replace(self.states[session_id], requested=preset, failure=None)

    async def restore_requested(
        self, session_id: SessionId, preset: PermissionPreset, *, replacing: PermissionPreset
    ) -> bool:
        if self.states[session_id].requested is not replacing:
            return False
        self.states[session_id] = replace(
            self.states[session_id],
            requested=preset,
            applied=None,
            daemon=None,
            failure=None,
        )
        return True


class FakeSessionDefault:
    def __init__(self) -> None:
        self.calls: list[tuple[SessionId, str, str | None]] = []
        self.outcomes: list[ModelDefaultOutcome] = []

    async def set_model_default(
        self, session_id: SessionId, model: str, effort: str | None = None
    ) -> ModelDefaultOutcome:
        self.calls.append((session_id, model, effort))
        return self.outcomes.pop(0) if self.outcomes else ModelDefaultOutcome.done()


class Rig:
    def __init__(
        self,
        *records: SessionRecord,
        model_defaults=None,
        session_model_appliers=None,
    ) -> None:
        self.records = list(records)
        self.server = FakeServer()
        self.live = FakeLive()
        self.bindings = FakeBindings()
        self.threads: dict[str, str] = {}
        self.gave_up: set[str] = set()
        self.bound_answers: list[bool] = []
        self.bound_asked: list[tuple[SessionId, ProfileId, bool]] = []
        self.told: list[tuple[SessionId, str]] = []
        self.rollover_successors: set[SessionId] = set()
        self.notify_error: Exception | None = None
        self.resolution: ConversationResolution | None = None
        self.now = START
        self.slept: list[float] = []
        self.apply_pass = PermissionApplyPass(
            self.bindings,
            sessions=self._sessions,
            appliers={str(PROVIDER): self.server},
            live_appliers={str(LIVE_PROVIDER): self.live},
            unbound=self.gave_up.__contains__,
            bound=self._bound,
            notify=self._notify,
            told_elsewhere=self._told_elsewhere,
            now=lambda: self.now,
            sleep=self._sleep,
            resolve_conversation=self._resolve,
            model_defaults=model_defaults,
            session_model_appliers=session_model_appliers,
        )

    async def _resolve(self, session_id: SessionId) -> ConversationResolution:
        if self.resolution is not None:
            return self.resolution
        record = next((item for item in self.records if item.session_id == session_id), None)
        resumed = None if record is None else record.resume_source_id
        thread = resumed or self.threads.get(str(session_id))
        return ConversationResolution(thread=thread)

    async def _notify(self, record: SessionRecord, reason: str) -> None:
        if self.notify_error is not None:
            raise self.notify_error
        self.told.append((record.session_id, reason))

    async def _told_elsewhere(self, session_id: SessionId) -> bool:
        return session_id in self.rollover_successors

    async def _sessions(self) -> Sequence[SessionRecord]:
        return tuple(self.records)

    async def _bound(self, session_id: SessionId, profile_id: ProfileId, *, tell: bool) -> bool:
        self.bound_asked.append((session_id, profile_id, tell))
        return self.bound_answers.pop(0) if self.bound_answers else True

    async def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += timedelta(seconds=seconds)

    async def tick(self, *, seconds: float = RETRY_SECONDS) -> None:
        """One pass, then the clock moves on to the next one."""
        await self.apply_pass.run_once()
        self.now += timedelta(seconds=seconds)


async def test_a_fresh_session_gets_no_call_until_its_thread_is_bound_then_exactly_one() -> None:
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    await rig.tick()
    await rig.tick()
    assert rig.server.calls == [], "nothing names the session's thread yet"

    rig.threads[str(SESSION)] = THREAD
    await rig.tick()
    await rig.tick()
    await rig.tick()

    assert rig.server.calls == [(THREAD, PermissionPreset.ASK)]
    assert rig.bindings.states[SESSION] == PermissionState(
        PermissionPreset.ASK, PermissionPreset.ASK, "daemon-A", None
    )


async def test_no_folder_or_time_rule_picks_a_thread() -> None:
    """A SECOND thread sits loaded on the server in the session's own folder, opened at the same
    moment. It is never applied to: without a trusted mark only the binding or the resume id
    names a thread (DEC-128, DEC-134, DEC-207), and the pass has no way to ask the server what is
    loaded."""
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.FULL_ACCESS)
    assert rig.server.loaded[DECOY] == rig.server.loaded[THREAD]

    await rig.tick()
    rig.threads[str(SESSION)] = THREAD
    await rig.tick()

    assert [thread for thread, _ in rig.server.calls] == [THREAD]
    assert not hasattr(rig.apply_pass, "loaded_threads")


async def test_a_resumed_session_is_applied_through_its_resume_id() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.APPROVE_FOR_ME)
    # A binding for some other thread must not win over the conversation that was resumed.
    rig.threads[str(SESSION)] = DECOY

    await rig.tick()

    assert rig.server.calls == [(THREAD, PermissionPreset.APPROVE_FOR_ME)]


async def test_the_provider_default_gets_no_call_and_counts_as_applied() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.PROVIDER_DEFAULT)

    await rig.tick()

    assert rig.server.calls == []
    assert rig.bindings.writes == []
    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == READY


async def test_a_session_with_no_state_row_is_never_touched() -> None:
    """Launched with flags by an older build: its pane runs off the shared server."""
    rig = Rig(_record(resumed_from=THREAD))

    await rig.tick()

    assert rig.server.calls == []
    assert rig.bindings.writes == []
    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == READY


async def test_a_provider_without_the_capability_is_never_touched() -> None:
    rig = Rig(_record(profile=OTHER, resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    await rig.tick()

    assert rig.server.calls == []
    assert await rig.apply_pass.wait_ready(SESSION, OTHER) == READY


async def test_an_applied_session_is_left_alone_on_later_passes() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    for _ in range(5):
        await rig.tick()

    assert len(rig.server.calls) == 1
    assert rig.bindings.writes == [("applied", SESSION)]


async def test_a_changed_daemon_identity_reapplies_once() -> None:
    """A restarted server has forgotten the setting: the pane is back on the provider default."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    await rig.tick()

    rig.server.identity = "daemon-B"
    await rig.tick()
    await rig.tick()
    await rig.tick()

    assert rig.server.calls == [(THREAD, PermissionPreset.ASK)] * 2
    assert rig.bindings.states[SESSION].daemon == "daemon-B"


async def test_an_unreadable_daemon_identity_does_not_reapply_every_pass() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    await rig.tick()

    rig.server.identity = None
    await rig.tick()
    await rig.tick()

    assert len(rig.server.calls) == 1


async def test_a_failure_retries_once_on_the_next_pass_then_stands_with_its_reason() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.server.failures = ["timed out", "no Codex daemon", "never reached"]

    await rig.tick()
    assert rig.bindings.states[SESSION].failure is None, "one failure is not yet a verdict"
    await rig.tick()
    assert rig.bindings.states[SESSION] == PermissionState(
        PermissionPreset.ASK, None, "daemon-A", "no Codex daemon"
    )

    for _ in range(4):
        await rig.tick()

    assert len(rig.server.calls) == 2, "the failure stands: no third try"
    assert rig.bindings.writes == [("failed", SESSION)]


async def test_the_retry_waits_for_the_next_pass_even_when_a_caller_is_waiting() -> None:
    """A caller polling every SECOND must not spend both tries inside one pass interval: a
    thread that is a moment late on the server would then fail for good."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.server.failures = ["thread is not loaded"]

    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == READY

    assert len(rig.server.calls) == 2
    assert sum(rig.slept) >= RETRY_SECONDS


async def test_a_retry_that_succeeds_leaves_no_failure() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.server.failures = ["timed out"]

    await rig.tick()
    await rig.tick()

    assert rig.bindings.states[SESSION] == PermissionState(
        PermissionPreset.ASK, PermissionPreset.ASK, "daemon-A", None
    )


async def test_a_standing_failure_is_tried_again_when_the_daemon_changes() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.server.failures = ["no Codex daemon", "no Codex daemon"]
    await rig.tick()
    await rig.tick()
    assert rig.bindings.states[SESSION].failure == "no Codex daemon"

    rig.server.identity = "daemon-B"
    await rig.tick()

    assert rig.bindings.states[SESSION] == PermissionState(
        PermissionPreset.ASK, PermissionPreset.ASK, "daemon-B", None
    )


async def test_a_failure_recorded_before_a_restart_of_the_service_stands() -> None:
    """A new pass has no memory of the tries. It must not start them over, or every service
    restart would tell the owner about the same failure again."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.states[SESSION] = PermissionState(PermissionPreset.ASK, None, None, "timed out")

    for _ in range(3):
        await rig.tick()

    assert rig.server.calls == []


async def test_a_new_request_after_a_failure_is_applied() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.server.failures = ["timed out", "timed out"]
    await rig.tick()
    await rig.tick()

    await rig.bindings.set_requested(SESSION, PermissionPreset.FULL_ACCESS)
    await rig.tick()

    assert rig.server.calls[-1] == (THREAD, PermissionPreset.FULL_ACCESS)
    assert rig.bindings.states[SESSION] == PermissionState(
        PermissionPreset.FULL_ACCESS, PermissionPreset.FULL_ACCESS, "daemon-A", None
    )


async def test_a_failure_of_a_preset_the_owner_has_since_replaced_is_not_recorded() -> None:
    """An apply can take seconds. If the owner asks for another preset meanwhile, the old
    preset's failure is not news about the new one, and must not stop the new one being tried."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.server.failures = ["timed out", "timed out"]
    await rig.tick()

    async def the_owner_changes_it() -> None:
        await rig.bindings.set_requested(SESSION, PermissionPreset.FULL_ACCESS)

    rig.server.during_apply = [the_owner_changes_it]
    await rig.tick()

    assert rig.bindings.states[SESSION] == PermissionState(
        PermissionPreset.FULL_ACCESS, None, None, None
    ), "the failure belonged to a request that no longer stands"
    assert rig.bindings.writes == []

    await rig.tick()

    assert rig.server.calls[-1] == (THREAD, PermissionPreset.FULL_ACCESS)
    assert rig.bindings.states[SESSION] == PermissionState(
        PermissionPreset.FULL_ACCESS, PermissionPreset.FULL_ACCESS, "daemon-A", None
    )


async def test_a_binding_that_gave_up_is_not_recorded_against_a_replaced_request() -> None:
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    stale = rig.bindings.states[SESSION]
    await rig.bindings.set_requested(SESSION, PermissionPreset.FULL_ACCESS)

    step = await rig.apply_pass._fail(SESSION, stale, "its thread could not be bound", "daemon-A")

    assert step.value == "waiting"
    assert rig.bindings.states[SESSION].failure is None
    assert rig.apply_pass.tracked == frozenset()


async def test_a_failure_from_before_a_service_restart_is_tried_again_on_a_new_daemon() -> None:
    """The new run learns which daemon the failure stands under on its first look, and tries
    again only once that daemon is another one."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.states[SESSION] = PermissionState(PermissionPreset.ASK, None, None, "timed out")
    await rig.tick()
    await rig.tick()
    assert rig.server.calls == []

    rig.server.identity = "daemon-B"
    await rig.tick()

    assert rig.server.calls == [(THREAD, PermissionPreset.ASK)]
    assert rig.bindings.states[SESSION] == PermissionState(
        PermissionPreset.ASK, PermissionPreset.ASK, "daemon-B", None
    )


async def test_a_failure_keeps_the_daemon_it_happened_under() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.server.failures = ["timed out", "timed out"]
    await rig.tick()
    await rig.tick()

    assert rig.bindings.states[SESSION] == PermissionState(
        PermissionPreset.ASK, None, "daemon-A", "timed out"
    )


async def test_a_failure_from_before_a_joint_restart_is_tried_again_on_the_new_daemon() -> None:
    """Service and daemon restarted together (a reboot): the new run's first look already sees
    the new daemon. The failure names the old one, so it is tried again (release review)."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.states[SESSION] = PermissionState(
        PermissionPreset.ASK, None, "daemon-old", "timed out"
    )

    await rig.tick()

    assert rig.server.calls == [(THREAD, PermissionPreset.ASK)]
    assert rig.bindings.states[SESSION] == PermissionState(
        PermissionPreset.ASK, PermissionPreset.ASK, "daemon-A", None
    )


async def test_a_failure_with_no_daemon_is_tried_again_by_a_later_service_on_the_next_one() -> None:
    """The daemon was killed, so the failure can name none. A service started after the next
    daemon sees only that one, and must not take the failure for one of its own."""
    first = Rig(_record(resumed_from=THREAD))
    first.bindings.pending(SESSION, PermissionPreset.ASK)
    first.server.identity = None
    first.server.failures = ["no Codex daemon", "no Codex daemon"]
    await first.tick()
    await first.tick()
    failed = first.bindings.states[SESSION]
    assert failed.failure == "no Codex daemon"

    later = Rig(_record(resumed_from=THREAD))
    later.bindings.states[SESSION] = failed
    later.server.identity = "daemon-B"
    await later.tick()

    assert later.server.calls == [(THREAD, PermissionPreset.ASK)]
    assert later.bindings.states[SESSION] == PermissionState(
        PermissionPreset.ASK, PermissionPreset.ASK, "daemon-B", None
    )


async def test_an_unreadable_identity_on_the_first_look_does_not_retry_a_standing_failure() -> None:
    """The daemon still starting answers no identity once; the failure names daemon-A, and the
    next look's daemon-A is the same one, so nothing is tried again (v0.70.1 release review)."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.states[SESSION] = PermissionState(
        PermissionPreset.ASK, None, "daemon-A", "timed out"
    )
    rig.server.identity = None
    await rig.tick()
    rig.server.identity = "daemon-A"
    for _ in range(3):
        await rig.tick()

    assert rig.server.calls == []


async def test_a_failure_from_before_a_restart_stands_on_the_same_daemon() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.states[SESSION] = PermissionState(
        PermissionPreset.ASK, None, "daemon-A", "timed out"
    )

    for _ in range(3):
        await rig.tick()

    assert rig.server.calls == []


async def test_a_changed_request_is_applied_over_an_applied_one() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    await rig.tick()

    await rig.bindings.set_requested(SESSION, PermissionPreset.APPROVE_FOR_ME)
    await rig.tick()
    await rig.tick()

    assert rig.server.calls == [
        (THREAD, PermissionPreset.ASK),
        (THREAD, PermissionPreset.APPROVE_FOR_ME),
    ]


async def test_an_ended_session_is_skipped() -> None:
    rig = Rig(_record(state=SessionState.ENDED, resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    await rig.tick()

    assert rig.server.calls == []
    assert rig.bindings.writes == []


async def test_a_session_on_its_trust_dialog_waits() -> None:
    """Its agent has not opened a thread on the server yet, so an apply could only fail."""
    rig = Rig(_record(state=SessionState.UNTRUSTED, resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    await rig.tick()
    assert rig.server.calls == []

    rig.records[0] = _record(resumed_from=THREAD)
    await rig.tick()
    assert len(rig.server.calls) == 1


async def test_a_fresh_session_whose_binding_gave_up_is_recorded_as_failed_without_a_call() -> None:
    """With no thread there is nothing to apply to, and the pane keeps the provider's default.
    That is a failure the owner must hear, not a session left pending for ever."""
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.gave_up.add(str(SESSION))

    await rig.tick()
    await rig.tick()

    assert rig.server.calls == []
    assert rig.bindings.states[SESSION].failure == UNBOUND_REASON
    assert rig.bindings.writes == [("failed", SESSION)]


async def test_one_session_failing_does_not_stop_the_pass_reaching_the_next() -> None:
    rig = Rig(_record(resumed_from="missing-thread"), _record(SECOND, resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.bindings.pending(SECOND, PermissionPreset.FULL_ACCESS)

    await rig.tick()

    assert rig.bindings.states[SECOND].applied is PermissionPreset.FULL_ACCESS


async def test_an_applier_that_raises_something_else_is_a_failure_not_a_dead_pass() -> None:
    class Broken(FakeServer):
        async def apply(
            self, thread_id: str, preset: PermissionPreset, *, writable_roots: tuple = ()
        ) -> None:
            self.calls.append((thread_id, preset))
            raise RuntimeError("a traceback with /home/owner/secret in it")

    rig = Rig(_record(resumed_from=THREAD), _record(SECOND, profile=OTHER, resumed_from=THREAD))
    broken = Broken()
    rig.apply_pass = PermissionApplyPass(
        rig.bindings,
        sessions=rig._sessions,
        appliers={str(PROVIDER): broken},
        resolve_conversation=rig._resolve,
        now=lambda: rig.now,
        sleep=rig._sleep,
    )
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    await rig.tick()
    await rig.tick()

    assert rig.bindings.states[SESSION].failure == "the apply failed unexpectedly"
    assert len(broken.calls) == 2


async def test_wait_ready_is_bound_then_applied() -> None:
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.threads[str(SESSION)] = THREAD

    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == READY
    assert rig.server.calls == [(THREAD, PermissionPreset.ASK)]


async def test_wait_ready_says_unbound_before_it_tries_to_apply() -> None:
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.bound_answers = [False]

    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == Readiness(
        bound=False, unapplied=NOT_IN_TIME_REASON
    )
    assert rig.server.calls == []


async def test_wait_ready_says_unapplied_once_the_failure_stands() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.server.failures = ["timed out", "timed out"]

    held = Readiness(bound=True, unapplied="timed out")
    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == held
    assert rig.bindings.states[SESSION].failure == "timed out"
    # And again, without another try: the failure stands.
    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == held
    assert len(rig.server.calls) == 2


async def test_wait_ready_is_bounded_when_the_session_never_becomes_ready() -> None:
    """Bound by the caller's own check, yet no thread is named: the wait ends, unapplied."""
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == Readiness(
        bound=True, unapplied=NOT_IN_TIME_REASON
    )

    assert rig.server.calls == []
    assert APPLY_PATIENCE_SECONDS <= sum(rig.slept) <= APPLY_PATIENCE_SECONDS + 1.0


async def test_wait_ready_for_an_ended_session_is_unapplied_at_once() -> None:
    rig = Rig(_record(state=SessionState.ENDED, resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == Readiness(
        bound=True, unapplied=ENDED_REASON
    )
    assert rig.slept == []


async def test_wait_ready_never_asks_the_binder_about_a_resumed_session() -> None:
    """A resumed session's thread is the conversation it resumed. It asked for no binding, so
    the binder would call it unbound for ever."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.bound_answers = [False]

    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == READY
    assert rig.bound_asked == []


async def test_wait_ready_finds_the_profile_itself_when_the_caller_has_only_the_session() -> None:
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.threads[str(SESSION)] = THREAD

    assert await rig.apply_pass.wait_ready(SESSION) == READY
    assert rig.bound_asked == [(SESSION, PROVIDER, False)]
    assert await rig.apply_pass.wait_ready(SECOND) == Readiness(unapplied=ENDED_REASON)


async def test_a_binder_that_fails_reads_as_unbound_and_says_nothing_about_permissions() -> None:
    """So a provider that takes no preset still gets its owner's scheduled prompt, as before."""
    rig = Rig(_record(profile=OTHER))

    async def broken(session_id, profile_id, *, tell):
        raise RuntimeError("the store went away")

    rig.apply_pass._bound = broken

    assert await rig.apply_pass.wait_ready(SESSION, OTHER) == Readiness(bound=False)


async def test_an_unbound_session_that_is_owed_nothing_is_only_unbound() -> None:
    """The provider's own default asks for nothing, so its owner's work may still be typed."""
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.PROVIDER_DEFAULT)
    rig.bound_answers = [False]

    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == Readiness(bound=False)


async def test_an_unbound_session_that_is_owed_a_preset_is_unapplied_too_and_says_why() -> None:
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.FULL_ACCESS)
    rig.bound_answers = [False]
    rig.gave_up.add(str(SESSION))

    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER, tell=True) == Readiness(
        bound=False, unapplied=UNBOUND_REASON
    )
    assert rig.bound_asked == [(SESSION, PROVIDER, True)]
    assert rig.slept == [], "one look: the binder has already waited"


async def test_a_session_that_ends_is_forgotten_and_a_reused_key_starts_clean() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.server.failures = ["timed out"]
    await rig.tick()

    rig.records.clear()
    await rig.tick()

    assert rig.apply_pass.tracked == frozenset()


# --- A thread that is not on the server yet is waited for, not failed (Stage 2 gate). ---

LATE = "01a1c7a4-0000-7000-8000-00000000001a"


async def test_a_thread_that_loads_a_little_late_is_applied_and_never_recorded_as_failed() -> None:
    """A resumed pane is RUNNING before its agent has loaded the conversation, and after a
    daemon restart every pane reloads its thread. Neither is a failure: two tries three
    seconds apart would make both permanent."""
    rig = Rig(_record(resumed_from=LATE))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    for _ in range(4):
        await rig.tick()
    assert rig.bindings.states[SESSION] == PermissionState(PermissionPreset.ASK, None, None, None)
    assert rig.told == []

    rig.server.loaded[LATE] = "/srv/project"
    await rig.tick()

    assert rig.bindings.states[SESSION] == PermissionState(
        PermissionPreset.ASK, PermissionPreset.ASK, "daemon-A", None
    )
    assert rig.told == [] and rig.bindings.writes == [("applied", SESSION)]


async def test_a_thread_that_never_loads_is_a_failure_once_the_grace_is_over() -> None:
    rig = Rig(_record(resumed_from=LATE))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    passes = int(LOAD_GRACE_SECONDS // RETRY_SECONDS)

    for _ in range(passes):
        await rig.tick()
    assert rig.bindings.states[SESSION].failure is None, "still inside the grace"

    for _ in range(3):
        await rig.tick()

    reason = f"thread {LATE} is not loaded on the daemon"
    assert rig.bindings.states[SESSION].failure == reason
    assert rig.told == [(SESSION, reason)]
    calls = len(rig.server.calls)
    await rig.tick()
    assert len(rig.server.calls) == calls, "the failure stands: no further try"


async def test_a_caller_waiting_on_a_thread_not_loaded_yet_is_held_without_a_failure() -> None:
    """The caller's patience is shorter than the grace: its work is held, nothing is recorded,
    and the pass keeps waiting for the thread."""
    assert APPLY_PATIENCE_SECONDS < LOAD_GRACE_SECONDS
    rig = Rig(_record(resumed_from=LATE))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == Readiness(
        unapplied=NOT_IN_TIME_REASON
    )
    assert rig.bindings.states[SESSION].failure is None and rig.told == []


async def test_the_tries_are_spaced_while_a_thread_is_not_loaded() -> None:
    rig = Rig(_record(resumed_from=LATE))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    await rig.apply_pass.wait_ready(SESSION, PROVIDER)

    # One a second would be thirty; spaced by the retry gap it is about ten.
    assert len(rig.server.calls) <= APPLY_PATIENCE_SECONDS // RETRY_SECONDS + 1


async def test_a_real_failure_after_a_late_thread_still_gets_its_two_tries() -> None:
    rig = Rig(_record(resumed_from=LATE))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    await rig.tick()
    rig.server.loaded[LATE] = "/srv/project"
    rig.server.failures = ["timed out", "timed out"]

    await rig.tick()
    assert rig.bindings.states[SESSION].failure is None
    await rig.tick()
    assert rig.bindings.states[SESSION].failure == "timed out"


async def test_a_clock_that_steps_back_does_not_block_the_retry() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.server.failures = ["timed out"]
    await rig.tick()

    rig.now -= timedelta(hours=1)
    await rig.tick()
    await rig.tick()

    assert rig.bindings.states[SESSION].applied is PermissionPreset.ASK


# --- One notice for one cause (Stage 2 gate). ---


async def test_preset_owed_is_true_only_for_a_session_asking_for_an_explicit_preset() -> None:
    rig = Rig()
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.bindings.pending(SECOND, PermissionPreset.PROVIDER_DEFAULT)

    assert await preset_owed(rig.bindings, SESSION) is True
    assert await preset_owed(rig.bindings, SECOND) is False
    assert await preset_owed(rig.bindings, SessionId.new()) is False, "no state row"


async def test_the_unbound_reason_says_what_else_follows_from_it() -> None:
    """The binder's own notice is not sent for a session owed a preset, so this one sentence
    carries both facts: no permissions, and handoffs that will refuse."""
    assert UNBOUND_REASON == "its thread could not be bound, so its handoffs will refuse too"


async def test_the_unbound_watch_leaves_a_session_to_the_permission_notice_when_told_so() -> None:
    from remote_agents.application.thread_binding import UnboundWatch
    from remote_agents.ports.thread_binding import PendingBinding

    owed, plain = _record(), _record(SECOND)
    states = {str(owed.session_id): PendingBinding.NONE, str(plain.session_id): PendingBinding.NONE}

    class Bindings:
        def state(self, session_id: str) -> PendingBinding:
            return states[session_id]

    async def sessions():
        return (owed, plain)

    async def told_elsewhere(session_id: SessionId) -> bool:
        return session_id == owed.session_id

    watch = UnboundWatch(Bindings(), sessions, told_elsewhere=told_elsewhere)
    assert await watch.newly_given_up() == ()
    states.update(dict.fromkeys(states, PendingBinding.GAVE_UP))

    assert await watch.newly_given_up() == (plain,)
    assert await watch.newly_given_up() == ()


async def test_a_rollover_past_its_check_no_longer_speaks_for_its_successor() -> None:
    """Only a rollover that has yet to ask about its successor will report the failure. One
    already adopting never asks again, so the notice must not be left to it."""
    from types import SimpleNamespace

    from remote_agents.composition.service import reported_by_its_rollover
    from remote_agents.domain.rollover import RolloverState

    waiting, adopting = SessionId.new(), SessionId.new()

    class Rollovers:
        async def open_rollovers(self):
            return (
                SimpleNamespace(
                    successor_session_id=waiting, state=RolloverState.SUCCESSOR_STARTING
                ),
                SimpleNamespace(successor_session_id=adopting, state=RolloverState.ADOPTING),
                SimpleNamespace(successor_session_id=None, state=RolloverState.REQUESTED),
            )

    told_elsewhere = reported_by_its_rollover(Rollovers())

    assert await told_elsewhere(waiting) is True
    assert await told_elsewhere(adopting) is False
    assert await told_elsewhere(SessionId.new()) is False


# --- Telling the owner (Task 2.4). ---


def test_permissions_notice_names_the_session_and_the_reason_and_no_provider() -> None:
    text = permissions_notice(_record(), "remote-agents", "no Codex daemon")

    assert text == (
        "shared-server-provider in remote-agents #1 could not be given its permissions: "
        "no Codex daemon. It runs on the agent's own configuration, and nothing automatic is "
        "typed into it."
    )


async def test_permission_failure_is_told_once_by_the_pass() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.server.failures = ["timed out", "no Codex daemon"]

    await rig.tick()
    assert rig.told == [], "one failure is retried, not reported"
    for _ in range(4):
        await rig.tick()

    assert rig.told == [(SESSION, "no Codex daemon")]


async def test_permission_failure_seen_while_a_caller_waits_is_told_too() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.server.failures = ["timed out", "timed out"]

    assert (await rig.apply_pass.wait_ready(SESSION, PROVIDER)).unapplied == "timed out"
    await rig.tick()

    assert rig.told == [(SESSION, "timed out")]


async def test_permission_failure_of_an_unbound_session_is_told_with_that_reason() -> None:
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.gave_up.add(str(SESSION))

    await rig.tick()
    await rig.tick()

    assert rig.told == [(SESSION, UNBOUND_REASON)]


async def test_permission_failure_of_a_rollovers_successor_is_left_to_the_rollover() -> None:
    """The rollover ends `permissions-failed` and says so itself: no second notice."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.rollover_successors.add(SESSION)
    rig.server.failures = ["timed out", "timed out"]

    assert (await rig.apply_pass.wait_ready(SESSION, PROVIDER)).unapplied == "timed out"
    await rig.tick()

    assert rig.told == []
    assert rig.bindings.states[SESSION].failure == "timed out", "recorded all the same"


async def test_permission_failure_notice_that_raises_costs_only_the_notice() -> None:
    rig = Rig(_record(resumed_from="missing"), _record(SECOND, resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.bindings.pending(SECOND, PermissionPreset.ASK)
    rig.notify_error = RuntimeError("the bot is away")

    for _ in range(int(LOAD_GRACE_SECONDS // RETRY_SECONDS) + 2):
        await rig.tick()

    assert rig.bindings.states[SESSION].failure is not None
    assert rig.bindings.states[SECOND].applied is PermissionPreset.ASK


async def test_permission_failure_from_before_a_service_restart_is_not_told_again() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.states[SESSION] = PermissionState(PermissionPreset.ASK, None, None, "timed out")

    for _ in range(3):
        await rig.tick()

    assert rig.told == []


async def test_permission_failure_watch_learns_on_its_first_look_then_reports_each_once() -> None:
    """The console is another process and reads the store. A console opened later is not the
    moment to report an old failure, which the bot has said and `doctor` still counts."""
    rig = Rig(_record(), _record(SECOND))
    rig.bindings.states[SESSION] = PermissionState(PermissionPreset.ASK, None, None, "timed out")
    rig.bindings.pending(SECOND, PermissionPreset.ASK)
    watch = PermissionFailureWatch(rig.bindings, rig._sessions)

    assert await watch.newly_failed() == ()

    await rig.bindings.mark_failed(SECOND, "no Codex daemon", requested=PermissionPreset.ASK)
    fresh = await watch.newly_failed()

    assert [(record.session_id, reason) for record, reason in fresh] == [
        (SECOND, "no Codex daemon")
    ]
    assert await watch.newly_failed() == ()


async def test_permission_failure_watch_reports_a_session_that_fails_again_after_it_cleared() -> (
    None
):
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    watch = PermissionFailureWatch(rig.bindings, rig._sessions)
    assert await watch.newly_failed() == ()
    await rig.bindings.mark_failed(SESSION, "timed out", requested=PermissionPreset.ASK)
    assert len(await watch.newly_failed()) == 1

    await rig.bindings.set_requested(SESSION, PermissionPreset.FULL_ACCESS)
    assert await watch.newly_failed() == ()
    await rig.bindings.mark_failed(SESSION, "timed out", requested=PermissionPreset.FULL_ACCESS)

    assert len(await watch.newly_failed()) == 1


def test_permission_failure_or_success_reads_as_one_inspection_line() -> None:
    ask = PermissionPreset.ASK
    default = PermissionPreset.PROVIDER_DEFAULT

    assert permission_state_line(ask, PermissionState(ask, ask, "d", None)) == "applied"
    assert (
        permission_state_line(ask, PermissionState(ask, None, None, "no Codex daemon"))
        == "not applied: no Codex daemon"
    )
    # A re-apply that failed after a daemon restart: what the pane had is gone.
    assert (
        permission_state_line(ask, PermissionState(ask, ask, "d", "timed out"))
        == "not applied: timed out"
    )
    assert permission_state_line(ask, PermissionState(ask, None, None, None)) == "not applied yet"
    assert (
        permission_state_line(default, PermissionState(default, None, None, None))
        == "nothing to apply"
    )
    assert permission_state_line(ask, None) == "not known until changed"
    # Launched before this version with no flag at all: it is on the daemon already.
    assert permission_state_line(default, None) is None
    # No snapshot either: nothing is known about how it was launched.
    assert permission_state_line(None, None) is None


async def test_a_thread_addressed_provider_keeps_its_thread_path_when_both_are_declared() -> None:
    rig = Rig(_record(profile=PROVIDER))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.apply_pass = PermissionApplyPass(
        rig.bindings,
        sessions=rig._sessions,
        appliers={str(PROVIDER): rig.server},
        live_appliers={str(PROVIDER): rig.live},
        notify=rig._notify,
        resolve_conversation=rig._resolve,
    )
    rig.threads[str(SESSION)] = THREAD

    await rig.tick()

    assert str(PROVIDER) not in rig.apply_pass._live_appliers
    assert rig.server.calls == [(THREAD, PermissionPreset.ASK)]
    assert rig.live.calls == []


async def test_a_session_addressed_change_is_handed_once_and_stored() -> None:
    rig = Rig(_record(profile=LIVE_PROVIDER))
    rig.bindings.pending(SESSION, PermissionPreset.FULL_ACCESS)

    await rig.tick()
    await rig.tick()
    await rig.tick()

    assert rig.server.calls == []
    assert rig.live.calls == [(SESSION, PermissionPreset.FULL_ACCESS)]
    assert rig.bindings.states[SESSION] == PermissionState(
        PermissionPreset.FULL_ACCESS, PermissionPreset.FULL_ACCESS, "", None
    )


async def test_a_failed_session_addressed_change_is_kept_shown_and_retried() -> None:
    rig = Rig(_record(profile=LIVE_PROVIDER))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.live.failures = ["the pane is busy", "the pane is busy"]

    await rig.tick()
    assert rig.bindings.states[SESSION].failure is None and rig.told == [], "one brief refusal"
    await rig.tick()
    state = rig.bindings.states[SESSION]
    assert (state.requested, state.applied, state.failure) == (
        PermissionPreset.ASK,
        None,
        "the pane is busy",
    )
    assert permission_state_line(PermissionPreset.ASK, state) == "not applied: the pane is busy"
    assert rig.told == [(SESSION, "the pane is busy")]

    await rig.tick()
    assert rig.live.calls == [(SESSION, PermissionPreset.ASK)] * 3
    state = rig.bindings.states[SESSION]
    assert (state.applied, state.failure) == (PermissionPreset.ASK, None)


async def test_a_permanent_session_addressed_refusal_is_not_retried_until_a_new_pick() -> None:
    rig = Rig(_record(profile=LIVE_PROVIDER))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.live.failures = ["the session rules were refused (status 400)"]
    rig.live.retryable = [False]

    await rig.tick()
    assert rig.bindings.states[SESSION].failure == ("the session rules were refused (status 400)")
    await rig.tick()
    assert rig.live.calls == [(SESSION, PermissionPreset.ASK)]

    rig.bindings.pending(SESSION, PermissionPreset.FULL_ACCESS)
    await rig.tick()
    assert rig.live.calls == [
        (SESSION, PermissionPreset.ASK),
        (SESSION, PermissionPreset.FULL_ACCESS),
    ]


def test_a_session_addressed_failure_is_held_with_its_reason() -> None:
    state = PermissionState(PermissionPreset.ASK, None, None, "the pane is busy")
    assert permission_state_line(PermissionPreset.ASK, state) == "not applied: the pane is busy"
    assert (
        permission_state_line(
            PermissionPreset.ASK, state, agent_label="OpenCode", retries_failure=True
        )
        == "OpenCode permissions change is held: the pane is busy"
    )
    moved = PermissionState(PermissionPreset.FULL_ACCESS, None, None, "the pane is busy")
    assert (
        permission_state_line(
            PermissionPreset.ASK, moved, agent_label="OpenCode", retries_failure=True
        )
        == "requested Full access; OpenCode permissions change is held: the pane is busy"
    )
    notice = permissions_notice(_record(), "orchard", "the pane is busy", held=True)
    assert notice == (
        "shared-server-provider in orchard #1 permissions change is held: the pane is busy. "
        "It keeps its current mode."
    )


# --- The pass as `serve` builds it: over the real binding store and the real state rows. ---


class Service:
    """`build_permission_apply_pass` over a real store, with the provider's server faked."""

    def __init__(self, tmp_path) -> None:
        from remote_agents.adapters.agents.registry import provider_descriptors
        from remote_agents.adapters.agents.thread_binding import FileThreadBindings
        from remote_agents.adapters.sqlite.database import open_database
        from remote_agents.adapters.sqlite.migrations import MIGRATIONS
        from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
        from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
        from remote_agents.composition.service import build_permission_apply_pass

        self.spool = tmp_path / "activity"
        self.connection = open_database(tmp_path / "state.sqlite3", migrations=MIGRATIONS)
        self.store = SQLiteSessionStore(self.connection)
        self.state = SQLitePermissionBindings(self.connection)
        self.files = FileThreadBindings(self.spool)
        self.server = FakeServer()
        self.apply_pass = build_permission_apply_pass(
            store=self.store,
            descriptors=provider_descriptors(),
            activity_directory=self.spool,
            connection=self.connection,
        )
        assert list(self.apply_pass._appliers) == ["codex"]
        # The one seam: nothing below `tests/live` reaches the host's own daemon.
        self.apply_pass._appliers["codex"] = self.server

    async def launch(self, preset: PermissionPreset) -> SessionRecord:
        from remote_agents.adapters.agents.hook_identity import (
            RosterEntry,
            roster_path,
            write_roster,
        )

        record = _record(profile=ProfileId("codex"))
        await self.store.save(record, permissions=preset)
        write_roster(
            roster_path(self.spool, "codex"),
            [RosterEntry(str(record.session_id), "/srv/project", record.created_at)],
        )
        self.files.request(str(record.session_id))
        return record

    def bind(self, thread: str = THREAD) -> None:
        from remote_agents.adapters.agents.thread_binding import consume_nonce

        nonce = self.files.mint(str(SESSION))
        assert consume_nonce(self.spool, str(SESSION), nonce, thread) is None


async def test_serve_applies_to_the_thread_the_binding_names_and_only_once_bound(tmp_path) -> None:
    service = Service(tmp_path)
    await service.launch(PermissionPreset.ASK)

    await service.apply_pass.run_once()
    assert service.server.calls == [], "wanted, not yet bound"

    service.bind()
    await service.apply_pass.run_once()
    await service.apply_pass.run_once()

    assert service.server.calls == [(THREAD, PermissionPreset.ASK)]
    state = await service.state.state(SESSION)
    assert (state.applied, state.daemon, state.failure) == (PermissionPreset.ASK, "daemon-A", None)


async def test_serve_does_not_apply_to_a_thread_the_sessions_own_mark_vetoes(tmp_path) -> None:
    """The thread file names the session, but the pane has since reported another thread. The
    binder would not call that bound, so a policy is not sent to it either."""
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks

    service = Service(tmp_path)
    await service.launch(PermissionPreset.FULL_ACCESS)
    service.bind()
    FileConversationMarks(service.spool).record(str(SESSION), "another-thread")
    assert not service.files.names(str(SESSION), "codex"), "the veto is the required control"

    await service.apply_pass.run_once()

    assert service.server.calls == []
    assert (await service.state.state(SESSION)).failure is None


async def test_serve_records_a_binding_that_gave_up_as_a_failure(tmp_path) -> None:
    service = Service(tmp_path)
    await service.launch(PermissionPreset.ASK)
    service.files.give_up(str(SESSION))

    await service.apply_pass.run_once()

    assert service.server.calls == []
    assert (await service.state.state(SESSION)).failure == UNBOUND_REASON


# --- Everything that types on its own waits for the apply (OD-2). ---

UNAPPLIED = Readiness(unapplied="timed out")


def _answers(readiness: Readiness | Exception):
    """A `ready` that answers `readiness`, taking the session and, where given, its profile."""

    async def ready(session_id, profile_id=None):
        if isinstance(readiness, Exception):
            raise readiness
        return readiness

    return ready


async def _drive_rollover(readiness, tmp_path) -> list:
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore

    from .test_rollover_binding import _gate
    from .test_rollover_pass import Rig as RolloverRig

    rig = RolloverRig(SQLiteRolloverStore(open_database(tmp_path / "rollover.sqlite3")))
    _gate(rig, _answers(readiness))
    rig.ready()
    await rig.run(passes=3)
    return rig.sends


async def _drive_schedule(readiness, tmp_path) -> list:
    from .test_schedule_pass import FIRE, MemoryScheduleStore, _run, _schedule
    from .test_schedule_pass import Rig as ScheduleRig

    rig = ScheduleRig(ready=_answers(readiness))
    await _run(MemoryScheduleStore(_schedule()), rig, FIRE)
    return rig.sends


async def _drive_restart_nudge(readiness, tmp_path) -> list:
    from remote_agents.application.interrupted_resume import (
        NUDGING,
        InterruptedResumePass,
        ResumeReport,
    )
    from remote_agents.ports.terminal import PromptDelivery, PromptOutcome

    sends: list = []
    recorded: dict[str, str] = {}

    class Outcomes:
        async def record(self, session: str, outcome: str, *, decided_at) -> bool:
            recorded[session] = outcome
            return True

    async def send(session_id, text):
        sends.append((session_id, text))
        return PromptDelivery(PromptOutcome.SENT)

    async def unused(*_args, **_kwargs):
        raise AssertionError("the nudge step calls nothing else")

    restart = InterruptedResumePass(
        Outcomes(),
        resume=unused,
        folder_of=unused,
        key_claimed=unused,
        send=send,
        ready=_answers(readiness),
        now=lambda: START,
    )
    old = _record(SECOND, state=SessionState.ENDED)
    report = await restart._nudged(
        ResumeReport(old, f"{NUDGING}:{SESSION}", SESSION, True), stopping=False
    )
    assert recorded[str(SECOND)] == report.outcome
    if not sends:
        assert report.outcome == f"resumed:{SESSION}; not nudged:{PERMISSIONS_HELD}"
    return sends


async def _drive_limit_nudge(readiness, tmp_path) -> list:
    from remote_agents.application.limit_resume import LimitResume, NotResumed
    from remote_agents.ports.limit_stop_outcomes import LimitStop
    from remote_agents.ports.terminal import PromptDelivery, PromptOutcome

    sends: list = []

    async def send(session_id, text):
        sends.append((session_id, text))
        return PromptDelivery(PromptOutcome.SENT)

    async def yes(*_args) -> bool:
        return True

    resume = LimitResume(send=send, enabled=yes, settled=yes, amend=yes, ready=_answers(readiness))
    stop = LimitStop(str(SESSION), START, None, START.isoformat())  # type: ignore[arg-type]
    verdict = await resume.nudge(stop)
    if not sends:
        assert verdict.reason is NotResumed.PERMISSIONS
        assert (await resume.nudge(stop)) == verdict, "given up for this stop, not tried again"
    return sends


#: Every application module that is handed a way to type into a pane, and what it is.
#: A driver types through the module's own pass; the others say why they need no gate.
AUTOMATIC_TYPERS = {
    "rollover.py": _drive_rollover,
    "schedules.py": _drive_schedule,
    "interrupted_resume.py": _drive_restart_nudge,
    "limit_resume.py": _drive_limit_nudge,
}
NOT_AUTOMATIC_WORK = {
    "prompt_relay.py": "the owner's own message, relayed when they send it",
    "thread_binding.py": "the binding line, which the apply itself waits on",
    "thread_rebinding.py": "the same line, asked again; the apply waits on its answer",
    "prompt_delivery.py": "reads what a send came to, and sends nothing",
    "message_delivery.py": "carries what each of these hands it, once that one let it go",
    "backend.py": "holds that chooser as a field, and sends nothing",
}


def _modules_that_can_type() -> set[str]:
    import re
    from pathlib import Path

    import remote_agents.application as application

    typing = re.compile(
        r"\b(PromptDelivery|MessageDelivery|message_delivery|send_prompt|send_binding_line)\b"
    )
    return {
        path.name
        for path in Path(application.__file__).parent.rglob("*.py")
        if typing.search(path.read_text(encoding="utf-8"))
    }


async def test_every_automatic_typer_is_held_until_permissions_are_applied(tmp_path) -> None:
    """Enumerated from the source, so a new module that can type is red until it is listed,
    and a listed one is driven for real: nothing typed while the preset is not applied, or
    while that cannot be told; typed once it is."""
    found = _modules_that_can_type()
    assert found, "the enumeration found nothing, so it proves nothing"
    assert found == set(AUTOMATIC_TYPERS) | set(NOT_AUTOMATIC_WORK), (
        "a module that can type into a pane is neither held behind wait_ready nor explained"
    )

    for index, (module, drive) in enumerate(AUTOMATIC_TYPERS.items()):
        for held in (UNAPPLIED, Readiness(bound=False, unapplied=UNBOUND_REASON), RuntimeError()):
            folder = tmp_path / f"{index}-held-{type(held).__name__}-{getattr(held, 'bound', 0)}"
            folder.mkdir()
            assert await drive(held, folder) == [], f"{module} typed into an unapplied session"
        folder = tmp_path / f"{index}-ready"
        folder.mkdir()
        assert len(await drive(READY, folder)) == 1, f"{module} typed nothing when ready"


async def test_serve_tells_a_failed_binding_once_through_the_permission_notice(tmp_path) -> None:
    """The binder gives up and the pass records why the preset cannot be applied. That is one
    cause, so the binder leaves the telling to the permission notice when a preset is owed."""
    from types import SimpleNamespace

    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.composition.service import build_thread_binder

    service = Service(tmp_path)
    await service.launch(PermissionPreset.ASK)
    binder = build_thread_binder(
        store=service.store,
        terminal=SimpleNamespace(send_binding_line=None, pane_idle=None),
        descriptors=provider_descriptors(),
        activity_directory=service.spool,
        connection=service.connection,
    )

    assert await binder._told_elsewhere(SESSION) is True
    service.connection.execute("UPDATE session_permission_state SET requested = 'provider_default'")
    service.connection.commit()
    assert await binder._told_elsewhere(SESSION) is False, "owed nothing: the binder speaks"


async def test_a_preset_asked_for_during_an_apply_is_applied_next_not_read_as_confirmed() -> None:
    """The owner changed the preset while the launch's apply was in flight. The confirmation
    that comes back is for the old one: it is refused, and the next pass applies the new one."""
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.threads[str(SESSION)] = THREAD

    async def change_meanwhile() -> None:
        await rig.bindings.set_requested(SESSION, PermissionPreset.FULL_ACCESS)

    rig.server.during_apply.append(change_meanwhile)
    await rig.tick()
    state = await rig.bindings.state(SESSION)
    assert (state.requested, state.applied) == (PermissionPreset.FULL_ACCESS, None)

    await rig.tick()
    assert rig.server.calls == [
        (THREAD, PermissionPreset.ASK),
        (THREAD, PermissionPreset.FULL_ACCESS),
    ]
    assert (await rig.bindings.state(SESSION)).applied is PermissionPreset.FULL_ACCESS


async def test_wait_ready_is_not_satisfied_by_a_confirmation_of_a_replaced_preset() -> None:
    """Automatic work waits for the preset the session asks for now, not the one an apply in
    flight was confirming when the owner changed it."""
    rig = Rig(_record())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.threads[str(SESSION)] = THREAD

    async def change_meanwhile() -> None:
        await rig.bindings.set_requested(SESSION, PermissionPreset.FULL_ACCESS)

    rig.server.during_apply.append(change_meanwhile)
    readiness = await rig.apply_pass.wait_ready(SESSION)
    assert readiness.unapplied is None
    assert rig.server.calls[-1] == (THREAD, PermissionPreset.FULL_ACCESS)


def test_inspection_names_the_mode_a_live_change_moved_the_session_to() -> None:
    ask, full = PermissionPreset.ASK, PermissionPreset.FULL_ACCESS
    assert permission_state_line(ask, PermissionState(full, full, "d", None)) == (
        "now Full access; applied"
    )
    assert permission_state_line(ask, PermissionState(full, None, None, None)) == (
        "now Full access; not applied yet"
    )
    assert permission_state_line(ask, PermissionState(ask, ask, "d", None)) == "applied"


async def test_a_trusted_mark_on_a_new_thread_is_given_the_preset_once() -> None:
    """/new in the pane loses the old thread's settings: the pass applies to the marked
    thread once, even though the row still says the requested preset was applied."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.FULL_ACCESS)
    await rig.tick()
    assert rig.server.calls == [(THREAD, PermissionPreset.FULL_ACCESS)]
    assert rig.bindings.states[SESSION].applied is PermissionPreset.FULL_ACCESS

    # The pane now runs DECOY; the mark is trusted and names it.
    rig.resolution = ConversationResolution(thread=DECOY)
    await rig.tick()
    await rig.tick()
    await rig.tick()

    assert rig.server.calls == [
        (THREAD, PermissionPreset.FULL_ACCESS),
        (DECOY, PermissionPreset.FULL_ACCESS),
    ]
    assert rig.bindings.states[SESSION].applied is PermissionPreset.FULL_ACCESS
    assert rig.bindings.writes == [("applied", SESSION), ("applied", SESSION)]


async def test_a_mark_that_cannot_be_trusted_sets_nothing_and_says_why_on_the_page() -> None:
    reason = f"{UNTRUSTED_CONVERSATION_PREFIX}: 2 sessions of this agent share its folder"
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.resolution = ConversationResolution(refusal=reason)

    await rig.tick()
    await rig.tick()
    await rig.tick()

    assert rig.server.calls == [], (
        "a mark that cannot be trusted is never applied to another thread"
    )
    assert rig.bindings.states[SESSION].failure == reason
    assert rig.told == [(SESSION, reason)], "the page says why, once"


async def test_a_refused_mark_is_applied_once_its_bounds_hold_again() -> None:
    reason = f"{UNTRUSTED_CONVERSATION_PREFIX}: 2 sessions of this agent share its folder"
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.resolution = ConversationResolution(refusal=reason)
    await rig.tick()
    assert rig.server.calls == []
    assert rig.bindings.states[SESSION].failure == reason

    rig.resolution = ConversationResolution(thread=DECOY)
    await rig.tick()
    await rig.tick()

    assert rig.server.calls == [(DECOY, PermissionPreset.ASK)]
    assert rig.bindings.states[SESSION].failure is None


async def test_a_trusted_mark_naming_the_applied_thread_is_applied_once() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.resolution = ConversationResolution(thread=THREAD)
    for _ in range(4):
        await rig.tick()
    assert rig.server.calls == [(THREAD, PermissionPreset.ASK)]


async def test_a_restarted_pass_leaves_a_mark_written_before_the_last_apply_alone() -> None:
    """After a service restart the in-process memory is gone; the row's apply time says the
    mark's thread was already given the preset."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.states[SESSION] = PermissionState(
        PermissionPreset.ASK, PermissionPreset.ASK, "daemon-A", None
    )
    rig.bindings.applied_times[SESSION] = START
    rig.resolution = ConversationResolution(thread=THREAD, proven_at=START - timedelta(seconds=30))
    await rig.tick()
    await rig.tick()
    assert rig.server.calls == []
    assert rig.bindings.writes == []


async def test_a_mark_written_after_the_last_apply_is_given_the_preset_after_a_restart() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.states[SESSION] = PermissionState(
        PermissionPreset.ASK, PermissionPreset.ASK, "daemon-A", None
    )
    rig.bindings.applied_times[SESSION] = START
    rig.resolution = ConversationResolution(thread=DECOY, proven_at=START + timedelta(seconds=30))
    await rig.tick()
    await rig.tick()
    assert rig.server.calls == [(DECOY, PermissionPreset.ASK)]
    assert rig.bindings.states[SESSION].applied is PermissionPreset.ASK


async def test_a_pane_still_to_be_asked_waits_and_records_no_failure() -> None:
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    await rig.tick()
    rig.resolution = ConversationResolution(thread=THREAD, pending=CONVERSATION_PENDING)
    for _ in range(4):
        await rig.tick()
    assert (await rig.apply_pass.wait_ready(SESSION)).unapplied is not None, "nothing automatic"
    assert rig.server.calls == [(THREAD, PermissionPreset.ASK)]
    assert rig.bindings.states[SESSION].failure is None and rig.told == []

    rig.resolution = ConversationResolution(thread=DECOY, proven_at=rig.now)
    await rig.tick()
    await rig.tick()
    assert rig.server.calls[1:] == [(DECOY, PermissionPreset.ASK)]


@pytest.mark.parametrize("prefix", CONVERSATION_REFUSALS)
async def test_a_refusal_an_earlier_run_recorded_is_checked_again(prefix: str) -> None:
    """What 0.105.0 stored for two sessions in one folder clears after the upgrade."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.states[SESSION] = PermissionState(
        PermissionPreset.ASK, None, "daemon-A", f"{prefix}: 2 sessions share its folder"
    )
    await rig.tick()
    assert rig.server.calls == [(THREAD, PermissionPreset.ASK)]
    assert rig.bindings.states[SESSION].failure is None


def test_the_page_says_what_the_permissions_wait_for() -> None:
    ask, full = PermissionPreset.ASK, PermissionPreset.FULL_ACCESS
    waits = PermissionState(ask, ask, "d", None, awaiting=CONVERSATION_PENDING)
    assert permission_state_line(ask, waits) == CONVERSATION_PENDING
    assert "empty, idle pane" in CONVERSATION_PENDING
    assert permission_state_line(full, waits) == f"now Ask me; {CONVERSATION_PENDING}"
    refused = replace(waits, model_failure="no such model")
    assert permission_state_line(ask, refused) == (
        f"default model refused: no such model; {CONVERSATION_PENDING}"
    )


async def test_a_default_preset_with_an_untrusted_mark_says_on_the_page_to_act_in_the_pane() -> (
    None
):
    """The controls are not offered; the session's page says why and where to act."""
    rig = Rig(_record(resumed_from=THREAD))
    rig.bindings.pending(SESSION, PermissionPreset.PROVIDER_DEFAULT)
    reason = f"{UNTRUSTED_CONVERSATION_PREFIX}: 2 sessions of this agent share its folder"
    rig.resolution = ConversationResolution(refusal=reason)

    await rig.tick()

    state = rig.bindings.states[SESSION]
    assert state.failure == reason
    line = permission_state_line(PermissionPreset.PROVIDER_DEFAULT, state)
    assert line is not None and "act in the pane" in line
    assert "its conversation mark cannot be trusted" in line

    rig.resolution = ConversationResolution(thread=THREAD)
    await rig.tick()
    state = rig.bindings.states[SESSION]
    assert state.failure is None
    assert permission_state_line(PermissionPreset.PROVIDER_DEFAULT, state) == "nothing to apply"


# --- A default model and effort for a fresh session on a `told after launch` agent ----------


def _default(model: str = "second-model", effort: str | None = "high"):
    async def resolved(_profile):
        return ModelDefault(model, effort)

    return resolved


async def test_a_fresh_threaded_session_gets_its_default_model_once_after_binding() -> None:
    rig = Rig(_record(), model_defaults=_default())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    await rig.tick()
    assert rig.server.model_calls == [], "nothing names the thread yet"

    rig.threads[str(SESSION)] = THREAD
    await rig.tick()
    await rig.tick()
    await rig.tick()

    assert rig.server.model_calls == [(THREAD, "second-model", "high")]
    assert len(rig.server.calls) == 1, "the permission update and the default are separate"


async def test_a_resumed_threaded_session_is_not_given_the_default_model() -> None:
    rig = Rig(_record(resumed_from=THREAD), model_defaults=_default())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    await rig.tick()
    await rig.tick()

    assert rig.server.calls == [(THREAD, PermissionPreset.ASK)]
    assert rig.server.model_calls == []


async def test_a_provider_default_with_a_default_model_sends_the_model_and_marks_applied() -> None:
    rig = Rig(_record(), model_defaults=_default())
    rig.bindings.pending(SESSION, PermissionPreset.PROVIDER_DEFAULT)

    await rig.tick()
    assert rig.server.model_calls == []

    rig.threads[str(SESSION)] = THREAD
    await rig.tick()
    await rig.tick()

    assert rig.server.model_calls == [(THREAD, "second-model", "high")]
    assert rig.bindings.states[SESSION].model_decided is True
    assert rig.bindings.states[SESSION].applied is None


async def test_a_refused_default_model_is_kept_on_the_page_and_never_retried_in_a_loop() -> None:
    rig = Rig(_record(), model_defaults=_default())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.threads[str(SESSION)] = THREAD
    rig.server.model_failures = ["unknown model", "unknown model", "unknown model"]

    await rig.tick()
    assert rig.bindings.states[SESSION].failure is None
    await rig.tick()

    state = rig.bindings.states[SESSION]
    assert (state.failure, state.model_failure) == (None, "unknown model")
    assert rig.server.model_calls == [(THREAD, "second-model", "high")] * 2
    for _ in range(4):
        await rig.tick()
    assert len(rig.server.model_calls) == 2, "the refusal stands"
    assert rig.told == [], "a refused default model is not a permissions failure notice"
    assert permission_state_line(PermissionPreset.ASK, state) == (
        "default model refused: unknown model; permissions applied"
    )
    assert "could not be given its default model: unknown model" in permissions_notice(
        _record(), "orchard", f"{MODEL_DEFAULT_FAILURE_PREFIX}{state.model_failure}"
    )


async def test_a_prompt_is_not_typed_during_the_retry_gap_of_a_default_model() -> None:
    for preset in (PermissionPreset.ASK, PermissionPreset.PROVIDER_DEFAULT):
        rig = Rig(_record(), model_defaults=_default())
        rig.bindings.pending(SESSION, preset)
        rig.threads[str(SESSION)] = THREAD
        rig.server.model_failures = ["timed out"]
        await rig.tick(seconds=1)

        assert await rig.apply_pass.wait_ready(SESSION, PROVIDER) == READY
        assert rig.bindings.states[SESSION].model_decided is True, "ready before the model was set"
        assert len(rig.server.model_calls) == 2


async def _refused_model(preset: PermissionPreset = PermissionPreset.ASK) -> Rig:
    rig = Rig(_record(), model_defaults=_default())
    rig.bindings.pending(SESSION, preset)
    rig.threads[str(SESSION)] = THREAD
    rig.server.model_failures = ["unknown model", "unknown model"]
    await rig.tick()
    await rig.tick()
    assert rig.bindings.states[SESSION].model_failure == "unknown model"
    rig.server.calls.clear()
    return rig


async def test_permissions_are_still_applied_after_a_refused_default_model() -> None:
    ask, full = PermissionPreset.ASK, PermissionPreset.FULL_ACCESS

    changed = await _refused_model()
    await changed.bindings.set_requested(SESSION, full)
    await changed.tick()
    assert changed.server.calls == [(THREAD, full)]

    restarted = await _refused_model()
    restarted.server.identity = "daemon-B"
    await restarted.tick()
    await restarted.tick()
    assert restarted.server.calls == [(THREAD, ask)], "a new daemon has forgotten the preset"

    for rig in (changed, restarted):
        state = rig.bindings.states[SESSION]
        assert state.applied is state.requested
        assert state.model_failure == "unknown model", "the page still names the refused model"
        assert "default model refused: unknown model" in permission_state_line(ask, state)
        assert len(rig.server.model_calls) == 2, "and it is not tried again"


async def test_a_refused_default_model_and_a_later_permission_failure_are_both_said() -> None:
    rig = await _refused_model()
    watch = PermissionFailureWatch(rig.bindings, rig._sessions)
    assert await watch.newly_failed() == ()
    await rig.bindings.set_requested(SESSION, PermissionPreset.FULL_ACCESS)
    rig.server.failures = ["no Codex daemon", "no Codex daemon"]
    await rig.tick()
    await rig.tick()

    state = rig.bindings.states[SESSION]
    assert permission_state_line(PermissionPreset.FULL_ACCESS, state) == (
        "default model refused: unknown model; not applied: no Codex daemon"
    )
    assert [reason for _, reason in await watch.newly_failed()] == ["no Codex daemon"]
    assert (await rig.apply_pass.wait_ready(SESSION, PROVIDER)).unapplied == "no Codex daemon"


async def test_a_permission_change_follows_a_refused_model_on_a_session_addressed_agent() -> None:
    default = FakeSessionDefault()
    default.outcomes = [ModelDefaultOutcome.refused("bad model")]
    rig = _live_rig(_record(profile=LIVE_PROVIDER), session_default=default)
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    await rig.tick()

    await rig.bindings.set_requested(SESSION, PermissionPreset.FULL_ACCESS)
    await rig.tick()

    assert rig.live.calls[-1] == (SESSION, PermissionPreset.FULL_ACCESS)
    state = rig.bindings.states[SESSION]
    assert (state.applied, state.model_failure) == (PermissionPreset.FULL_ACCESS, "bad model")


def _live_rig(*records: SessionRecord, session_default=None, model_defaults=_default()):
    rig = Rig(
        *records,
        model_defaults=model_defaults,
        session_model_appliers={str(LIVE_PROVIDER): session_default},
    )
    return rig


async def test_a_fresh_session_addressed_agent_gets_its_default_model_once_after_permissions() -> (
    None
):
    default = FakeSessionDefault()
    rig = _live_rig(_record(profile=LIVE_PROVIDER), session_default=default)
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    await rig.tick()
    await rig.tick()
    await rig.tick()

    assert rig.live.calls == [(SESSION, PermissionPreset.ASK)]
    assert default.calls == [(SESSION, "second-model", "high")]
    state = rig.bindings.states[SESSION]
    assert (state.applied, state.failure) == (PermissionPreset.ASK, None)


async def test_a_resumed_session_addressed_agent_is_not_given_the_default_model() -> None:
    default = FakeSessionDefault()
    rig = _live_rig(_record(profile=LIVE_PROVIDER, resumed_from=THREAD), session_default=default)
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    await rig.tick()
    await rig.tick()

    assert rig.live.calls == [(SESSION, PermissionPreset.ASK)]
    assert default.calls == []


async def test_a_session_addressed_agents_default_model_is_sent_for_its_own_configuration() -> None:
    default = FakeSessionDefault()
    rig = _live_rig(_record(profile=LIVE_PROVIDER), session_default=default)
    rig.bindings.pending(SESSION, PermissionPreset.PROVIDER_DEFAULT)

    await rig.tick()
    await rig.tick()

    assert default.calls == [(SESSION, "second-model", "high")]
    assert rig.live.calls == []


async def test_a_refused_session_addressed_default_is_kept_and_not_retried() -> None:
    default = FakeSessionDefault()
    default.outcomes = [ModelDefaultOutcome.refused("bad model")]
    rig = _live_rig(_record(profile=LIVE_PROVIDER), session_default=default)
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    await rig.tick()
    state = rig.bindings.states[SESSION]
    assert (state.failure, state.model_failure) == (None, "bad model")
    assert state.applied is PermissionPreset.ASK
    assert await rig.apply_pass.wait_ready(SESSION, LIVE_PROVIDER) == READY
    for _ in range(4):
        await rig.tick()
    assert default.calls == [(SESSION, "second-model", "high")]
    assert rig.live.calls == [(SESSION, PermissionPreset.ASK)]


async def test_an_agent_with_no_default_model_declared_sends_nothing() -> None:
    async def no_default(_profile):
        return None

    rig = Rig(_record(), model_defaults=no_default)
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.threads[str(SESSION)] = THREAD

    await rig.tick()
    await rig.tick()

    assert rig.server.model_calls == []
    assert rig.bindings.states[SESSION].applied is PermissionPreset.ASK


async def test_a_transient_session_default_refusal_is_retried_then_applied() -> None:
    default = FakeSessionDefault()
    default.outcomes = [
        ModelDefaultOutcome.refused("its session is not on the server yet", retryable=True),
        ModelDefaultOutcome.done(),
    ]
    rig = _live_rig(_record(profile=LIVE_PROVIDER), session_default=default)
    rig.bindings.pending(SESSION, PermissionPreset.ASK)

    await rig.tick()
    assert rig.bindings.states[SESSION].failure is None
    await rig.tick()
    state = rig.bindings.states[SESSION]
    assert (state.model_decided, state.failure) == (True, None)
    assert default.calls == [(SESSION, "second-model", "high")] * 2


async def test_a_resolver_is_not_consulted_again_after_the_default_was_sent() -> None:
    calls = 0

    async def counted(_profile):
        nonlocal calls
        calls += 1
        return ModelDefault("second-model", "high")

    rig = Rig(_record(), model_defaults=counted)
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.threads[str(SESSION)] = THREAD

    await rig.tick()
    await rig.tick()
    await rig.tick()

    assert calls == 1
    assert rig.server.model_calls == [(THREAD, "second-model", "high")]


async def test_a_sent_default_model_is_not_sent_again_after_a_pass_restart() -> None:
    rig = Rig(_record(), model_defaults=_default())
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.threads[str(SESSION)] = THREAD
    await rig.tick()
    assert rig.server.model_calls == [(THREAD, "second-model", "high")]

    rig.apply_pass = PermissionApplyPass(
        rig.bindings,
        sessions=rig._sessions,
        appliers={str(PROVIDER): rig.server},
        resolve_conversation=rig._resolve,
        model_defaults=_default(),
    )
    await rig.tick()
    assert rig.server.model_calls == [(THREAD, "second-model", "high")]

    live_default = FakeSessionDefault()
    live = _live_rig(_record(SESSION, profile=LIVE_PROVIDER), session_default=live_default)
    live.bindings.pending(SESSION, PermissionPreset.ASK)
    await live.tick()
    assert len(live_default.calls) == 1
    live.apply_pass = PermissionApplyPass(
        live.bindings,
        sessions=live._sessions,
        appliers={},
        live_appliers={str(LIVE_PROVIDER): live.live},
        resolve_conversation=live._resolve,
        model_defaults=_default(),
        session_model_appliers={str(LIVE_PROVIDER): live_default},
    )
    await live.tick()
    assert len(live_default.calls) == 1


async def test_a_session_with_no_default_is_decided_and_never_takes_a_later_setting() -> None:
    current = {"default": None}

    async def changing(_profile):
        return current["default"]

    rig = Rig(_record(), model_defaults=changing)
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    rig.threads[str(SESSION)] = THREAD
    await rig.tick()
    assert rig.bindings.states[SESSION].model_decided is True
    assert rig.server.model_calls == []

    current["default"] = ModelDefault("second-model", "high")
    await rig.tick()
    await rig.tick()
    assert rig.server.model_calls == [], "a later Settings default does not alter a running session"
    assert rig.bindings.states[SESSION].model_decided is True


async def test_a_session_addressed_agent_with_no_default_is_decided_too() -> None:
    current = {"default": None}

    async def changing(_profile):
        return current["default"]

    default = FakeSessionDefault()
    rig = _live_rig(
        _record(profile=LIVE_PROVIDER), session_default=default, model_defaults=changing
    )
    rig.bindings.pending(SESSION, PermissionPreset.ASK)
    await rig.tick()
    assert rig.bindings.states[SESSION].model_decided is True

    current["default"] = ModelDefault("second-model", "high")
    await rig.tick()
    await rig.tick()
    assert default.calls == []


async def test_a_seeded_legacy_session_is_not_given_the_default_model() -> None:
    """A pre-0.102.0 session gets a seeded row on its first live permission change; that row is
    already model-decided, so Settings must not change the running conversation's model."""
    default = FakeSessionDefault()
    rig = _live_rig(_record(profile=LIVE_PROVIDER), session_default=default)
    await rig.bindings.seed_requested(SESSION, PermissionPreset.ASK)

    await rig.tick()
    await rig.tick()

    assert rig.live.calls == [(SESSION, PermissionPreset.ASK)]
    assert default.calls == []
    assert rig.bindings.states[SESSION].model_decided is True
