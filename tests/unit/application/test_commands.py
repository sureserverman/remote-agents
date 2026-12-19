"""Use-case tests prove the sealed command surface and durable ordering."""

import asyncio
import logging
from collections.abc import Collection, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from remote_agents.adapters.tmux.fake import FakeTerminal as OwnershipAwareTerminal
from remote_agents.application.commands import (
    CleanupCommand,
    ForceStopCommand,
    GracefulStopCommand,
    LaunchCommand,
    ResumeCommand,
)
from remote_agents.application.errors import DuplicateCommandError
from remote_agents.application.services import SessionService, _event_for_recheck
from remote_agents.domain.conversations import (
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProviderConversationId,
    ResolvedConversation,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.remote_control import RemoteControlDefault
from remote_agents.domain.state_machine import LifecycleEvent, transition
from remote_agents.ports.agent_server import ServerHold
from remote_agents.ports.terminal import (
    SERVER_UNAVAILABLE,
    TERMINAL_NOT_LIVE,
    WORKTREE_REMOVED,
    TerminalObservation,
)


class FakeStore:
    def __init__(self) -> None:
        self.records: dict[SessionId, SessionRecord] = {}
        self.claims: set[str] = set()
        self.events: list[LifecycleEvent] = []

    async def next_sequence(self, project_id: ProjectId, profile_id: ProfileId) -> int:
        return 1

    async def save(self, record: SessionRecord) -> None:
        self.records[record.session_id] = record

    async def get(self, session_id: SessionId) -> SessionRecord | None:
        return self.records.get(session_id)

    async def list(self, states: Collection[SessionState] | None = None) -> Sequence[SessionRecord]:
        return tuple(self.records.values())

    async def record_event(
        self, session_id: SessionId, event: LifecycleEvent, *, error_code: str | None = None
    ) -> SessionRecord:
        self.events.append(event)
        # `replace` rather than a positional rebuild — see the twin in test_reconcile.py: the
        # old shape dropped every field after created_at, so a fake could lose what the real
        # store carries and the test would still pass.
        current = self.records[session_id]
        updated = replace(current, state=transition(current.state, event).to_state)
        self.records[session_id] = updated
        return updated

    async def claim_idempotency_key(self, key: str) -> bool:
        if key in self.claims:
            return False
        self.claims.add(key)
        return True


class FakeTerminal:
    def __init__(
        self,
        live: bool = True,
        *,
        graceful_preserved: bool = True,
        graceful_detail: str = "",
        awaiting_trust: bool = False,
    ) -> None:
        self.live = live
        self.graceful_preserved = graceful_preserved
        self.graceful_detail = graceful_detail
        self.awaiting_trust = awaiting_trust
        self.launches: list[tuple[SessionId, ProjectId, ProfileId]] = []
        self.force_stop_calls = 0
        #: (profile, remote_control) per launch, in order. The pair rather than the flag
        #: alone: what needs asserting is that the *right* agent got it.
        self.remote_control_asks: list[tuple[ProfileId, bool]] = []

    async def launch(
        self,
        session_id: SessionId,
        project_id: ProjectId,
        profile_id: ProfileId,
        *,
        remote_control: bool = False,
    ) -> TerminalObservation:
        self.launches.append((session_id, project_id, profile_id))
        self.remote_control_asks.append((profile_id, remote_control))
        return TerminalObservation(
            session_id, live=self.live, preserved=False, awaiting_trust=self.awaiting_trust
        )

    async def inspect(self, session_id: SessionId) -> TerminalObservation | None:
        return TerminalObservation(session_id, live=self.live, preserved=False)

    async def confirm_ready(
        self, session_id: SessionId, _profile_id: ProfileId
    ) -> TerminalObservation:
        return TerminalObservation(
            session_id, live=self.live, preserved=False, awaiting_trust=self.awaiting_trust
        )

    async def graceful_stop(
        self, session_id: SessionId, profile_id: ProfileId
    ) -> TerminalObservation:
        return TerminalObservation(
            session_id,
            live=not self.graceful_preserved,
            preserved=self.graceful_preserved,
            detail=self.graceful_detail,
        )

    async def cleanup(self, session_id: SessionId) -> None:
        return None

    async def force_stop(self, session_id: SessionId) -> TerminalObservation:
        self.force_stop_calls += 1
        return TerminalObservation(session_id, live=False, preserved=False)


class _ProbeCountingTerminal(FakeTerminal):
    """Counts readiness probes, so a test can assert a pane was *not* read."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.probes = 0

    async def confirm_ready(
        self, session_id: SessionId, profile_id: ProfileId
    ) -> TerminalObservation:
        self.probes += 1
        return await super().confirm_ready(session_id, profile_id)


class _GonePaneTerminal(FakeTerminal):
    """A recheck that finds no pane at all, as `TmuxTerminal.confirm_ready` reports it."""

    async def confirm_ready(
        self, session_id: SessionId, _profile_id: ProfileId
    ) -> TerminalObservation:
        return TerminalObservation(
            session_id, live=False, preserved=False, detail=TERMINAL_NOT_LIVE
        )


class _SlowAgentTerminal(FakeTerminal):
    """A live pane whose agent has not printed its marker yet."""

    async def confirm_ready(
        self, session_id: SessionId, _profile_id: ProfileId
    ) -> TerminalObservation:
        return TerminalObservation(session_id, live=False, preserved=False, detail="not_ready")


class YieldingForceStopTerminal(FakeTerminal):
    async def force_stop(self, session_id: SessionId) -> TerminalObservation:
        self.force_stop_calls += 1
        await asyncio.sleep(0)
        return TerminalObservation(session_id, live=False, preserved=False)


async def test_launch_uses_only_typed_ids_and_terminal_evidence_for_liveness() -> None:
    store = FakeStore()
    terminal = FakeTerminal(live=False)
    service = SessionService(store, terminal)

    record = (
        await service.launch(
            LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "key-1")
        )
    ).record

    assert terminal.launches[0][1:] == (ProjectId("opaque-editor"), ProfileId("claude"))
    assert record.state is SessionState.FAILED
    assert store.events == [LifecycleEvent.STARTUP_ERROR]


class _RemovedWorktreeTerminal(FakeTerminal):
    """Refuses every launch the way the tmux terminal does for a gone worktree."""

    async def launch(self, session_id, project_id, profile_id, *, remote_control=False):
        self.launches.append((session_id, project_id, profile_id))
        return TerminalObservation(session_id, live=False, preserved=False, detail=WORKTREE_REMOVED)


async def test_a_launch_refused_for_a_removed_worktree_says_so_in_its_outcome() -> None:
    """The record is FAILED either way; only the outcome can say no pane was ever made."""
    refused = await SessionService(FakeStore(), _RemovedWorktreeTerminal(live=False)).launch(
        LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "key-removed")
    )
    failed = await SessionService(FakeStore(), FakeTerminal(live=False)).launch(
        LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "key-failed")
    )

    assert refused.record.state is SessionState.FAILED
    assert refused.worktree_removed
    assert not failed.worktree_removed


@pytest.mark.parametrize("hold", list(ServerHold))
async def test_a_launch_held_for_its_server_carries_the_reason_in_its_outcome(hold) -> None:
    class Held(FakeTerminal):
        async def launch(self, session_id, project_id, profile_id, *, remote_control=False):
            return TerminalObservation(
                session_id,
                live=False,
                preserved=False,
                detail=SERVER_UNAVAILABLE,
                server_hold=hold,
            )

    command = LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "key-held")
    held = await SessionService(FakeStore(), Held(live=False)).launch(command)
    failed = await SessionService(FakeStore(), FakeTerminal(live=False)).launch(command)

    assert held.record.state is SessionState.FAILED
    assert held.server_hold is hold
    assert failed.server_hold is None


async def test_duplicate_launch_does_not_repeat_terminal_side_effect() -> None:
    service = SessionService(FakeStore(), FakeTerminal())
    command = LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "same")
    (await service.launch(command)).record

    with pytest.raises(DuplicateCommandError):
        (await service.launch(command)).record


async def test_refresh_readiness_recovers_only_a_failed_launch_with_readiness_evidence() -> None:
    terminal = FakeTerminal(live=False)
    service = SessionService(FakeStore(), terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "key"))
    ).record

    terminal.live = True
    refreshed = await service.refresh_readiness()

    assert record.state is SessionState.FAILED
    assert refreshed[0].state is SessionState.RUNNING


async def test_graceful_stop_timeout_restores_running_state_for_explicit_force_stop() -> None:
    store = FakeStore()
    service = SessionService(store, FakeTerminal(graceful_preserved=False))
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("codex"), "key"))
    ).record

    observation = await service.graceful_stop(
        GracefulStopCommand(record.session_id, record.profile_id)
    )

    assert observation.preserved is False
    assert store.records[record.session_id].state is SessionState.RUNNING
    assert store.events[-2:] == [
        LifecycleEvent.GRACEFUL_STOP_REQUESTED,
        LifecycleEvent.GRACEFUL_STOP_TIMED_OUT,
    ]


async def test_a_stop_that_was_never_sent_is_not_recorded_as_a_timeout() -> None:
    """The audit log must not assert an exit sequence that was never sent (DEC-022).

    `TmuxRuntime.graceful_stop` answers `unknown_session` when this host could not match the
    session to a live pane it owns — no profile curated, no managed pane found, or a pane
    belonging to a different one. Nothing is signalled to the agent in any of those, so
    recording `GRACEFUL_STOP_TIMED_OUT` claimed a wait that never happened. The state still
    lands on RUNNING, because nothing was stopped; only the event differs.

    Existing rows are deliberately not migrated (DEC-022): the stored row records the event
    and not the observation behind it, so nothing in the database says which historical
    `GRACEFUL_STOP_TIMED_OUT` rows were real timeouts. A migration would have to guess, and
    rewriting audit history with a guess is worse than the ambiguity it replaces.
    """
    store = FakeStore()
    terminal = FakeTerminal(graceful_preserved=False, graceful_detail="unknown_session")
    service = SessionService(store, terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("codex"), "key"))
    ).record

    observation = await service.graceful_stop(
        GracefulStopCommand(record.session_id, record.profile_id)
    )

    assert observation.preserved is False
    assert store.records[record.session_id].state is SessionState.RUNNING
    assert store.events[-2:] == [
        LifecycleEvent.GRACEFUL_STOP_REQUESTED,
        LifecycleEvent.GRACEFUL_STOP_NEVER_SENT,
    ]


async def test_a_stop_reporting_an_unknown_cause_says_so_rather_than_defaulting_quietly(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unrecognised `detail` still records something, and does not do it silently.

    `stop_failure` already refuses the fail-dangerous reading of this exact field — "an
    unrecognised `detail` is a failure, not an unknown" — and the same reasoning applies to
    the event. The two known causes are different *claims*, so falling through to the timeout
    without a word is how a future "nothing left the host" cause gets written into the durable
    history as a wait that never happened, which is the defect DEC-022 exists to remove.

    The timeout is still what gets recorded, because it is what this method recorded for every
    cause before DEC-022 — the fallback adds no claim that was not already there. What is new
    is that it is visible. Found by the Stage 2 gate evaluator.
    """
    store = FakeStore()
    terminal = FakeTerminal(graceful_preserved=False, graceful_detail="something_nobody_added_yet")
    service = SessionService(store, terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("codex"), "key"))
    ).record

    with caplog.at_level(logging.WARNING):
        await service.graceful_stop(GracefulStopCommand(record.session_id, record.profile_id))

    assert store.events[-1] is LifecycleEvent.GRACEFUL_STOP_TIMED_OUT
    assert "something_nobody_added_yet" in caplog.text, (
        "an unrecognised cause was recorded as a timeout with nothing said about it"
    )


async def test_concurrent_force_stops_allow_only_one_terminal_side_effect() -> None:
    terminal = YieldingForceStopTerminal()
    service = SessionService(FakeStore(), terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "one"))
    ).record

    results = await asyncio.gather(
        service.force_stop(ForceStopCommand(record.session_id)),
        service.force_stop(ForceStopCommand(record.session_id)),
        return_exceptions=True,
    )

    assert terminal.force_stop_calls == 1
    assert sum(isinstance(result, Exception) for result in results) == 1


@pytest.mark.parametrize("provenance", [None, "ambiguous"])
async def test_a_stop_the_policy_refuses_also_raises_in_the_service(provenance) -> None:
    """Defence in depth: availability is presentation, and something else must be authority.

    Written after a policy edit offered force from ORPHANED. Every surface-level test passed,
    because their fakes recorded the dispatch instead of transitioning; only the real service
    showed that the terminal was never reached.

    **What the authority is changed under DEC-020, and that is the whole point of this test
    now.** It used to be the state machine: availability narrowed the domain on `SessionState`
    alone, so anything the policy refused the matrix refused too. DEC-020 gives ORPHANED one
    outgoing transition and branches the *policy* on `orphan_provenance` — a record field the
    matrix, a pure function of state, cannot read. So the matrix stopped being able to make
    this refusal, and for one commit nothing else made it either.

    `SessionService.force_stop` now asks `available_actions` directly for the ORPHANED case.
    Both conservative provenances are driven here because they are different facts — an
    unreadable or pre-migration-6 row, and a positively-ambiguous one — that must not diverge.
    """
    from remote_agents.application.errors import StopNotPermittedError
    from remote_agents.application.session_actions import available_actions
    from remote_agents.domain.models import OrphanProvenance

    resolved = OrphanProvenance.AMBIGUOUS if provenance == "ambiguous" else None
    store = FakeStore()
    terminal = FakeTerminal()
    service = SessionService(store, terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "one"))
    ).record
    store.records[record.session_id] = SessionRecord(
        record.session_id,
        record.project_id,
        record.profile_id,
        record.display,
        SessionState.ORPHANED,
        record.created_at,
        orphan_provenance=resolved,
    )

    assert "force" not in available_actions(SessionState.ORPHANED, resolved)
    with pytest.raises(StopNotPermittedError):
        await service.force_stop(ForceStopCommand(record.session_id))
    assert terminal.force_stop_calls == 0


@pytest.mark.parametrize("state", [SessionState.RUNNING, SessionState.STOP_REQUESTED])
async def test_cleanup_is_refused_from_a_state_the_policy_never_offers_it_from(
    state: SessionState,
) -> None:
    """The gap a false premise had been hiding, and it predates DEC-020 entirely.

    `CLEANUP_CONFIRMED` is domain-legal from RUNNING and STOP_REQUESTED, while
    `available_actions` offers cleanup only from PRESERVED. So for these two states the
    matrix would walk a live session to ENDED and ask the terminal to kill its tmux session,
    on an action no surface offers and no confirmation guards. Both surfaces check the policy
    before calling, so an owner could not reach it — it was simply undefended at the layer
    that owns the action.

    Found by the Stage 4 gate's adversarial pass, which noticed that the sibling guard added
    to `force_stop` had been justified by a docstring claiming no such gap existed. The
    architecture test asserting the policy is *narrower* than the domain had been asserting
    the opposite of that claim all along.
    """
    from remote_agents.application.errors import StopNotPermittedError
    from remote_agents.application.session_actions import CLEANUP, available_actions
    from remote_agents.domain.state_machine import LifecycleEvent, transition

    assert CLEANUP not in available_actions(state, None)
    assert transition(state, LifecycleEvent.CLEANUP_CONFIRMED).to_state is SessionState.ENDED, (
        "the premise: the domain would allow this, so only the policy can refuse it"
    )

    store = FakeStore()
    terminal = FakeTerminal()
    service = SessionService(store, terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "one"))
    ).record
    store.records[record.session_id] = SessionRecord(
        record.session_id,
        record.project_id,
        record.profile_id,
        record.display,
        state,
        record.created_at,
    )

    with pytest.raises(StopNotPermittedError):
        await service.cleanup(CleanupCommand(record.session_id))

    assert store.records[record.session_id].state is state


async def test_cleanup_still_works_from_the_state_the_policy_does_offer_it_from() -> None:
    """So the guard above cannot be tightened into refusing the only case that matters."""
    from remote_agents.application.session_actions import CLEANUP, available_actions

    assert CLEANUP in available_actions(SessionState.PRESERVED, None)

    store = FakeStore()
    terminal = FakeTerminal()
    service = SessionService(store, terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "one"))
    ).record
    store.records[record.session_id] = SessionRecord(
        record.session_id,
        record.project_id,
        record.profile_id,
        record.display,
        SessionState.PRESERVED,
        record.created_at,
    )

    await service.cleanup(CleanupCommand(record.session_id))

    assert store.records[record.session_id].state is SessionState.ENDED


async def test_the_service_lets_a_force_reach_an_adopted_orphan() -> None:
    """The other side of the guard above, so it cannot be tightened into refusing everything.

    A backstop that refused both branches would pass every test asserting a refusal and
    silently delete the capability DEC-020 exists to add.
    """
    from remote_agents.domain.models import OrphanProvenance

    store = FakeStore()
    terminal = FakeTerminal()
    service = SessionService(store, terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "one"))
    ).record
    store.records[record.session_id] = SessionRecord(
        record.session_id,
        record.project_id,
        record.profile_id,
        record.display,
        SessionState.ORPHANED,
        record.created_at,
        orphan_provenance=OrphanProvenance.ADOPTED,
    )

    await service.force_stop(ForceStopCommand(record.session_id))

    assert terminal.force_stop_calls == 1
    assert store.records[record.session_id].state is SessionState.ENDED


async def test_the_service_still_refuses_a_force_from_a_state_with_no_transition() -> None:
    """The half of the double guard that survives, kept so the whole idea is not lost.

    STARTING offers no force and the matrix permits none from it, so for every state but
    ORPHANED the service is still the backstop it always was.
    """
    from remote_agents.application.session_actions import available_actions
    from remote_agents.domain.state_machine import InvalidTransition

    store = FakeStore()
    terminal = FakeTerminal()
    service = SessionService(store, terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "one"))
    ).record
    store.records[record.session_id] = SessionRecord(
        record.session_id,
        record.project_id,
        record.profile_id,
        record.display,
        SessionState.STARTING,
        record.created_at,
    )

    assert "force" not in available_actions(SessionState.STARTING, None)
    with pytest.raises(InvalidTransition):
        await service.force_stop(ForceStopCommand(record.session_id))
    assert terminal.force_stop_calls == 0


async def test_copy_attach_refuses_a_pane_that_belongs_to_another_project() -> None:
    """The ownership half of copy_attach's guard, exercised rather than merely reachable.

    FakeTerminal records project and profile on launch precisely so this branch can be
    driven; without that, every fake observation was unowned and this refusal was dead.
    """
    store = FakeStore()
    terminal = OwnershipAwareTerminal()
    service = SessionService(store, terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "one"))
    ).record

    assert await service.copy_attach(record.session_id) is not None

    # The same pane, now reporting a different project than the record carries.
    observation = await terminal.inspect(record.session_id)
    terminal._observations[record.session_id] = replace(
        observation, project_id=ProjectId("someone-elses-project")
    )

    assert await service.copy_attach(record.session_id) is None


async def test_copy_attach_offers_a_preserved_pane_read_only() -> None:
    """DEC-021: PRESERVED gets its output back, and gets it read-only.

    The refusal this replaces read as though tmux forbade attaching to a preserved pane. It
    does not — the pane is still there, holding exactly the output PRESERVED exists to keep,
    and refusing to show it made the state less useful than the thing it replaced. What the
    agent's exit does remove is anything to type *to*, which is why the form is `-r`.
    """
    store = FakeStore()
    terminal = OwnershipAwareTerminal()
    service = SessionService(store, terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "one"))
    ).record
    observation = await terminal.inspect(record.session_id)
    terminal._observations[record.session_id] = replace(observation, live=False, preserved=True)

    command = await service.copy_attach(record.session_id)

    assert command is not None, "a preserved pane still has the output PRESERVED exists to keep"
    assert "attach-session -r -t" in command, f"the offer must be read-only, but it was {command!r}"


async def test_the_fake_carries_ownership_across_a_preserving_stop() -> None:
    """The fake's preserved observation names its owner, as the real runtime's does.

    Ownership is what `copy_attach` compares against the record, so a fake that blanked it on
    the transition modelled a terminal whose preserved panes have no owner — and the real one
    does keep them: a dead pane still answers `parse_pane` with its `@remote_agents_*` marks,
    verified against tmux 3.4 during the Stage 3 gate — and re-verified 2026-08-19 once those
    marks became pane-scoped, by killing a marked pane's process under `remain-on-exit` and
    re-reading its options (Claim 6, `tests/contract/adapters/tmux/test_feature_probe.py`).

    **This does not assert that a gracefully stopped session is attachable, and an earlier
    draft did — wrongly, on a premise a reviewer and I both accepted without checking.**
    `SessionService.graceful_stop` calls `terminal.cleanup` immediately after `PANE_EXITED`,
    so the pane is removed and the record reaches ENDED; there is nothing left to attach to.
    PRESERVED as an *attachable* state comes from reconciliation finding a dead pane
    (`RECONCILED_PANE_DEAD`), which is why the DEC-021 tests above build that observation
    directly rather than by driving a stop. What is pinned here is the fidelity of the
    transition itself, which is the thing that was actually wrong.
    """
    terminal = OwnershipAwareTerminal()
    service = SessionService(FakeStore(), terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "one"))
    ).record

    observation = await service.graceful_stop(
        GracefulStopCommand(record.session_id, record.profile_id)
    )

    assert observation.preserved
    assert observation.project_id == record.project_id, (
        "the preserved observation lost its project, so an ownership check against the record "
        "would refuse a pane the record owns"
    )
    assert observation.profile_id == record.profile_id


async def test_copy_attach_still_refuses_a_pane_that_is_neither_live_nor_preserved() -> None:
    """The half the relaxation must not take with it.

    Widening the gate to accept `preserved` is one step from accepting anything that is not
    `None`, and an observation that is neither live nor preserved is a pane whose evidence is
    ambiguous — the ORPHANED producer. Handing over an attach command for it would be
    inventing a pane.
    """
    store = FakeStore()
    terminal = OwnershipAwareTerminal()
    service = SessionService(store, terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "one"))
    ).record
    observation = await terminal.inspect(record.session_id)
    terminal._observations[record.session_id] = replace(observation, live=False, preserved=False)

    assert await service.copy_attach(record.session_id) is None


async def test_copy_attach_refuses_a_pane_running_another_profile() -> None:
    store = FakeStore()
    terminal = OwnershipAwareTerminal()
    service = SessionService(store, terminal)
    record = (
        await service.launch(LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "one"))
    ).record
    observation = await terminal.inspect(record.session_id)
    terminal._observations[record.session_id] = replace(observation, profile_id=ProfileId("codex"))

    assert await service.copy_attach(record.session_id) is None


async def test_a_launch_that_lands_on_a_trust_dialog_is_recorded_untrusted() -> None:
    """Ask 1, at the use case: the record says what happened rather than "failed".

    The observation is `live` *and* `awaiting_trust`, which is the pair the old branch could
    not represent — it read liveness alone and would have recorded READY here, promoting an
    agent that has not run a thing.
    """
    store = FakeStore()
    service = SessionService(store, FakeTerminal(live=True, awaiting_trust=True))

    record = (
        await service.launch(
            LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "trust-launch")
        )
    ).record

    assert record.state is SessionState.UNTRUSTED
    assert store.events == [LifecycleEvent.TRUST_REQUIRED]


async def test_a_launch_whose_pane_never_came_up_is_still_a_startup_error() -> None:
    """`awaiting_trust` must not swallow the failure it sits beside."""
    store = FakeStore()
    service = SessionService(store, FakeTerminal(live=False))

    record = (
        await service.launch(
            LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "dead-launch")
        )
    ).record

    assert record.state is SessionState.FAILED
    assert store.events == [LifecycleEvent.STARTUP_ERROR]


async def test_a_recheck_never_probes_the_pane_of_a_running_session() -> None:
    """This method is on the list-rendering path, so what it walks is a cost, not just a rule.

    Both surfaces call it through `listed_sessions` on every render. Walking RUNNING here
    would turn one tmux capture per FAILED session into one per *live* session, on every
    listing — the exact periodic workload `adapters/tui/screens/feed.py` refuses for the feed
    pane, citing this method's cost as "a tmux capture per FAILED session".

    It would also gain nothing: since DEC-081 a re-read never sets `untrusted`, so a RUNNING
    record has no answer a capture could change; the late-dialog race is caught by the launch
    settle instead. Pinned here
    because the widening was made once, was correct in isolation, and was invisible until a
    strict double in `tests/integration/sqlite/test_session_rename.py` failed at a gate.
    """
    store = FakeStore()
    terminal = _ProbeCountingTerminal(live=True)
    service = SessionService(store, terminal)
    record = (
        await service.launch(
            LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "late-dialog")
        )
    ).record
    assert record.state is SessionState.RUNNING
    terminal.probes = 0

    await service.refresh_readiness()

    assert terminal.probes == 0


async def test_a_recheck_clears_untrusted_once_the_dialog_is_answered_in_the_pane() -> None:
    """DEC-047's other half: the local surface answers the dialog *in the pane*.

    Nothing tells this service that happened, so the state has to be cleared by observation
    on a later pass rather than by the act. A record that could enter UNTRUSTED and not leave
    it would strand every session the owner answers at the keyboard.
    """
    store = FakeStore()
    terminal = FakeTerminal(live=True, awaiting_trust=True)
    service = SessionService(store, terminal)
    record = (
        await service.launch(
            LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "answered-by-hand")
        )
    ).record
    assert record.state is SessionState.UNTRUSTED

    terminal.awaiting_trust = False
    (refreshed,) = await service.refresh_readiness()

    assert refreshed.state is SessionState.RUNNING
    assert store.events[-1] is LifecycleEvent.READY


async def test_a_recheck_leaves_an_untrusted_record_alone_while_the_dialog_stands() -> None:
    """No churn: an unanswered question is not news on every pass (DEC-048's shape)."""
    store = FakeStore()
    terminal = FakeTerminal(live=True, awaiting_trust=True)
    service = SessionService(store, terminal)
    (
        await service.launch(
            LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "still-asking")
        )
    ).record
    before = list(store.events)

    await service.refresh_readiness()

    assert store.events == before


async def test_a_recheck_ends_an_untrusted_session_whose_pane_is_gone() -> None:
    """The local surface has no reconciler, so this path has to carry the repair too.

    `composition/tui.py` builds no `ReconciliationService` — only `composition/service.py`
    does, for `serve`. So with the daemon down, `refresh_readiness` is the *only* thing that
    ever re-reads a record, and an agent that quit at its own trust dialog left a session
    nothing could clear. Worse together with the console: UNTRUSTED is displayable, so the
    console kept itself stepped aside for that dead session indefinitely rather than recovering
    its pane.
    """
    store = FakeStore()
    terminal = _GonePaneTerminal(live=True, awaiting_trust=True)
    service = SessionService(store, terminal)
    record = (
        await service.launch(
            LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "died-at-the-dialog")
        )
    ).record
    assert record.state is SessionState.UNTRUSTED

    terminal.awaiting_trust = False
    (refreshed,) = await service.refresh_readiness()

    assert refreshed.state is SessionState.FAILED
    assert store.events[-1] is LifecycleEvent.STARTUP_ERROR


async def test_a_recheck_does_not_end_an_untrusted_session_whose_agent_is_merely_slow() -> None:
    """The reason the repair reads the detail rather than `live` alone.

    A recheck answers `live=False` for a live pane whose marker has not arrived yet, and
    demoting one of those would fail a launch that was about to succeed. Only a pane that is
    actually gone ends the session.
    """
    store = FakeStore()
    terminal = _SlowAgentTerminal(live=True, awaiting_trust=True)
    service = SessionService(store, terminal)
    (
        await service.launch(
            LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "slow-but-alive")
        )
    ).record
    before = list(store.events)

    terminal.awaiting_trust = False
    (refreshed,) = await service.refresh_readiness()

    assert refreshed.state is SessionState.UNTRUSTED
    assert store.events == before


@pytest.mark.parametrize("age", (timedelta(seconds=1), timedelta(hours=1)), ids=("1s", "1h"))
@pytest.mark.parametrize("state", tuple(SessionState), ids=lambda state: state.value)
async def test_no_pane_read_sets_untrusted_on_a_list_open(
    state: SessionState, age: timedelta
) -> None:
    """DEC-081 on the list-open path: a re-read never records TRUST_REQUIRED, from any state.

    Asserted twice, because the two halves fail differently. Through `refresh_readiness`, which
    walks only FAILED and UNTRUSTED, so a restored FAILED arm turns this red; and through
    `_event_for_recheck` directly, which is total over `SessionState`, so an arm restored for
    a state the walk skips today is caught before the walk widens to reach it.
    """
    now = datetime.now(UTC)
    item = SessionRecord(
        SessionId.new(),
        ProjectId("opaque-editor"),
        ProfileId("codex"),
        SessionDisplayIdentity("opaque-editor", "codex", "regular", 1),
        state,
        now - age,
    )
    store = FakeStore()
    await store.save(item)
    blocked = TerminalObservation(item.session_id, live=True, preserved=False, awaiting_trust=True)
    service = SessionService(store, FakeTerminal(live=True, awaiting_trust=True))

    await service.refresh_readiness()

    assert store.events == [], (state, store.events)
    assert store.records[item.session_id].state is state
    assert _event_for_recheck(state, blocked) is None, state


async def test_a_resume_blocked_at_its_settle_is_untrusted() -> None:
    """DEC-081 close-out (a): resume keeps its settle conclusion, and is not carved out.

    "A launch conclusion only" covers resume too, and it is kept on evidence of its own: a
    resume spawns a fresh pane whose record starts in STARTING, and its settle reads that pane
    at start -- the same evidence a launch has. What lost the setting arm is the two
    correctors that read a pane long after it started.
    """

    class _ResumingTerminal(FakeTerminal):
        async def resume(self, session_id, project_id, profile_id, source_id):
            del source_id
            return await self.launch(session_id, project_id, profile_id)

    class _ResumeStore(FakeStore):
        async def get_by_resume_source(self, profile_id, source_id):
            del profile_id, source_id
            return None

    store = _ResumeStore()
    service = SessionService(store, _ResumingTerminal(live=True, awaiting_trust=True))
    summary = ConversationSummary(
        ConversationReference("c-0123456789abcdef"),
        ProfileId("codex"),
        ProjectId("opaque-editor"),
        ConversationState.RESUMABLE,
        datetime.now(UTC),
    )
    command = ResumeCommand(
        ProjectId("opaque-editor"),
        ProfileId("codex"),
        ResolvedConversation(summary, ProviderConversationId("source-123")),
        "resume-blocked",
    )

    outcome = await service.resume(command)

    assert outcome.record.state is SessionState.UNTRUSTED
    assert store.events == [LifecycleEvent.TRUST_REQUIRED]


class _StoredDefault:
    """A `ports/remote_control_default` fake whose answer a test can change mid-run.

    It counts reads, which is the only way to tell a value read *at launch* from one read
    once at construction and remembered: both answer the same thing on the first launch.
    """

    def __init__(self, value: RemoteControlDefault) -> None:
        self.value = value
        self.reads = 0

    async def read(self) -> RemoteControlDefault:
        self.reads += 1
        return self.value

    async def write(self, value: RemoteControlDefault) -> None:
        self.value = value


async def test_a_governed_launch_carries_the_flag_when_the_stored_default_reads_on() -> None:
    terminal = FakeTerminal()
    stored = _StoredDefault(RemoteControlDefault.ON)
    service = SessionService(
        FakeStore(), terminal, remote_control_defaults={ProfileId("claude"): stored}
    )

    outcome = await service.launch(
        LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "launch-on")
    )

    assert terminal.remote_control_asks == [(ProfileId("claude"), True)]
    assert outcome.remote_control is True, (
        "the outcome must report what the launch did -- a surface cannot recover it from the "
        "record, because a connected launch and an unconnected one both answer RUNNING"
    )


@pytest.mark.parametrize("value", (RemoteControlDefault.OFF, RemoteControlDefault.PROVIDER_DEFAULT))
async def test_off_and_the_provider_default_both_launch_unconnected(
    value: RemoteControlDefault,
) -> None:
    """The whole reason this is not a boolean read.

    `PROVIDER_DEFAULT` is not an *off* -- it is "whatever Claude decides", which this project
    does not know. Both answers pass `False` for the same reason: the flag **overrides** the
    settings file (`docs/acceptance-2026-09-11-surface-refresh.md` section 8 part C), so
    passing it would force on a session the owner had either turned off or never spoken about.
    Collapsing the third state into `ON` is the one direction that cannot be undone from here.
    """
    terminal = FakeTerminal()
    service = SessionService(
        FakeStore(),
        terminal,
        remote_control_defaults={ProfileId("claude"): _StoredDefault(value)},
    )

    outcome = await service.launch(
        LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), f"launch-{value}")
    )

    assert terminal.remote_control_asks == [(ProfileId("claude"), False)]
    assert outcome.remote_control is False


@pytest.mark.parametrize("profile", ("codex", "opencode", "cursor-agent"))
async def test_an_ungoverned_agent_never_carries_the_flag_however_the_row_reads(
    profile: str,
) -> None:
    """The port is *Claude's* stored default, and it answers for Claude's launches only.

    A reading of `ON` says the next `claude` pane comes up connected. It says nothing about
    codex, whose remote control is a daemon enrollment read over a socket and a different port
    entirely -- so a codex launch that carried this flag would be naming a session the owner
    asked this project to keep out of.
    """
    terminal = FakeTerminal()
    service = SessionService(
        FakeStore(),
        terminal,
        remote_control_defaults={ProfileId("claude"): _StoredDefault(RemoteControlDefault.ON)},
    )

    outcome = await service.launch(
        LaunchCommand(ProjectId("opaque-editor"), ProfileId(profile), f"launch-{profile}")
    )

    assert terminal.remote_control_asks == [(ProfileId(profile), False)]
    assert outcome.remote_control is False


async def test_the_stored_default_is_read_at_every_launch_rather_than_once_at_construction() -> (
    None
):
    """Changing the answer between two launches changes the second, with no re-composition.

    The service is built once and lives for the life of the process, while the Settings row
    that writes this value is pressed whenever the owner likes. A value captured at
    construction would mean the setting took effect at the next *restart* -- which is the
    shape of a bug the owner would report as "the toggle does nothing".

    Both halves are asserted. The read count rules out a remembered first answer, and the
    flags rule out a service that re-reads and then ignores what it read.
    """
    terminal = FakeTerminal()
    stored = _StoredDefault(RemoteControlDefault.OFF)
    service = SessionService(
        FakeStore(), terminal, remote_control_defaults={ProfileId("claude"): stored}
    )

    first = await service.launch(
        LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "launch-first")
    )
    stored.value = RemoteControlDefault.ON
    second = await service.launch(
        LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "launch-second")
    )

    assert (first.remote_control, second.remote_control) == (False, True)
    assert terminal.remote_control_asks == [
        (ProfileId("claude"), False),
        (ProfileId("claude"), True),
    ]
    assert stored.reads == 2, "one read per launch, so the row takes effect on the next launch"


async def test_a_composition_that_wires_no_stored_default_launches_unconnected() -> None:
    """The optional port's absent branch, which has to stay reachable (DEC-061/067).

    A host with no Claude provider wired has no such default to read, and the honest answer
    is the ordinary launch -- not a refusal, and not a guess at what Claude would have done.
    """
    terminal = FakeTerminal()
    service = SessionService(FakeStore(), terminal)

    outcome = await service.launch(
        LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "launch-unwired")
    )

    assert terminal.remote_control_asks == [(ProfileId("claude"), False)]
    assert outcome.remote_control is False


async def test_the_shipped_fake_records_the_flag_the_application_asked_it_for() -> None:
    """The fake that ships in the wheel, driven through the real service.

    `FakeTerminal.launched_remote_control` is the only record any fake-backed test has of
    what the launch-time read decided, and it was written by every launch and asserted by
    nothing until the Stage 4 gate's evaluator said so. Asserted here rather than only
    through this module's own local double, because the two prove different things: the
    local double proves the service reads the port, and this proves the *shipped* fake
    reports it — which is what a future fake-backed e2e will rely on.

    The resume arm is the half that was actually broken. `FakeTerminal.resume` delegates to
    `launch` for its observation, so an unconditional record filed every resume as a launch
    that asked for nothing: an assertion of `[(claude, True)]` would have failed for a
    reason unrelated to launching, and one of `[(claude, False)]` could have passed on an
    entry no launch produced.
    """
    terminal = OwnershipAwareTerminal()
    service = SessionService(
        FakeStore(),
        terminal,
        remote_control_defaults={ProfileId("claude"): _StoredDefault(RemoteControlDefault.ON)},
    )

    await service.launch(
        LaunchCommand(ProjectId("opaque-editor"), ProfileId("claude"), "shipped-on")
    )
    await service.launch(
        LaunchCommand(ProjectId("opaque-editor"), ProfileId("codex"), "shipped-codex")
    )
    await terminal.resume(
        SessionId.new(),
        ProjectId("opaque-editor"),
        ProfileId("claude"),
        ProviderConversationId("conv-1"),
    )

    assert terminal.launched_remote_control == [
        (ProfileId("claude"), True),
        (ProfileId("codex"), False),
    ], "the shipped fake must report one entry per launch, in order, and none for a resume"


@pytest.mark.parametrize("hold", list(ServerHold))
async def test_a_resume_held_for_its_server_carries_the_reason_and_lets_go(hold) -> None:
    class Held(FakeTerminal):
        async def resume(self, session_id, project_id, profile_id, source_id):
            return TerminalObservation(
                session_id,
                live=False,
                preserved=False,
                detail=SERVER_UNAVAILABLE,
                server_hold=hold,
            )

    class Store(FakeStore):
        released = 0

        async def get_by_resume_source(self, profile_id, source_id):
            return None

        async def release_resume_source(self, session_id):
            self.released += 1
            return self.records[session_id]

    store = Store()
    summary = ConversationSummary(
        ConversationReference("c-0123456789abcdef"),
        ProfileId("codex"),
        ProjectId("opaque-editor"),
        ConversationState.RESUMABLE,
        datetime.now(UTC),
    )
    outcome = await SessionService(store, Held(live=False)).resume(
        ResumeCommand(
            ProjectId("opaque-editor"),
            ProfileId("codex"),
            ResolvedConversation(summary, ProviderConversationId("source-123")),
            "resume-held",
        )
    )

    assert outcome.record.state is SessionState.FAILED
    assert outcome.server_hold is hold
    assert store.released == 1
