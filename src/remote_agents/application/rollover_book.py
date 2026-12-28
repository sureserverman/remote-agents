"""Ask for, cancel and read rollovers -- what both surfaces call (DEC-046, DEC-115).

Neither surface launches, types or stops anything for a rollover. Asking writes a REQUESTED row
and nothing else; the pass in `serve` is what hands the request to the workflow and acts on
the `ready` the workflow writes back, so "Rollover now" never bypasses the workflow's own gate
(brief §32). A cancel is offered only before the workflow answered: from HANDOFF_READY on, a
successor may already be starting, and only the pass may end the rollover then.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from remote_agents.application.session_actions import (
    CANCEL_ROLLOVER,
    NOTE_ROLLOVER,
    NOTE_ROLLOVER_UNAVAILABLE,
    RETRY_ROLLOVER,
    ROLLOVER,
    ROLLOVER_UNAVAILABLE,
    rollover_actions,
    rollover_outcome,
)
from remote_agents.domain.models import ProfileId, ProjectId, SessionId, SessionRecord
from remote_agents.domain.rollover import RolloverKind, RolloverState
from remote_agents.ports.rollover_setting import RolloverSettingPort
from remote_agents.ports.rollover_store import (
    HANDOFF_TAKES,
    IllegalRolloverMove,
    Rollover,
    RolloverEvent,
    RolloverStore,
    handoff_waits,
    retryable,
)


@dataclass(frozen=True, slots=True)
class RolloverReadings:
    """What a listing's rows need of the rollover store, read once for all of them.

    `latest` is each session's newest non-cancelled rollover, `events` each of those
    rollovers' history oldest first, and the two lineage maps the other end of each session's
    newest COMPLETED rollover. A session with nothing is absent from a map.
    """

    latest: Mapping[SessionId, Rollover]
    events: Mapping[str, Sequence[RolloverEvent]]
    continued_from: Mapping[SessionId, SessionId]
    continued_as: Mapping[SessionId, SessionId]


_OWNER_CANCELLABLE = (RolloverState.REQUESTED, RolloverState.HANDOFF_READY)
"""Where an owner's stop may end a rollover: before a successor is started. From
SUCCESSOR_STARTING on a successor may exist, and only the pass ends the rollover."""


class RolloverBook:
    """The rollover use cases both surfaces share, over the one domain store."""

    def __init__(
        self,
        store: RolloverStore,
        *,
        rollable: frozenset[ProfileId | str] = frozenset(),
        note_rollable: frozenset[ProfileId] = frozenset(),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        #: Which profiles may roll over with a note (`profiles_that_roll_over_with_a_note`,
        #: the verticals' `note_rollover`), handed in for `rollable`'s reason. Empty offers
        #: Rollover with a note on nothing.
        self._note_rollable = note_rollable
        #: Which programs roll over (`adapters.agents.registry.profiles_that_roll_over`, keyed
        #: as a pane's controls are), handed in by the composition because neither this layer
        #: nor a surface may name a provider. A session is matched by the program its pane was
        #: read to run. Empty offers Rollover now on nothing.
        self._rollable = rollable
        self._now = now

    @property
    def rollable(self) -> frozenset[ProfileId | str]:
        return self._rollable

    async def offered(
        self, record: SessionRecord, switch: RolloverSettingPort | None
    ) -> tuple[str, ...]:
        """`session_actions.rollover_actions` for `record`, with the switch and its open
        rollover read now -- the one read both surfaces draw their rollover rows from (DEC-007).
        No switch reads as off."""
        rollover = await self.open_for(record.session_id)
        return rollover_actions(
            record.state,
            record.profile_id,
            self._rollable,
            program=record.cli_generation,
            switch_on=await _switch_on(switch),
            open_state=None if rollover is None else rollover.state,
            note_rollable=self._note_rollable,
            retryable=rollover is None and await self._retryable(record.session_id) is not None,
        )

    async def _retryable(self, session_id: SessionId) -> Rollover | None:
        """`session_id`'s failed rollover the owner may run again from its own handoff (R11)."""
        latest = await self._store.latest_for(session_id)
        if latest is None or not retryable(latest, await self._store.events(latest.id)):
            return None
        return latest

    async def press(
        self, action: str, record: SessionRecord, switch: RolloverSettingPort | None
    ) -> str:
        """Perform a pressed rollover action on `record` and say what happened, in the words
        both surfaces show. Writes or withdraws at most one row; never launches, types or stops.

        Rollover now re-checks the policy at issue time (DEC-007) -- a button or key drawn
        before the switch went off, or the session stopped, asks for nothing. An open rollover
        is not part of that re-check: it is the store's own refusal, and says "already open".
        """
        if action == ROLLOVER:
            if ROLLOVER not in rollover_actions(
                record.state,
                record.profile_id,
                self._rollable,
                program=record.cli_generation,
                switch_on=await _switch_on(switch),
                open_state=None,
            ):
                return ROLLOVER_UNAVAILABLE
            asked = await self.request(
                record.session_id, project_id=record.project_id, profile_id=record.profile_id
            )
            return rollover_outcome(ROLLOVER, done=asked is not None)
        if action == NOTE_ROLLOVER:
            # The switch is read only to hand the policy its argument: the note rollover is
            # offered whatever it says (OD-2), so its position never refuses this press.
            if NOTE_ROLLOVER not in rollover_actions(
                record.state,
                record.profile_id,
                self._rollable,
                program=record.cli_generation,
                switch_on=await _switch_on(switch),
                open_state=None,
                note_rollable=self._note_rollable,
            ):
                return NOTE_ROLLOVER_UNAVAILABLE
            asked = await self.request_note(
                record.session_id, project_id=record.project_id, profile_id=record.profile_id
            )
            return rollover_outcome(NOTE_ROLLOVER, done=asked is not None)
        if action == CANCEL_ROLLOVER:
            return rollover_outcome(CANCEL_ROLLOVER, done=await self.cancel(record.session_id))
        if action == RETRY_ROLLOVER:
            # Re-checked at the press (DEC-007): a button drawn before the switch went off, the
            # session stopped, or its handoff was answered or replaced, runs nothing.
            failed = await self._retryable(record.session_id)
            if RETRY_ROLLOVER not in rollover_actions(
                record.state,
                record.profile_id,
                self._rollable,
                program=record.cli_generation,
                switch_on=await _switch_on(switch),
                open_state=None,
                retryable=failed is not None,
            ):
                return rollover_outcome(RETRY_ROLLOVER, done=False)
            assert failed is not None
            retried = await self._store.retry(failed.id, at=self._now())
            return rollover_outcome(RETRY_ROLLOVER, done=retried is not None)
        raise ValueError(f"not a rollover action: {action!r}")

    async def request(
        self, session_id: SessionId, *, project_id: ProjectId, profile_id: ProfileId
    ) -> Rollover | None:
        """Ask for `session_id` to be rolled over at its workflow's next gate. None when it
        already has an open rollover: one at a time per session, whoever opened it.

        When the failed rollover before it holds a later `ready` (R11), the request names that
        one: it is the only `ready` written before the asking the request takes."""
        before = await self._store.latest_for(session_id)
        waiting = (
            None
            if before is None or before.state is not RolloverState.FAILED
            else handoff_waits(await self._store.events(before.id))
        )
        requested = await self._store.request(
            session_id, project_id=project_id, profile_id=profile_id, at=self._now()
        )
        if requested is not None and waiting is not None:
            await self._store.note(requested.id, HANDOFF_TAKES + waiting, at=self._now())
        return requested

    async def request_note(
        self, session_id: SessionId, *, project_id: ProjectId, profile_id: ProfileId
    ) -> Rollover | None:
        """Ask for `session_id` to be rolled over with a note: a REQUESTED row of kind `note`,
        and nothing else. None when it already has an open rollover of either kind."""
        return await self._store.request(
            session_id,
            project_id=project_id,
            profile_id=profile_id,
            at=self._now(),
            kind=RolloverKind.NOTE,
        )

    async def cancel(self, session_id: SessionId) -> bool:
        """Withdraw `session_id`'s request while it is still only a request. False when there
        is none to withdraw -- no open rollover, or one the workflow has already answered."""
        rollover = await self.open_for(session_id)
        if rollover is None or rollover.state is not RolloverState.REQUESTED:
            return False
        try:
            await self._store.advance(
                rollover.id,
                RolloverState.CANCELLED,
                at=self._now(),
                detail="owner cancelled",
                # Only the request the owner saw: one the workflow answered since is the pass's.
                expected_from=RolloverState.REQUESTED,
            )
        except IllegalRolloverMove:
            # The pass moved it first (the `ready` arrived): the rollover is under way, and the
            # cancel has nothing left to withdraw.
            return False
        return True

    async def cancel_for_owner(self, session_id: SessionId, why: str) -> bool:
        """End `session_id`'s open rollover as CANCELLED by the owner, with `why` as its cause,
        before the owner's Stop, Force stop or Fresh acts on the session (R10). True when one
        was cancelled.

        Only before a successor is started (`_OWNER_CANCELLABLE`). The move is made only from
        the state read, so a pass that moved the row in between wins and the row is read
        again: REQUESTED becoming HANDOFF_READY is still cancelled, a successor starting is
        not. Without this, the stop ended the pane under an open rollover, and the pass then
        failed it `predecessor-gone` (2026-11-27 12:24).

        A rollover already past that keeps going, its history noting `why`: from ADOPTING on
        it completes over a stopped predecessor, and a successor still held on its trust
        dialog fails `predecessor-gone` naming the owner (`RolloverPass`)."""
        for _ in range(len(_OWNER_CANCELLABLE) + 1):
            rollover = await self.open_for(session_id)
            if rollover is None:
                return False
            if rollover.state not in _OWNER_CANCELLABLE:
                await self._store.note(rollover.id, why, at=self._now())
                return False
            try:
                await self._store.advance(
                    rollover.id,
                    RolloverState.CANCELLED,
                    at=self._now(),
                    detail=why,
                    expected_from=rollover.state,
                )
            except IllegalRolloverMove:
                continue
            return True
        return False

    async def open_for(self, session_id: SessionId) -> Rollover | None:
        """The open rollover whose predecessor is `session_id`, if any."""
        for rollover in await self._store.open_rollovers():
            if rollover.predecessor_session_id == session_id:
                return rollover
        return None

    async def open_rollovers(self) -> tuple[Rollover, ...]:
        return await self._store.open_rollovers()

    async def events(self, rollover_id: str) -> Sequence[RolloverEvent]:
        """A rollover's history, oldest first -- a row reads its notes (`waiting:`) from it."""
        return await self._store.events(rollover_id)

    async def latest_for(self, session_id: SessionId) -> Rollover | None:
        """`session_id`'s newest rollover that was not cancelled, open or ended -- what its row
        reports (`session_views.rollover_marks`)."""
        return await self._store.latest_for(session_id)

    async def continued_from(self, session_id: SessionId) -> SessionId | None:
        return await self._store.continued_from(session_id)

    async def continued_as(self, session_id: SessionId) -> SessionId | None:
        return await self._store.continued_as(session_id)

    async def marks_for(self, session_ids: Sequence[SessionId]) -> RolloverReadings:
        """Every listed session's rollover reads, in three store reads whatever the count.

        `latest_for`, the events of each rollover found and both ends of the lineage, for a
        whole listing at once -- what `session_views.rollover_marks` reads per row. Before
        this a refresh of either surface cost up to six reads per row (BL-126, item 3). No
        sessions reads nothing.
        """
        if not session_ids:
            return RolloverReadings({}, {}, {}, {})
        latest = await self._store.latest_for_each(session_ids)
        events = await self._store.events_for_each([rollover.id for rollover in latest.values()])
        continued_from, continued_as = await self._store.lineage_for_each(session_ids)
        return RolloverReadings(latest, events, continued_from, continued_as)


async def _switch_on(switch: RolloverSettingPort | None) -> bool:
    """The switch, or off with none and for a file that cannot be read."""
    if switch is None:
        return False
    try:
        return await switch.read()
    except Exception:
        return False
