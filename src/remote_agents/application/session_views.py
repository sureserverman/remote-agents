"""What a session looks like in a list, and which directories may be offered as areas.

Both of these were written twice, once per frontend, with byte-identical bodies — the row at
`adapters/telegram/service.py: _session_row_label` and `adapters/tui/model.py: session_row`,
each carrying a comment naming the other (BL-031); the area predicate at
`_selectable_area`/`selectable_area`, docstring included.

**This is the move DEC-029 already made once, finished.** That decision put `state_word` into
`application/session_actions.py` on the argument that what a state is *called* is lifecycle
policy rather than surface rendering, and that byte-identical copies are how the two surfaces
broke together. `state_word` moved; the line that renders it did not, so the two surfaces went
on holding their own copies of the format around a shared word.

**Rendering, not presentation.** These return plain strings for a frontend to place. Nothing
here escapes HTML, measures UTF-16 units, or knows what a keyboard is — DEC-014 keeps the
encodable-once boundary per surface, and a shared renderer sits *upstream* of both presenters
rather than absorbing either. `adapters/telegram/presenters.py` still escapes what it sends
and the Textual side still hands its rows to a widget.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, tzinfo
from enum import Enum
from math import ceil
from typing import TYPE_CHECKING, Protocol, TypedDict

from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.relative_time import age, age_short, until
from remote_agents.application.session_actions import state_word
from remote_agents.domain.cli_generation import generation_label, launch_token
from remote_agents.domain.models import (
    OrphanProvenance,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.projects import ProjectIdentity
from remote_agents.domain.rollover import TERMINAL, RolloverKind, RolloverState
from remote_agents.ports.agent_activity import BackgroundWork
from remote_agents.ports.agent_usage import (
    AgentUsage,
    ContextWindow,
    LimitsAbsence,
    LimitsNote,
    ResetInventory,
    SessionSpend,
    UsageWindow,
)
from remote_agents.ports.current_step import CurrentStep, CurrentWork, PlanProgress, StepKind
from remote_agents.ports.git_checkout import GitSummary
from remote_agents.ports.limit_account import AccountLimits, Count, KeyFileFault, Money, RowLayout
from remote_agents.ports.rollover_store import (
    LIMIT_HOLD_UNDATED,
    NOTE_ASKED,
    NOTE_FIRST_TYPED,
    OWNER_HOLD,
    REQUEST_WRITTEN,
    TRUST_HOLD,
    TRUST_UNANSWERED,
    TRUSTED_WAITING,
    Rollover,
    RolloverEvent,
    handoff_spent,
    handoff_waits,
    limit_hold,
    retryable,
)
from remote_agents.ports.schedules import Once, Repeat, Schedule, When
from remote_agents.ports.terminal import PromptReason

if TYPE_CHECKING:
    from remote_agents.application.limit_accounts import LimitAccountSetting
    from remote_agents.ports.provider_descriptor import LimitsSourceSpec

_LOG = logging.getLogger(__name__)


def session_row(record: SessionRecord) -> str:
    """One list row. The state word comes from the shared policy, never from `state.value`.

    Both surfaces had this exact line, independently, which is how they rendered both kinds
    of ORPHANED identically (BL-031). `state_word` is the single authority, and now so is
    this.

    The identity is `display.rendered` rather than the generated parts, so a renamed session
    reads under its new name. The two are indistinguishable on any record without a custom
    label, which is most of them, so it is pinned by a test rather than left to inspection.
    """
    word = state_word(record.state, record.orphan_provenance)
    return f"{rendered_with_generation(record)} · {word} · {age(record.created_at)}"


class StateGroup(Enum):
    """The four buckets a listed session falls into, in the order a list shows them.

    A `SessionState` is the lifecycle's word; a group is how a *list* arranges those words so
    the owner can scan it -- what is working, what is between states, what needs a hand, and
    what is kept for reading. Both surfaces draw the same four buckets (the bot as headed
    sections, the local surface as a coloured glyph and a count), so the mapping from state to
    bucket lives here once rather than as two dictionaries that agree today (DEC-029, DEC-043).

    Definition order is presentation order and `tuple(StateGroup)` is how a surface walks it.
    """

    ACTIVE = "active"
    IN_TRANSITION = "in_transition"
    NEEDS_ATTENTION = "needs_attention"
    PRESERVED = "preserved"


_GROUP_OF_STATE: dict[SessionState, StateGroup] = {
    SessionState.RUNNING: StateGroup.ACTIVE,
    SessionState.STARTING: StateGroup.IN_TRANSITION,
    SessionState.STOP_REQUESTED: StateGroup.IN_TRANSITION,
    SessionState.FAILED: StateGroup.NEEDS_ATTENTION,
    # Not IN_TRANSITION, though a launch is what produced it. Nothing is in flight: the agent
    # has finished starting and stopped, and it will stay stopped until a person answers. It
    # belongs beside the other rows that need a hand, which is where an owner scanning the
    # list looks for the thing that is waiting on them (DEC-010: the word carries the
    # condition, the colour is the second signal).
    SessionState.UNTRUSTED: StateGroup.NEEDS_ATTENTION,
    # Both provenances and the pre-migration `None`: DEC-020 gives the two kinds of ORPHANED
    # different *actions*, and the same place in the list -- an orphan is the row an owner most
    # needs to notice, whichever kind it is.
    SessionState.ORPHANED: StateGroup.NEEDS_ATTENTION,
    SessionState.PRESERVED: StateGroup.PRESERVED,
}
"""ENDED is deliberately absent: `listed_in_sessions` filters it before any grouping happens."""

_EMOJI_OF_GROUP: dict[StateGroup, str] = {
    StateGroup.ACTIVE: "\U0001f7e2",  # 🟢
    StateGroup.IN_TRANSITION: "\U0001f7e1",  # 🟡
    StateGroup.NEEDS_ATTENTION: "\U0001f534",  # 🔴
    StateGroup.PRESERVED: "\u26aa",  # ⚪
}


def state_group(state: SessionState) -> StateGroup | None:
    """Which bucket a state is listed under, or `None` for the one state no list shows.

    Keyed on the state alone and never on provenance, for the reason `listed_in_sessions`
    gives: DEC-020 distinguishes the two kinds of ORPHANED by what can be *done* to them, and
    a list that filed them apart would be inventing a third distinction nobody decided.
    """
    return _GROUP_OF_STATE.get(state)


def group_emoji(group: StateGroup) -> str:
    """The status mark for a whole bucket -- the one every member of it carries."""
    return _EMOJI_OF_GROUP[group]


def state_emoji(state: SessionState) -> str:
    """The status mark for a state, mapped through its group so the two can never disagree.

    Empty for ENDED rather than a fifth mark: nothing lists an ENDED row, and a mark for it
    would be a symbol the owner never learns. A surface that does render one has already made
    the mistake `listed_in_sessions` exists to prevent, and an empty string is the quietest
    honest answer to it.
    """
    group = state_group(state)
    return "" if group is None else group_emoji(group)


def group_counts(records: Iterable[SessionRecord]) -> dict[StateGroup, int]:
    """How many listed sessions sit in each bucket, every bucket present, in list order.

    Every group is a key even at zero, so a surface deciding to *omit* an empty bucket does so
    by reading a zero rather than by noticing an absence -- the two read the same on screen and
    differently in a test. Counted from the records handed in and never from a second read,
    which is the rule `_sessions_reply` already states for its own header.
    """
    counts = dict.fromkeys(StateGroup, 0)
    for record in records:
        group = state_group(record.state)
        if group is not None:
            counts[group] += 1
    return counts


def session_identity(record: SessionRecord) -> str:
    """`project · agent[ · label]` -- the compact name both surfaces put on a two-line row.

    The mode (`regular`, `resumed`, `recovered`) and the sequence are deliberately not here.
    `SessionDisplayIdentity.rendered` carries both because a one-line list needed every token to
    keep siblings apart; the two-line row spends its second line on the state instead and puts
    the sequence in its own weight beside the name, so the surfaces need the name on its own.
    The custom label stays: it is the one token the owner chose. `display.rendered` remains
    the full identity where a screen wants it -- the local surface's breadcrumb, for one.
    """
    display = record.display
    named = f"{display.project_slug} · {display.agent_label}"
    # A `cursor-agent` pane not yet verified to run Grok says so beside its name, on both
    # surfaces (DEC-177).
    generation = _generation_label(record)
    if generation is not None:
        named = f"{named} ({generation})"
    return f"{named} · {display.custom_label}" if display.custom_label else named


ADOPTED_NOTE = "may still be running"
"""What an adopted orphan's row appends, in the words `_ADOPTED_ORPHAN_EXPLANATION` uses.

The strongest honest tense, for the reason that explanation gives: `reconcile` never observes an
ORPHANED record again, so a pane that died weeks ago and one still working read identically.
"""


@dataclass(frozen=True, slots=True)
class Lineage:
    """The other end of a completed rollover, as a row names it.

    `sequence` is that session's `display.sequence`, or None when no record of it could be
    found -- the link is still a fact then, and the row says so without a number.
    """

    sequence: int | None


@dataclass(frozen=True, slots=True)
class RolloverMark:
    """What one row says about its session's rollovers -- a value handed in, never read here.

    `state` is the predecessor's latest non-cancelled rollover while it is open, or when it
    ended FAILED or STOP_FAILED (the end that holds its next `ready`); lineage comes from
    COMPLETED rollovers only, so a failure links nothing (DEC-115). Built by `rollover_marks`
    from `Backend.rollovers`, so both surfaces hand their rows the same one (DEC-046).
    """

    state: RolloverState | None = None
    continued_from: Lineage | None = None
    continued_as: Lineage | None = None
    waiting: bool = False
    """A REQUESTED rollover held back behind another session's request in its checkout."""
    trust_hold: bool = False
    """A SUCCESSOR_STARTING rollover held for its successor, which is still asking (DEC-125)."""
    route: str | None = None
    hold_reason: str | None = None
    failure_reason: str | None = None
    idle_wait: bool = False
    """A SUCCESSOR_STARTING rollover whose trusted successor waits for this session's idle."""


_ROLLOVER_NOTES: dict[RolloverState, str | None] = {
    RolloverState.REQUESTED: "rollover pending · waiting for workflow boundary",
    RolloverState.HANDOFF_READY: "starting successor",
    RolloverState.SUCCESSOR_STARTING: "starting successor",
    RolloverState.ADOPTING: "successor validating handoff",
    # One line for both: the successor has accepted, and the predecessor is being stopped --
    # waiting for its idle composer first, then the stop. The owner's next step is the same.
    RolloverState.SUCCESSOR_ACCEPTED: "successor accepted · stopping",
    RolloverState.PREDECESSOR_STOPPING: "successor accepted · stopping",
    # No state line: a completed rollover is said by its lineage instead.
    RolloverState.COMPLETED: None,
    RolloverState.FAILED: "rollover failed · predecessor preserved",
    RolloverState.STOP_FAILED: "stop failed · use force stop",
    # No line: a withdrawn request is not asking, and `rollover_marks` never reports one.
    RolloverState.CANCELLED: None,
    RolloverState.WORKFLOW_FINISHED: "workflow complete · no successor needed",
}
"""Every state decided (brief §31), a line or a deliberate None, indexed rather than `.get`-ed
so a state added without a decision raises on the first row that carries it."""

_WAITING_NOTE = "rollover pending · waiting for another session's request"
"""REQUESTED, held back: the checkout's one `request.json` is another session's until it ends."""

_NOTE_IDLE_NOTE = "rollover with a note · waiting for this session to be idle"
"""REQUESTED, kind `note`: the request for a note goes in once this session's pane is idle."""

_NOTE_ASKED_NOTE = "rollover with a note · waiting for the session's note"
"""REQUESTED, kind `note`, asked: the agent was asked for its note and has not written it."""

_NOTE_READING_NOTE = "rollover with a note · successor reading the note"
"""ADOPTING, kind `note`: the successor was typed the note's path and has not finished a turn."""

_TRUST_HOLD_NOTE = "starting successor · waiting for folder trust"
"""SUCCESSOR_STARTING, held: the successor is up on its folder-trust question (DEC-125)."""

_IDLE_WAIT_NOTE = "starting successor · waiting for this session to be idle"
"""SUCCESSOR_STARTING, trusted: the template goes in once this session's pane is idle."""


def rollover_note(mark: RolloverMark) -> str | None:
    """`state line[ · continued from #N][ · continued as #N]`, or None for nothing to say."""
    pieces = []
    if mark.hold_reason is not None:
        pieces.append(mark.hold_reason)
    elif mark.state is RolloverState.REQUESTED and mark.waiting:
        pieces.append(_WAITING_NOTE)
    elif mark.state is RolloverState.SUCCESSOR_STARTING and mark.idle_wait:
        pieces.append(_IDLE_WAIT_NOTE)
    elif mark.state is RolloverState.SUCCESSOR_STARTING and mark.trust_hold:
        pieces.append(_TRUST_HOLD_NOTE)
    elif mark.state is not None and (line := _ROLLOVER_NOTES[mark.state]) is not None:
        pieces.append(line)
    if mark.failure_reason is not None:
        pieces.append(mark.failure_reason)
    if mark.route is not None:
        pieces.append(mark.route)
    if mark.continued_from is not None:
        number = mark.continued_from.sequence
        pieces.append(
            "continued from an earlier session" if number is None else f"continued from #{number}"
        )
    if mark.continued_as is not None:
        number = mark.continued_as.sequence
        pieces.append(
            "continued as a later session" if number is None else f"continued as #{number}"
        )
    return " · ".join(pieces) or None


def _rollover_failure_reason(code: str, detail: str | None = None) -> str:
    if code == "successor-untrusted" and detail and detail != TRUST_UNANSWERED:
        # It waited on a dialog only the owner may answer, which `detail` names (BL-146).
        return f"waiting on {detail} timed out"
    words = _ROLLOVER_FAILURE_WORDS.get(code, code.replace("-", " "))
    # What the pass saw, stored with the ending (R12), unless it names only the code.
    if not detail or code in detail or code == "successor-untrusted":
        return words
    return f"{words} ({detail})"


def _handoff_left(rollover: Rollover, events: Sequence[RolloverEvent]) -> str | None:
    """What a failed workflow rollover left of its handoff, and the press that uses it (R11)."""
    spent = handoff_spent(events)
    if spent is not None:
        return f"handoff spent: {spent}"
    if handoff_waits(events) is not None:
        return "a later handoff waits · Rollover now starts it"
    if retryable(rollover, events):
        return "handoff kept · Retry rollover runs it again"
    return None


_ROLLOVER_FAILURE_WORDS = {
    "successor-untrusted": "folder trust timed out",
    "successor-failed": "successor exited before acceptance",
    "adoption-timeout": "successor did not accept in time",
    "predecessor-not-idle": "predecessor stayed busy",
    "branch-mismatch": "destination branch changed",
    "destination-unregistered": "destination project is not registered",
    "ambiguous-destination": "destination matches several registrations",
    "destination-root": "destination checkout is unavailable",
    "stale-destination": "handoff or destination changed",
    "id-mismatch": "handoff identity did not match",
    "request-unanswered": "workflow did not answer the request in time",
    "request-lost": "workflow request is no longer present",
    "note-unwritten": "no handoff note was written in time",
    "note-refused": "the handoff note was not a plain file",
    "request-stale": "the press or its note went stale before it was acted on",
}


class _RolloverReadings(Protocol):
    latest: Mapping[SessionId, Rollover]
    events: Mapping[str, Sequence[RolloverEvent]]
    continued_from: Mapping[SessionId, SessionId]
    continued_as: Mapping[SessionId, SessionId]


class _RolloverReads(Protocol):
    """What the rows need of `Backend.rollovers` (`application.rollover_book`): one call that
    reads every listed session's rollover facts in a fixed number of store reads (BL-126)."""

    async def marks_for(self, session_ids: Sequence[SessionId]) -> _RolloverReadings: ...


class _SessionLister(Protocol):
    async def list_sessions(self) -> Iterable[SessionRecord]: ...


_REPORTED_ENDS = frozenset(
    {RolloverState.FAILED, RolloverState.STOP_FAILED, RolloverState.WORKFLOW_FINISHED}
)
"""The terminal states a row keeps showing: each holds the session's next `ready`."""


async def rollover_marks(
    rollovers: object | None,
    records: Iterable[SessionRecord],
    *,
    sessions: object | None = None,
    catalogue: Iterable[CatalogProject] = (),
    now: datetime | None = None,
) -> dict[str, RolloverMark]:
    """Each record's rollover mark, keyed by session id as a string; only rows with one.

    `rollovers` is `Backend.rollovers` and `sessions` is `Backend.sessions`, both typed
    `object` for the reason `Backend` gives; None for `rollovers` marks nothing, which is how a
    surface without the feature draws its rows unchanged. The other end of a lineage is named
    from `records` first, and only when it is not there -- typically a predecessor its
    completed rollover stopped, so ENDED and off the list -- from one `sessions` read.
    """
    if rollovers is None:
        return {}
    book: _RolloverReads = rollovers  # type: ignore[assignment]
    listed = tuple(records)
    catalogue = tuple(catalogue)
    project_ids = {r.session_id: str(r.project_id) for r in listed}
    sequences = {record.session_id: record.display.sequence for record in listed}
    found: dict[str, tuple[RolloverState | None, SessionId | None, SessionId | None]] = {}
    waiting: set[str] = set()
    held: dict[str, SessionId | None] = {}
    idle_waits: set[str] = set()
    routes: dict[str, str] = {}
    holds: dict[str, str] = {}
    failures: dict[str, str] = {}
    readings = await book.marks_for([record.session_id for record in listed])

    def history(rollover_id: str) -> Sequence[RolloverEvent]:
        return readings.events.get(rollover_id, ())

    for record in listed:
        latest = readings.latest.get(record.session_id)
        state = latest.state if latest is not None else None
        if state is not None and state in TERMINAL and state not in _REPORTED_ENDS:
            # COMPLETED: its lineage says it. CANCELLED never comes back from `latest_for`.
            state = None
        if (
            state in {RolloverState.FAILED, RolloverState.STOP_FAILED}
            and record.state is not SessionState.RUNNING
        ):
            # "predecessor preserved" and "use force stop" are about a running session; once it
            # has stopped since, either line would say something no longer true.
            state = None
        key = str(record.session_id)
        if latest is not None and (state is not None or latest.state is RolloverState.COMPLETED):
            if latest.target is not None:
                routes[key] = (
                    f"{project_name(str(latest.project_id), catalogue)} → "
                    f"{project_name(str(latest.target.project_id), catalogue)}"
                )
            details = {event.detail or "" for event in history(latest.id)}
            if any(d.startswith("waiting: legacy-destination-unbound") for d in details):
                holds[key] = "rollover held · original destination needs owner resolution"
            if state in {RolloverState.FAILED, RolloverState.STOP_FAILED} and latest.failure_code:
                failures[key] = _rollover_failure_reason(latest.failure_code, latest.failure_detail)
            left = (
                _handoff_left(latest, history(latest.id)) if state is RolloverState.FAILED else None
            )
            if left is not None:
                failures[key] = " · ".join(filter(None, (failures.get(key), left)))
        if (
            state is RolloverState.REQUESTED
            and latest is not None
            and latest.kind is RolloverKind.NOTE
        ):
            asked = any(event.detail == NOTE_ASKED for event in history(latest.id))
            holds[key] = _NOTE_ASKED_NOTE if asked else _NOTE_IDLE_NOTE
        elif (
            state is RolloverState.ADOPTING
            and latest is not None
            and latest.kind is RolloverKind.NOTE
            and any(event.detail == NOTE_FIRST_TYPED for event in history(latest.id))
        ):
            holds[key] = _NOTE_READING_NOTE
        elif state is RolloverState.REQUESTED and latest is not None:
            details = [event.detail or "" for event in history(latest.id)]
            waits = [d for d in details if d.startswith("waiting:")]
            if (
                any(not d.startswith(LIMIT_HOLD_UNDATED) for d in waits)
                and REQUEST_WRITTEN not in details
            ):
                waiting.add(str(record.session_id))
        if latest is not None and state is not None and state not in TERMINAL:
            hold = limit_hold(history(latest.id))
            if hold is not None and hold.open_at(now or datetime.now(UTC)):
                # Held on a spent usage limit (R7): said with the instant it lifts, if known.
                holds[key] = (
                    "rollover waits for the usage limit"
                    if hold.until is None
                    else f"rollover waits for the limit reset at {expiry_label(hold.until, True)}"
                )
        if state is RolloverState.SUCCESSOR_STARTING and latest is not None:
            details = {event.detail for event in history(latest.id)}
            owner = sorted(d for d in details if d and d.startswith(OWNER_HOLD))
            if TRUSTED_WAITING in details:
                idle_waits.add(str(record.session_id))
            elif owner:
                # Held on a dialog only the owner may answer (BL-146), said by its name until
                # the pass moves on: once answered, the next pass types or waits for idle.
                holds[key] = f"rollover held - successor waits on {owner[0][len(OWNER_HOLD) :]}"
            elif TRUST_HOLD in details:
                held[str(record.session_id)] = latest.successor_session_id
        before = readings.continued_from.get(record.session_id)
        after = readings.continued_as.get(record.session_id)
        if state is not None or before is not None or after is not None:
            found[str(record.session_id)] = (state, before, after)
    missing = {
        other
        for _state, before, after in found.values()
        for other in (before, after)
        if other is not None and other not in sequences
    }
    # A hold is said only while its successor is still asking: once the owner has trusted it,
    # the row would send them back to a question already answered. A successor no row lists
    # is looked up once; one nobody can find is not claimed to be asking.
    states = {record.session_id: record.state for record in listed}
    unlisted = {other for other in held.values() if other is not None and other not in states}
    if (missing or unlisted) and sessions is not None:
        lister: _SessionLister = sessions  # type: ignore[assignment]
        for record in await lister.list_sessions():
            if record.session_id in missing:
                project_ids[record.session_id] = str(record.project_id)
                sequences[record.session_id] = record.display.sequence
            if record.session_id in unlisted:
                states[record.session_id] = record.state
    for key, (_state, before, _after) in found.items():
        if key not in routes and before in project_ids:
            own = next(r for r in listed if str(r.session_id) == key)
            source = project_ids[before]
            if source != str(own.project_id):
                routes[key] = (
                    f"{project_name(source, catalogue)} → "
                    f"{project_name(str(own.project_id), catalogue)}"
                )
    asking = {
        key
        for key, other in held.items()
        if other is not None and states.get(other) is SessionState.UNTRUSTED
    }

    def lineage(other: SessionId | None) -> Lineage | None:
        return None if other is None else Lineage(sequences.get(other))

    return {
        key: RolloverMark(
            state,
            lineage(before),
            lineage(after),
            waiting=key in waiting,
            trust_hold=key in asking,
            idle_wait=key in idle_waits,
            route=routes.get(key),
            hold_reason=holds.get(key),
            failure_reason=failures.get(key),
        )
        for key, (state, before, after) in found.items()
    }


@dataclass(frozen=True, slots=True)
class SessionRowParts:
    """One listed session, taken apart so a surface can weight and colour each piece.

    `session_lines` joins these into the two plain lines the bot sends; the local surface draws
    each field in its own column and colour and so needs them apart. Both read *this*, which is
    what keeps the two renders one decision: which word, which age, whether a gauge is drawn at
    all, and what an adopted orphan's row confesses are all answered here and nowhere else.
    """

    identity: str
    sequence: int
    group: StateGroup
    state: str
    age: str
    gauge: str | None
    note: str | None
    git: str = ""
    """`git_token` of the session's git summary, or empty: drawn after the identity and the
    note, and the first thing a row drops at its narrow width (`with_token`)."""


UNREPORTED_NOTE = "activity not reported"
"""On a running row whose agent has none of this project's hooks in its settings: no "finished"
notice will come. `doctor` names the command that installs them."""


def context_mark(context: ContextWindow | None, threshold: int | None) -> str | None:
    """`context N% - roll over?` when the shown percentage is at or over the owner's figure.

    The figure is `[rollover] mark_at` for the session's profile (BL-119). The percentage is
    the one the gauge shows (`whole_percent`), so the mark never disagrees with the bar beside
    it. No figure, no reading, or a ceiling nobody knows marks nothing: a percentage of an
    unknown window would be invented (DEC-061). A mark only -- nothing is typed or pushed.
    """
    if threshold is None or context is None or context.used_fraction is None:
        return None
    shown = whole_percent(context.used_fraction * 100)
    return f"context {shown}% - roll over?" if shown >= threshold else None


#: The states whose pane may still be read: only there is an unbound `cursor-agent` row an
#: open question. An ended or failed one is never read again, so it is left unlabelled.
_READABLE_STATES = frozenset(
    {
        SessionState.STARTING,
        SessionState.UNTRUSTED,
        SessionState.RUNNING,
        SessionState.STOP_REQUESTED,
    }
)


def session_generation(record: SessionRecord) -> str | None:
    """The word for a pane not yet verified to run its agent, or None (DEC-177)."""
    return _generation_label(record)


def _generation_label(record: SessionRecord) -> str | None:
    if record.cli_generation is None and record.state not in _READABLE_STATES:
        return None
    return generation_label(record.profile_id, record.cli_generation)


def rendered_with_generation(record: SessionRecord) -> str:
    """`display.rendered` with `unverified` beside the agent of a pane not yet read, as every
    list row draws it -- for a message that names the session where the owner decides
    something about it, such as a trust question."""
    rendered = record.display.rendered
    generation = _generation_label(record)
    if generation is not None:
        named = f"{record.display.project_slug} · {record.display.agent_label}"
        rendered = rendered.replace(named, f"{named} ({generation})", 1)
    return rendered


def session_row_parts(
    record: SessionRecord,
    context: ContextWindow | None = None,
    rollover: RolloverMark | None = None,
    git: GitSummary | None = None,
    *,
    mark_at: int | None = None,
    waiting: bool = False,
    unreported: bool = False,
    paused: str | None = None,
) -> SessionRowParts:
    """Take one listed record apart for a two-line or columned row.

    **A gauge is drawn only for a RUNNING session.** That rule is the redesign's: a preserved or
    failed session's context is history, and a bar beside `failed` reads as a live figure. What it
    draws is `context_gauge`'s: a bar and a share where the ceiling is known, else the count alone
    (a bar with no denominator is DEC-061's forbidden inference drawn instead of written).

    Raises on ENDED rather than inventing a group for it, because no list is allowed to hand one
    in (`listed_in_sessions`), and a row quietly filed under "preserved" would hide exactly the
    widening DEC-017 forbids.

    **The note composes, in a fixed order:** what qualifies the state word (an adopted orphan's
    `ADOPTED_NOTE`) first, then the session's rollover (`rollover_note`: where it stands, then
    its lineage), each joined by ` · `. `rollover` is handed in, never read here; None draws
    the row exactly as it was before rollovers existed. Last, the owner's threshold mark
    (`context_mark`, with `mark_at` the figure for this session's profile), then
    `activity not reported` where nothing would tell the owner a turn ended (`unreported`), both
    on a RUNNING row only -- the same rule the gauge keeps.

    `paused` is the session's `paused_line`, also for a RUNNING row only. It leads the note, since
    it says what the state word `paused` means.
    """
    group = state_group(record.state)
    if group is None:
        raise ValueError("an ENDED session has no row; filter with `only_listed` first")
    gauge = None
    if record.state is SessionState.RUNNING and context is not None:
        gauge = context_gauge(context)
    note = (
        ADOPTED_NOTE
        if record.state is SessionState.ORPHANED
        and record.orphan_provenance is OrphanProvenance.ADOPTED
        else None
    )
    rolled = None if rollover is None else rollover_note(rollover)
    if rolled is not None:
        note = rolled if note is None else f"{note} · {rolled}"
    marked = context_mark(context, mark_at) if record.state is SessionState.RUNNING else None
    if marked is not None:
        note = marked if note is None else f"{note} · {marked}"
    if unreported and record.state is SessionState.RUNNING:
        note = UNREPORTED_NOTE if note is None else f"{note} · {UNREPORTED_NOTE}"
    if paused is not None and record.state is SessionState.RUNNING:
        note = paused if note is None else f"{paused} · {note}"
    return SessionRowParts(
        identity=session_identity(record),
        sequence=record.display.sequence,
        group=group,
        state=state_word(
            record.state, record.orphan_provenance, waiting=waiting, paused=paused is not None
        ),
        age=age_short(record.created_at),
        gauge=gauge,
        note=note,
        git="" if git is None else git_token(git),
    )


def session_lines(
    record: SessionRecord,
    context: ContextWindow | None = None,
    rollover: RolloverMark | None = None,
    *,
    mark_at: int | None = None,
    waiting: bool = False,
    unreported: bool = False,
) -> tuple[str, str]:
    """The two-line row: `identity #n` over `state · age[ · gauge][ · note]`.

    Beside `session_row` rather than in place of it, as the redesign's handoff asked: that
    function is pinned as the one-line format and stays importable, this is the two-line one.
    Plain strings, no markup -- the bot bolds the identity and leaves the sequence outside the
    bold, and that is its `escape()`-then-compose business (DEC-014), not this module's.
    """
    parts = session_row_parts(
        record, context, rollover, mark_at=mark_at, waiting=waiting, unreported=unreported
    )
    tail = " · ".join(piece for piece in (parts.state, parts.age, parts.gauge, parts.note) if piece)
    return f"{parts.identity} #{parts.sequence}", tail


#: How long one pane may hold up a list for its word, and how many are read at once.
WAITING_READ_SECONDS = 2.0
_WAITING_READS = 4


async def waiting_sessions(
    read: Callable[[SessionId], Awaitable[str | None]] | None,
    records: Iterable[SessionRecord],
    *,
    states: Collection[SessionState] = (SessionState.RUNNING,),
) -> dict[str, str]:
    """What the pane of each session in one of `states` asks the owner now, by session id.

    Read off the pane and never stored, so the word ends with the question. A few at a time, each
    bounded: a pane that fails or hangs costs its row the word, never the list."""
    if read is None:
        return {}
    turns = asyncio.Semaphore(_WAITING_READS)

    async def one(session_id: SessionId) -> str | None:
        async with turns:
            try:
                return await asyncio.wait_for(read(session_id), WAITING_READ_SECONDS)
            except Exception:
                _LOG.debug("a session's question could not be read", exc_info=True)
                return None

    asked = [record.session_id for record in records if record.state in states]
    reasons = await asyncio.gather(*(one(session_id) for session_id in asked))
    return {
        str(session_id): reason for session_id, reason in zip(asked, reasons, strict=True) if reason
    }


def with_project_names(
    records: Iterable[SessionRecord], catalogue: Iterable[CatalogProject]
) -> tuple[SessionRecord, ...]:
    """Re-render each record's project under the name the catalogue gives it.

    **The same argument DEC-029 made about a state's name, made about a project's.** What a
    project is *called* is one rule, and it was living in `adapters/telegram/service.py:
    _with_project_name` -- where the local surface could not reach it, and so rendered
    `SessionDisplayIdentity.project_slug` raw. That slug is the catalogue's `opaque_id`, a
    24-character sha256 prefix: a correct key and an unreadable name.

    Promoted rather than copied, and the distinction is the whole reason this function is
    here. A second copy in `adapters/tui/` would have been byte-identical to the bot's on the
    day it was written and answerable to nothing afterwards -- which is precisely BL-031, and
    precisely what this module's own docstring exists to record having ended. The twin is
    caught one step *before* it exists rather than one step after, by
    `tests/unit/application/test_session_views.py:
    test_no_adapter_redefines_the_row_or_the_area_predicate`, whose forbidden tuple names
    both spellings.

    The index is built once per call rather than per record: both callers pass a whole
    listing, and a per-record rebuild would walk a 97-project catalogue once per row.
    *Per call*, and not once per process -- a caller that invokes this on every navigation
    rebuilds it every time. That is deliberate rather than overlooked: the catalogue is
    mutable state on the surface holding it, and a cached index would need invalidating
    wherever a refresh lands. At a 97-project catalogue the rebuild is not measurable; the
    distinction is written down so nobody reads the sentence above as the stronger promise.
    """
    names = {project.opaque_id: project.name for project in catalogue}
    return tuple(
        _with_project_name(record, names.get(str(record.project_id))) for record in records
    )


def project_name(project_id: str, catalogue: Iterable[CatalogProject]) -> str:
    """One project's catalogue name, for a line about a project rather than a session record --
    its opaque id where the catalogue no longer names it, as `with_project_names` declines."""
    return next(
        (project.name for project in catalogue if project.opaque_id == project_id), project_id
    )


#: How long a surface waits before re-reading the catalogue again after a read that still did
#: not name every project on screen.
#:
#: **Shared because the alternative is the constant drifting between the two surfaces**, which
#: is BL-031's shape applied to a number instead of a function. It bounds the one case that
#: never resolves -- a session outliving its project's deregistration, which `_with_project_name`
#: already documents as one of its three declines -- while keeping the case that does resolve, a
#: project registered since the process started, to under a minute without a restart.
CATALOGUE_GAP_RETRY_SECONDS = 60.0


def unnamed_projects(
    records: Iterable[SessionRecord], catalogue: Iterable[CatalogProject]
) -> frozenset[str]:
    """The project ids in `records` that `catalogue` has no name for.

    **The question a stale snapshot cannot ask itself, asked in one place.** A surface holds
    the catalogue it last read, and `with_project_names` silently draws the opaque id for a
    record it cannot name -- correct, unreadable, and indistinguishable from a project that has
    genuinely gone. Empty here means every row on screen can be named; non-empty means a
    re-read is the only thing that could help.

    Deliberately *not* the re-read itself. How a surface re-reads its catalogue is that
    surface's own business -- the bot ranks by recency and decides whether opening a picker
    also drops the picker views it remembers; the local surface applies whichever of two
    orders the owner chose -- and DEC-043 keeps that split. What both must agree on is when
    there is anything to re-read *for*, which is this, and for how long a gap that never
    closes may go on asking, which is `CATALOGUE_GAP_RETRY_SECONDS` above.

    A frozenset rather than a bool because the ids are what a caller would log; today both
    callers only ask whether it is empty.
    """
    named = {project.opaque_id for project in catalogue}
    return frozenset(
        str(record.project_id) for record in records if str(record.project_id) not in named
    )


def _with_project_name(record: SessionRecord, name: str | None) -> SessionRecord:
    """One record under a readable project name, or exactly the record that came in.

    **Three ways to decline, and all three return the record rather than raising.** No name
    in the catalogue (a project deregistered or moved while its session runs); a name the
    slug already carries (nothing to do); and a name `SessionDisplayIdentity` refuses.

    That third one is the one worth stating. The identity demands a non-empty, single,
    printable token, and a catalogue name is a *directory* name -- under no such obligation.
    So `ValueError` here is not a fault, it is the domain declining to render a badly-named
    directory, and the honest answer is the unreadable-but-correct slug. Letting it out would
    take down every session list on both surfaces over one directory with a space in it.
    """
    if name is None or name == record.display.project_slug:
        return record
    try:
        display = replace(record.display, project_slug=name)
    except ValueError:
        return record
    return replace(record, display=display)


def selectable_area(value: str) -> bool:
    """Offer an existing directory only when the project identity rule also accepts it.

    A predicate where the domain answers by raising: a chooser screening candidate
    directories wants a yes or no per row, and `ProjectIdentity` is the authority on which
    ones could ever become a project. Catching `ValueError` alone is deliberate — anything
    else is a fault rather than a refusal, and swallowing it here would take the chooser down
    quietly on the value it was asked to screen.
    """
    try:
        ProjectIdentity(area=value, name=value)
    except ValueError:
        return False
    return True


def listed_in_sessions(record: SessionRecord) -> bool:
    """Whether a session belongs in the list a surface draws. Exactly ENDED does not.

    **The "exactly" is DEC-017's load-bearing word, not emphasis.** That decision keeps force
    stop clearing the record — a row the owner cannot clear was judged the worse failure than
    an over-confident message — and what makes a cleared row acceptable is that every *other*
    state stays visible and actionable. Widen this by one state and the sessions DEC-017
    promises remain reachable are stranded instead, with nothing to say so.

    So the test that guards it enumerates `SessionState` and asserts the whole set, rather
    than naming the states it happens to think of. The record is kept for audit either way;
    what ENDED has lost is anything left to reach, inspect or stop.

    **Provenance is not read, and must not be.** DEC-020 gives the two kinds of ORPHANED
    different *actions*; it gives them the same visibility, and an ORPHANED row is precisely
    the one an owner most needs to see.

    Both surfaces had this as an inline generator expression, and the TUI's carried a comment
    claiming it filtered "exactly as the bot filters it" — true when written, and checked by
    nothing.
    """
    return not record.closed


def only_listed(records: Iterable[SessionRecord]) -> tuple[SessionRecord, ...]:
    """The listable subset, in the order given.

    Order is the caller's: neither surface sorts here, and the row's own age column is what
    tells the owner how old a session is.
    """
    return tuple(record for record in records if listed_in_sessions(record))


class _ListReadableSessions(Protocol):
    """The two questions a list open asks, named so this module needs no use-case import.

    A Protocol rather than `SessionService` because `application/session_views.py` renders and
    filters; importing the service to type one argument would tie a rendering module to the
    one that owns locks and a store. The two frontends pass the same object either way.
    """

    async def refresh_readiness(self) -> object: ...

    async def list_sessions(self) -> Iterable[SessionRecord]: ...


async def listed_sessions(sessions: _ListReadableSessions) -> tuple[SessionRecord, ...]:
    """Refresh readiness, then return the sessions worth showing. The list-open read.

    Both surfaces did exactly this, in exactly this order, and nothing held them together.
    Neither half was the duplicate — `refresh_readiness` was always one method and
    `only_listed` has been shared since Stage 2 — so what was written twice was the *pairing*,
    which is the kind of duplicate no sweep for a repeated name can see.

    **The pairing is the interesting part, because it is deliberately not applied everywhere.**
    The pass rescans every record and runs a tmux capture per FAILED or UNTRUSTED session, so
    the paths that re-read one session — the bot's `_record`, the local surface's
    `current_record` —
    read without it, and both had written that reasoning down separately. Putting the pair
    here makes "a list open refreshes, a re-read does not" a single decision with one place to
    change it, instead of an agreement between two comments.

    Order is load-bearing and is the reason this is a function rather than two calls a caller
    makes: reading first would draw the list from records the pass is about to promote, so a
    launch that has just become ready would show as FAILED until the next open.

    What happens *after* is the caller's. The local surface hands the result to its console
    (ARCH-B3); the bot does not, because it hosts no console to arrange around a list it has
    just drawn. **Not "the bot has nothing to do with a console"** — it wires a hide-only
    composer of its own (`bootstrap._private_boundary`), so a stop from the phone steps the
    console aside before destroying a pane. That is the correction `application/backend.py`
    already records, and the narrow claim is the one worth repeating here: the asymmetry is in
    what each composer may *do*, not in who has one.
    """
    await sessions.refresh_readiness()
    return only_listed(await sessions.list_sessions())


OWNER_DIALOG_STATES = frozenset(
    {SessionState.STARTING, SessionState.UNTRUSTED, SessionState.RUNNING}
)
"""The states whose pane is read for a dialog only the owner can answer: a live pane that has
started, whether or not it is trusted yet. An ended session has no pane to read."""


class _OwnerDialogs(Protocol):
    def owner_dialog(self, session_id: SessionId) -> Awaitable[str | None]: ...


def owner_dialog_line(names: str) -> str:
    """`waits on <names> - answer it in its pane`: the owner's to answer, nothing to press."""
    return f"waits on {names} - answer it in its pane"


async def owner_dialog(sessions: _OwnerDialogs | None, record: SessionRecord) -> str | None:
    """The line for a dialog only the owner may answer on this session's pane, or None (BL-146).

    The dialog's name is the agent's vertical's (`ComposerScreen.owner_dialogs`, DEC-070); the
    sentence around it is this one, on both surfaces (DEC-091). Total: a pane read that fails
    costs only the line, never the detail it is drawn on.
    """
    if sessions is None or record.state not in OWNER_DIALOG_STATES:
        return None
    try:
        names = await sessions.owner_dialog(record.session_id)
    except Exception:
        _LOG.debug("the owner dialog read failed", exc_info=True)
        return None
    return owner_dialog_line(names) if isinstance(names, str) and names.strip() else None


AGENT_SAID_LABEL = "agent said"
"""The label on the agent's last words: they are its claim about its own turn, not a fact
this service measured, and the label keeps the two apart on both surfaces (BL-122, OD-3)."""


class _LastWords(Protocol):
    def __call__(self, session_ids: Sequence[str]) -> Awaitable[Mapping[str, str]]: ...


def agent_said_line(words: str) -> str:
    """`agent said: <words>`, on one line whatever the words carried."""
    return f"{AGENT_SAID_LABEL}: {' '.join(words.split())}"


async def agent_said(last_words: _LastWords | None, session_ids: Sequence[str]) -> dict[str, str]:
    """Each listed session's `agent said:` line, from one read of the feed for all of them.

    The words are the newest finished turn the agent reported (the feed's `last_words`, which
    skips inferred rows and questions). A session with no such turn, or only blank words, has
    no line -- the surfaces then draw nothing rather than an empty label. No reader, or no
    sessions, reads nothing. Both surfaces draw what this returns, in these words (DEC-091).
    """
    if last_words is None or not session_ids:
        return {}
    words = await last_words(tuple(session_ids))
    return {
        session: agent_said_line(said)
        for session, said in words.items()
        if isinstance(said, str) and said.strip()
    }


def paused_line(runs: BackgroundWork | None) -> str:
    """`Paused: 2 shells and 1 helper agent still running`, for every place that says it (DEC-091).

    Counts only: no command or description of the work is known here. Where the agent gave no
    count, the line says that work runs and no number.
    """
    counted: list[str] = []
    if runs is not None:
        other = "other job" if runs.shells or runs.helpers else "background job"
        counted = [
            f"{count} {word}{'' if count == 1 else 's'}"
            for count, word in (
                (runs.shells, "shell"),
                (runs.helpers, "helper agent"),
                (runs.other, other),
            )
            if count
        ]
    *most, last = counted or ["background work"]
    what = f"{', '.join(most)} and {last}" if most else last
    return f"Paused: {what} still running"


class _PausedTurns(Protocol):
    def __call__(
        self, session_ids: Sequence[str]
    ) -> Awaitable[Mapping[str, BackgroundWork | None]]: ...


async def paused_lines(read: _PausedTurns | None, session_ids: Sequence[str]) -> dict[str, str]:
    """Each paused session's `paused_line`, from one read for all of them.

    Total, like `waiting_sessions`: a read that fails costs the lines, never the list."""
    if read is None or not session_ids:
        return {}
    try:
        paused = await read(tuple(session_ids))
    except Exception:
        _LOG.debug("the paused sessions could not be read", exc_info=True)
        return {}
    return {session: paused_line(runs) for session, runs in paused.items()}


def step_line(step: CurrentStep) -> str:
    """What the agent does now, and for how long: "Now: running `make test` (12 s)"."""
    if step.kind is StepKind.COMMAND:
        doing = f"running `{step.text}`" if step.text else "running a command"
    elif step.kind is StepKind.FILE:
        doing = f"editing {step.text or 'a file'}"
    elif step.kind is StepKind.TOOL:
        doing = f"using {step.text or 'a tool'}"
    else:
        doing = "a helper agent"
    lasted = age_short(step.began_at)
    return f"Now: {doing} ({lasted[:-1]} {lasted[-1]})"


def plan_line(plan: PlanProgress) -> str:
    return f"Plan: {plan.done} of {plan.total} step{'' if plan.total == 1 else 's'} done"


_STILL_ACTIVE = timedelta(minutes=10)


def last_active_line(at: datetime) -> str | None:
    """ "Active 4 s ago", or nothing for a time that is too long ago to say that it works.

    An agent says nothing during one long command or answer, so an old time is no sign that it is
    stuck, and is not drawn as one."""
    if datetime.now(UTC) - at > _STILL_ACTIVE:
        return None
    lasted = age_short(at)
    return f"Active {lasted[:-1]} {lasted[-1]} ago"


async def active_lines(
    read: Callable[[SessionId], Awaitable[datetime | None]] | None,
    record: SessionRecord,
    *,
    at_work: bool,
) -> tuple[str, ...]:
    """When a session's agent last said that it worked, or nothing.

    `at_work` is the page's own word that a turn or its background work runs, and waits for nobody.
    Total, as `work_lines` is."""
    if read is None or not at_work or record.state is not SessionState.RUNNING:
        return ()
    try:
        at = await read(record.session_id)
    except Exception:
        _LOG.debug("when a session was last active could not be read", exc_info=True)
        return ()
    line = None if at is None else last_active_line(at)
    return () if line is None else (line,)


async def work_lines(
    read: Callable[[SessionId], Awaitable[CurrentWork | None]] | None,
    record: SessionRecord,
    *,
    busy: bool,
) -> tuple[str, ...]:
    """What a session's agent does now and how far its plan is, or nothing.

    `busy` is the page's own word that a turn runs and waits for nobody: an agent names a call
    before the owner has allowed it, so a page that asks draws no step. Total: a read that fails
    costs the lines, never the page. Neither line is logged: the words are the owner's."""
    if read is None or not busy or record.state is not SessionState.RUNNING:
        return ()
    try:
        work = await read(record.session_id)
    except Exception:
        _LOG.debug("what a session is doing could not be read", exc_info=True)
        return ()
    if work is None:
        return ()
    step = () if work.step is None else (step_line(work.step),)
    return step if work.plan is None else (*step, plan_line(work.plan))


def usage_lines(usage: AgentUsage | None) -> tuple[str, ...]:
    """Render what a session has spent, or say plainly why there is nothing to render.

    Four outcomes, and keeping them distinct is the whole reason this returns a tuple rather
    than a string:

    - **`None`** — the reader could not match this session to a provider conversation. Usually
      temporary: an agent that has not written its first turn yet has no file to find, so the
      line says *yet* and the owner can reopen the screen.
    - **awaiting its screen** — the agent draws its figures and none has been seen yet.
    - **empty** — the provider matched and publishes nothing. Permanent, and said so, because
      an owner told "not yet" about cursor-agent would wait for a number that is never coming.
    - **anything else** — the context window, and only that.

    **Values, not sentences, since the redesign.** These used to open `Usage: …` / `Context: …`
    and close with a full stop; the bot now renders them as the value of a labelled fact line
    (`context  █████░░░ 62% · 124k / 200k declared`), so the label moved to the surface and
    the wording here is what sits after it. Still plain strings (DEC-043, DEC-014).

    **The plan's rate-limit windows used to render here too, and moving them out is the whole
    of Task 2.1.** They are the account's: both providers that publish one publish it for the
    plan, so the same figure was appearing under whichever session happened to be open and
    reading as that session's spend. `limit_rows` lays them out once per account instead. A
    reading may still *carry* windows — the reader is free to — and this function ignores them.

    A percentage is shown only where the ceiling is *known*, and there are two ways for it to
    be. Codex states it, so its line carries one. Claude records what each turn used and never
    the window it used it out of, so nothing can be derived from the transcript — deriving it
    from the model name would be this function guessing, and it would guess wrong the first time
    the owner switched models mid-session, which Claude Code lets them do. So Claude's line is a
    bare count **unless the owner declares the ceiling in config**, in which case it is used and
    stamped `declared` — see `_context_phrase`. A declared number is configuration, never an
    inference (DEC-061).
    """
    if usage is None:
        return ("no conversation matched yet",)
    if usage.awaits_screen:
        return ("not seen on its screen yet",)
    if usage.is_empty:
        return ("not reported by this agent",)
    if usage.context is None and usage.spend is not None:
        # The conversation is matched: its own figures stand under this (`spend_line`).
        return ()
    if usage.context is None:
        # Not the sentence above, and the difference is the point. `is_empty` means the provider
        # matched and publishes nothing -- permanent, and worded so. *This* is a reading that
        # carries something (windows, today) but no context, which is a conversation that has
        # not produced a turn yet and will. Collapsing the two told the owner Claude "does not
        # report" in the single most likely moment to open a session detail: launched, prompted,
        # still thinking. `ClaudeUsageReader` no longer produces this shape, but `AgentUsage` is
        # a port type and any reader may, so the distinction is kept where it is rendered rather
        # than left to one adapter's discipline.
        return ("no conversation matched yet",)
    return (_context_phrase(usage.context),)


def spend_line(spend: SessionSpend | None) -> str | None:
    """What a session used so far: "Used: 412k in, 38k out · $1.84", or nothing.

    The cost is the agent's own figure, and `~` marks one it calls an estimate. An agent that
    states none, or zero, has the tokens alone: "$0.00" would say that the session was free."""
    if spend is None or not (spend.tokens_in or spend.tokens_out):
        return None
    counts = (_tokens(count).replace(".0", "") for count in (spend.tokens_in, spend.tokens_out))
    used = "Used: {} in, {} out".format(*counts)
    if not spend.cost_usd:
        return used
    cost = dollars(spend.cost_usd)
    mark = "~" if spend.cost_estimated else ""
    return f"{used} · {mark}{'<$0.01' if cost == '$0.00' else cost}"


_STALE_READING_AGE = timedelta(minutes=30)
"""How old an account reading may be before a line says so.

Deliberately the same span `adapters.agents.claude.usage._STALE_LIMIT_AGE` discards a borrowed cache
after. The two do different things with it — that one withholds the figure, this one dates it —
because the cases differ: a borrowed number this project cannot vouch for is better absent,
while a provider's own number stays worth showing as long as it is labelled.
"""


@dataclass(frozen=True, slots=True)
class LimitPart:
    """One separately metered pool of a window as a surface draws it: its label and a whole
    percent *of its own pool*, so two parts never add up to their window's figure."""

    label: str
    percent: int
    title: str | None = None
    """`UsagePart.title`: what a line of its own calls the pool, or None for `label`."""


@dataclass(frozen=True, slots=True)
class LimitWindow:
    """One rate-limit window as a surface draws it: the provider's label, a whole percent, and
    how long until it resets (`None` when the provider did not say)."""

    label: str
    percent: int
    resets_in: str | None
    expected_percent: int | None = None
    """Where an even spend would stand today, in whole percent, or None when there is no pace.

    Only a window whose length is known has pace -- one that states its start, or one whose
    label names a length (`_length`) -- and only on a live reading with a reset time
    (DEC-106, DEC-117): a figure hours old says nothing about where the account is *today*, the
    same reason `_stale_for` dates it. Defaulted so a fixture that builds a window
    positionally keeps meaning "no pace".
    """
    pace_delta: int | None = None
    """`percent - expected_percent`: positive is ahead of an even spend. A value, never a word
    (DEC-043) -- how it is said, and in which colour, is the surface's."""
    parts: tuple[LimitPart, ...] = ()
    """The window's pools, or empty for a window with one figure. Last, and defaulted, so the
    positional fixtures above it keep meaning what they meant."""
    name: str | None = None
    """What a line labelled on its own calls this cell, when the column's kind would misname it.

    Set only on a pool `limit_rows` placed in a fixed column (`_placed`): Cursor's pool sits under
    `5h` and is not a five-hour figure, so a stacked line or the bot's block says `Cursor`
    where it would have said `5h`. None everywhere else, and the column's own word is used.
    """
    counted: str | None = None
    """What the percent is of where the provider states a count: `312 of 1,000 free requests used
    today · 688 left`. None for a window that is published as a percent."""
    resets_on: str | None = None
    """The local day a month resets, as `7 Jan`: `12d` alone is too coarse to plan by. None for
    every other window, and for a stale reading."""
    spare_a_day: float | None = None
    """What is left of a month over the days left of it, in percent a day. None for every other
    window, for a stale or a spent one, and in a month's last two days."""


@dataclass(frozen=True, slots=True)
class LimitAmount:
    """Dollars as a surface draws them, where a window would be a bar: `$7.60 left of $10`, or
    `$2.40 spent` where the provider states no total."""

    label: str
    text: str
    short: str
    """`text` without the total, for a cell that is too narrow for it."""
    full: str
    """`text`, and what was spent where `text` does not say it."""


FIXED_LIMIT_WINDOWS = ("5h", "week")
"""The window kinds every row laid out as `RowLayout.WINDOWS` draws, in this order, whatever it
published (DEC-100). A rule both surfaces follow, so it is spelled once; how a kind is labelled
and laid out stays each surface's."""


def column_cells(
    layout: RowLayout, windows: tuple[LimitWindow, ...]
) -> tuple[LimitWindow | None, ...]:
    """The window each of a table's two columns holds for a row, or None for an empty one.

    By kind on the fixed grid, by position in a row of named cells. A window in neither column
    is one of `long_windows`.
    """
    if layout is RowLayout.CELLS:
        first = windows[: len(FIXED_LIMIT_WINDOWS)]
        return first + (None,) * (len(FIXED_LIMIT_WINDOWS) - len(first))
    published = {window.label: window for window in windows}
    return tuple(published.get(kind) for kind in FIXED_LIMIT_WINDOWS)


def long_windows(row: LimitRow) -> tuple[LimitWindow, ...]:
    """The windows no column holds, in the order published: OpenCode Go's month. A table draws
    each on a line of its own under the row, whatever its figure (DEC-100's grid has two kinds)."""
    drawn = column_cells(row.layout, row.windows)
    return tuple(window for window in row.windows if window not in drawn)


def _placed(windows: tuple[LimitWindow, ...]) -> tuple[LimitWindow, ...]:
    """A named-cell row's windows with a pooled one taken apart, one pool per column.

    The owner's layout (2026-10-01): the first pool is drawn under `5h` and the second under
    `week`, each a cell like any other -- its own percent, the window's one reset, the window's
    expected share with the pool's own distance from it (DEC-117; none when the month states no
    reset) -- and named for its pool, so a line that labels itself says `Cursor` rather than
    `5h`. A third pool follows the fixed columns under its own
    name. The total is drawn nowhere: it decides a stop (DEC-110), and each pool's percent is
    of its own pool, so no cell could hold a sum.

    Only a row whose one window is pooled is placed. A pooled window beside another is laid out
    by kind, total and all; no provider publishes that shape.
    """
    if len(windows) != 1 or not windows[0].parts:
        return windows
    (window,) = windows
    columns = FIXED_LIMIT_WINDOWS + tuple(part.label for part in window.parts[2:])
    expected = window.expected_percent
    return tuple(
        LimitWindow(
            column,
            part.percent,
            window.resets_in,
            expected,
            None if expected is None else part.percent - expected,
            name=part.title or part.label,
        )
        for column, part in zip(columns, window.parts, strict=False)
    )


def row_cells(row: LimitRow) -> tuple[LimitWindow | LimitAmount | None, ...]:
    """What each of a table's two columns holds for a row: a window, or in the last column the
    row's first amount where no window took it.

    An amount is never in the first column, so the same account keeps it in one place whether or
    not its count was answered. The other amounts are for the opened row.
    """
    cells = column_cells(row.layout, row.windows)
    return (*cells[:-1], row.amounts[0]) if row.amounts and cells[-1] is None else cells


def is_pooled(row: LimitRow) -> bool:
    """Whether `limit_rows` placed this row's cells as the pools of one window.

    Only `_placed` names a cell, so a named cell is the mark. Spelled once here, because the
    pace slot (`pace_cell`) and both surfaces' layouts (the one reset the pools share) ask.
    """
    return any(window.name is not None for window in row.windows)


def pace_cell(row: LimitRow) -> LimitWindow | None:
    """The cell whose pace a row's one pace slot shows, or None when it has no pace.

    A surface has room for one pace slot per row, so which cell fills it is a rule
    both surfaces share rather than one each spells (DEC-043, DEC-091): the `week` cell, or for
    a pooled row -- whose cells `_placed` named -- its first pool, which is Cursor's own (the
    owner's pick, 2026-10-07; DEC-117).
    """
    window = (
        (row.windows[0] if row.windows else None)
        if is_pooled(row)
        else next((w for w in row.windows if w.label == "week"), None)
    )
    if window is None or window.expected_percent is None or window.pace_delta is None:
        return None
    return window


def summary_window(row: LimitRow) -> LimitWindow | None:
    """The one window a one-line summary shows, shared by both surfaces; None with no windows.

    A pooled row shows its first pool, the cell `pace_cell` chooses; any other row its fullest
    window, the earlier column winning a tie. A summary states this window's own pace.
    """
    if not row.windows:
        return None
    if is_pooled(row):
        return row.windows[0]
    return max(row.windows, key=lambda window: window.percent)


#: The one-line summary's longest agent name, and the shortest it is squeezed to: six cells,
#: `claude`'s length, which still tells `curso…` from `openc…` (BL-149: both surfaces).
SUMMARY_LONGEST_NAME = 8
SUMMARY_SHORTEST_NAME = 6

#: A paced kind in two characters, where a line has no room for the word: the one-line
#: summaries on both surfaces and every line of the bot's `/limits`.
_SHORT_LABELS = {"week": "wk", "day": "1d"}

#: The console's stacked lines shorten `week` and `month`, so that every account's bars start in
#: one column; they have room for `day`.
_STACKED_LABELS = {"week": "wk", "month": "mo"}

#: A month's summary label, pooled as Cursor's or plain as Grok's.
SUMMARY_MONTH_LABEL = "mo"


def short_label(kind: str) -> str:
    """A window kind as a two-character line writes it (`wk`, `1d`), else the kind itself."""
    return _SHORT_LABELS.get(kind, kind)


def stacked_label(kind: str) -> str:
    """A window kind as the console's stacked line writes it (`wk`), else the kind itself."""
    return _STACKED_LABELS.get(kind, kind)


def summary_label(row: LimitRow, window: LimitWindow) -> str:
    """The label a one-line summary puts before its bar: `mo` for a month, else short.

    None for a count, whose words have no short form: a label as long as `free today` would take
    the countdown from every line, and the account has no other bar to be told from.
    """
    if window.counted is not None:
        return ""
    month = is_pooled(row) or window.label in ("month", "monthly")
    return SUMMARY_MONTH_LABEL if month else short_label(window.label)


def summary_mark(row: LimitRow, shown: LimitWindow) -> str | None:
    """`■` for a spent window, else the short pace of the window on the line, else None.

    One function for both one-line summaries (BL-149): `=` on pace, `▲8` ahead, `▼3` behind.
    Pace is said only about the window the line shows, a month as well as a week, and never for
    a stale reading, whose pace `limit_rows` has already dropped.
    """
    if row.stale_for is not None:
        return None
    if shown.percent >= 100:
        return "■"
    if shown.pace_delta is None:
        return None
    delta = shown.pace_delta
    return "=" if delta == 0 else f"▲{delta}" if delta > 0 else f"▼{-delta}"


@dataclass(frozen=True, slots=True)
class SummaryFit:
    """How a one-line summary fits its width: the name's cells and what it still shows."""

    name_width: int
    show_reset: bool
    show_label: bool


def summary_fit(*, longest: int, fixed: int, label: int, reset: int, width: int) -> SummaryFit:
    """The shed order both one-line summaries keep, for every line at once.

    `fixed` is a line's cells besides the name, the label and the countdown; `label` is the
    widest window label's cells and its gap;
    `reset` is the countdown column's cells, 0 when no line has one. The name is squeezed
    first, down to `SUMMARY_SHORTEST_NAME`; then the countdown goes; then the label; and a line
    still too wide takes the rest from the name.
    """
    fixed += label
    name_width = min(SUMMARY_LONGEST_NAME, longest)
    show_reset = reset > 0
    if name_width + fixed + reset > width:
        name_width = max(SUMMARY_SHORTEST_NAME, min(name_width, width - fixed - reset))
    if name_width + fixed + reset > width:
        show_reset = False
        name_width = max(SUMMARY_SHORTEST_NAME, min(SUMMARY_LONGEST_NAME, width - fixed, longest))
    show_label = name_width + fixed <= width
    if not show_label:  # the last cell comes from the name, never from the figure or its mark
        name_width = max(1, min(name_width, width - fixed + label))
    return SummaryFit(name_width, show_reset, show_label)


def countdown(row: LimitRow, window: LimitWindow) -> str | None:
    """How long until `window` resets, or None when no surface may draw a countdown.

    None when the provider published no reset, and None for a stale reading: a countdown on a
    stale number is a claim about the present made from the past. The glyph beside it is the
    surface's.
    """
    if window.resets_in is None or row.stale_for is not None:
        return None
    return window.resets_in


_PACED_WINDOWS = {"week": timedelta(days=7), "day": timedelta(days=1)}
"""How long a window lasts, by the provider's own label, for a window that states no start
(DEC-106).

Codex's reader turns its `window_minutes` into the label and stops there. A window that states
its start -- Cursor's month, 28 to 31 days -- is measured over its own two ends instead
(DEC-117), and a `month` that states none over the calendar month before its reset
(`_month_before`). A 5h window has no pace -- it is gone before an even spend means anything --
and an unknown label with no start is left without one rather than guessed.
"""


_UNPACED_WINDOWS = frozenset({"5h"})
"""Windows that never have pace, even when their start is known (DEC-106)."""


def _month_before(resets: datetime) -> datetime:
    """The same day of the month before, or that month's last day when it has no such day.

    An inference, not a figure: OpenCode Go says only that its allowance resets "every month of
    your billing cycle", never when a month began.
    """
    ends = resets.astimezone(UTC)
    last = ends.replace(day=1) - timedelta(days=1)
    return last.replace(day=min(ends.day, last.day))


def _length(window: UsageWindow, resets: datetime) -> timedelta | None:
    """How long a window lasts: by its own two ends, else by its label; None when unknown."""
    if window.starts_at is not None:
        return resets - window.starts_at
    if window.label == "month":
        return resets - _month_before(resets)
    return _PACED_WINDOWS.get(window.label)


def _pace(window: UsageWindow, percent: int, live: bool) -> tuple[int | None, int | None]:
    """A window's expected share and how far `percent` is from it; (None, None) for no pace."""
    # A 5h window turns over before a schedule means anything (DEC-106), whatever a reader
    # states about its start.
    if window.resets_at is None or not live or window.label in _UNPACED_WINDOWS:
        return None, None
    duration = _length(window, window.resets_at)
    if duration is None:
        return None, None
    elapsed = duration - (window.resets_at - datetime.now(UTC))
    expected = min(100, max(0, round(100 * elapsed / duration)))
    return expected, percent - expected


class _MonthAhead(TypedDict, total=False):
    resets_on: str
    spare_a_day: float


def _month_ahead(window: UsageWindow, percent: int, live: bool) -> _MonthAhead:
    """A live month's reset day, and the even daily share of what is left of it."""
    if window.label != "month" or window.resets_at is None or not live:
        return {}
    on = expiry_label(window.resets_at, True)
    days = (window.resets_at - datetime.now(UTC)) / timedelta(days=1)
    if percent >= 100 or days < 2:
        return {"resets_on": on}
    return {"resets_on": on, "spare_a_day": (100 - percent) / days}


@dataclass(frozen=True, slots=True)
class SwitchView:
    """The Settings switch a silent row is waiting on, for the view that opens the row."""

    title: str
    others: tuple[str, ...]
    """The labels of the values it is not on now. Each says what it reads and whom it calls."""


@dataclass(frozen=True, slots=True)
class LimitRow:
    """One account's windows, taken apart for a surface to lay out.

    `stale_for` is how long ago the figure was read, rendered by `age_short`, and only once that
    is old enough to be news -- `_dated`'s bound. `borrowed` is DEC-061's disclosure, the name
    of the file another program maintains, when the figure came from one.
    """

    account: str
    """The account's id: what an open row is remembered by."""
    windows: tuple[LimitWindow, ...]
    """Every window the account published, drawn in a column or not."""
    borrowed: str | None
    stale_for: str | None
    absence: str | None = None
    """The word for why the row has no figure, or None when it has one (`silent`).

    Defaulted so the many fixtures that build a populated row positionally keep working, and
    because a populated row genuinely has nothing to say here -- the two are exclusive.
    """

    banked: BankedView | None = None
    """The reset inventory as parts each surface lays out; None when the provider reports none."""

    read: str | None = None
    """How long ago the figure was read (`age_short`), whenever the reading says, stale or not.

    `stale_for` still decides everything staleness decides; this is the age a detail view
    states for a live reading too.
    """

    name: str | None = None
    """What the account is called, lower-cased; None shows its id."""

    switch: SwitchView | None = None
    """The Settings switch that would end `absence`; None when no switch would."""

    layout: RowLayout = RowLayout.WINDOWS
    """How the row is laid out: on the fixed grid, or under a header of its own."""

    amounts: tuple[LimitAmount, ...] = ()
    """The dollars the account states, the first of them the one its row draws."""

    key: str | None = None
    """Whose key was read for it, as "Pi's key"; None for an account that takes none."""

    @property
    def silent(self) -> bool:
        """Whether there is no figure to draw, so that `absence` is what the row says."""
        return not self.windows and not self.amounts

    @property
    def shown(self) -> str:
        """What a surface calls the account, whose id need not be what the owner calls it:
        `cursor-agent` runs Grok.
        """
        return self.name or self.account

    @property
    def absence_beside_name(self) -> str:
        """`absence` for a one-line summary, which cuts the end: without the switch's title, whose
        agent the line already names, so that "off" is not what is cut."""
        said = self.absence or ""
        return said.removeprefix(f"{self.switch.title}: ") if self.switch else said


@dataclass(frozen=True, slots=True)
class GrantView:
    """One group of banked resets: one kind, one expiry, as `_banked` groups them."""

    when: str
    """`expiry_label` of the group's expiry."""
    kind: str
    """The provider's words, whitespace collapsed, 80 characters at most."""
    quantity: int
    unusable: int
    """How many of `quantity` the provider marks unusable now."""


@dataclass(frozen=True, slots=True)
class BankedView:
    """A row's banked-reset inventory as data, so each surface words and lays it out itself."""

    total: int | None
    grants: tuple[GrantView, ...] = ()
    next_in: str | None = None
    """`until` the earliest known expiry, e.g. "21d"; None when no grant states one."""
    source: str | None = None
    age: str | None = None
    """How old the inventory is, only once that is news (`_stale_for`'s bound)."""
    unavailable: bool = False
    """The provider reports inventories and this read had none."""

    @property
    def detailed(self) -> int:
        return sum(grant.quantity for grant in self.grants)

    @property
    def unusable(self) -> int:
        return sum(grant.unusable for grant in self.grants)


_EXPIRY_WITH_TIME = timedelta(hours=48)
_EXPIRY_WITHOUT_YEAR = timedelta(days=300)


def expiry_label(instant: datetime | None, known: bool, now: datetime | None = None) -> str:
    """A banked reset's expiry in the local time zone, as short as it can be without doubt.

    The hour only under 48 hours away, the year only beyond 300 days. Both surfaces use it.
    """
    if instant is None:
        return "no expiry" if known else "unknown"
    local = instant.astimezone()
    away = instant - (now or datetime.now(UTC))
    label = f"{local.day} {local:%b}"
    if away < _EXPIRY_WITH_TIME:
        return f"{label} {local:%H:%M}"
    if away > _EXPIRY_WITHOUT_YEAR:
        return f"{label} {local:%Y}"
    return label


def _banked(inventory: ResetInventory | None, supported: bool) -> BankedView | None:
    """A reset inventory grouped by (expiry, known, kind) and ordered by expiry, as data."""
    if inventory is None:
        return BankedView(total=None, unavailable=True) if supported else None
    groups: dict[tuple[datetime | None, bool, str], int] = {}
    unusable: dict[tuple[datetime | None, bool, str], int] = {}
    for grant in inventory.grants:
        kind = " ".join(grant.kind.split())[:80] or "Unspecified reset"
        key = (grant.expires_at, grant.expiry_known, kind)
        groups[key] = groups.get(key, 0) + grant.quantity
        if grant.usable is False:
            unusable[key] = unusable.get(key, 0) + grant.quantity

    def order(key: tuple[datetime | None, bool, str]):
        instant, known, kind = key
        return instant is None, not known, instant, kind.casefold()

    now = datetime.now(UTC)
    keys = sorted(groups, key=order)
    expiries = [key[0] for key in keys if key[0] is not None]
    return BankedView(
        total=inventory.total,
        grants=tuple(
            GrantView(expiry_label(key[0], key[1], now), key[2], groups[key], unusable.get(key, 0))
            for key in keys
        ),
        next_in=until(min(expiries)) if expiries else None,
        source=inventory.source,
        age=_stale_for(inventory.observed_at),
    )


NOT_REPORTED = "never reported"
"""What `LimitsAbsence.NOT_REPORTED` would read as: the account publishes no limits at all.

No surface draws it: `limit_rows` gives such an account no row. The word is kept so that the
absence has a rendering, distinct from the others, the moment a surface chooses to show one.
*Never*, not *not*: the row beside it says *no reading yet*, and the difference between them is
whether waiting will help (DEC-061).
"""

NO_READING = "no reading yet"
"""What `LimitsAbsence.NO_READING` reads as: it does publish them, and none was found."""

UNREADABLE = "unreadable"
"""What `LimitsAbsence.UNREADABLE` reads as: the read failed. A fault, not a state."""

UNQUALIFIED = "unqualified"
"""What `LimitsAbsence.UNQUALIFIED` reads as: matched a shape with no measured sample yet."""

_ABSENCE_WORDS: dict[LimitsAbsence, str] = {
    LimitsAbsence.NOT_REPORTED: NOT_REPORTED,
    LimitsAbsence.NO_READING: NO_READING,
    LimitsAbsence.UNREADABLE: UNREADABLE,
    LimitsAbsence.UNQUALIFIED: UNQUALIFIED,
}
"""The word for each silence, chosen here once and rendered verbatim by both surfaces.

One a Settings switch would end names the switch instead (`_absence_phrase`).

DEC-043's split: the port decides *which* absence a reading is, presentation decides what it
is called. Two surfaces choosing their own phrases would be two vocabularies for one
condition, which is the failure `session_views` exists to prevent. DEC-010 is the other half:
the three are told apart by their words, so the grid still reads correctly in monochrome and a
colour is only ever a second signal.
"""


_SIGN_IN = "sign in to {name}"
"""What `LimitsNote.SIGN_IN` puts in place of its absence's word, on both surfaces.

In place of, not beside: "unreadable" says a read failed and "sign in to grok" says whose login
ends it, and a row has room for one phrase. `LimitsNote.OFF` has no phrase: it has no row.
"""


_NO_KEY = "no key found, set one in Settings"
_KEY_REFUSED = "{label} was refused"
_KEY_FILE_UNREADABLE = "the key file cannot be read"
_KEY_FILE_NOT_PRIVATE = "the key file is not private"
"""What a provider account's row says when no key could be used. Which way the file is not private
is for `doctor` and the key's own step in Settings, which have the room."""


WITHHELD_IN_SETTINGS = "withheld, see Settings"
"""What `UNQUALIFIED` reads as beside its switch's title: another of its values may answer."""


def _switch(entry: AccountLimits | None, spec: LimitsSourceSpec | None) -> SwitchView | None:
    """The switch that would fill this row: one on a value whose answer is withheld."""
    if entry is None or spec is None or entry.absence is not LimitsAbsence.UNQUALIFIED:
        return None
    current = entry.setting or spec.default
    return SwitchView(
        spec.title, tuple(spec.labels[value] for value in spec.cycle if value != current)
    )


def _absence_phrase(entry: AccountLimits | None, name: str, switch: SwitchView | None) -> str:
    """Why a row has no figure, in the words that say what would change it.

    A one-line summary leaves the switch's title out (`LimitRow.absence_beside_name`).
    """
    if entry is None or entry.absence is None:
        return NO_READING
    if switch is not None:
        return f"{switch.title}: {WITHHELD_IN_SETTINGS}"
    if entry.note is LimitsNote.SIGN_IN:
        return _SIGN_IN.format(name=entry.login or name)
    if entry.note is LimitsNote.NO_KEY:
        return _NO_KEY
    if entry.note is LimitsNote.KEY_REFUSED:
        return _KEY_REFUSED.format(label=entry.key_label or "the key")
    if entry.key_fault is not None:
        unreadable = entry.key_fault is KeyFileFault.UNREADABLE
        return _KEY_FILE_UNREADABLE if unreadable else _KEY_FILE_NOT_PRIVATE
    return _ABSENCE_WORDS[entry.absence]


def _has_no_row(entry: AccountLimits | None) -> bool:
    """Whether the account's switch is off, or it says it never publishes limits.

    Told from the reading alone, which is where the switch was read: a surface that asked the
    port again could disagree with the figures beside it. Any other silence keeps its row.
    """
    return entry is not None and (
        entry.note is LimitsNote.OFF or entry.absence is LimitsAbsence.NOT_REPORTED
    )


def limit_rows(
    readings: Iterable[AccountLimits], accounts: Iterable[LimitAccountSetting]
) -> tuple[LimitRow, ...]:
    """Each account's windows as parts -- the decision half, shared by both surfaces.

    The local surface lays the parts out as a grid and the bot as a padded monospace block.
    Which accounts have a row, in what order, how a percent is rounded, and when a reading is
    old enough to be dated are all decided here once (DEC-043).

    **`accounts` decides the rows and their order**, which is `Backend.limit_accounts`: the
    fixed grid first and rows of named cells after it, each in the order given (DEC-200). So
    the order never follows a reading, and an account that answered nothing keeps its place and
    says which silence it is. One whose switch is off has no row (`_has_no_row`).

    An account no reading mentions is `NO_READING`: nothing was read for it. That is
    deliberately not `NOT_REPORTED`, which is a claim only the account's own reader can make.
    """
    entries = {entry.account: entry for entry in readings}
    rows = []
    for setting in sorted(accounts, key=lambda setting: setting.layout is RowLayout.CELLS):
        entry = entries.get(setting.account)
        if _has_no_row(entry):
            continue
        name = setting.name.lower()
        stale_for = _stale_for(entry.observed_at) if entry is not None else None
        windows = tuple(
            LimitWindow(
                window.label,
                percent,
                None if window.resets_at is None else until(window.resets_at),
                *_pace(window, percent, live=stale_for is None),
                parts=tuple(
                    LimitPart(part.label, whole_percent(part.used_percent), part.title)
                    for part in window.parts
                ),
                **_month_ahead(window, percent, live=stale_for is None),
            )
            for window in (entry.windows if entry is not None else ())
            for percent in (whole_percent(window.used_percent),)
        )
        if setting.layout is RowLayout.CELLS:
            windows = _placed(windows)
        figures = entry.figures if entry is not None else ()
        windows += tuple(_counted(figure) for figure in figures if isinstance(figure, Count))
        amounts = tuple(_amount(figure) for figure in figures if isinstance(figure, Money))
        read = bool(windows or amounts)
        switch = None if read else _switch(entry, setting.spec)
        rows.append(
            LimitRow(
                account=str(setting.account),
                windows=windows,
                borrowed=entry.stale_source if entry is not None else None,
                stale_for=stale_for,
                absence=None if read else _absence_phrase(entry, name, switch),
                banked=_banked(entry.inventory, entry.reports_reset_inventory) if entry else None,
                read=age_short(entry.observed_at)
                if entry is not None and entry.observed_at is not None
                else None,
                name=name,
                switch=switch,
                layout=setting.layout,
                amounts=amounts,
                key=entry.key_label if entry is not None and read else None,
            )
        )
    return tuple(rows)


def _counted(count: Count) -> LimitWindow:
    """A count as a window: its share of the limit, and the sentence that says it in full.

    A hundred percent is said of a spent limit alone: 999 of 1,000 has one left to use.
    """
    percent = whole_percent(100 * count.used / count.limit)
    return LimitWindow(
        count.label,
        percent if count.used == count.limit else min(percent, 99),
        None if count.resets_at is None else until(count.resets_at),
        counted=f"{count.used:,} of {count.limit:,} {count.title or count.label}"
        f" · {count.limit - count.used:,} left",
    )


def _amount(money: Money) -> LimitAmount:
    """Dollars in words. What is left of a total never reads below zero: `full` has what was
    spent beside it, so a total that is overdrawn is still told."""
    spent = f"{dollars(money.spent)} spent"
    if money.total is None:
        return LimitAmount(money.label, spent, spent, spent)
    left = f"{dollars(max(0.0, money.total - money.spent))} left"
    whole = float(money.total).is_integer()
    text = f"{left} of {f'${money.total:,.0f}' if whole else dollars(money.total)}"
    return LimitAmount(money.label, text, left, f"{text} · {spent}")


def dollars(amount: float) -> str:
    """`$7.60`, and `$1,234` from a hundred up, where the cents are noise."""
    return f"${amount:,.2f}" if round(amount, 2) < 100 else f"${amount:,.0f}"


def _stale_for(observed_at: datetime | None) -> str | None:
    """How old a reading is, once it is old enough for that to be news; see `_dated`."""
    if observed_at is None or datetime.now(UTC) - observed_at <= _STALE_READING_AGE:
        return None
    return age_short(observed_at)


def _dated(observed_at: datetime | None) -> str:
    """Say how old a reading is, but only once it is old enough for that to be news.

    A rate-limit percentage is frozen the moment its agent stops taking turns, while the window
    it counts against keeps moving — so a figure hours old is a claim about the past rendered in
    the present tense. Codex writes its limits into a rollout and then goes quiet with the
    session, which makes an old reading ordinary rather than exceptional.

    Below the bound nothing is said, because a timestamp on a current number is noise. The
    span matches the one `adapters.agents.claude.usage` fences Claude's borrowed cache
    with, but it is
    a separate constant rather than a shared one — `application` may not import an adapter
    (ARCH-02), and the two do different things with the same number, so `_STALE_READING_AGE`
    states the agreement rather than inheriting it.
    """
    if observed_at is None or datetime.now(UTC) - observed_at <= _STALE_READING_AGE:
        return ""
    return f" — as of {age(observed_at)}"


_GAUGE_CELLS = 8
"""How many cells the bar is drawn from.

Eight, because the gauge sits at the end of a session row that already carries a project, an
agent, a state and an age, and the row has to stay readable in a pane roughly a third of a
narrow terminal wide. Eight cells resolve to 12.5% each, which is finer than the decision the
bar supports -- it answers "roughly how full", and the percent beside it answers exactly.
"""


def percent_gauge(percent: float, cells: int = _GAUGE_CELLS) -> str:
    """The eight-cell bar for a share already expressed as a percentage, bar only.

    For the account-wide limits, whose figure the provider publishes as a percent and whose
    percent the surface prints beside the bar in its own column. Same cells, same rounding-up,
    same clamp as `context_gauge`, so the two gauges on one screen cannot fill differently for
    the same share.

    `cells` is for the one wider bar: a paced week window on a wide pane, whose tick needs
    resolution eight cells do not give (DEC-106). The rounding is still this function's.
    """
    return _cells(percent / 100, cells)


def _cells(fraction: float, cells: int = _GAUGE_CELLS) -> str:
    filled = min(cells, max(0, ceil(fraction * cells)))
    return f"{'█' * filled}{'░' * (cells - filled)}"


def context_gauge(context: ContextWindow) -> str:
    """Render how full one session's context is, as a bar and a share, or as a bare count.

    The owner's sixth ask, and the reason it is a gauge rather than the count the detail screen
    already showed: a list is read by scanning, and `185k` requires knowing the ceiling to mean
    anything while a bar does not.

    **A bar is only drawn where a ceiling is known**, which for Claude means the owner declared
    one and for Codex means the provider published one. Without it this renders the abbreviated
    count `_tokens` already produces and nothing else -- a bar with no denominator would be a
    picture of a number nobody stated, which is the inference DEC-061 forbids, drawn instead of
    written.

    **Over 100% is deliberate and is not clamped.** The Claude ceiling is the owner's
    declaration, so it can be wrong, and a percentage above 100 is impossible for a correct one
    -- which makes it the single loud tell this row can produce. Clamping would delete it and
    leave a wrong ceiling silent in both directions, which is the failure this stage's risk flag
    names. The *bar* is clamped, because a bar wider than its track is a rendering fault rather
    than a signal, and an unclamped one would draw thousands of cells across the row at the
    schema's own floor.

    Returns a string and never an empty one (DEC-043): both surfaces append it to a row they
    have already built, so an empty answer would leave a dangling separator. Placement, and the
    decision to append it at all, stay with each surface -- the TUI appends it and the bot does
    not, because `session_row` is shared and pinned by the parity contract.
    """
    fraction = context.used_fraction
    if fraction is None:
        assert context.used_tokens is not None, "a reading with no share has a count"
        return _tokens(context.used_tokens)
    # Rounded up (in `_cells`), so any use at all shows one cell: a session that has taken a
    # turn is not in the same state as one that has not, and a bar that reads empty for both
    # hides the difference the gauge exists to show.
    return f"{_cells(fraction)} {round(fraction * 100)}%"


def context_line(context: ContextWindow | None) -> str | None:
    """The context a detail states, whoever stated it, or None for no figure.

    The row's bar gives the share alone. This has the counts, a ceiling that was declared, and
    that a figure was read off the screen (DEC-061, DEC-107)."""
    return None if context is None else _context_phrase(context)


SCREEN_READING = "read from the screen"
"""What a detail says of a context the agent drew and never reported (DEC-107), before its age."""


def _context_phrase(context: ContextWindow) -> str:
    """The session's context, saying which denominators this service did not measure.

    The `declared` stamp is DEC-061's disclosure rule reaching the ceiling: Codex publishes its
    window and Claude does not, so one of these percentages is computed against a measurement and
    the other against the owner's statement. Rendered identically they read as equally solid, and
    the owner has no way to tell which number to distrust when a row looks wrong.

    Said here, on the detail line, and not on the row gauge -- the gauge is a glance in a pane a
    third of a narrow terminal wide, and the detail is where a reader goes to check.

    Gauge first, then `used / limit`: the bar is what a reader takes in, the counts are what
    they check it against, and the order follows the reading. An agent that states its share alone
    has the bar alone.
    """
    seen = "" if context.seen_at is None else f" · {SCREEN_READING} {age(context.seen_at)}"
    if context.used_tokens is None:
        return f"{context_gauge(context)}{seen}"
    used = _tokens(context.used_tokens)
    if context.limit_tokens is None or context.used_fraction is None:
        return used
    declared = " declared" if context.limit_declared else ""
    return f"{context_gauge(context)} · {used} / {_tokens(context.limit_tokens)}{declared}{seen}"


def whole_percent(value: float) -> int:
    """The one rounding rule for a usage percentage, shared by everything that renders one.

    Public, and extracted on 2026-09-18, because a third renderer arrived: the early-reset
    message (DEC-097). The rule was already spelled twice — here and in `limit_rows`, which
    rounds on its way into `LimitWindow.percent` — and a third copy in an adapter would have
    put a figure reading `90.6%` in a Telegram message beside one reading `91%` two screens
    away. Two opinions about one number is what DEC-043 forbids, so the number has one.
    """
    return round(value)


def _tokens(count: int) -> str:
    """Abbreviate a token count to the precision a reader can actually use.

    One decimal below a hundred thousand and none above it, so `24.3k` keeps the digit that
    distinguishes it from `24.9k` while `185k` does not carry a `.3` nobody reads. Millions get
    one decimal for the same reason `1.0M` and `1.9M` are different answers.
    """
    if count < 1_000:
        return str(count)
    if count < 100_000:
        return f"{count / 1_000:.1f}k"
    if count < 1_000_000:
        return f"{round(count / 1_000)}k"
    return f"{count / 1_000_000:.1f}M"


#: How much of a schedule's message its listing shows, on the line under its facts.
SCHEDULE_PREVIEW_WIDTH = 40

_DAY_WORDS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


@dataclass(frozen=True, slots=True)
class ScheduleLine:
    """One schedule as both surfaces list it (DEC-091): its facts, and its message's start."""

    schedule_id: str
    facts: str
    """`claude · remote-agents · weekdays 09:00 · next Mon 09:00`, or `… · paused`."""
    preview: str
    paused: bool
    # The facts apart, for a surface that lays them out on lines of its own (the bot).
    profile_id: str = ""
    project: str = ""
    repeat: str = ""
    next_words: str | None = None
    """`next Mon 09:00`, or None where `facts` says `paused`."""
    first_line: str = ""
    """The message's first line, uncut."""


def repeat_words(when: When) -> str:
    """When a schedule fires, in words: `daily 09:00`, `weekdays 09:00`, `Mon Thu 09:00`, or a
    one-shot's date and time, `once 3 Oct 03:00`."""
    if isinstance(when, Once):
        return f"once {when.at.day} {when.at:%b %H:%M}"
    assert isinstance(when, Repeat)
    at = f"{when.time:%H:%M}"
    if len(when.days) == 7:
        return f"daily {at}"
    if when.days == frozenset(range(5)):
        return f"weekdays {at}"
    return " ".join(_DAY_WORDS[day] for day in sorted(when.days)) + f" {at}"


def fire_words(moment: datetime, zone: tzinfo, now: datetime) -> str:
    """A fire instant on the local clock, as near as words allow: `today 09:00`, `tomorrow
    09:00`, `Mon 09:00` within the week, else `12 Oct 09:00`."""
    local = moment.astimezone(zone)
    today = now.astimezone(zone).date()
    at = f"{local:%H:%M}"
    days = (local.date() - today).days
    if days == 0:
        return f"today {at}"
    if days == 1:
        return f"tomorrow {at}"
    if 1 < days < 7:
        return f"{_DAY_WORDS[local.weekday()]} {at}"
    return f"{local.day} {local:%b} {at}"


def schedule_lines(
    schedules: Iterable[Schedule],
    catalogue: Iterable[CatalogProject],
    zone: tzinfo,
    now: datetime,
) -> tuple[ScheduleLine, ...]:
    """Every schedule's line, in the order given. Plain text: each surface escapes and marks
    it up for itself (DEC-014)."""
    projects = tuple(catalogue)
    lines = []
    for schedule in schedules:
        when = repeat_words(schedule.when)
        if schedule.paused or schedule.next_fire_at is None:
            following = None
        else:
            following = "next " + fire_words(schedule.next_fire_at, zone, now)
        state = following or "paused"
        project = project_name(str(schedule.project_id), projects)
        facts = f"{launch_token(str(schedule.profile_id))} · {project} · {when} · {state}"
        first = " ".join(schedule.prompt.split())
        if len(first) > SCHEDULE_PREVIEW_WIDTH:
            first = first[: SCHEDULE_PREVIEW_WIDTH - 1] + "…"
        lines.append(
            ScheduleLine(
                schedule.id,
                facts,
                first,
                bool(schedule.paused),
                profile_id=str(schedule.profile_id),
                project=project,
                repeat=when,
                next_words=following,
                first_line=next(
                    (" ".join(row.split()) for row in schedule.prompt.splitlines() if row.strip()),
                    "",
                ),
            )
        )
    return tuple(lines)


@dataclass(frozen=True, slots=True)
class SessionGit:
    """What `Backend.git_summary` reads for one session: the summary, and whether it is of a
    shared folder (the whole checkout) or of the session's own worktree (its changes against
    the commit it was cut from). Read live on each render and never stored (DEC-090)."""

    summary: GitSummary
    shared: bool


def server_line(shared: bool | None) -> str | None:
    """Where the session's agent server runs, the same words on both surfaces; None when the
    session has no server to speak of."""
    if shared is None:
        return None
    return "shared service" if shared else "private server, not reachable from a paired phone"


PASTED = "typed into its pane"
"""How a message reaches an agent by no way of its own."""


class _MessageWays(Protocol):
    """All a page asks of the chooser: nothing here can send."""

    async def route_words(self, session_id: SessionId) -> str | None: ...


async def message_line(ways: _MessageWays | None, record: SessionRecord) -> str | None:
    """How the next message would reach this session's agent, the same words on both surfaces.

    The agent's route says its own (`MessageRoute.words`). None for a session that runs no agent,
    and on a host that sends no messages. Total: a failed read costs only the line."""
    if ways is None or record.state is not SessionState.RUNNING:
        return None
    try:
        return await ways.route_words(record.session_id) or PASTED
    except Exception:
        _LOG.debug("the way a message goes could not be read", exc_info=True)
        return None


def queued_sentence(reason: PromptReason | None) -> str:
    """When a message that waits is sent, by why it waits."""
    if reason is PromptReason.MODE_CHANGING:
        return "It will be sent when the change ends."
    return "It will be sent when the agent next finishes."


def steered_sentence(session: str) -> str:
    """What the owner is told of a message that went into the running turn of `session`.

    An agent may drop it without a word when that turn is interrupted before it reads the message
    (`docs/acceptance-steer.md`), and nothing here would hear of it."""
    return (
        f"Sent into the running turn of {session}. If that turn is interrupted before the agent "
        "reads it, the message may be lost."
    )


def git_line(summary: GitSummary, shared: bool) -> str:
    """The detail's git fact, the same on both surfaces (DEC-091), e.g.
    `ra/3f2a1b2c · 6 files +182 −74 · 2 ahead · dirty`; prefixed `checkout:` for a shared folder,
    whose figures are every session's in that checkout, not this one's. A part with nothing to
    say is left out; with nothing at all the line says `clean`."""
    parts = [summary.branch or "detached"]
    if summary.files:
        noun = "file" if summary.files == 1 else "files"
        parts.append(f"{summary.files} {noun} +{summary.added} −{summary.removed}")
    if summary.ahead:
        parts.append(f"{summary.ahead} ahead")
    if summary.dirty:
        parts.append("dirty")
    if len(parts) == 1:
        parts.append("clean")
    line = " · ".join(parts)
    return f"checkout: {line}" if shared else line


def with_token(line: str, token: str, width: int) -> str:
    """`line · token` when it fits in `width` cells, else `line` alone: the token is the first
    thing a row gives up, whole, never a cut-off `±` beside a cut-off name."""
    if not token:
        return line
    joined = f"{line} · {token}"
    return joined if len(joined) <= width else line


def git_token(summary: GitSummary) -> str:
    """The row's short git mark: `±6` for six changed tracked files, a bare `±` when only
    untracked files changed, empty when nothing did. The first thing dropped from a row at its
    narrow width."""
    if summary.files:
        return f"±{summary.files}"
    return "±" if summary.dirty else ""
