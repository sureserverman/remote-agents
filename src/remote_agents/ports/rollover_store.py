"""Durable rollovers: one row per rollover, an append-only history, and lineage read off both.

A rollover is its own object rather than fields on `SessionRecord`, whose rebuild is positional
(`domain/models.py`), so an appended field risks a silent mis-rebuild (DEC-115). Lineage --
"continued from" and "continued as" -- is therefore never stored on a session; it is derived
from COMPLETED rollovers, so a rollover that failed after launching a successor links nothing.

Rows live in the domain store so a change wakes the store watcher on both surfaces (DEC-090).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.rollover import RolloverKind, RolloverState
from remote_agents.ports.handoff_envelopes import HandoffDestination

REQUEST_WRITTEN = "request written"
"""The history detail `record_request` writes: the owner's request was handed to the workflow.
A row reads it to tell a written request from one still waiting for its checkout's slot."""

TRUST_UNANSWERED = "the folder-trust question went unanswered"
"""The detail of a `successor-untrusted` ending held on folder trust alone (R12); any other
detail on that code names the dialog only the owner may answer (BL-146)."""

LIMIT_HOLD = "waiting: usage limit resets at "
"""A rollover held on a spent usage limit (R7), followed by the reset's ISO instant."""


LIMIT_HOLD_UNDATED = "waiting: usage limit"
"""A rollover held on a limit stop that names no reset."""

UNDATED_PATIENCE = timedelta(hours=5)
"""How long a stop that names no reset holds: the shortest window an agent publishes. Nothing
says when such a limit lifts, and the lift pass never decides one (DEC-108), so past this the
rollover goes on as after a lift, and the agent's own answer says whether it was one."""

LIMIT_OVER = "usage limit lifted early"
"""Noted when a hold ends before the reset it named: the waits then count from this row."""

TYPING_AGAIN = "typing again after the limit"
"""Noted *before* a successor's one message is typed a second time. Found by a process that did
not write it, with no outcome after it, whether the text landed is unknown (DEC-099)."""

TYPED_AGAIN = "typed again after the limit"
"""Noted once that second typing landed: the adoption wait counts from this row."""

NOT_TYPED_AGAIN = "not typed again after the limit: "
"""Noted when it was refused or may not have landed, followed by why: it is not tried again."""

TYPING_UNCONFIRMED = NOT_TYPED_AGAIN + "unconfirmed"
"""Noted when that second typing may have landed: no later hold of the state types again."""


@dataclass(frozen=True, slots=True)
class LimitHold:
    """The newest usage-limit hold of a rollover's current state, read off its history."""

    until: datetime | None
    """The reset it waits for, or None when nobody knows it."""
    noted_at: datetime
    repeated: bool
    """The message was typed again after an earlier hold of this state, and met a limit again."""
    ended_at: datetime | None = None
    """When it ended ahead of its reset; None while it stands, and when the reset ended it."""
    typing: bool = False
    """The second typing was begun (`TYPING_AGAIN`)."""
    outcome: str | None = None
    """What came of it: `TYPED_AGAIN`, or `NOT_TYPED_AGAIN` and why."""
    outcome_at: datetime | None = None
    unsure: bool = False
    """A typing after an earlier hold of this state may have landed (`TYPING_UNCONFIRMED`):
    nothing is typed after this one (DEC-099)."""

    @property
    def ends_by(self) -> datetime:
        """When it ends at the latest: its reset, or the end of `UNDATED_PATIENCE`."""
        return self.until or self.noted_at + UNDATED_PATIENCE

    @property
    def over_at(self) -> datetime:
        """Where a wait behind this hold starts to count. An end found late, by a service that was
        down, counts from the hold's own end."""
        return self.outcome_at or min(self.ended_at or self.ends_by, self.ends_by)

    @property
    def stands(self) -> bool:
        """Whether nothing but its own reset can have ended it yet."""
        return self.ended_at is None and not self.typing and self.outcome is None

    def open_at(self, moment: datetime) -> bool:
        """Whether it still holds at `moment`: it stands, and its latest end is ahead."""
        return self.stands and self.ends_by > moment


def limit_hold(events: Sequence[RolloverEvent]) -> LimitHold | None:
    """The newest limit hold noted since the state's last move, or None.

    `events` in history order. A hold noted before the last move held a state the rollover has
    left. Order, never timestamps, decides, since a move and a note can share an instant."""
    ended_at = outcome = outcome_at = None
    typing = False
    found: LimitHold | None = None
    for event in reversed(events):
        if event.from_state is not event.to_state:
            break
        detail = event.detail or ""
        if found is not None:
            if detail == TYPED_AGAIN:
                return replace(found, repeated=True)
            if detail == TYPING_UNCONFIRMED:
                found = replace(found, unsure=True)
        elif detail == LIMIT_HOLD_UNDATED or detail.startswith(LIMIT_HOLD):
            try:
                until = (
                    None
                    if detail == LIMIT_HOLD_UNDATED
                    else datetime.fromisoformat(detail[len(LIMIT_HOLD) :])
                )
            except ValueError:
                return None
            found = LimitHold(until, event.created_at, False, ended_at, typing, outcome, outcome_at)
        elif detail == LIMIT_OVER:
            ended_at = event.created_at
        elif detail == TYPING_AGAIN:
            typing = True
        elif outcome is None and (detail == TYPED_AGAIN or detail.startswith(NOT_TYPED_AGAIN)):
            outcome, outcome_at = detail, event.created_at
    return found


HANDOFF_KEPT = "handoff kept for a retry"
"""Noted when a workflow rollover fails and no session answered its handoff: its `ready` stays
on disk, so the owner's Retry rollover can run it again (R11)."""

HANDOFF_SPENT = "handoff spent: "
"""Noted when a workflow rollover fails after some session answered its handoff, followed by
`accepted` or the `failed` envelope's code: the writer allows one outcome per id (R11)."""

HANDOFF_WAITS = "a later handoff waits: "
"""Noted on a failed rollover whose running predecessor wrote a later `ready`, followed by its
id: that `ready` waits for the owner's Rollover now, and the failed one's own is stale (R11)."""

OWNER_RETRIED = "owner retried"
"""The history detail of the owner's Retry rollover, the one move out of FAILED (R11)."""


def _this_attempt(events: Sequence[RolloverEvent]) -> Sequence[RolloverEvent]:
    """The events since the owner's last retry: an earlier attempt's notes speak for it only."""
    for index in range(len(events) - 1, -1, -1):
        if events[index].detail == OWNER_RETRIED:
            return events[index + 1 :]
    return events


def handoff_spent(events: Sequence[RolloverEvent]) -> str | None:
    """The code this attempt's handoff was spent with (`accepted` or a `failed` code), or None."""
    for event in _this_attempt(events):
        detail = event.detail or ""
        if detail.startswith(HANDOFF_SPENT):
            return detail[len(HANDOFF_SPENT) :]
    return None


HANDOFF_TAKES = "takes the later handoff: "
"""Noted on the owner's request when the failed rollover before it held a later `ready`: the one
`ready` written before the asking that the request still takes (R11)."""


def handoff_taken(events: Sequence[RolloverEvent]) -> str | None:
    """The waiting handoff id an owner's request takes, or None."""
    for event in events:
        detail = event.detail or ""
        if detail.startswith(HANDOFF_TAKES):
            return detail[len(HANDOFF_TAKES) :]
    return None


def handoff_waits(events: Sequence[RolloverEvent]) -> str | None:
    """The id of the newest later `ready` this attempt's failure holds back, or None."""
    waiting = None
    for event in _this_attempt(events):
        detail = event.detail or ""
        if detail.startswith(HANDOFF_WAITS):
            waiting = detail[len(HANDOFF_WAITS) :]
    return waiting


def retryable(rollover: Rollover, events: Sequence[RolloverEvent]) -> bool:
    """Whether Retry rollover may run `rollover` again from its own handoff (R11): a failed
    workflow rollover whose `ready` was kept, that no session answered, and that no later
    handoff of its predecessor has made stale."""
    attempt = [event.detail for event in _this_attempt(events)]
    return (
        rollover.state is RolloverState.FAILED
        and rollover.kind is RolloverKind.WORKFLOW
        and rollover.handoff_id is not None
        and HANDOFF_KEPT in attempt
        and handoff_spent(events) is None
        and handoff_waits(events) is None
    )


def attempts(events: Sequence[RolloverEvent]) -> int:
    """How many times the owner retried this rollover: its launch key's suffix (R11)."""
    return sum(1 for event in events if event.detail == OWNER_RETRIED)


TRUST_HOLD = "trust-hold: successor on its folder-trust dialog"
"""The history detail that holds a rollover for its successor's folder trust (DEC-125). Its
presence is the durable fact that nothing was typed at the launch, the one case a later pass may
still type; a row reads it to say the rollover is waiting for trust. Written by
`record_successor` in the transaction that records the successor, so neither exists alone."""

OWNER_HOLD = "owner-hold: successor waits on "
"""The prefix of the history detail a pass writes, once, on finding a held successor on a dialog
only the owner may answer (BL-146): `OWNER_HOLD + <the dialog's name>`, the name its vertical
declares (`ComposerScreen.owner_dialogs`). The rollover holds as for `TRUST_HOLD`, which is
written with it and is still the fact that nothing was typed; a row reads this one to say what
the successor waits on."""

TRUSTED_WAITING = "trusted: waiting for an idle predecessor"
"""The history detail a pass writes, once, on finding a trust-held successor trusted but its
predecessor working (DEC-125). Its time starts the wait for idle; a row reads it to say so."""


NOTE_ASKED = "note requested"
"""The history detail a note rollover's pass records *before* typing its request (BL-119):
present, the request is never typed again (DEC-004), and its time starts the note's
patience. A row reads it to say the rollover waits for the note rather than for an idle
session."""


NOTE_FOLDER = "note folder: "
"""The history detail's prefix a note rollover records once, before its own folder is made,
followed by the folder it is made in (DEC-147 as amended 2026-12-20): every later step reads
it back, so the request, the read, the successor's message and the cleanup name one folder even
if where the session works changes meanwhile."""


NOTE_FIRST_TYPED = "first message typed"
"""The history detail a note rollover records *before* typing its successor's first message
(BL-119). Its time is the line a finished turn must cross to count as the successor's adoption:
a turn the successor finished before it was typed to never read the note."""


class IllegalRolloverMove(ValueError):
    """An `advance` the domain matrix does not allow; nothing was written."""


@dataclass(frozen=True, slots=True)
class ResolvedRolloverDestination:
    project_id: ProjectId
    destination: HandoffDestination


@dataclass(frozen=True, slots=True)
class RolloverTarget:
    """Immutable launch/adoption data resolved before any successor can start."""

    version: int
    project_id: ProjectId
    destination: HandoffDestination
    source_plan: str | None
    selection: tuple[bool, int | None, int | None] | None
    ready_sha256: str | None
    permissions: PermissionPreset | None

    def __post_init__(self) -> None:
        d = self.destination
        valid = (
            type(self.version) is int
            and self.version in (1, 2)
            and isinstance(d, HandoffDestination)
            and isinstance(d.root, Path)
            and d.root.is_absolute()
            and all(isinstance(v, str) for v in (d.branch, d.plan, d.locator))
            and (
                d.master_plan is None
                or (isinstance(d.master_plan, str) and d.master_plan.startswith("/"))
            )
            and (self.source_plan is None or isinstance(self.source_plan, str))
            and (self.permissions is None or isinstance(self.permissions, PermissionPreset))
        )
        if self.version == 2:
            valid = valid and (
                bool(d.branch)
                and d.plan.startswith("/")
                and re.fullmatch(r"Task \d+\.\d+", d.locator) is not None
                and isinstance(self.source_plan, str)
                and self.source_plan.startswith("/")
                and isinstance(self.ready_sha256, str)
                and re.fullmatch(r"[0-9a-f]{64}", self.ready_sha256) is not None
                and isinstance(self.selection, tuple)
                and len(self.selection) == 3
                and type(self.selection[0]) is bool
                and all(v is None or (type(v) is int and v > 0) for v in self.selection[1:])
            )
        elif self.version == 1:
            valid = valid and (
                self.source_plan is None
                and self.selection is None
                and self.ready_sha256 is None
                and d.master_plan is None
                and d.locator == ""
            )
        if not valid:
            raise ValueError("invalid stored rollover target")


@dataclass(frozen=True, slots=True)
class Rollover:
    """One stored rollover; project_id is the source, target.project_id the destination.

    `plan` is carried and shown, never opened or interpreted by the receiver.
    """

    id: str
    handoff_id: str | None
    """None only while REQUESTED: the owner asked, and no `ready` has arrived yet."""
    predecessor_session_id: SessionId
    successor_session_id: SessionId | None
    project_id: ProjectId
    profile_id: ProfileId
    reason: str
    """`workflow` when a `ready` envelope opened it, `owner` when the owner asked first."""
    plan: str | None
    state: RolloverState
    failure_code: str | None
    failure_detail: str | None
    requested_at: datetime
    updated_at: datetime
    source_root: Path | None = None
    target: RolloverTarget | None = None
    kind: RolloverKind = RolloverKind.WORKFLOW
    """`note` for the owner's plan-less press; every row stored before migration 27 is a
    `workflow` one."""


@dataclass(frozen=True, slots=True)
class RolloverEvent:
    """One row of a rollover's history. `from_state` is None on the row that created it, and
    equals `to_state` on a row that recorded something without a move (the successor)."""

    from_state: RolloverState | None
    to_state: RolloverState
    failure_code: str | None
    """The move's own cause, kept on the history row too, so the audit names it (DEC-022)."""
    detail: str | None
    created_at: datetime


class RolloverStore(Protocol):
    """Rollovers in the domain store. Every write is one transaction with its history row."""

    async def open_for_ready(
        self,
        predecessor: SessionId,
        handoff_id: str,
        *,
        project_id: ProjectId,
        profile_id: ProfileId,
        plan: str | None,
        at: datetime,
        source_root: Path | None = None,
        target: RolloverTarget | None = None,
    ) -> Rollover | None:
        """Open a HANDOFF_READY rollover for a `ready` envelope.

        Idempotent on `handoff_id`: a handoff already seen returns its row as it stands, in any
        state, so one envelope read on every pass opens one rollover -- but only to the
        predecessor and project it was opened for; any other caller gets None. A REQUESTED row
        for this predecessor is advanced instead of opening another. None when the predecessor
        already has a different open rollover, and None when its latest rollover FAILED or
        STOP_FAILED and the owner has not asked again: then a `ready` waits for the owner.
        """
        ...

    async def freeze(
        self, rollover_id: str, source_root: Path, target: RolloverTarget | None, *, at: datetime
    ) -> Rollover:
        """Bind an unset source/target once, refusing later changes; safe for legacy holds."""
        ...

    async def request(
        self,
        predecessor: SessionId,
        *,
        project_id: ProjectId,
        profile_id: ProfileId,
        at: datetime,
        kind: RolloverKind = RolloverKind.WORKFLOW,
    ) -> Rollover | None:
        """Open a REQUESTED rollover for the owner's "Rollover now" (kind `workflow`) or
        "Rollover with a note" (kind `note`, id `n-<20 hex>`); None when one is open, of either
        kind. A `note` row is never advanced by `open_for_ready`."""
        ...

    async def advance(
        self,
        rollover_id: str,
        to_state: RolloverState,
        *,
        at: datetime,
        successor_session_id: SessionId | None = None,
        failure_code: str | None = None,
        failure_detail: str | None = None,
        detail: str | None = None,
        expected_from: RolloverState | None = None,
    ) -> Rollover:
        """Move a rollover by the domain matrix and append the move to its history.

        `expected_from` makes the move conditional on the state the caller read: a row moved
        since by another writer -- the pass in `serve`, while a surface acts -- is refused with
        `IllegalRolloverMove` rather than moved from wherever it now stands.

        A successor id, once recorded, is kept by later moves that pass None and never replaced.
        From ADOPTING on a successor must be recorded, and it is never the predecessor. Raises
        `IllegalRolloverMove` for a move these rules or the matrix refuse, and `LookupError`
        for no such row.
        """
        ...

    async def record_successor(
        self, rollover_id: str, successor: SessionId, *, at: datetime, held: bool = False
    ) -> Rollover:
        """Record the session a launch just started, while SUCCESSOR_STARTING, as its own
        history row. The launch mints the id, so it is known only after the state that licensed
        the launch is persisted. Idempotent for the same id; any other is `IllegalRolloverMove`.
        With `held`, a `TRUST_HOLD` row is appended in the same transaction: a successor up on
        its trust dialog is never recorded without the hold that says nothing was typed.
        """
        ...

    async def record_request(self, rollover_id: str, *, at: datetime) -> bool:
        """Record, while REQUESTED, that the owner's request is about to be written, as its own
        history row. True the first time only: the request is written once, after this record,
        so a restart finds it recorded and never asks again (DEC-004). False in any other state.
        """
        ...

    async def note(
        self,
        rollover_id: str,
        detail: str,
        *,
        at: datetime,
        expected_state: RolloverState | None = None,
    ) -> None:
        """Append a history row recording something that happened without a move -- a restart
        finding the rollover where it stands. Nothing else changes; `LookupError` for no row.

        With `expected_state`, the row is appended only while the rollover is in it, judged in
        the same transaction; otherwise `IllegalRolloverMove` and nothing is written. That is
        what a record-before-act needs when another writer (the owner's cancel) may move the
        rollover between the caller's read and its record."""
        ...

    async def retry(self, rollover_id: str, *, at: datetime) -> Rollover | None:
        """The owner's Retry rollover: a FAILED workflow rollover back to HANDOFF_READY, its
        successor and failure cleared, history noting `OWNER_RETRIED` (R11). None when it is
        no longer FAILED, is not a workflow's, or its predecessor has another open rollover.
        The caller decides it is `retryable`; the store only makes the move once."""
        ...

    async def get(self, rollover_id: str) -> Rollover | None: ...

    async def open_rollovers(self) -> tuple[Rollover, ...]:
        """Every rollover not in a terminal state, oldest request first."""
        ...

    async def events(self, rollover_id: str) -> Sequence[RolloverEvent]: ...

    async def latest_for(
        self, predecessor: SessionId, *, include_cancelled: bool = False
    ) -> Rollover | None:
        """The newest rollover of `predecessor` that was not cancelled, in any state -- the one
        whose FAILED or STOP_FAILED holds the next `ready`, so the one a row reports."""
        ...

    async def continued_from(self, session_id: SessionId) -> SessionId | None:
        """The predecessor this session completed a rollover from, if any."""
        ...

    async def continued_as(self, session_id: SessionId) -> SessionId | None:
        """The successor this session completed a rollover to, if any."""
        ...

    async def latest_for_each(self, predecessors: Sequence[SessionId]) -> dict[SessionId, Rollover]:
        """`latest_for` of every predecessor at once: one read, whatever the count (BL-126)."""
        ...

    async def events_for_each(
        self, rollover_ids: Sequence[str]
    ) -> dict[str, tuple[RolloverEvent, ...]]:
        """`events` of every rollover at once, each oldest first: one read."""
        ...

    async def lineage_for_each(
        self, session_ids: Sequence[SessionId]
    ) -> tuple[dict[SessionId, SessionId], dict[SessionId, SessionId]]:
        """`(continued_from, continued_as)` of every session at once: one read.

        Each maps a session to the other end of its newest COMPLETED rollover, as the two
        single reads do; a session with none is absent."""
        ...
