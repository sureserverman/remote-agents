"""The row format and the area predicate, now that there is one of each.

`adapters/telegram/service.py: _session_row_label` and `adapters/tui/model.py: session_row`
had byte-identical bodies, and each carried a comment naming the other (BL-031). So did
`_selectable_area` and `selectable_area`, docstring included. DEC-029 had already moved
`state_word` into `application/session_actions.py` on exactly this argument — what a state is
*called* belongs to the lifecycle, not to whichever surface draws it — and the rest of the
line simply did not follow it across.

**What these tests are for, given the parity contracts already exist.** Once both surfaces
render from one function, `tests/contract/test_session_row_parity.py` compares that function
with itself and can no longer detect divergence — that is DEC-019's problem and Task 2.4's
job. What it *also* stops doing is pinning the format at all, because a change to the shared
function moves both sides of its assertion together. These tests are where the format is
pinned directly, so the contract file is free to claim only what it checks.
"""

from __future__ import annotations

import itertools
import pathlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from account_rows import agent_accounts, agent_rows

from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.application import session_views
from remote_agents.application.limit_accounts import LimitAccountSetting, agent_account
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.relative_time import age, age_short
from remote_agents.application.rollover_book import RolloverBook
from remote_agents.application.session_actions import state_word
from remote_agents.application.session_views import (
    _ABSENCE_WORDS,
    ADOPTED_NOTE,
    NO_READING,
    NOT_REPORTED,
    UNREADABLE,
    LimitRow,
    LimitWindow,
    Lineage,
    RolloverMark,
    StateGroup,
    context_gauge,
    dollars,
    expiry_label,
    group_counts,
    group_emoji,
    is_pooled,
    limit_rows,
    listed_in_sessions,
    listed_sessions,
    long_windows,
    only_listed,
    pace_cell,
    paused_line,
    percent_gauge,
    rollover_marks,
    row_cells,
    selectable_area,
    session_identity,
    session_lines,
    session_row,
    session_row_parts,
    spend_line,
    state_emoji,
    state_group,
    summary_label,
    summary_window,
    with_project_names,
)
from remote_agents.domain.models import (
    OrphanProvenance,
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.rollover import RolloverState
from remote_agents.ports.agent_activity import BackgroundWork
from remote_agents.ports.agent_usage import (
    AgentLimits,
    ContextWindow,
    LimitsAbsence,
    LimitsNote,
    ResetGrant,
    ResetInventory,
    SessionSpend,
    UsagePart,
    UsageWindow,
)
from remote_agents.ports.limit_account import (
    AccountId,
    AccountLimits,
    Count,
    KeyFileFault,
    Money,
    RowLayout,
)
from remote_agents.ports.rollover_store import TRUST_HOLD, TRUSTED_WAITING

_NOW = datetime(2026, 8, 22, 12, 0, tzinfo=UTC)


def _record(
    state: SessionState = SessionState.RUNNING,
    provenance: OrphanProvenance | None = None,
    *,
    custom_label: str | None = None,
) -> SessionRecord:
    return SessionRecord(
        session_id=SessionId(UUID(int=1)),
        project_id=ProjectId("demo"),
        profile_id=ProfileId("claude"),
        display=SessionDisplayIdentity("demo", "claude", "regular", 1, custom_label),
        state=state,
        created_at=_NOW - timedelta(minutes=5),
        orphan_provenance=provenance,
    )


# The row ----------------------------------------------------------------------------------


def test_the_row_is_identity_then_state_word_then_age() -> None:
    """The format itself, pinned here rather than in a contract that now compares one
    function with itself."""
    record = _record()

    row = session_row(record)

    # Counted on the *remainder*, not the whole row: `display.rendered` carries separators
    # of its own (`demo · claude · regular · #1`), so a count over the row asserts a number
    # that moves whenever the identity format does — which is a different thing from what
    # this test is about, and was the first version's mistake.
    assert row.startswith(f"{record.display.rendered} · ")
    tail = row.removeprefix(f"{record.display.rendered} · ")
    assert tail.split(" · ") == [state_word(record.state, None), age(record.created_at)]


def test_the_row_reads_the_shared_policy_and_never_state_value() -> None:
    """DEC-029. ORPHANED is the state where the two differ, so it is the one that proves it.

    Both surfaces rendered `state.value` here independently, which is how they showed both
    kinds of ORPHANED identically (BL-031). A row built from `state.value` would pass every
    other assertion in this file.
    """
    adopted = _record(SessionState.ORPHANED, OrphanProvenance.ADOPTED)

    row = session_row(adopted)

    assert SessionState.ORPHANED.value not in row.split(" · ")[1]
    assert state_word(SessionState.ORPHANED, OrphanProvenance.ADOPTED) in row


@pytest.mark.parametrize("state", list(SessionState))
def test_every_state_renders_its_own_word(state: SessionState) -> None:
    record = _record(state)

    assert f" · {state_word(state, None)} · " in session_row(record)


def test_the_three_orphan_cases_stay_distinguishable_in_the_row() -> None:
    """BL-031 was felt in the *list*, so it is the row that has to keep them apart.

    `state_word` has its own test for this; what this adds is that the row actually carries
    the distinction through rather than rendering something upstream of it.
    """
    rows = {
        session_row(_record(SessionState.ORPHANED, provenance))
        for provenance in (OrphanProvenance.ADOPTED, OrphanProvenance.AMBIGUOUS, None)
    }

    assert len(rows) == 3


def test_a_custom_label_reaches_the_row_through_the_identity() -> None:
    """The row renders `display.rendered`, so a renamed session shows its new name.

    Pinned because the row could equally have been built from the generated parts, and the
    two are indistinguishable on every record that has no custom label — which is most of
    the fixtures in this suite.
    """
    assert session_row(_record(custom_label="release review")).startswith(
        "demo · claude · regular · #1 · release review · "
    )


# The two-line row and its parts (the 2026-09-02 redesign) ---------------------------------------


def test_the_two_lines_are_identity_with_sequence_over_state_and_short_age() -> None:
    first, second = session_lines(_record())

    assert first == "demo · claude #1"
    assert (
        second
        == f"{state_word(SessionState.RUNNING, None)} · {age_short(_NOW - timedelta(minutes=5))}"
    )


def test_the_compact_identity_drops_the_mode_and_keeps_the_owners_label() -> None:
    """`display.rendered` carries `regular · #1`; the two-line row spends its second line on the
    state and puts the sequence in its own weight, so the name is project, agent and label."""
    assert session_identity(_record()) == "demo · claude"
    assert (
        session_identity(_record(custom_label="release review")) == "demo · claude · release review"
    )


def test_a_running_session_draws_its_gauge_or_its_count_alone() -> None:
    window = ContextWindow(250_000, 1_000_000)

    assert session_row_parts(_record(), window).gauge == context_gauge(window)
    assert session_row_parts(_record(), ContextWindow(250_000)).gauge == "250k", "no ceiling"
    assert session_row_parts(_record(SessionState.PRESERVED), window).gauge is None, "not live"
    assert session_row_parts(_record()).gauge is None


def test_an_adopted_orphan_confesses_it_may_still_be_running() -> None:
    adopted = session_row_parts(_record(SessionState.ORPHANED, OrphanProvenance.ADOPTED))
    ambiguous = session_row_parts(_record(SessionState.ORPHANED, OrphanProvenance.AMBIGUOUS))

    assert adopted.note == ADOPTED_NOTE
    assert ambiguous.note is None
    assert session_lines(_record(SessionState.ORPHANED, OrphanProvenance.ADOPTED))[1].endswith(
        f" · {ADOPTED_NOTE}"
    )


def test_the_row_parts_read_the_shared_state_word() -> None:
    assert (
        session_row_parts(_record(SessionState.ORPHANED, OrphanProvenance.ADOPTED)).state
        == "adopted"
    )


# A session's rollover on its row (Stage 3 Task 3.1, brief §31) -------------------------------

_ROLLOVER_LINES: dict[RolloverState, str | None] = {
    RolloverState.REQUESTED: "rollover pending · waiting for workflow boundary",
    RolloverState.HANDOFF_READY: "starting successor",
    RolloverState.SUCCESSOR_STARTING: "starting successor",
    RolloverState.ADOPTING: "successor validating handoff",
    RolloverState.SUCCESSOR_ACCEPTED: "successor accepted · stopping",
    RolloverState.PREDECESSOR_STOPPING: "successor accepted · stopping",
    # Deliberately no line: a completed rollover is said by its lineage instead, and a
    # cancelled request is not asking (the store's hold passes over it for the same reason).
    RolloverState.COMPLETED: None,
    RolloverState.FAILED: "rollover failed · predecessor preserved",
    RolloverState.STOP_FAILED: "stop failed · use force stop",
    RolloverState.CANCELLED: None,
    RolloverState.WORKFLOW_FINISHED: "workflow complete · no successor needed",
}
"""Literals, not the module's own table: a state added to `RolloverState` without a decision
here fails the parametrization below with a KeyError, which is the gate this exists for."""


@pytest.mark.parametrize("state", list(RolloverState), ids=lambda state: state.value)
def test_every_rollover_state_has_its_row_line_or_deliberately_none(state: RolloverState) -> None:
    expected = _ROLLOVER_LINES[state]
    mark = RolloverMark(state=state)
    plain = session_lines(_record())[1]

    assert session_row_parts(_record(), rollover=mark).note == expected
    assert session_lines(_record(), rollover=mark)[1] == (
        plain if expected is None else f"{plain} · {expected}"
    )


def test_no_mark_and_an_empty_mark_draw_the_row_as_before() -> None:
    assert session_lines(_record(), rollover=None) == session_lines(_record())
    assert session_lines(_record(), rollover=RolloverMark()) == session_lines(_record())


def test_a_rollover_note_follows_an_existing_note_and_lineage_follows_the_state() -> None:
    """The order: what qualifies the state word first (the adopted orphan's confession), then
    where the rollover stands, then where the session came from and went."""
    mark = RolloverMark(state=RolloverState.FAILED, continued_from=Lineage(3))

    parts = session_row_parts(_record(SessionState.ORPHANED, OrphanProvenance.ADOPTED), None, mark)

    assert parts.note == (
        f"{ADOPTED_NOTE} · rollover failed · predecessor preserved · continued from #3"
    )


def test_lineage_names_the_other_sessions_sequence_both_ways() -> None:
    mark = RolloverMark(continued_from=Lineage(3), continued_as=Lineage(7))

    assert session_row_parts(_record(), rollover=mark).note == "continued from #3 · continued as #7"


def test_lineage_to_a_session_no_record_names_says_earlier_or_later() -> None:
    """The fallback: the link is a fact even when the other record cannot be found, and
    "earlier" and "later" are true of a predecessor and a successor whatever became of them."""
    mark = RolloverMark(continued_from=Lineage(None), continued_as=Lineage(None))

    assert session_row_parts(_record(), rollover=mark).note == (
        "continued from an earlier session · continued as a later session"
    )


def _numbered(sequence: int, state: SessionState = SessionState.RUNNING) -> SessionRecord:
    return SessionRecord(
        session_id=SessionId(UUID(int=100 + sequence)),
        project_id=ProjectId("demo"),
        profile_id=ProfileId("claude"),
        display=SessionDisplayIdentity("demo", "claude", "regular", sequence),
        state=state,
        created_at=_NOW - timedelta(minutes=5),
    )


_ROLL_AT = datetime(2026, 10, 5, 9, 0, tzinfo=UTC)


async def _roll(
    store: SQLiteRolloverStore,
    predecessor: SessionRecord,
    successor: SessionRecord,
    last: RolloverState,
    handoff: str = "h-0123456789abcdef0123",
) -> None:
    """Open a rollover from a `ready` and walk it, successor recorded, to `last`."""
    opened = await store.open_for_ready(
        predecessor.session_id,
        handoff,
        project_id=predecessor.project_id,
        profile_id=predecessor.profile_id,
        plan=None,
        at=_ROLL_AT,
    )
    assert opened is not None
    path = (
        RolloverState.SUCCESSOR_STARTING,
        RolloverState.ADOPTING,
        RolloverState.SUCCESSOR_ACCEPTED,
        RolloverState.PREDECESSOR_STOPPING,
    )
    at = _ROLL_AT
    for state in path:
        if last is RolloverState.FAILED and state is RolloverState.SUCCESSOR_ACCEPTED:
            break
        at += timedelta(seconds=1)
        successor_id = successor.session_id if state is RolloverState.SUCCESSOR_STARTING else None
        await store.advance(opened.id, state, at=at, successor_session_id=successor_id)
    await store.advance(opened.id, last, at=at + timedelta(seconds=1))


class _Lister:
    def __init__(self, *records: SessionRecord) -> None:
        self._records = records

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        return self._records


@pytest.fixture
def rollover_store(tmp_path: pathlib.Path) -> SQLiteRolloverStore:
    return SQLiteRolloverStore(open_database(tmp_path / "sessions.sqlite3"))


def _notes(
    records: tuple[SessionRecord, ...], marks: dict[str, RolloverMark]
) -> dict[int, str | None]:
    return {
        record.display.sequence: session_row_parts(
            record, rollover=marks.get(str(record.session_id))
        ).note
        for record in records
    }


async def test_no_rollover_book_marks_nothing() -> None:
    """A surface whose backend wires no rollovers shows no rollover note at all."""
    assert await rollover_marks(None, (_numbered(1), _numbered(2))) == {}


async def test_lineage_is_drawn_from_a_completed_rollover_on_both_rows(
    rollover_store: SQLiteRolloverStore,
) -> None:
    predecessor, successor = _numbered(1, SessionState.PRESERVED), _numbered(2)
    await _roll(rollover_store, predecessor, successor, RolloverState.COMPLETED)
    listed = (predecessor, successor)

    marks = await rollover_marks(RolloverBook(rollover_store), listed)

    assert _notes(listed, marks) == {1: "continued as #2", 2: "continued from #1"}


async def test_a_failed_rollover_links_nothing_and_holds_the_predecessors_line(
    rollover_store: SQLiteRolloverStore,
) -> None:
    """A successor was launched and recorded, then the rollover failed: no lineage either way,
    and the predecessor says what happened to it."""
    predecessor, successor = _numbered(1), _numbered(2)
    await _roll(rollover_store, predecessor, successor, RolloverState.FAILED)
    listed = (predecessor, successor)

    marks = await rollover_marks(RolloverBook(rollover_store), listed)

    assert _notes(listed, marks) == {1: "rollover failed · predecessor preserved", 2: None}


async def test_an_open_request_shows_while_open_and_replaces_an_earlier_failure(
    rollover_store: SQLiteRolloverStore,
) -> None:
    predecessor, successor = _numbered(1), _numbered(2)
    await _roll(rollover_store, predecessor, successor, RolloverState.FAILED)
    book = RolloverBook(rollover_store, now=lambda: _ROLL_AT + timedelta(minutes=1))
    await book.request(
        predecessor.session_id,
        project_id=predecessor.project_id,
        profile_id=predecessor.profile_id,
    )

    marks = await rollover_marks(book, (predecessor,))

    assert _notes((predecessor,), marks) == {1: "rollover pending · waiting for workflow boundary"}


async def test_a_cancelled_request_leaves_the_failure_before_it_on_the_row(
    rollover_store: SQLiteRolloverStore,
) -> None:
    """The row reads the latest *non-cancelled* rollover, as the store's hold does: asking and
    then withdrawing is not asking, so the failure that holds the next `ready` still shows."""
    predecessor, successor = _numbered(1), _numbered(2)
    await _roll(rollover_store, predecessor, successor, RolloverState.STOP_FAILED)
    book = RolloverBook(rollover_store, now=lambda: _ROLL_AT + timedelta(minutes=1))
    await book.request(
        predecessor.session_id,
        project_id=predecessor.project_id,
        profile_id=predecessor.profile_id,
    )
    assert await book.cancel(predecessor.session_id) is True

    marks = await rollover_marks(book, (predecessor,))

    assert _notes((predecessor,), marks) == {1: "stop failed · use force stop"}


async def test_lineage_to_an_unlisted_session_is_found_through_the_store_or_falls_back(
    rollover_store: SQLiteRolloverStore,
) -> None:
    """The common case: a completed rollover stopped its predecessor, which is ENDED and so
    not on the list. Its sequence is still the store's to give; only a record nobody has
    falls back to words."""
    predecessor, successor = _numbered(1, SessionState.ENDED), _numbered(2)
    await _roll(rollover_store, predecessor, successor, RolloverState.COMPLETED)
    book = RolloverBook(rollover_store)

    found = await rollover_marks(book, (successor,), sessions=_Lister(predecessor, successor))
    unfound = await rollover_marks(book, (successor,), sessions=_Lister(successor))
    unread = await rollover_marks(book, (successor,))

    assert _notes((successor,), found) == {2: "continued from #1"}
    assert _notes((successor,), unfound) == {2: "continued from an earlier session"}
    assert _notes((successor,), unread) == {2: "continued from an earlier session"}


def test_an_ended_session_has_no_row_parts() -> None:
    """`only_listed` filters ENDED first; a row for it would be DEC-017's widening in disguise."""
    with pytest.raises(ValueError):
        session_row_parts(_record(SessionState.ENDED))


@pytest.mark.parametrize(
    ("state", "group"),
    [
        (SessionState.RUNNING, StateGroup.ACTIVE),
        (SessionState.STARTING, StateGroup.IN_TRANSITION),
        (SessionState.STOP_REQUESTED, StateGroup.IN_TRANSITION),
        (SessionState.FAILED, StateGroup.NEEDS_ATTENTION),
        (SessionState.ORPHANED, StateGroup.NEEDS_ATTENTION),
        (SessionState.PRESERVED, StateGroup.PRESERVED),
        (SessionState.ENDED, None),
    ],
)
def test_every_state_falls_in_exactly_the_bucket_the_design_names(state, group) -> None:
    assert state_group(state) is group


def test_the_marks_follow_the_buckets() -> None:
    assert state_emoji(SessionState.RUNNING) == "🟢"
    assert state_emoji(SessionState.STARTING) == state_emoji(SessionState.STOP_REQUESTED) == "🟡"
    assert state_emoji(SessionState.FAILED) == state_emoji(SessionState.ORPHANED) == "🔴"
    assert state_emoji(SessionState.PRESERVED) == "⚪"
    assert state_emoji(SessionState.ENDED) == ""
    assert {group_emoji(group) for group in StateGroup} == {"🟢", "🟡", "🔴", "⚪"}


def test_the_buckets_are_walked_in_presentation_order() -> None:
    assert tuple(StateGroup) == (
        StateGroup.ACTIVE,
        StateGroup.IN_TRANSITION,
        StateGroup.NEEDS_ATTENTION,
        StateGroup.PRESERVED,
    )


def test_group_counts_name_every_bucket_even_at_zero() -> None:
    counts = group_counts((_record(), _record(SessionState.FAILED), _record(SessionState.ENDED)))

    assert counts == {
        StateGroup.ACTIVE: 1,
        StateGroup.IN_TRANSITION: 0,
        StateGroup.NEEDS_ATTENTION: 1,
        StateGroup.PRESERVED: 0,
    }


def test_the_percent_gauge_fills_like_the_context_gauge() -> None:
    assert percent_gauge(34) == "███░░░░░"
    assert percent_gauge(0) == "░░░░░░░░"
    assert percent_gauge(100) == "████████"
    assert percent_gauge(25) == context_gauge(ContextWindow(250_000, 1_000_000)).split(" ")[0]


def test_limit_rows_carry_the_parts_the_surfaces_lay_out() -> None:
    resets = datetime.now(UTC) + timedelta(hours=3)
    (row,) = agent_rows(
        (
            _account(
                "codex",
                UsageWindow("5h", 41.4, resets_at=resets),
                UsageWindow("week", 61.0),
                observed=datetime.now(UTC) - timedelta(hours=8),
            ),
        )
    )

    assert row.account == "codex"
    assert [(w.label, w.percent, w.resets_in) for w in row.windows] == [
        ("5h", 41, "2h"),
        ("week", 61, None),
    ]
    assert row.stale_for == "8h"
    assert row.borrowed is None


def test_every_absence_the_port_can_declare_has_a_word_here() -> None:
    """A member with no word raises `KeyError` from a render, outside anybody's guard.

    `_reload_limits` catches a raising *reader*; this lookup happens in the `else:` branch,
    after the read succeeded, so a fifth `LimitsAbsence` added without a word would take the
    pane down on a host whose provider filed it. The words are presentation's to choose
    (DEC-043) and the members are the port's to declare, which is exactly the seam where the
    two can be added out of step.
    """
    for member in LimitsAbsence:
        assert member in _ABSENCE_WORDS, (
            f"{member} has no word in `_ABSENCE_WORDS`; a row filing it would raise KeyError "
            "from inside a render"
        )
        assert _ABSENCE_WORDS[member].strip(), f"{member}'s word is blank"
    assert len(set(_ABSENCE_WORDS.values())) == len(LimitsAbsence), (
        "two absences share a word, which is the conflation DEC-061 forbids"
    )


def test_a_reporting_agent_keeps_its_row_whatever_it_reported() -> None:
    """A grid is a fixture *for the agents on it*. One that answered nothing still has a row.

    Before any of this, an agent with no windows contributed no row and a host where none
    answered lost the whole grid -- so the pane's shape depended on what the providers happened
    to publish that minute, and the owner could not tell "spent nothing" from "nothing read".
    That is the property here, and it survives the 2026-09-09 narrowing unchanged: what
    narrowed is *which agents are on the grid at all*, not whether a missing figure costs one
    its place. See `test_the_grid_carries_only_agents_that_report_limits_at_all`.
    """
    profiles = (ProfileId("claude"), ProfileId("codex"))
    rows = agent_rows(
        (
            AgentLimits(ProfileId("claude"), absence=LimitsAbsence.NO_READING),
            _account("codex", UsageWindow("5h", 41.0)),
        ),
        profiles,
    )

    assert [row.account for row in rows] == ["claude", "codex"]
    assert [row.absence for row in rows] == [NO_READING, None]


def test_a_row_with_windows_names_no_absence_and_a_row_without_names_exactly_one() -> None:
    """The two are exclusive: a phrase beside a gauge would be a contradiction on one line."""
    profiles = (ProfileId("claude"), ProfileId("codex"), ProfileId("opencode"))
    rows = agent_rows(
        (
            _account("claude", UsageWindow("5h", 2.0)),
            AgentLimits(ProfileId("codex"), absence=LimitsAbsence.NO_READING),
            AgentLimits(ProfileId("opencode"), absence=LimitsAbsence.UNREADABLE),
        ),
        profiles,
    )

    with_windows, no_reading, unreadable = rows
    assert with_windows.windows and with_windows.absence is None
    assert not with_windows.absence

    assert no_reading.windows == () and no_reading.absence == NO_READING
    assert unreadable.windows == () and unreadable.absence == UNREADABLE
    assert NOT_REPORTED.startswith("never"), (
        "the permanent absence must say so in its own words: the row beside it reads 'no "
        "reading yet', and the difference between them is whether waiting will help"
    )
    # All three words stay distinct even though only two of them reach a row since the
    # 2026-09-09 narrowing: `NOT_REPORTED` now decides that an agent has no row at all, and a
    # word that ever becomes reachable again must not arrive already colliding with another.
    assert len({NOT_REPORTED, NO_READING, UNREADABLE}) == 3, (
        "the three absences DEC-061 distinguishes must read as three different things; "
        "two sharing a phrase would conflate exactly what the decision separates"
    )


def test_a_limits_row_is_shown_under_the_providers_name_and_keyed_by_its_id() -> None:
    """The stored id is a key (records, settings, the open row); the owner reads the name."""
    rows = agent_rows(
        (
            _account("cursor-agent", UsageWindow("5h", 41.0)),
            _account("opencode", UsageWindow("5h", 3.0)),
        ),
        (ProfileId("cursor-agent"), ProfileId("opencode")),
        {"cursor-agent": "Grok", "opencode": "OpenCode"},
    )

    assert [(row.account, row.shown) for row in rows] == [
        ("opencode", "opencode"),
        ("cursor-agent", "grok"),
    ]


def test_a_short_age_is_the_age_without_its_word() -> None:
    moment = _NOW - timedelta(hours=5)

    assert age(moment) == f"{age_short(moment)} ago"


# The area predicate -----------------------------------------------------------------------


def test_an_area_the_project_identity_rule_accepts_is_selectable() -> None:
    assert selectable_area("infra") is True


@pytest.mark.parametrize("value", ["", " ", "has space", "\x00", "a" * 200, "."])
def test_an_area_the_identity_rule_refuses_is_not_selectable(value: str) -> None:
    """The predicate exists to answer with a bool where the domain answers by raising.

    Parametrized over the refusals rather than asserting one, because a `try/except` that
    caught too broadly — or too narrowly — would pass a single-case test.
    """
    assert selectable_area(value) is False


def test_the_predicate_answers_rather_than_raising() -> None:
    """It swallows `ValueError` and nothing else. A predicate that let another exception
    through would take the project chooser down on a value it was asked to screen."""
    for value in ("", "ok", "..", "x" * 4096):
        assert isinstance(selectable_area(value), bool)


# Neither adapter keeps a copy ---------------------------------------------------------------


def test_no_frontend_decides_for_itself_which_sessions_are_listed() -> None:
    """The ENDED filter's own guard, which the name-based sweep above cannot provide.

    The sweep beside this one forbids *definitions* — `def session_row`, `def
    selectable_area` — because those twins were named functions. **The ENDED filter never
    was.** Both surfaces carried it as an inline generator expression (`if record.state is
    not SessionState.ENDED`), which is the cheapest form to reintroduce and the one form no
    name-based sweep can see: an adapter could grow the comprehension back tomorrow and every
    other test in this file would stay green.

    Found by the Stage 2 gate's evaluator, which noticed the guard covered two of the three
    things the stage merged.

    Scoped to the two frontend trees rather than all of `adapters/`, because
    `adapters/sqlite/session_store.py` legitimately names `SessionState.ENDED` in a
    resume-binding query — that is storage, not a list decision, and a sweep that failed on
    it would be one somebody adds an exemption to and then stops trusting.
    """
    adapters = pathlib.Path(__file__).resolve().parents[3] / "src" / "remote_agents" / "adapters"
    frontends = [adapters / "telegram", adapters / "tui"]
    for tree in frontends:
        assert tree.is_dir(), f"{tree} must exist or this sweep passes over nothing"

    offenders = sorted(
        path.relative_to(adapters).as_posix()
        for tree in frontends
        for path in tree.rglob("*.py")
        if "SessionState.ENDED" in path.read_text("utf-8")
    )
    assert offenders == [], (
        "a frontend named ENDED itself; which sessions are listed is `listed_in_sessions`'s "
        "decision and DEC-017's argument depends on there being exactly one of it"
    )


def test_no_adapter_redefines_the_row_or_the_area_predicate() -> None:
    """The Stage 2 gate's own sweep, as a test, for the reason Stage 1's sweep became one.

    Byte-identical twins are what BL-031 was: two definitions that agreed on the day they
    were written and had no mechanism keeping them agreeing. A gate check that runs once
    cannot see the day one of them is edited.
    """
    adapters = pathlib.Path(__file__).resolve().parents[3] / "src" / "remote_agents" / "adapters"
    assert adapters.is_dir(), "the sweep must fail loudly rather than pass over nothing"

    forbidden = (
        "def session_row",
        "def _session_row_label",
        "def selectable_area",
        "def _selectable_area",
        # The naming rule joined the sweep the day it was promoted, not the day a second
        # surface wanted it. `_with_project_name` lived in the bot alone and was *about* to
        # be copied into the local surface -- the manufactured-twin shape BL-031 records,
        # caught one step before it existed rather than one step after.
        "def _with_project_name",
        "def with_project_name",
        "def with_project_names",
        # The 2026-09-02 redesign's helpers, added the day they were written rather than the
        # day a second surface wanted them: the two-line row and its parts, the compact
        # identity, the four buckets and their marks, and the short age.
        "def session_lines",
        "def session_row_parts",
        "def session_identity",
        "def state_group",
        "def state_emoji",
        "def group_emoji",
        "def group_counts",
        "def age_short",
        # Stage 3 Task 3.1: what a row says about a session's rollover, and the read behind it.
        "def rollover_marks",
        "def rollover_note",
    )
    offenders = {
        path.relative_to(adapters).as_posix(): sorted(found)
        for path, found in (
            (path, {name for name in forbidden if name in path.read_text("utf-8")})
            for path in sorted(adapters.rglob("*.py"))
        )
        if found
    }
    assert offenders == {}


# Which sessions a list shows -----------------------------------------------------------------


def test_exactly_ended_is_filtered_from_the_list() -> None:
    """DEC-017's argument turns on *only* ENDED being hidden, so the whole set is asserted.

    That decision keeps force stop clearing the record — a row the owner cannot clear being
    judged the worse failure — and the reason a cleared row is acceptable is that every other
    state stays visible and actionable. Widening this predicate by one state would strand
    exactly the sessions DEC-017 promises remain reachable, and would do it silently: a test
    naming two or three states would still pass.

    Both surfaces had this as an inline generator expression, and the TUI's carried a comment
    asserting it filtered "exactly as the bot filters it" — a claim nothing checked.
    """
    listed = {state for state in SessionState if listed_in_sessions(_record(state))}

    assert listed == set(SessionState) - {SessionState.ENDED}


@pytest.mark.parametrize("state", list(SessionState))
def test_the_predicate_answers_for_every_state_and_reads_only_the_state(
    state: SessionState,
) -> None:
    """Provenance must not reach this decision. ORPHANED is visible whichever kind it is —
    DEC-020 gives the two branches different *actions*, never different visibility."""
    answers = {
        listed_in_sessions(_record(state, provenance))
        for provenance in (OrphanProvenance.ADOPTED, OrphanProvenance.AMBIGUOUS, None)
    }

    assert len(answers) == 1, "provenance changed whether the row is listed, and must not"


def test_filtering_a_batch_keeps_order_and_drops_only_the_ended() -> None:
    records = tuple(_record(state) for state in SessionState)

    kept = only_listed(records)

    assert [r.state for r in kept] == [s for s in SessionState if s is not SessionState.ENDED]


class _RecordingSessions:
    """Answers a list open while writing down what it was asked, and in which order."""

    def __init__(self, records: tuple[SessionRecord, ...]) -> None:
        self._records = records
        self.asked: list[str] = []

    async def refresh_readiness(self) -> None:
        self.asked.append("refresh")

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        self.asked.append("read")
        return self._records


@pytest.mark.asyncio
async def test_a_list_open_refreshes_before_it_reads() -> None:
    """The order is the reason this is one function rather than two calls at each surface.

    Reading first would draw the list from records the pass is about to promote, so a launch
    that had just become ready would show as FAILED until the owner opened the list again —
    a stale row that corrects itself, which is the hardest kind to notice or report.
    """
    sessions = _RecordingSessions((_record(SessionState.RUNNING),))

    await listed_sessions(sessions)

    assert sessions.asked == ["refresh", "read"]


@pytest.mark.asyncio
async def test_a_list_open_returns_only_what_a_list_may_show() -> None:
    """The read half is `only_listed`, so DEC-017's "exactly ENDED" reaches both surfaces."""
    running = _record(SessionState.RUNNING)
    ended = _record(SessionState.ENDED)
    sessions = _RecordingSessions((running, ended))

    assert await listed_sessions(sessions) == (running,)


@pytest.mark.asyncio
async def test_a_list_open_keeps_the_order_the_store_gave() -> None:
    """Neither surface sorts here; the row's age column is what tells the owner how old it is."""
    first = _record(SessionState.RUNNING)
    second = _record(SessionState.PRESERVED)
    sessions = _RecordingSessions((second, first))

    assert await listed_sessions(sessions) == (second, first)


# Which name a row shows for its project -------------------------------------------------------


def _catalogued(opaque_id: str, name: str = "remote-agents") -> CatalogProject:
    return CatalogProject(opaque_id, name, "infra", "Registered")


def _record_for(project_id: str, slug: str) -> SessionRecord:
    """A record whose `project_slug` is whatever the store persisted for it.

    The store persists the *slug*, and for a catalogue project that slug is the opaque id --
    a 24-character sha256 prefix. That is the whole defect: it is a correct, stable key and
    an unreadable name, and only the catalogue can turn one into the other.
    """
    return SessionRecord(
        session_id=SessionId(UUID(int=2)),
        project_id=ProjectId(project_id),
        profile_id=ProfileId("claude"),
        display=SessionDisplayIdentity(slug, "claude", "regular", 3),
        state=SessionState.RUNNING,
        created_at=_NOW - timedelta(minutes=5),
    )


def test_a_slug_that_is_a_catalogue_id_renders_the_catalogue_name() -> None:
    opaque = "000000000000000000000000"
    record = _record_for(opaque, opaque)
    (named,) = with_project_names((record,), (_catalogued(opaque),))
    assert named.display.project_slug == "remote-agents"
    assert opaque not in named.display.rendered


def test_the_row_key_is_untouched_by_the_naming() -> None:
    """The id is the handle every action screen is reached through; only the *name* moves."""
    opaque = "000000000000000000000000"
    record = _record_for(opaque, opaque)
    (named,) = with_project_names((record,), (_catalogued(opaque),))
    assert named.session_id == record.session_id
    assert named.project_id == record.project_id
    assert named.state is record.state


def test_a_project_absent_from_the_catalogue_is_left_alone() -> None:
    """Unchanged, never blanked. A project can leave the catalogue while its session runs --
    deregistered, or a directory moved -- and the slug is then the only name there is."""
    record = _record_for("gone", "gone")
    (named,) = with_project_names((record,), (_catalogued("other"),))
    assert named is record


def test_a_slug_already_equal_to_the_name_is_left_alone() -> None:
    record = _record_for("plain", "plain")
    (named,) = with_project_names((record,), (_catalogued("plain", "plain"),))
    assert named is record


@pytest.mark.parametrize(
    "rejected",
    ("", "  ", "my project", "tab\there", "bell\x07"),
    ids=("empty", "whitespace-only", "inner-space", "tab", "unprintable"),
)
def test_a_name_the_identity_would_reject_leaves_the_record_unchanged(rejected: str) -> None:
    """`SessionDisplayIdentity` demands a single printable token, and a catalogue name is a
    directory name -- which is under no such obligation. Raising here would take down every
    list on both surfaces over one badly-named directory, so the unreadable-but-correct slug
    is kept and the row still renders."""
    record = _record_for("id", "id")
    (named,) = with_project_names((record,), (_catalogued("id", rejected),))
    assert named is record


def test_every_record_is_returned_even_when_none_can_be_named() -> None:
    """The count is the contract: a surface fills its list from this and a dropped record is
    a session the owner cannot reach."""
    records = tuple(_record_for(f"p{index}", f"p{index}") for index in range(4))
    assert len(with_project_names(records, ())) == len(records)


def test_an_empty_catalogue_returns_the_records_unchanged() -> None:
    records = (_record_for("a", "a"), _record_for("b", "b"))
    assert with_project_names(records, ()) == records


# --- the account-wide limits block --------------------------------------------------------


def _account(
    profile: str, *windows, stale: str | None = None, observed: datetime | None = None
) -> AgentLimits:
    return AgentLimits(ProfileId(profile), tuple(windows), observed_at=observed, stale_source=stale)


# --- the per-row context gauge ------------------------------------------------------------


def test_a_known_ceiling_renders_a_bar_and_a_whole_percent() -> None:
    """A share is the readable form, and the bar is what makes it readable at a glance."""
    gauge = context_gauge(ContextWindow(250_000, 1_000_000))

    assert "25%" in gauge
    assert gauge.count("█") == 2 and gauge.count("░") == 6


@pytest.mark.parametrize(
    ("used", "limit", "expected"),
    [(0, 1_000_000, "0%"), (1_000_000, 1_000_000, "100%"), (999_999, 1_000_000, "100%")],
)
def test_the_percent_spans_its_whole_range(used: int, limit: int, expected: str) -> None:
    assert expected in context_gauge(ContextWindow(used, limit))


def test_a_ceilingless_reading_renders_the_count_it_already_had() -> None:
    """No ceiling, no share -- and the abbreviated count `_tokens` already produces, not a bar.

    A bar with no denominator would be a picture of a number nobody stated, which is the
    inference DEC-061 exists to forbid rendered as a graphic.
    """
    assert context_gauge(ContextWindow(24_349)) == "24.3k"


def test_nothing_ever_renders_an_empty_string() -> None:
    """The surfaces append this to a row, so an empty answer would leave a dangling separator."""
    for context in (ContextWindow(0), ContextWindow(0, 1_000_000), ContextWindow(1)):
        assert context_gauge(context).strip()


def test_the_gauge_is_never_folded_into_the_shared_row() -> None:
    """`tests/contract/test_session_row_parity.py` pins that both surfaces resolve to one
    `session_row`, so a gauge added there would appear on the bot's rows too -- which the owner
    asked for on the TUI alone. The TUI appends it at its own draw sites instead."""
    record = _record()

    assert "%" not in session_row(record)
    assert "█" not in session_row(record)


def test_a_session_that_has_taken_a_turn_never_reads_as_an_empty_bar() -> None:
    """Rounded up, so the first cell lights the moment there is anything to show.

    A session that has taken one turn is not in the same state as one that has taken none, and
    a bar that floors renders both as empty -- hiding exactly the difference a glance-readable
    gauge exists to show. Pinned because the rounding is otherwise invisible: flooring passed
    every other check in this file.
    """
    barely = context_gauge(ContextWindow(1, 1_000_000))
    untouched = context_gauge(ContextWindow(0, 1_000_000))

    assert barely.startswith("█")
    assert untouched.startswith("░")
    assert barely != untouched


@pytest.mark.parametrize(
    ("used", "limit", "percent", "cells"),
    [(400_000, 200_000, "200%", 8), (2_000_000, 200_000, "1000%", 8), (10**6, 1_000, "100000%", 8)],
)
def test_a_session_past_a_wrong_ceiling_says_so_instead_of_clamping(
    used: int, limit: int, percent: str, cells: int
) -> None:
    """The one loud tell a row can produce, and the reason the percent is not clamped.

    The Claude ceiling is the owner's declaration, so it can be wrong. Above 100% is impossible
    for a correct one, so the row announces an understated ceiling by itself -- clamping to 100%
    would delete that and leave a wrong ceiling silent in both directions, which is the risk
    this stage was flagged for. Pinned as intended behaviour rather than left as an
    unconsidered path.
    """
    gauge = context_gauge(ContextWindow(used, limit))

    assert percent in gauge
    assert gauge.count("█") == cells and gauge.count("░") == 0


def test_the_bar_is_clamped_even_though_the_percent_is_not() -> None:
    """The bar has a track and the number does not, so only one of them may overflow.

    Without the clamp the fill count grows with the fraction and the empty remainder goes
    negative -- rendering an 8000-cell bar across one row at the schema's own floor. That guard
    had no test: every case constructed here previously topped out at exactly the ceiling, where
    `min` is a no-op.
    """
    gauge = context_gauge(ContextWindow(1_000_000, 1_000))

    assert len(gauge.split(" ")[0]) == 8


def test_an_agent_that_never_reports_limits_is_not_listed() -> None:
    """Two rows on this host -- claude and codex -- and the rule, not the pair, is what is coded.

    Narrowed on the owner's instruction 2026-09-09, after the pane shipped with a row per
    curated profile. Their words: "we need only codex and claude/claude-remote (named claude),
    others we don't need at all". The rule that produces exactly that, and keeps producing the
    right thing without being re-decided, is **a row for every provider that publishes rate
    limits at all**:

    - `opencode` and `cursor-agent` publish none, ever, and say so with `NOT_REPORTED`. A row
      reading "never reported" on every refresh is a permanent line of screen saying nothing
      will ever appear there.
    - `claude-remote` has no reading *of its own* -- it is `claude --remote-control`, the same
      account, and `ClaudeUsageReader` files one answer for both spellings under `claude`. Its
      row could only ever say "no reading yet", which means *this may resolve*, and for that
      row it never would.

    What survives is the distinction that earns its place: for an agent that does report,
    "no reading yet" and "unreadable" still get their own words (DEC-061), because there a
    missing number is news.
    """
    profiles = tuple(ProfileId(name) for name in ("claude", "codex", "opencode", "cursor-agent"))
    rows = agent_rows(
        (
            _account("claude", UsageWindow("5h", 9.0)),
            AgentLimits(ProfileId("codex"), absence=LimitsAbsence.NO_READING),
            AgentLimits(ProfileId("opencode"), absence=LimitsAbsence.NOT_REPORTED),
            AgentLimits(ProfileId("cursor-agent"), absence=LimitsAbsence.NOT_REPORTED),
        ),
        profiles,
    )

    assert [row.account for row in rows] == ["claude", "codex"]
    assert rows[1].absence == NO_READING, "an agent that does report keeps its absence words"


def test_limit_rows_keep_a_profile_no_reader_mentioned_as_no_reading_yet() -> None:
    """Nothing read for an agent is `NO_READING`, and it costs the agent no row.

    Until 0.46.0 the profile path kept only profiles the readings named, so an agent whose
    reader answered nothing at all vanished from the pane -- the opposite of what this
    function's own docstring promised. Only an agent that *says* it never reports
    (`NOT_REPORTED`) is left off the grid.
    """
    profiles = tuple(ProfileId(name) for name in ("claude", "codex", "opencode"))
    rows = agent_rows(
        (
            _account("claude", UsageWindow("5h", 9.0)),
            AgentLimits(ProfileId("opencode"), absence=LimitsAbsence.NOT_REPORTED),
        ),
        profiles,
    )

    assert [row.account for row in rows] == ["claude", "codex"]
    assert rows[1].windows == () and rows[1].absence == NO_READING


def test_an_agent_whose_read_failed_keeps_its_row_and_says_so() -> None:
    """`unreadable` is a fault on an agent that reports, so it must not be filtered away.

    The filter is "publishes nothing, ever", not "has nothing right now" -- collapsing the two
    would hide a broken reader behind a provider that never had anything to say, which is the
    conflation DEC-061 exists to prevent.
    """
    rows = agent_rows(
        (
            AgentLimits(ProfileId("codex"), absence=LimitsAbsence.UNREADABLE),
            # What opencode's reader always files. Until 0.46.0 this entry was left out and the
            # profile dropped anyway; a profile no reader mentions now reads "no reading yet".
            AgentLimits(ProfileId("opencode"), absence=LimitsAbsence.NOT_REPORTED),
        ),
        (ProfileId("codex"), ProfileId("opencode")),
    )

    assert [row.account for row in rows] == ["codex"]
    assert rows[0].absence == UNREADABLE


# --- Cursor's split window and its switch --------------------------------------------------


def _cursor_month(resets: datetime | None = None) -> UsageWindow:
    return UsageWindow(
        "month",
        70.4,
        resets_at=resets,
        parts=(UsagePart("cursor", 61.6, "Cursor"), UsagePart("other", 18.4)),
    )


def test_a_cursor_pool_is_placed_in_the_5h_column_and_the_other_pool_in_week() -> None:
    """The owner's layout (2026-10-01): each pool is a cell of a fixed column, named for itself.

    Each percent is rounded by the one rule and is of its own pool; both carry the window's
    one reset, because the pools are metered over the same month.
    """
    resets = datetime.now(UTC) + timedelta(days=4, hours=2)
    (row,) = agent_rows((_account("cursor-agent", _cursor_month(resets), stale="Cursor API"),))

    assert [(w.label, w.percent, w.resets_in, w.name) for w in row.windows] == [
        ("5h", 62, "4d", "Cursor"),
        ("week", 18, "4d", "other"),
    ]
    assert row.borrowed == "Cursor API"


def test_a_pool_row_draws_no_total() -> None:
    """The total decides a stop (DEC-110); no surface draws it, so no cell carries it."""
    (row,) = agent_rows((_account("cursor-agent", _cursor_month()),))

    assert 70 not in [window.percent for window in row.windows]


def _cycle(cursor: float, other: float, *, left: timedelta, length: timedelta) -> UsageWindow:
    """Cursor's month as its reader gives it: both ends stated, two pools."""
    resets = datetime.now(UTC) + left
    return UsageWindow(
        "month",
        14.0,
        resets_at=resets,
        parts=(UsagePart("cursor", cursor, "Cursor"), UsagePart("other", other)),
        starts_at=resets - length,
    )


def test_a_cycle_with_its_start_paces_both_pools_over_its_own_length() -> None:
    """The owner's ask of 2026-10-07: 25 days left of a 30-day cycle is 5 days in, so an even
    spend would stand at 17% today. Each pool carries that share and its own distance from it
    (DEC-117, superseding DEC-113's "no pace" and DEC-106's label-only duration)."""
    (row,) = agent_rows(
        (
            _account(
                "cursor-agent",
                _cycle(29.0, 2.0, left=timedelta(days=25), length=timedelta(days=30)),
            ),
        )
    )

    assert [(w.name, w.expected_percent, w.pace_delta) for w in row.windows] == [
        ("Cursor", 17, 12),
        ("other", 17, -15),
    ]


def test_a_cycle_of_another_length_is_paced_over_that_length() -> None:
    """A 31-day cycle 10 days in is 32%, where a label table's 30 days would say 33%."""
    (row,) = agent_rows(
        (
            _account(
                "cursor-agent",
                _cycle(40.0, 1.0, left=timedelta(days=21), length=timedelta(days=31)),
            ),
        )
    )

    assert [w.expected_percent for w in row.windows] == [32, 32]


def test_a_pooled_month_without_its_start_is_paced_over_its_calendar_month() -> None:
    """The label `month` and the reset name the length (superseding DEC-117's "none is guessed"),
    so every pool carries the same share as a month that states the same start."""
    resets = datetime.now(UTC) + timedelta(days=10)
    (row,) = agent_rows((_account("cursor-agent", _cursor_month(resets)),))

    assert [w.expected_percent for w in row.windows] == [row.windows[0].expected_percent] * 2
    assert 60 <= row.windows[0].expected_percent <= 70, "18 to 21 days of 28 to 31 are gone"


def test_a_stale_cycle_has_no_pace() -> None:
    window = _cycle(29.0, 2.0, left=timedelta(days=25), length=timedelta(days=30))
    stale = datetime.now(UTC) - timedelta(hours=8)
    (row,) = agent_rows((_account("cursor-agent", window, observed=stale),))

    assert [(w.expected_percent, w.pace_delta) for w in row.windows] == [(None, None)] * 2


def test_the_pace_slot_is_the_week_or_a_pooled_rows_first_pool() -> None:
    """One `expected` / `vs pace` slot per row: the week for Claude and Codex, the Cursor pool
    for Cursor (the owner's pick, 2026-10-07). Nothing paced, nothing in the slot."""
    claude, codex, cursor = agent_rows(
        (
            _account(
                "claude",
                UsageWindow("5h", 3.0, resets_at=datetime.now(UTC) + timedelta(hours=2)),
                UsageWindow("week", 30.0, resets_at=datetime.now(UTC) + timedelta(days=3)),
            ),
            _account(
                "cursor-agent",
                _cycle(29.0, 2.0, left=timedelta(days=25), length=timedelta(days=30)),
            ),
            _account(
                "codex", UsageWindow("5h", 3.0, resets_at=datetime.now(UTC) + timedelta(hours=2))
            ),
        )
    )

    assert (pace_cell(claude).label, pace_cell(claude).pace_delta) == ("week", 30 - 57)
    assert (pace_cell(cursor).name, pace_cell(cursor).pace_delta) == ("Cursor", 12)
    assert pace_cell(codex) is None


def test_a_five_hour_window_has_no_pace_even_with_its_start() -> None:
    """DEC-106 keeps the 5h rule whatever a reader states: it turns over before a schedule means
    anything. Held by a guard, not by no reader happening to give a 5h window a start."""
    resets = datetime.now(UTC) + timedelta(hours=2)
    window = UsageWindow("5h", 40.0, resets_at=resets, starts_at=resets - timedelta(hours=5))
    (row,) = agent_rows((_account("claude", window),))

    assert [(w.expected_percent, w.pace_delta) for w in row.windows] == [(None, None)]


def test_no_pace_slot_for_a_stale_pooled_row_or_a_day_without_a_week() -> None:
    stale = datetime.now(UTC) - timedelta(hours=8)
    daily, pooled = agent_rows(
        (
            _account(
                "cursor-agent",
                _cycle(29.0, 2.0, left=timedelta(days=25), length=timedelta(days=30)),
                observed=stale,
            ),
            _account(
                "codex", UsageWindow("day", 30.0, resets_at=datetime.now(UTC) + timedelta(hours=12))
            ),
        )
    )

    assert pace_cell(pooled) is None
    assert pace_cell(daily) is None


def test_a_row_is_pooled_only_when_limit_rows_placed_its_pools() -> None:
    claude, cursor = agent_rows(
        (
            _account("cursor-agent", _cursor_month()),
            _account("claude", UsageWindow("week", 3.0)),
        )
    )

    assert (is_pooled(cursor), is_pooled(claude)) == (True, False)


def test_a_pool_window_beside_another_window_is_laid_out_by_kind() -> None:
    """Only a row whose one window is pooled is placed; no provider publishes the other shape."""
    (row,) = agent_rows((_account("cursor-agent", UsageWindow("5h", 9.0), _cursor_month()),))

    assert [(w.label, w.percent, w.name) for w in row.windows] == [
        ("5h", 9, None),
        ("month", 70, None),
    ]


def test_a_pooled_window_on_the_fixed_grid_keeps_its_total() -> None:
    """Pools are cells only where the account declares named cells; the grid's columns are kinds."""
    (row,) = agent_rows((_account("claude", _cursor_month()),))

    assert [(w.label, w.percent, w.name) for w in row.windows] == [("month", 70, None)]
    assert not is_pooled(row)


def test_a_third_pool_follows_the_fixed_columns_under_its_own_name() -> None:
    window = UsageWindow(
        "month",
        50.0,
        parts=(
            UsagePart("cursor", 10.0, "Cursor"),
            UsagePart("other", 20.0),
            UsagePart("max", 30.0),
        ),
    )
    (row,) = agent_rows((_account("cursor-agent", window),))

    assert [(w.label, w.percent, w.name) for w in row.windows] == [
        ("5h", 10, "Cursor"),
        ("week", 20, "other"),
        ("max", 30, "max"),
    ]


def test_a_cursor_row_with_no_login_names_the_program_to_sign_in_to() -> None:
    (row,) = agent_rows(
        (
            AgentLimits(
                ProfileId("cursor-agent"),
                absence=LimitsAbsence.UNREADABLE,
                stale_source="Cursor API",
                note=LimitsNote.SIGN_IN,
            ),
        ),
        (ProfileId("cursor-agent"),),
        {"cursor-agent": "Grok"},
    )

    assert row.absence == "sign in to grok"


def test_a_cursor_read_that_failed_without_a_note_is_still_unreadable() -> None:
    (row,) = agent_rows(
        (AgentLimits(ProfileId("cursor-agent"), absence=LimitsAbsence.UNREADABLE),),
        (ProfileId("cursor-agent"),),
    )

    assert row.absence == UNREADABLE


@pytest.mark.parametrize(
    ("said", "phrase"),
    [
        ({"note": LimitsNote.NO_KEY}, "no key found, set one in Settings"),
        (
            {"note": LimitsNote.KEY_REFUSED, "key_label": "OpenCode's key"},
            "OpenCode's key was refused",
        ),
        ({"note": LimitsNote.KEY_REFUSED, "key_label": "own key"}, "own key was refused"),
        ({"key_fault": KeyFileFault.LINK}, "the key file is not private"),
        ({"key_fault": KeyFileFault.NOT_OWNED}, "the key file is not private"),
        ({"key_fault": KeyFileFault.SHARED}, "the key file is not private"),
        ({"key_fault": KeyFileFault.UNREADABLE}, "the key file cannot be read"),
    ],
)
def test_an_account_with_no_usable_key_says_which_way(said: dict, phrase: str) -> None:
    account = AccountId("example")
    reading = AccountLimits(account, absence=LimitsAbsence.UNREADABLE, **said)

    (row,) = limit_rows([reading], [LimitAccountSetting(account, "Example", RowLayout.WINDOWS)])

    assert row.absence == phrase


def test_every_note_is_either_no_row_or_a_phrase_of_its_own() -> None:
    """A note with no word would fall back to the bare absence and hide what would mend it."""
    for note in LimitsNote:
        rows = agent_rows(
            (AgentLimits(ProfileId("cursor-agent"), absence=LimitsAbsence.NO_READING, note=note),)
        )
        if note is LimitsNote.OFF:
            assert rows == ()
        else:
            assert rows[0].absence not in set(_ABSENCE_WORDS.values()), f"{note} has no wording"


# --- which accounts have a row, and in what order (DEC-200) ---------------------------------


_FILLED = (UsageWindow("5h", 9.0), UsageWindow("week", 20.0))


def test_named_cell_rows_come_after_the_fixed_grid_whatever_was_read() -> None:
    """Every mix of silent and filled rows is drawn in one order: red if a silent row moves."""
    names = ("claude", "cursor-agent", "codex", "agy")
    accounts = agent_accounts(names)
    silences = (LimitsAbsence.NO_READING, LimitsAbsence.UNREADABLE, None)
    for states in itertools.product((None, *silences), repeat=len(names)):
        readings = tuple(
            _account(name, *_FILLED)
            if state is None
            else AgentLimits(ProfileId(name), absence=state)
            for name, state in zip(names, states, strict=True)
        )
        rows = limit_rows(map(agent_account, readings), accounts)
        assert [row.account for row in rows] == ["claude", "codex", "agy", "cursor-agent"], states
    assert [row.account for row in limit_rows((), accounts)][-1] == "cursor-agent"
    assert [row.layout for row in rows] == [RowLayout.WINDOWS] * 3 + [RowLayout.CELLS]


def test_an_account_whose_switch_is_off_has_no_row() -> None:
    off = AgentLimits(ProfileId("claude"), absence=LimitsAbsence.NOT_REPORTED, note=LimitsNote.OFF)
    rows = agent_rows((off, _account("codex", *_FILLED)))

    assert [row.account for row in rows] == ["codex"]


def test_a_reading_of_no_declared_account_has_no_row() -> None:
    """Pi answers and declares no account: the accounts decide the rows, not the readings."""
    rows = agent_rows((_account("claude", *_FILLED), _account("pi")), ("claude",))

    assert [row.account for row in rows] == ["claude"]


@pytest.mark.parametrize(
    ("profile", "windows", "long"),
    [
        ("claude", (("5h", 34.0), ("week", 48.0), ("month", 71.0)), ["month"]),
        ("claude", (("month", 71.0), ("5h", 34.0), ("week", 48.0)), ["month"]),
        ("claude", (("5h", 34.0), ("week", 71.0), ("month", 48.0)), ["month"]),
        ("claude", (("5h", 3.0), ("day", 60.0), ("month", 71.0)), ["day", "month"]),
        ("claude", (("month", 0.0),), ["month"]),
        ("claude", (("5h", 34.0), ("week", 48.0)), []),
        ("claude", (), []),
        ("cursor-agent", (("free today", 31.0), ("tokens", 12.0), ("month", 71.0)), ["month"]),
    ],
)
def test_the_long_windows_are_those_no_column_holds_whatever_their_figures(
    profile, windows, long
) -> None:
    """Red if a month is left out because another window is nearer its limit."""
    (row,) = agent_rows((_account(profile, *(UsageWindow(*window) for window in windows)),))

    assert [window.label for window in long_windows(row)] == long
    assert [window.label for window in row.windows] == [label for label, _percent in windows]


def test_a_third_pool_is_a_long_window_named_for_its_pool() -> None:
    pools = (UsagePart("a", 10.0, "Cursor"), UsagePart("other", 20.0), UsagePart("max", 30.0))
    (row,) = agent_rows((_account("cursor-agent", UsageWindow("month", 50.0, parts=pools)),))

    assert [window.name for window in long_windows(row)] == ["max"]


def test_a_live_month_says_the_day_it_resets_and_an_even_share_of_what_is_left() -> None:
    now = datetime.now(UTC)
    resets = now + timedelta(days=10, minutes=1)

    def month(percent: float, at: datetime = resets, observed: datetime | None = None):  # noqa: ANN202
        account = _account(
            "codex",
            UsageWindow("week", 40.0, now + timedelta(days=3)),
            UsageWindow("month", percent, at),
            observed=observed,
        )
        (row,) = agent_rows((account,))
        return row.windows

    week, live = month(70.0)
    assert live.resets_on == expiry_label(resets, True)
    assert live.spare_a_day == pytest.approx(3.0, abs=0.01)
    assert (week.resets_on, week.spare_a_day) == (None, None), "the week says neither"

    assert month(100.0)[1].spare_a_day is None and month(100.0)[1].resets_on
    assert month(70.0, now + timedelta(days=1))[1].spare_a_day is None, "too late to spread it"
    stale = month(70.0, observed=now - timedelta(hours=3))[1]
    assert (stale.resets_on, stale.spare_a_day) == (None, None)


# --- weekly pace (DEC-106) ----------------------------------------------------------------


def _paced(label: str, percent: float, resets_in: timedelta | None, **kwargs) -> LimitWindow:
    resets = None if resets_in is None else datetime.now(UTC) + resets_in
    (row,) = agent_rows(
        (_account("claude", UsageWindow(label, percent, resets_at=resets), **kwargs),)
    )
    (window,) = row.windows
    return window


def test_pace_is_the_elapsed_share_of_the_window() -> None:
    """A week with six days left is one day in: an even spend would be at 14% today."""
    window = _paced("week", 7.0, timedelta(days=6))
    assert window.expected_percent == 14


def test_a_day_window_has_pace() -> None:
    window = _paced("day", 30.0, timedelta(hours=12))
    assert window.expected_percent == 50


def test_five_hour_windows_have_no_pace() -> None:
    window = _paced("5h", 40.0, timedelta(hours=2))
    assert window.expected_percent is None
    assert window.pace_delta is None


def test_stale_reading_has_no_pace() -> None:
    """DEC-061: a reading hours old makes no claim about where the account is today."""
    window = _paced("week", 7.0, timedelta(days=6), observed=datetime.now(UTC) - timedelta(hours=8))
    assert window.expected_percent is None
    assert window.pace_delta is None


def test_a_window_with_no_reset_has_no_pace() -> None:
    window = _paced("week", 7.0, None)
    assert window.expected_percent is None
    assert window.pace_delta is None


def test_pace_delta_is_percent_minus_expected() -> None:
    behind = _paced("week", 7.0, timedelta(days=6))
    ahead = _paced("week", 71.0, timedelta(days=3))
    assert behind.pace_delta == 7 - 14 == -7
    assert ahead.expected_percent == 57
    assert ahead.pace_delta == 71 - 57 == 14


def _month_read_at(
    monkeypatch: pytest.MonkeyPatch, now: datetime, resets: datetime, **stated
) -> LimitWindow:
    """A `month` at 71%, read and drawn at `now`."""

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(session_views, "datetime", _Clock)
    observed = stated.pop("observed", now)
    window = UsageWindow("month", 71.0, resets_at=resets, **stated)
    (row,) = agent_rows((_account("claude", window, observed=observed),))
    return row.windows[0]


@pytest.mark.parametrize(
    ("now", "resets", "expected"),
    [
        # 16.5 of the 31 days from 31 December.
        (datetime(2027, 1, 16, 12, tzinfo=UTC), datetime(2027, 1, 31, tzinfo=UTC), 53),
        # February has no 31st, so the month began on the 28th: 1 of 31 days.
        (datetime(2027, 3, 1, tzinfo=UTC), datetime(2027, 3, 31, tzinfo=UTC), 3),
        # The month before January is the December of another year.
        (datetime(2027, 1, 1, 9, 15, tzinfo=UTC), datetime(2027, 1, 7, 9, 15, tzinfo=UTC), 81),
    ],
)
def test_a_month_with_no_start_is_paced_over_the_calendar_month_before_its_reset(
    monkeypatch: pytest.MonkeyPatch, now: datetime, resets: datetime, expected: int
) -> None:
    window = _month_read_at(monkeypatch, now, resets)

    assert (window.expected_percent, window.pace_delta) == (expected, 71 - expected)


def test_a_month_that_states_its_start_keeps_its_own_span(monkeypatch: pytest.MonkeyPatch) -> None:
    now, resets = datetime(2027, 1, 16, 12, tzinfo=UTC), datetime(2027, 1, 31, tzinfo=UTC)
    window = _month_read_at(monkeypatch, now, resets, starts_at=resets - timedelta(days=29))

    assert window.expected_percent == 50


def test_a_stale_month_has_no_pace(monkeypatch: pytest.MonkeyPatch) -> None:
    now, resets = datetime(2027, 1, 16, 12, tzinfo=UTC), datetime(2027, 1, 31, tzinfo=UTC)
    window = _month_read_at(monkeypatch, now, resets, observed=now - timedelta(hours=8))

    assert (window.expected_percent, window.pace_delta) == (None, None)


def test_pace_expected_is_clamped_to_0_100() -> None:
    too_far = _paced("week", 1.0, timedelta(days=9))
    already_reset = _paced("week", 99.0, -timedelta(hours=1))
    assert too_far.expected_percent == 0
    assert already_reset.expected_percent == 100


@pytest.mark.parametrize("ending", [RolloverState.FAILED, RolloverState.STOP_FAILED])
@pytest.mark.parametrize("now", [SessionState.PRESERVED, SessionState.FAILED])
async def test_a_failure_line_is_shown_only_while_its_session_runs(
    rollover_store: SQLiteRolloverStore, ending: RolloverState, now: SessionState
) -> None:
    """ "stop failed · use force stop" over a session already stopped would be false, and so
    would "predecessor preserved" over one that ended since."""
    predecessor, successor = _numbered(1), _numbered(2)
    await _roll(rollover_store, predecessor, successor, ending)
    stopped = _numbered(1, now)

    marks = await rollover_marks(RolloverBook(rollover_store), (stopped, successor))

    assert _notes((stopped,), marks) == {1: None}


async def test_a_request_waiting_behind_another_says_so(
    rollover_store: SQLiteRolloverStore,
) -> None:
    first, second = _numbered(1), _numbered(2)
    await rollover_store.request(
        first.session_id, project_id=ProjectId("demo"), profile_id=ProfileId("claude"), at=_ROLL_AT
    )
    waiting = await rollover_store.request(
        second.session_id,
        project_id=ProjectId("demo"),
        profile_id=ProfileId("claude"),
        at=_ROLL_AT + timedelta(seconds=1),
    )
    assert waiting is not None
    await rollover_store.note(
        waiting.id, f"waiting: {first.session_id}'s request holds this checkout", at=_ROLL_AT
    )

    marks = await rollover_marks(RolloverBook(rollover_store), (first, second))

    assert _notes((first, second), marks) == {
        1: "rollover pending · waiting for workflow boundary",
        2: "rollover pending · waiting for another session's request",
    }


@pytest.mark.parametrize("held", [False, True])
async def test_a_successor_held_on_its_trust_dialog_says_so_on_the_predecessors_row(
    rollover_store: SQLiteRolloverStore, held: bool
) -> None:
    predecessor, successor = _numbered(1), _numbered(2, SessionState.UNTRUSTED)
    opened = await rollover_store.open_for_ready(
        predecessor.session_id,
        "h-0123456789abcdef0123",
        project_id=predecessor.project_id,
        profile_id=predecessor.profile_id,
        plan=None,
        at=_ROLL_AT,
    )
    assert opened is not None
    await rollover_store.advance(
        opened.id,
        RolloverState.SUCCESSOR_STARTING,
        at=_ROLL_AT,
        successor_session_id=successor.session_id,
    )
    if held:
        await rollover_store.note(opened.id, TRUST_HOLD, at=_ROLL_AT)

    marks = await rollover_marks(RolloverBook(rollover_store), (predecessor, successor))

    line = "starting successor · waiting for folder trust" if held else "starting successor"
    assert _notes((predecessor,), marks) == {1: line}


@pytest.mark.parametrize(
    ("successor_state", "waiting", "line"),
    [
        # Trusted, and this pass has not looked yet: nothing is asked of the owner.
        (SessionState.RUNNING, False, "starting successor"),
        # Trusted, and the pass found this session working: the owner's turn is here.
        (SessionState.RUNNING, True, "starting successor · waiting for this session to be idle"),
        # A successor no row lists is not claimed to be asking.
        (None, False, "starting successor"),
    ],
)
async def test_a_trusted_successor_no_longer_sends_the_owner_to_its_trust_dialog(
    rollover_store: SQLiteRolloverStore,
    successor_state: SessionState | None,
    waiting: bool,
    line: str,
) -> None:
    predecessor = _numbered(1)
    successor = _numbered(2, successor_state or SessionState.RUNNING)
    opened = await rollover_store.open_for_ready(
        predecessor.session_id,
        "h-0123456789abcdef0123",
        project_id=predecessor.project_id,
        profile_id=predecessor.profile_id,
        plan=None,
        at=_ROLL_AT,
    )
    assert opened is not None
    await rollover_store.advance(
        opened.id,
        RolloverState.SUCCESSOR_STARTING,
        at=_ROLL_AT,
        successor_session_id=successor.session_id,
    )
    await rollover_store.note(opened.id, TRUST_HOLD, at=_ROLL_AT)
    if waiting:
        await rollover_store.note(opened.id, TRUSTED_WAITING, at=_ROLL_AT)
    listed = (predecessor, successor) if successor_state is not None else (predecessor,)

    marks = await rollover_marks(RolloverBook(rollover_store), listed)

    assert _notes((predecessor,), marks) == {1: line}


# --- Sub-plan 5 Task 1.3: the agent's last words (BL-122) -------------------------------------


async def test_agent_said_labels_each_session_s_words_in_one_read() -> None:
    from remote_agents.application.session_views import agent_said

    calls: list[tuple[str, ...]] = []

    async def last_words(session_ids):
        calls.append(tuple(session_ids))
        return {"s3": "Tests pass; pushed the branch", "s7": "  done  "}

    sessions = tuple(f"s{index}" for index in range(20))
    lines = await agent_said(last_words, sessions)

    assert lines == {"s3": "agent said: Tests pass; pushed the branch", "s7": "agent said: done"}
    assert calls == [sessions]


async def test_agent_said_without_a_reader_or_sessions_reads_nothing() -> None:
    from remote_agents.application.session_views import agent_said

    calls: list[object] = []

    async def last_words(session_ids):
        calls.append(session_ids)
        return {}

    assert await agent_said(None, ("s1",)) == {}
    assert await agent_said(last_words, ()) == {}
    assert calls == []


async def test_agent_said_draws_no_line_for_blank_words() -> None:
    from remote_agents.application.session_views import agent_said

    async def last_words(session_ids):
        return {"s1": "   ", "s2": ""}

    assert await agent_said(last_words, ("s1", "s2")) == {}


def test_the_agent_said_line_keeps_the_agent_s_words_on_one_line() -> None:
    from remote_agents.application.session_views import agent_said_line

    assert agent_said_line("first\nsecond") == "agent said: first second"


# --- Sub-plan 5 Task 1.4: rollover marks in three store reads (BL-126 item 3) -------------------


class _CountingStore:
    """The real store, counting every call made on it: a store read is a call."""

    def __init__(self, store: SQLiteRolloverStore) -> None:
        self._store = store
        self.calls: list[str] = []

    def __getattr__(self, name: str):
        attribute = getattr(self._store, name)
        if not callable(attribute):
            return attribute

        def counted(*arguments, **keywords):
            self.calls.append(name)
            return attribute(*arguments, **keywords)

        return counted


async def _rolled_pairs(store: SQLiteRolloverStore, pairs: int) -> tuple[SessionRecord, ...]:
    """`pairs` completed rollovers, each predecessor with a listed successor, plus a waiting one."""
    listed: list[SessionRecord] = []
    for index in range(pairs):
        predecessor = _numbered(2 * index + 1, SessionState.PRESERVED)
        successor = _numbered(2 * index + 2)
        await _roll(store, predecessor, successor, RolloverState.COMPLETED, f"h-{index:020d}")
        listed += [predecessor, successor]
    return tuple(listed)


@pytest.mark.parametrize("pairs", [1, 20])
async def test_rollover_marks_make_the_same_few_store_reads_for_any_number_of_rows(
    rollover_store: SQLiteRolloverStore, pairs: int
) -> None:
    listed = await _rolled_pairs(rollover_store, pairs)
    counting = _CountingStore(rollover_store)

    marks = await rollover_marks(RolloverBook(counting), listed)  # type: ignore[arg-type]

    assert len(listed) == 2 * pairs
    assert len(counting.calls) <= 3, counting.calls
    assert sorted(marks) == sorted(str(record.session_id) for record in listed)
    assert _notes(listed[:2], marks) == {1: "continued as #2", 2: "continued from #1"}


async def test_one_row_and_forty_rows_cost_the_same_reads(
    rollover_store: SQLiteRolloverStore,
) -> None:
    listed = await _rolled_pairs(rollover_store, 20)
    one, forty = _CountingStore(rollover_store), _CountingStore(rollover_store)

    await rollover_marks(RolloverBook(one), listed[:1])  # type: ignore[arg-type]
    await rollover_marks(RolloverBook(forty), listed)  # type: ignore[arg-type]

    assert len(one.calls) == len(forty.calls) <= 3, (one.calls, forty.calls)


# --- Sub-plan 5 Task 1.5: a mark at the owner's threshold (BL-119) ----------------------------


def test_context_mark_reads_the_shown_percentage_against_the_threshold() -> None:
    from remote_agents.application.session_views import context_mark

    at_83 = ContextWindow(830_000, 1_000_000)
    at_79 = ContextWindow(790_000, 1_000_000)
    at_80 = ContextWindow(800_000, 1_000_000)

    assert context_mark(at_83, 80) == "context 83% - roll over?"
    assert context_mark(at_80, 80) == "context 80% - roll over?"
    assert context_mark(at_79, 80) is None
    assert context_mark(at_83, None) is None
    assert context_mark(None, 80) is None
    # A ceiling nobody knows is never marked: the percentage would be invented (DEC-061).
    assert context_mark(ContextWindow(830_000), 80) is None


def test_the_mark_joins_the_note_of_a_running_row_only() -> None:
    at_83 = ContextWindow(830_000, 1_000_000)
    running = _numbered(1)
    preserved = _numbered(2, SessionState.PRESERVED)

    assert session_row_parts(running, at_83, mark_at=80).note == "context 83% - roll over?"
    assert session_row_parts(running, at_83, mark_at=None).note is None
    assert session_row_parts(running, ContextWindow(790_000, 1_000_000), mark_at=80).note is None
    assert session_row_parts(preserved, at_83, mark_at=80).note is None


def test_the_mark_follows_the_rollover_note() -> None:
    at_83 = ContextWindow(830_000, 1_000_000)
    mark = RolloverMark(None, Lineage(4), None)

    note = session_row_parts(_numbered(5), at_83, mark, mark_at=80).note

    assert note == "continued from #4 · context 83% - roll over?"


async def test_a_note_rollover_says_what_it_waits_for(
    rollover_store: SQLiteRolloverStore,
) -> None:
    """Never "waiting for workflow boundary": a note rollover waits for an idle session, then
    for its note (BL-119)."""
    from remote_agents.domain.rollover import RolloverKind
    from remote_agents.ports.rollover_store import NOTE_ASKED

    first, second = _numbered(1), _numbered(2)
    for record in (first, second):
        await rollover_store.request(
            record.session_id,
            project_id=ProjectId("demo"),
            profile_id=ProfileId("claude"),
            at=_ROLL_AT,
            kind=RolloverKind.NOTE,
        )
    asked = await rollover_store.latest_for(second.session_id)
    assert asked is not None
    await rollover_store.note(asked.id, NOTE_ASKED, at=_ROLL_AT)

    marks = await rollover_marks(RolloverBook(rollover_store), (first, second))

    assert _notes((first, second), marks) == {
        1: "rollover with a note · waiting for this session to be idle",
        2: "rollover with a note · waiting for the session's note",
    }


async def test_a_note_successor_reading_the_note_says_so(
    rollover_store: SQLiteRolloverStore,
) -> None:
    from remote_agents.domain.rollover import RolloverKind

    predecessor, successor = _numbered(1), _numbered(2)
    asked = await rollover_store.request(
        predecessor.session_id,
        project_id=ProjectId("demo"),
        profile_id=ProfileId("claude"),
        at=_ROLL_AT,
        kind=RolloverKind.NOTE,
    )
    assert asked is not None
    for state in (RolloverState.HANDOFF_READY, RolloverState.SUCCESSOR_STARTING):
        await rollover_store.advance(asked.id, state, at=_ROLL_AT)
    await rollover_store.record_successor(asked.id, successor.session_id, at=_ROLL_AT)
    await rollover_store.advance(asked.id, RolloverState.ADOPTING, at=_ROLL_AT)

    marks = await rollover_marks(RolloverBook(rollover_store), (predecessor, successor))
    assert _notes((predecessor,), marks) == {1: "successor validating handoff"}, (
        "nothing typed yet: no claim that the successor reads anything"
    )

    from remote_agents.ports.rollover_store import NOTE_FIRST_TYPED

    await rollover_store.note(asked.id, NOTE_FIRST_TYPED, at=_ROLL_AT)
    marks = await rollover_marks(RolloverBook(rollover_store), (predecessor, successor))
    assert _notes((predecessor,), marks) == {1: "rollover with a note · successor reading the note"}


# --- Sub-plan 5 Task 3.1: a dialog only the owner may answer (BL-146) ------------------------


def test_the_owner_dialog_line_names_the_dialog_and_who_answers_it() -> None:
    from remote_agents.application.session_views import owner_dialog_line

    assert owner_dialog_line("a hook review") == "waits on a hook review - answer it in its pane"


@pytest.mark.parametrize(
    ("state", "read"),
    [
        (SessionState.STARTING, True),
        (SessionState.UNTRUSTED, True),
        (SessionState.RUNNING, True),
        (SessionState.ENDED, False),
        (SessionState.FAILED, False),
        (SessionState.STOP_REQUESTED, False),
    ],
)
async def test_only_a_live_started_session_is_read_for_an_owner_dialog(
    state: SessionState, read: bool
) -> None:
    from remote_agents.application.session_views import owner_dialog

    asked: list[object] = []

    class _Sessions:
        async def owner_dialog(self, session_id):
            asked.append(session_id)
            return "a hook review"

    record = replace(_owner_dialog_record(), state=state)
    line = await owner_dialog(_Sessions(), record)

    assert (line is not None) is read
    assert bool(asked) is read


async def test_a_failing_or_empty_owner_dialog_read_draws_nothing() -> None:
    from remote_agents.application.session_views import owner_dialog

    class _Raising:
        async def owner_dialog(self, session_id):
            raise RuntimeError("tmux went away")

    class _Blank:
        async def owner_dialog(self, session_id):
            return "  "

    assert await owner_dialog(_Raising(), _owner_dialog_record()) is None
    assert await owner_dialog(_Blank(), _owner_dialog_record()) is None
    assert await owner_dialog(None, _owner_dialog_record()) is None


def _owner_dialog_record() -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-editor"),
        ProfileId("codex"),
        SessionDisplayIdentity("opaque-editor", "codex", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


# --- Sub-plan 5 Task 3.2: a rollover held on a hook review (BL-146) --------------------------


@pytest.mark.parametrize(
    ("successor_state", "answered", "line"),
    [
        (SessionState.RUNNING, False, "rollover held - successor waits on a hook review"),
        # BL-146's order: folder trust answered first, the record still UNTRUSTED.
        (SessionState.UNTRUSTED, False, "rollover held - successor waits on a hook review"),
        # Answered, and the pass found this session working: the hold is no longer said.
        (
            SessionState.RUNNING,
            True,
            "starting successor · waiting for this session to be idle",
        ),
    ],
)
async def test_a_successor_held_on_a_hook_review_says_so_on_the_predecessors_row(
    rollover_store: SQLiteRolloverStore,
    successor_state: SessionState,
    answered: bool,
    line: str,
) -> None:
    from remote_agents.ports.rollover_store import OWNER_HOLD

    predecessor, successor = _numbered(1), _numbered(2, successor_state)
    opened = await rollover_store.open_for_ready(
        predecessor.session_id,
        "h-0123456789abcdef0123",
        project_id=predecessor.project_id,
        profile_id=predecessor.profile_id,
        plan=None,
        at=_ROLL_AT,
    )
    assert opened is not None
    await rollover_store.advance(
        opened.id,
        RolloverState.SUCCESSOR_STARTING,
        at=_ROLL_AT,
        successor_session_id=successor.session_id,
    )
    await rollover_store.note(opened.id, TRUST_HOLD, at=_ROLL_AT)
    await rollover_store.note(opened.id, OWNER_HOLD + "a hook review", at=_ROLL_AT)
    if answered:
        await rollover_store.note(opened.id, TRUSTED_WAITING, at=_ROLL_AT)

    marks = await rollover_marks(RolloverBook(rollover_store), (predecessor, successor))

    assert _notes((predecessor,), marks) == {1: line}


async def test_a_rollover_that_timed_out_on_a_hook_review_says_which_on_the_row(
    rollover_store: SQLiteRolloverStore,
) -> None:
    predecessor, successor = _numbered(1), _numbered(2)
    opened = await rollover_store.open_for_ready(
        predecessor.session_id,
        "h-0123456789abcdef0123",
        project_id=predecessor.project_id,
        profile_id=predecessor.profile_id,
        plan=None,
        at=_ROLL_AT,
    )
    assert opened is not None
    await rollover_store.advance(
        opened.id,
        RolloverState.SUCCESSOR_STARTING,
        at=_ROLL_AT,
        successor_session_id=successor.session_id,
    )
    await rollover_store.advance(
        opened.id,
        RolloverState.FAILED,
        at=_ROLL_AT,
        failure_code="successor-untrusted",
        failure_detail="a hook review",
    )

    marks = await rollover_marks(RolloverBook(rollover_store), (predecessor, successor))

    assert "waiting on a hook review timed out" in _notes((predecessor,), marks)[1]


def test_a_row_carries_its_read_age_whether_or_not_it_is_stale() -> None:
    now = datetime.now(UTC)
    live, stale, unread = agent_rows(
        (
            _account("claude", UsageWindow("5h", 3.0), observed=now - timedelta(minutes=4)),
            _account("codex", UsageWindow("5h", 3.0), observed=now - timedelta(hours=3)),
            _account("cursor-agent", UsageWindow("5h", 3.0)),
        )
    )

    assert (live.read, live.stale_for) == ("4m", None)
    assert (stale.read, stale.stale_for) == ("3h", "3h")
    assert unread.read is None


def test_expiry_labels_carry_the_hour_only_when_near_and_the_year_only_when_far() -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    local = now.astimezone().tzinfo
    near = datetime(2026, 12, 6, 4, 49, tzinfo=local)
    month = datetime(2026, 12, 26, 9, 0, tzinfo=local)
    far = datetime(2027, 12, 26, 9, 0, tzinfo=local)

    assert expiry_label(near, True, now) == "6 Dec 04:49"
    assert expiry_label(month, True, now) == "26 Dec"
    assert expiry_label(far, True, now) == "26 Dec 2027"
    assert expiry_label(None, True, now) == "no expiry"
    assert expiry_label(None, False, now) == "unknown"


def test_banked_keeps_the_inventory_grouping_order_and_counts_as_data() -> None:
    now = datetime.now(UTC)
    first, second = now + timedelta(days=21, hours=1), now + timedelta(days=28)
    inventory = ResetInventory(
        now - timedelta(hours=2),
        "account API",
        3,
        (
            ResetGrant("Full  reset", 1, second, True, usable=False),
            ResetGrant("Full reset", 1, first, True),
        ),
        complete=False,
    )
    (row,) = agent_rows((AgentLimits(ProfileId("codex"), (), inventory=inventory),))

    banked = row.banked
    assert banked is not None
    assert [(g.kind, g.quantity, g.unusable) for g in banked.grants] == [
        ("Full reset", 1, 0),
        ("Full reset", 1, 1),
    ]
    assert (banked.total, banked.detailed, banked.unusable) == (3, 2, 1)
    assert (banked.next_in, banked.source, banked.age, banked.unavailable) == (
        "21d",
        "account API",
        "2h",
        False,
    )


def test_banked_is_unavailable_only_for_a_provider_that_reports_inventories() -> None:
    reports, silent = agent_rows(
        (
            AgentLimits(
                ProfileId("codex"), (UsageWindow("5h", 3.0),), reports_reset_inventory=True
            ),
            _account("claude", UsageWindow("5h", 3.0)),
        )
    )

    assert reports.banked is not None and reports.banked.unavailable
    assert silent.banked is None


def test_the_summary_window_is_the_fullest_or_a_pooled_rows_first_pool() -> None:
    claude, tie, silent, cursor = agent_rows(
        (
            _account("claude", UsageWindow("5h", 34.0), UsageWindow("week", 61.0)),
            _account("codex", UsageWindow("5h", 40.0), UsageWindow("week", 40.0)),
            _account(
                "cursor-agent",
                _cycle(9.0, 2.0, left=timedelta(days=25), length=timedelta(days=30)),
            ),
        ),
        (ProfileId("claude"), ProfileId("codex"), ProfileId("cursor-agent"), ProfileId("opencode")),
    )

    assert summary_window(claude).label == "week"
    assert summary_window(tie).label == "5h"
    assert summary_window(cursor) is cursor.windows[0]
    assert summary_window(silent) is None


# --- the one-line summary's decisions, held once (BL-149 item 3) ------------------------------


def _summary_row(*windows: UsageWindow, observed: datetime | None = None):  # noqa: ANN202
    (row,) = agent_rows((_account("codex", *windows, observed=observed),))
    return row


def _week_at(percent: float, elapsed: float) -> UsageWindow:
    """A week `elapsed` of the way through, used `percent`: its pace is the difference."""
    now = datetime.now(UTC)
    length = timedelta(days=7)
    return UsageWindow(
        "week", percent, resets_at=now + length * (1 - elapsed), starts_at=now - length * elapsed
    )


@pytest.mark.parametrize(
    ("window", "mark"),
    [
        (UsageWindow("5h", 100.0, resets_at=datetime.now(UTC) + timedelta(hours=1)), "■"),
        (_week_at(50.0, 0.5), "="),
        (_week_at(58.0, 0.5), "▲8"),
        (_week_at(47.0, 0.5), "▼3"),
        (replace(_week_at(58.0, 0.5), label="month"), "▲8"),
    ],
)
def test_the_summary_mark_is_one_function_for_spent_on_pace_ahead_and_behind(
    window: UsageWindow, mark: str
) -> None:
    from remote_agents.application.session_views import summary_mark, summary_window

    row = _summary_row(window)
    shown = summary_window(row)
    assert shown is not None
    assert summary_mark(row, shown) == mark


def test_a_stale_reading_has_no_summary_mark() -> None:
    from remote_agents.application.session_views import summary_mark, summary_window

    row = _summary_row(_week_at(58.0, 0.5), observed=datetime.now(UTC) - timedelta(hours=3))
    shown = summary_window(row)
    assert shown is not None and row.stale_for is not None
    assert summary_mark(row, shown) is None


def test_the_summary_sheds_its_countdown_first_and_its_label_second() -> None:
    from remote_agents.application.session_views import (
        SUMMARY_LONGEST_NAME,
        SUMMARY_SHORTEST_NAME,
        summary_fit,
    )

    assert (SUMMARY_LONGEST_NAME, SUMMARY_SHORTEST_NAME) == (8, 6)
    roomy = summary_fit(longest=8, fixed=17, label=3, reset=5, width=40)
    assert (roomy.name_width, roomy.show_reset, roomy.show_label) == (8, True, True)
    squeezed = summary_fit(longest=8, fixed=17, label=3, reset=5, width=32)
    assert (squeezed.name_width, squeezed.show_reset, squeezed.show_label) == (7, True, True)
    no_reset = summary_fit(longest=8, fixed=17, label=3, reset=5, width=29)
    assert (no_reset.name_width, no_reset.show_reset, no_reset.show_label) == (8, False, True)
    no_label = summary_fit(longest=8, fixed=17, label=3, reset=5, width=25)
    assert (no_label.name_width, no_label.show_reset, no_label.show_label) == (6, False, False)


def test_the_summary_labels_are_held_here() -> None:
    from remote_agents.application.session_views import (
        SUMMARY_MONTH_LABEL,
        short_label,
        stacked_label,
    )

    assert (short_label("week"), short_label("day"), short_label("5h")) == ("wk", "1d", "5h")
    assert [stacked_label(kind) for kind in ("week", "month", "day")] == ["wk", "mo", "day"]
    assert SUMMARY_MONTH_LABEL == "mo"


def test_both_renderers_ask_the_one_mark_function(monkeypatch: pytest.MonkeyPatch) -> None:
    """Red if either renderer still computes the mark: a stand-in for the shared function must
    reach both one-line summaries."""
    from remote_agents.adapters.telegram import limits_block
    from remote_agents.adapters.tui import rows as tui_rows

    row = _summary_row(_week_at(58.0, 0.5))
    monkeypatch.setattr(limits_block, "summary_mark", lambda row, shown: "※")
    monkeypatch.setattr(tui_rows, "summary_mark", lambda row, shown: "※")

    bot = limits_block.limits_block((row,))
    console = "\n".join(
        line.plain for line in tui_rows.limit_rows_content((row,), 40, compact=True)
    )

    assert "※" in bot, bot
    assert "※" in console, console


# --- counts and dollars -------------------------------------------------------------------


def _figures_row(*figures: Count | Money, **about: object) -> LimitRow:
    account = AccountId("counted")
    reading = AccountLimits(account, figures=figures, **about)
    (row,) = limit_rows([reading], [LimitAccountSetting(account, "Counted", RowLayout.CELLS)])
    return row


def test_a_count_is_a_window_that_also_says_what_was_counted() -> None:
    resets = datetime.now(UTC) + timedelta(hours=4, minutes=1)
    row = _figures_row(Count("free today", 312, 1000, resets, "free requests used today"))

    (window,) = row.windows
    assert (window.label, window.percent, window.resets_in) == ("free today", 31, "4h")
    assert window.counted == "312 of 1,000 free requests used today · 688 left"
    assert window.expected_percent is None and window.pace_delta is None
    assert not is_pooled(row) and not row.silent and row.absence is None
    assert row_cells(row) == (window, None)
    assert summary_label(row, window) == "", "its words would take the countdown from every line"


@pytest.mark.parametrize(
    "used, limit, percent", [(0, 50, 0), (999, 1000, 99), (1000, 1000, 100), (1, 3, 33)]
)
def test_only_a_spent_count_is_full(used: int, limit: int, percent: int) -> None:
    (window,) = _figures_row(Count("free today", used, limit, None)).windows

    assert window.percent == percent
    assert window.counted == f"{used:,} of {limit:,} free today · {limit - used:,} left"


@pytest.mark.parametrize(
    "spent, total, text, short, full",
    [
        (2.4, 10.0, "$7.60 left of $10", "$7.60 left", "$7.60 left of $10 · $2.40 spent"),
        (2.4, None, "$2.40 spent", "$2.40 spent", "$2.40 spent"),
        (0.0, 12.5, "$12.50 left of $12.50", "$12.50 left", "$12.50 left of $12.50 · $0.00 spent"),
        (10.5, 10.0, "$0.00 left of $10", "$0.00 left", "$0.00 left of $10 · $10.50 spent"),
        (10.0, 1510.0, "$1,500 left of $1,510", "$1,500 left", None),
    ],
)
def test_dollars_say_what_is_left_of_a_total_and_else_what_was_spent(
    spent: float, total: float | None, text: str, short: str, full: str | None
) -> None:
    row = _figures_row(Money("credit", spent, total))

    (amount,) = row.amounts
    assert (amount.label, amount.text, amount.short) == ("credit", text, short)
    assert full is None or amount.full == full
    assert not row.windows and not row.silent and row.absence is None
    assert row_cells(row) == (None, amount), "it keeps the last column when no count was answered"


@pytest.mark.parametrize(
    "amount, said",
    [(0.0, "$0.00"), (99.99, "$99.99"), (99.999, "$100"), (100.0, "$100"), (1234.5, "$1,234")],
)
def test_dollars_have_cents_below_a_hundred_alone(amount: float, said: str) -> None:
    assert dollars(amount) == said


def test_a_row_names_the_key_that_gave_its_figures_and_no_other() -> None:
    assert _figures_row(Money("credit", 1.0, None), key_label="Pi's key").key == "Pi's key"
    refused = _figures_row(
        absence=LimitsAbsence.UNREADABLE, note=LimitsNote.KEY_REFUSED, key_label="Pi's key"
    )
    assert refused.key is None and refused.absence == "Pi's key was refused" and refused.silent


@pytest.mark.parametrize(
    ("runs", "line"),
    [
        (BackgroundWork(1, 0, 0), "Paused: 1 shell still running"),
        (BackgroundWork(2, 1, 0), "Paused: 2 shells and 1 helper agent still running"),
        (
            BackgroundWork(1, 2, 3),
            "Paused: 1 shell, 2 helper agents and 3 other jobs still running",
        ),
        (BackgroundWork(0, 0, 1), "Paused: 1 background job still running"),
        (BackgroundWork(0, 0, 0), "Paused: background work still running"),
        (None, "Paused: background work still running"),
    ],
)
def test_the_paused_line_counts_each_kind_that_runs(runs, line) -> None:
    assert paused_line(runs) == line


@pytest.mark.parametrize(
    ("kind", "text", "seconds", "line"),
    [
        ("command", "make test", 12, "Now: running `make test` (12 s)"),
        ("command", "", 0, "Now: running a command (0 s)"),
        ("file", "service.py and 2 more", 75, "Now: editing service.py and 2 more (1 m)"),
        ("file", "", 3, "Now: editing a file (3 s)"),
        ("tool", "grep", 7300, "Now: using grep (2 h)"),
        ("tool", "", 3, "Now: using a tool (3 s)"),
        ("helper", "what it was told", 3, "Now: a helper agent (3 s)"),
        ("command", "ahead of our clock", -60, "Now: running `ahead of our clock` (0 s)"),
    ],
)
def test_a_step_is_said_in_one_line(kind: str, text: str, seconds: int, line: str) -> None:
    from remote_agents.application.session_views import step_line
    from remote_agents.ports.current_step import CurrentStep, StepKind

    began = datetime.now(UTC) - timedelta(seconds=seconds, milliseconds=300)
    assert step_line(CurrentStep(StepKind(kind), text, began)) == line


@pytest.mark.parametrize(
    ("done", "total", "line"),
    [(3, 7, "Plan: 3 of 7 steps done"), (0, 1, "Plan: 0 of 1 step done")],
)
def test_a_plan_is_said_as_how_much_is_done(done: int, total: int, line: str) -> None:
    from remote_agents.application.session_views import plan_line
    from remote_agents.ports.current_step import PlanProgress

    assert plan_line(PlanProgress(done, total)) == line


@pytest.mark.parametrize(
    ("seconds", "line"),
    [
        (4.5, "Active 4 s ago"),
        (-3, "Active 0 s ago"),
        (125, "Active 2 m ago"),
        (599, "Active 9 m ago"),
        (601, None),
        (86_400, None),
    ],
)
def test_an_agent_was_active_in_the_last_ten_minutes_or_nothing_is_said(
    seconds: float, line: str | None
) -> None:
    from remote_agents.application.session_views import last_active_line

    assert last_active_line(datetime.now(UTC) - timedelta(seconds=seconds)) == line


@pytest.mark.parametrize(
    ("spend", "line"),
    [
        (SessionSpend(412_000, 38_000, 1.84), "Used: 412k in, 38k out · $1.84"),
        (SessionSpend(24_349, 950), "Used: 24.3k in, 950 out"),
        (SessionSpend(1_000_000, 99_960), "Used: 1M in, 100k out"),
        (SessionSpend(2_810_000, 120_400, 123.4), "Used: 2.8M in, 120k out · $123"),
        (
            SessionSpend(412_000, 38_000, 1.84, cost_estimated=True),
            "Used: 412k in, 38k out · ~$1.84",
        ),
        (SessionSpend(900, 40, 0.0), "Used: 900 in, 40 out"),
        (SessionSpend(900, 40, 0.0, cost_estimated=True), "Used: 900 in, 40 out"),
        (SessionSpend(900, 40, 0.004), "Used: 900 in, 40 out · <$0.01"),
        (SessionSpend(900, 40, 0.005), "Used: 900 in, 40 out · $0.01"),
    ],
)
def test_what_a_session_used_is_one_line(spend: SessionSpend, line: str) -> None:
    assert spend_line(spend) == line


def test_a_session_that_used_nothing_has_no_line() -> None:
    assert spend_line(None) is None
    assert spend_line(SessionSpend(0, 0)) is None
