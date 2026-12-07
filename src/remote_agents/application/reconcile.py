"""Safe reconciliation policy for durable records and trusted terminal observations."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from remote_agents.application.errors import MutationsDraining
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import (
    OrphanProvenance,
    ProfileId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.state_machine import LifecycleEvent
from remote_agents.ports.session_store import SessionStore
from remote_agents.ports.terminal import TerminalObservation


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    session_id: SessionId
    state: SessionState
    reason: str


def reconcile(
    records: tuple[SessionRecord, ...],
    observations: tuple[TerminalObservation, ...],
    *,
    also_known: frozenset[SessionId] = frozenset(),
) -> tuple[ReconciliationResult, ...]:
    """Derive safe states from terminal evidence without terminal mutation.

    `also_known` names sessions that exist in the store but are deliberately **not** being
    reconciled on this pass — today, the ones still inside their settle window. They must
    still count as known, because "known" here answers "does a row exist for this pane", not
    "is this pane being reconciled". Conflating the two made every launch look like an
    unknown pane for the length of the settle window: `_save_trusted_orphan` then tried to
    INSERT a row whose primary key already existed, the `UNIQUE` constraint raised, and the
    whole pass aborted — taking the runtime coordinator down with it, since it does not
    swallow that. Found by the Stage 4 gate's adversarial pass, reproduced against a real
    store.
    """
    by_id = {observation.session_id: observation for observation in observations}
    results: list[ReconciliationResult] = []
    for record in records:
        if record.state is SessionState.ORPHANED:
            results.append(ReconciliationResult(record.session_id, record.state, "quarantined"))
            continue
        observation = by_id.get(record.session_id)
        if observation is None:
            state, reason = (
                (SessionState.FAILED, "startup_missing")
                if record.state is SessionState.STARTING
                else (SessionState.ENDED, "terminal_missing")
            )
        elif observation.preserved:
            state, reason = SessionState.PRESERVED, "pane_dead"
        elif observation.live:
            state, reason = SessionState.RUNNING, "terminal_live"
        else:
            # Unreachable from the real adapter, and kept deliberately. `codec.parse_pane`
            # derives both flags from one validated `pane_dead` field, so `live` and
            # `preserved` are exact complements and this `else` needs a pane that is neither.
            # Only a hand-built observation reaches it. Kept because it is the honest
            # fallthrough for a runtime that learns to report a third condition, and because
            # deleting it would make the next such runtime silently take the `live` branch.
            state, reason = SessionState.ORPHANED, "ambiguous_terminal"
        results.append(ReconciliationResult(record.session_id, state, reason))
    known = {record.session_id for record in records} | set(also_known)
    results.extend(
        ReconciliationResult(observation.session_id, SessionState.ORPHANED, "unknown_session")
        for observation in observations
        if observation.session_id not in known
    )
    return tuple(results)


_ConfirmReady = Callable[[SessionId, ProfileId], Awaitable[TerminalObservation]]

#: How long a repair write waits for a session's lock before giving up and leaving the record
#: to the next pass. Short on purpose: a lock held longer than this belongs to a mutation that
#: is either mid-flight (in which case this pass must not write anyway) or wedged (in which
#: case waiting is how one stuck session takes the whole reconciliation loop with it).
_LOG = logging.getLogger(__name__)

_REPAIR_LOCK_TIMEOUT_SECONDS = 1.0

#: The states whose pane showing a trust dialog leaves the record exactly where it is.
#: These are the three that used to be corrected down to UNTRUSTED, before DEC-081 made the
#: launch settle the only thing that records it. RUNNING is defensive: `_event_for` no longer
#: reads a RUNNING pane at all, because the pure policy has no event for it.
_READS_THE_DIALOG = frozenset({SessionState.STARTING, SessionState.RUNNING, SessionState.FAILED})


class ReconciliationService:
    """Persist deterministic terminal evidence and only quarantine trusted unknown tags."""

    def __init__(
        self,
        store: SessionStore,
        *,
        settle_after: timedelta = timedelta(minutes=2),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        confirm_ready: _ConfirmReady | None = None,
        locks: SessionLocks | None = None,
        after_pass: Callable[[tuple[TerminalObservation, ...]], Awaitable[None]] | None = None,
    ) -> None:
        self._store = store
        # Offered every pass's observations once the pass has written its repairs: the CLI
        # generation binder reads a live pane that has no binding yet (after a restart, or a
        # row older than migration 29). Its failure is logged and never ends the pass.
        self._after_pass = after_pass
        self._settle_after = settle_after
        self._now = now
        self._confirm_ready = confirm_ready
        # The service's own locks, when the composition root shares them (`bootstrap.py`).
        # Optional so that every existing caller constructing this with a store alone keeps
        # working; absent, the settle window below is the only guard, which is what this
        # class had before.
        self._locks = locks

    async def reconcile(
        self, observations: tuple[TerminalObservation, ...]
    ) -> tuple[ReconciliationResult, ...]:
        stored = tuple(await self._store.list())
        records = tuple(record for record in stored if self._has_settled(record))
        settling = frozenset(record.session_id for record in stored) - {
            record.session_id for record in records
        }
        results = reconcile(records, observations, also_known=settling)
        by_id = {record.session_id: record for record in records}
        for result in results:
            record = by_id.get(result.session_id)
            if record is None:
                await self._save_trusted_orphan(result, observations)
                continue
            event = await self._event_for(record, result)
            if event is not None:
                await self._record_if_unchanged(record, event)
        if self._after_pass is not None:
            try:
                await self._after_pass(observations)
            except Exception:
                _LOG.exception("the pass's follow-up failed")
        return results

    async def _record_if_unchanged(self, record: SessionRecord, event: LifecycleEvent) -> None:
        """Write the repair under the session's own lock, and only if nothing moved.

        `_has_settled` is evaluated for every record at the top of the pass, but the loop
        above it awaits -- on `_is_ready`, and on each `record_event`. So a stop can begin
        *after* the settle check cleared a session and *before* this pass reaches its write,
        and the check would still say it was safe. Reproduced with two sessions: the
        reconciler yields inside its write to the first, an owner's graceful stop runs to
        completion on the second in that gap, and the pass then writes
        `reconciled_terminal_missing` to a record that is already ENDED.

        That is the same crash class this stage exists to close, so closing it halfway would
        have been worse than not claiming it. The settle check stays -- it is what keeps an
        in-flight record out of `records` entirely, which `also_known` depends on -- and the
        write is made atomic with respect to the service here.

        The state re-read is not redundant with the lock. A mutation that completed *before*
        this coroutine acquired the lock leaves nothing held to see, so the lock alone would
        admit a write against a record that has already moved on. When it has, this pass is
        working from a stale reading and the right answer is to do nothing: whatever moved
        the record knows more than this pass does, and the next pass looks again.

        Takes `for_session` alone and never `operation()`, so there is no lock-ordering cycle
        with `SessionService`, which takes them in that order.

        **The acquisition is bounded, and that bound is load-bearing.** `_has_settled`
        consults the lock only for STARTING and STOP_REQUESTED; every other state is waved
        through and reaches this method, where an unbounded `async with` would wait on
        whatever holds it. `force_stop`, `cleanup`, `answer_trust`, `set_remote_control` and
        `refresh_readiness` all hold `for_session` across a terminal call, and
        the tmux runner bounds a call only at 30 s (since v0.70.5; with no timeout before),
        so "whatever holds it" can be a hung tmux invocation. Blocking here would stall the
        *whole pass* -- including records for other sessions later in the loop -- and
        `bootstrap._reconcile_quietly` catches exceptions, not hangs, so there would be no
        log, no retry and no recovery short of a restart. Skipping one record for one pass is
        the recoverable failure; losing the loop is not. Found by the Stage 4 gate evaluator,
        which reproduced the stall and showed an unrelated STARTING record left unrepaired.
        """
        if self._locks is None:
            await self._store.record_event(record.session_id, event)
            return
        lock = self._locks.for_session(record.session_id)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=_REPAIR_LOCK_TIMEOUT_SECONDS)
        except TimeoutError:
            # Whoever holds it is mid-flight, which is exactly when this pass must not write.
            # The next pass looks again.
            return
        try:
            current = await self._store.get(record.session_id)
            if current is None or current.state is not record.state:
                return
            await self._store.record_event(record.session_id, event)
        finally:
            lock.release()

    async def _event_for(
        self, record: SessionRecord, result: ReconciliationResult
    ) -> LifecycleEvent | None:
        """The pure policy's answer, narrowed by what the readiness check can see.

        **A live pane is not one fact but two.** The pure policy reads `terminal_live` as a
        working agent, which is right for the case it was written for -- slow or quiet output
        judged FAILED inside a bounded window -- and wrong for an agent stopped dead on a
        question it cannot answer. Both look identical from `managed_observations`, so the
        difference has to come from the check that already knows it.

        **Narrowings only.** The check can turn a promotion into nothing at all: a slow agent,
        one whose readiness cannot be read, or one whose pane shows the trust dialog. It never
        adds an event. It used to add one -- TRUST_REQUIRED for a RUNNING record whose pane
        carried the dialog, the late-dialog correction -- and that was the reason it read the
        check for every live record. DEC-081 retired it: a pane read may clear `untrusted` and
        may no longer set it, so only the launch or resume settle records it. With nothing
        left to add, a result the pure policy has no event for is not read at all, which saves
        a capture per working session every pass.

        With no check wired, the pure policy stands exactly as it did -- a composition that
        does not supply one gets the old behaviour rather than a silently different one.
        """
        fallback = _event_for_reconciliation(record, result)
        if fallback is None or result.reason != "terminal_live" or self._confirm_ready is None:
            return fallback
        reading = await self._readiness(record)
        if reading is None:
            # A readiness check that cannot run is not evidence of readiness. Refusing the
            # promotion leaves the record where it was, which is the recoverable direction:
            # the next pass tries again, and nothing has claimed a blocked agent is running.
            return None if fallback is LifecycleEvent.READY else fallback
        if reading.awaiting_trust:
            if record.state in _READS_THE_DIALOG:
                # A pane read may clear `untrusted` and may no longer set it (DEC-081): only a
                # launch or resume settle records it. **`None`, not the fallback**: for a
                # STARTING or FAILED record the pure policy's answer to a live pane is `READY`,
                # so falling through would *promote* a pane that just told us it was showing a
                # dialog -- the promotion `_is_ready` refuses a trust-blocked observation for,
                # arrived at by another road.
                return None
            if record.state is SessionState.UNTRUSTED:
                # Already the answer. **Returning `fallback` here instead flapped the record
                # forever**: the pure policy promotes UNTRUSTED on a live pane (it is how a
                # dialog answered at the keyboard is noticed), so a still-blocked session
                # went RUNNING on one pass and UNTRUSTED on the next, every 60 s, writing two
                # durable events a minute and showing a green ACTIVE row -- offering a
                # *graceful* stop -- over an agent that has run nothing. That is the
                # 2026-08-14 incident recreated inside the state invented to end it. The
                # promotion is correct only when the dialog is *gone*, which is the branch
                # below; while it stands, the right number of events is none.
                return None
            # Every other state has no edge for this event, so the pure policy's verdict
            # stands rather than being suppressed.
            return fallback
        if not reading.live and fallback is LifecycleEvent.READY:
            return None
        return fallback

    async def _readiness(self, record: SessionRecord) -> TerminalObservation | None:
        """The readiness check's observation, or None when it could not be taken."""
        if self._confirm_ready is None:
            return None
        try:
            return await self._confirm_ready(record.session_id, record.profile_id)
        except Exception:
            return None

    def _has_settled(self, record: SessionRecord) -> bool:
        """Leave a launch or stop that is still running to the call that started it.

        A pane exists as soon as tmux creates it, well before its agent reports ready, and
        the same holds while a graceful stop waits for the pane to exit. Reconciling either
        window would overwrite a state its own caller is about to record, and that caller's
        event is then an illegal transition from the state written underneath it.

        **Two guards, because there are two kinds of unsettled record and a clock cannot
        tell them apart.**

        The first is the lock, and it is the one that was missing. A mutation that has a
        session id in hand holds `for_session` for its whole body -- `graceful_stop` records
        `GRACEFUL_STOP_REQUESTED`, awaits the terminal, then records a second event, all
        inside it. If that lock is held, a caller is between two writes *right now*, and no
        elapsed time makes reconciling it safe.

        The second is the settle window, and after the Stage 4 gate review its job is
        narrower than it first appears. `launch` and `resume` now take `for_session` for
        everything after the record exists, so they are covered by the lock like any other
        mutation; before that fix they were not, and a launch slower than the window was
        reconciled to FAILED underneath itself. What the window is left covering is the
        genuinely abandoned record -- one left in STARTING or STOP_REQUESTED by a process
        that has since died, which holds no lock because nothing is running, and which must
        be repaired rather than protected forever.

        **What was wrong before:** the window was the only guard, so it was doing both jobs
        and could only do one. `now - created_at` asks how old the *session* is, so the guard
        held for the first two minutes of a session's life and then switched itself off
        permanently. A launch was protected, because a launch happens at the beginning; a
        stop almost never was, because the owner stops a session after working in it. The
        deployed service produced exactly that:
        `InvalidTransition: pane_exited is not legal while session is running`, reaching the
        owner as "callback action failed while its pending notice was on screen".

        Every test in `tests/unit/application/test_reconcile.py` but one passed
        `settle_after=0`, which disables the window entirely. The exception
        (`test_a_session_inside_its_settle_window_is_not_mistaken_for_an_unknown_pane`) uses a
        real two-minute window on a *fresh* STARTING record -- the case the old form got
        right. So the axis it got wrong, an aged record past the window, was covered by
        nothing.

        The lock guard is only as wide as the process holding it. DEC-005 accepts a second
        writer -- the local terminal -- and no asyncio lock reaches it; that race is unchanged
        and is not what crashed here.
        """
        if record.state not in {SessionState.STARTING, SessionState.STOP_REQUESTED}:
            return True
        if self._locks is not None and self._locks.session_is_busy(record.session_id):
            return False
        return self._now() - record.created_at >= self._settle_after

    async def _save_trusted_orphan(
        self,
        result: ReconciliationResult,
        observations: tuple[TerminalObservation, ...],
    ) -> None:
        if result.reason != "unknown_session":
            return
        observation = next(
            (item for item in observations if item.session_id == result.session_id), None
        )
        if observation is None or observation.project_id is None or observation.profile_id is None:
            return
        sequence = await self._store.next_sequence(observation.project_id, observation.profile_id)
        await self._store.save(
            SessionRecord(
                result.session_id,
                observation.project_id,
                observation.profile_id,
                SessionDisplayIdentity(
                    str(observation.project_id), str(observation.profile_id), "recovered", sequence
                ),
                SessionState.ORPHANED,
                datetime.now(UTC),
                # Keyword, not positional: provenance is the tenth field and every rebuild
                # that reached it positionally is exactly how it gets dropped.
                orphan_provenance=OrphanProvenance.ADOPTED,
            )
        )


def _event_for_reconciliation(
    record: SessionRecord, result: ReconciliationResult
) -> LifecycleEvent | None:
    """Translate only safe, documented divergence repairs into lifecycle events."""
    if result.state is record.state:
        return None
    if result.reason == "startup_missing" and record.state is SessionState.STARTING:
        return LifecycleEvent.STARTUP_ERROR
    if result.reason == "terminal_live":
        # FAILED belongs here as much as STARTING does. Readiness is judged from a pane's
        # output within a bounded window, so an agent that is slow or quiet is recorded as
        # having failed while its pane keeps working; the matrix has always allowed
        # FAILED -> RUNNING for exactly this repair, and nothing else ever issued it. A
        # live pane means a live process, because an agent that exits kills its pane.
        if record.state in {
            SessionState.STARTING,
            SessionState.FAILED,
            SessionState.UNTRUSTED,
        }:
            # UNTRUSTED belongs here for a reason the other two do not have: the folder-trust
            # question is answered *in the pane* (DEC-047), and nothing reports that back to
            # this service. Observing that the dialog has gone is the only way a record ever
            # leaves this state by being answered, so a policy without this line would let a
            # session enter UNTRUSTED and never leave it.
            return LifecycleEvent.READY
        if record.state is SessionState.STOP_REQUESTED:
            # Still a *timeout*, and it must stay one. DEC-022 split `GRACEFUL_STOP_NEVER_SENT`
            # out of this event for the case where nothing was ever signalled — but that is
            # `SessionService.graceful_stop` seeing `unknown_session` from the terminal, which
            # is a different producer from this one. Here the pane is live and the record has
            # been sitting in STOP_REQUESTED since a stop that was sent: the exit sequence went
            # out, the wait ran out, and the agent is still there. Two call sites recording two
            # events for what reads like one failure is exactly the shape that invites a
            # "consistency" fix, so the difference is written here rather than left to be
            # inferred.
            #
            # **Not exhaustive, and the gap is worth knowing rather than papering over.**
            # `graceful_stop` writes GRACEFUL_STOP_REQUESTED — which persists STOP_REQUESTED —
            # *before* it calls the terminal, so a process that dies in that window leaves a
            # durable STOP_REQUESTED behind a stop that never left the host. The next pass sees
            # a live pane and lands here, recording a timeout for it. That is the same
            # over-claim DEC-022 removed from the other producer, surviving in a narrower
            # crash-recovery case this branch cannot tell apart: the record stores the event,
            # not the observation, so nothing here can distinguish it. Named because it is
            # exactly the reasoning a reader needs, and it is *not* an argument for merging the
            # two events — that would give the ordinary case the wrong name to fix the rare one.
            return LifecycleEvent.GRACEFUL_STOP_TIMED_OUT
    if result.reason == "terminal_missing" and record.state is SessionState.UNTRUSTED:
        # Not RECONCILED_TERMINAL_MISSING, which lands in ENDED and would assert that a
        # session ran and finished. This one never ran: the agent quit at its own dialog, or
        # something outside took the pane. The matrix reaches ENDED from UNTRUSTED only via
        # TRUST_DECLINED, which is *this service* answering the question -- and it did not.
        return LifecycleEvent.STARTUP_ERROR
    if result.reason == "pane_dead" and record.state is SessionState.UNTRUSTED:
        # The common way an untrusted session ends, not a rare one. Every managed pane is
        # armed with `remain-on-exit` (`adapters/tmux/gateway.py`), so an agent that quits at
        # its own dialog does not vanish -- it leaves a dead pane, which reads as `pane_dead`
        # and never as `terminal_missing`. Without this branch the record sat in UNTRUSTED
        # forever, `notifiable`, telling the owner an agent was waiting for them to answer
        # something, about a process that had already exited; the only way out was a force
        # stop on a session that was already dead.
        #
        # STARTUP_ERROR rather than RECONCILED_PANE_DEAD for the reason the `terminal_missing`
        # branch below gives: PRESERVED means "the agent exited; its output is preserved for
        # inspection", and a session that never got past its trust dialog has no output worth
        # the claim.
        return LifecycleEvent.STARTUP_ERROR
    if result.reason == "pane_dead" and record.state is SessionState.RUNNING:
        return LifecycleEvent.RECONCILED_PANE_DEAD
    if result.reason == "terminal_missing" and record.state in {
        SessionState.RUNNING,
        SessionState.STOP_REQUESTED,
        SessionState.PRESERVED,
        # A failed launch with no pane has nothing left to act on. Its `pane_dead` twin has no
        # branch on purpose: `remain-on-exit` keeps that output on screen to be read.
        SessionState.FAILED,
    }:
        return LifecycleEvent.RECONCILED_TERMINAL_MISSING
    if result.reason == "ambiguous_terminal" and record.state not in {
        SessionState.ENDED,
        SessionState.ORPHANED,
    }:
        return LifecycleEvent.AMBIGUOUS_TERMINAL_EVIDENCE
    return None


class SessionLocks:
    """The asyncio locks `SessionService` takes around the mutations it issues.

    Every mutation it issues, not only the ones that end a session: the previous wording said
    "destructive mutations", which read as though a graceful stop were outside the lock, and it
    is not. But the set is bounded by the **caller** rather than by the kind of change, and
    saying "every state-changing mutation" would assert a guarantee this class does not give.
    `ReconciliationService` above is the counter-example, and it is not a hypothetical one: it
    is constructed with a store and a readiness check and no locks at all (`bootstrap.py`), runs
    on a timer beside the service (`_reconcile_periodically`), and writes `record_event`
    directly, so a reconciliation pass racing an owner's stop on the same session is not
    serialized by anything here.

    Which lock covers what also differs, because a session id is not always in hand yet:
    `launch` and `resume` take `operation()` alone — the record does not exist to key on — and
    `resume` adds `for_conversation`. `for_session` covers the mutations of a record that is
    already stored.
    """

    def __init__(self) -> None:
        self._locks: dict[SessionId, asyncio.Lock] = {}
        self._conversation_locks: dict[tuple[ProfileId, ProviderConversationId], asyncio.Lock] = {}
        self._active_operations = 0
        self._accepting_operations = True
        self._drained = asyncio.Event()
        self._drained.set()
        #: Set inside an admitted operation, so one nested in it is admitted too. Without it a
        #: caller holding an operation across "persist, then act" (the rollover pass) would
        #: have its act refused by a drain that began in between -- after the persist, which
        #: is the one order that cannot be undone. The drain waits for the outer one instead.
        self._inside: ContextVar[bool] = ContextVar(f"inside_operation_{id(self)}", default=False)

    def for_session(self, session_id: SessionId) -> asyncio.Lock:
        return self._locks.setdefault(session_id, asyncio.Lock())

    def session_is_busy(self, session_id: SessionId) -> bool:
        """Whether a mutation is in flight on this session right now.

        Deliberately does **not** use `for_session`, which is a `setdefault` and would mint a
        lock for every session merely asked about -- turning a read into an allocation on a
        map that lives as long as the process.

        This is what lets `ReconciliationService` stay off a record whose own caller is
        between two writes. Reading `locked()` is sound here because both sides run on the
        one event loop in the one process: the reconciler is a task beside the service, not a
        thread, so there is no window between this answer and acting on it. It says nothing
        about the *other* writer DEC-005 accepts -- the local TUI drives its own
        `SessionService` in a separate process with its own `SessionLocks`, and no asyncio
        lock spans processes. ("The local TUI", not "the local terminal": this file uses
        *terminal* for the `TerminalPort` both services share in-process, which is a
        different thing.)
        """
        lock = self._locks.get(session_id)
        return lock is not None and lock.locked()

    def for_conversation(
        self, profile_id: ProfileId, source_id: ProviderConversationId
    ) -> asyncio.Lock:
        return self._conversation_locks.setdefault((profile_id, source_id), asyncio.Lock())

    @asynccontextmanager
    async def operation(self):
        """Track a mutation so shutdown can finish it without admitting new work.

        Work nested inside an operation already admitted is part of it, not new work, so it is
        admitted while draining.
        """
        if not self._accepting_operations and not self._inside.get():
            raise MutationsDraining("mutations are draining")
        self._active_operations += 1
        self._drained.clear()
        token = self._inside.set(True)
        try:
            yield
        finally:
            self._inside.reset(token)
            self._active_operations -= 1
            if self._active_operations == 0:
                self._drained.set()

    @property
    def draining(self) -> bool:
        """Whether the admission gate has shut: a long wait outside any operation (the restart
        pass's nudges) reads it to stop early rather than hold shutdown up."""
        return not self._accepting_operations

    async def drain(self) -> None:
        """Close the mutation admission gate and wait for active operations to finish."""
        self._accepting_operations = False
        await self._drained.wait()
