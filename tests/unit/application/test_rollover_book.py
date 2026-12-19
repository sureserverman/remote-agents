"""What both surfaces call for rollovers (DEC-046, DEC-115): a request is a row and nothing
more, and a cancel withdraws only a request the workflow has not answered."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.application.rollover_book import RolloverBook
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.rollover import RolloverState

NOW = datetime(2026, 10, 5, 9, 0, tzinfo=UTC)
PROJECT = ProjectId("remote-agents")
CLAUDE = ProfileId("claude")
HANDOFF = "h-0123456789abcdef0123"


@pytest.fixture
def store(tmp_path: Path) -> SQLiteRolloverStore:
    return SQLiteRolloverStore(open_database(tmp_path / "sessions.sqlite3"))


def _book(store: SQLiteRolloverStore) -> RolloverBook:
    return RolloverBook(store, now=lambda: NOW)


async def test_a_request_is_one_requested_row_and_a_second_is_refused(
    store: SQLiteRolloverStore,
) -> None:
    book, session = _book(store), SessionId.new()

    first = await book.request(session, project_id=PROJECT, profile_id=CLAUDE)
    second = await book.request(session, project_id=PROJECT, profile_id=CLAUDE)

    assert first is not None and first.state is RolloverState.REQUESTED
    assert second is None
    assert await book.open_for(session) == first
    assert await book.open_rollovers() == (first,)


async def test_a_cancel_withdraws_a_request(store: SQLiteRolloverStore) -> None:
    book, session = _book(store), SessionId.new()
    requested = await book.request(session, project_id=PROJECT, profile_id=CLAUDE)
    assert requested is not None

    assert await book.cancel(session) is True

    assert (await store.get(requested.id)).state is RolloverState.CANCELLED
    assert await book.open_for(session) is None
    assert await book.cancel(session) is False


async def test_a_cancel_does_not_touch_a_rollover_the_workflow_answered(
    store: SQLiteRolloverStore,
) -> None:
    book, session = _book(store), SessionId.new()
    opened = await store.open_for_ready(
        session, HANDOFF, project_id=PROJECT, profile_id=CLAUDE, plan=None, at=NOW
    )
    assert opened is not None

    assert await book.cancel(session) is False

    assert (await store.get(opened.id)).state is RolloverState.HANDOFF_READY


async def test_lineage_reads_through_to_completed_rollovers(store: SQLiteRolloverStore) -> None:
    book, predecessor, successor = _book(store), SessionId.new(), SessionId.new()
    opened = await store.open_for_ready(
        predecessor, HANDOFF, project_id=PROJECT, profile_id=CLAUDE, plan=None, at=NOW
    )
    assert opened is not None
    await store.advance(opened.id, RolloverState.SUCCESSOR_STARTING, at=NOW)
    await store.record_successor(opened.id, successor, at=NOW)
    for state in (
        RolloverState.ADOPTING,
        RolloverState.SUCCESSOR_ACCEPTED,
        RolloverState.PREDECESSOR_STOPPING,
        RolloverState.COMPLETED,
    ):
        await store.advance(opened.id, state, at=NOW)

    assert await book.continued_as(predecessor) == successor
    assert await book.continued_from(successor) == predecessor


async def test_a_cancel_that_loses_the_race_to_the_workflow_withdraws_nothing(
    store: SQLiteRolloverStore,
) -> None:
    """The book read REQUESTED; before its write, the pass (another process) answered it."""
    book, session = _book(store), SessionId.new()
    requested = await book.request(session, project_id=PROJECT, profile_id=CLAUDE)
    assert requested is not None
    real_open_for = book.open_for

    async def read_then_lose_the_race(session_id: SessionId):
        seen = await real_open_for(session_id)
        await store.open_for_ready(
            session, HANDOFF, project_id=PROJECT, profile_id=CLAUDE, plan=None, at=NOW
        )
        return seen

    book.open_for = read_then_lose_the_race  # type: ignore[method-assign]

    assert await book.cancel(session) is False
    assert (await store.get(requested.id)).state is RolloverState.HANDOFF_READY


# --- Sub-plan 5 Task 1.4: every listed row's rollover reads at once ----------------------------


async def test_marks_for_answers_latest_events_and_lineage_for_many_sessions(
    store: SQLiteRolloverStore,
) -> None:
    from datetime import timedelta

    at = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    first, second, third, quiet = (SessionId.new() for _ in range(4))
    opened = await store.open_for_ready(
        first,
        "h-00000000000000000001",
        project_id=ProjectId("p"),
        profile_id=ProfileId("claude"),
        plan=None,
        at=at,
    )
    assert opened is not None
    for offset, state in enumerate(
        (
            RolloverState.SUCCESSOR_STARTING,
            RolloverState.ADOPTING,
            RolloverState.SUCCESSOR_ACCEPTED,
            RolloverState.PREDECESSOR_STOPPING,
            RolloverState.COMPLETED,
        ),
        start=1,
    ):
        await store.advance(
            opened.id,
            state,
            at=at + timedelta(seconds=offset),
            successor_session_id=second if state is RolloverState.SUCCESSOR_STARTING else None,
        )
    requested = await store.request(
        third, project_id=ProjectId("p"), profile_id=ProfileId("claude"), at=at
    )
    await store.note(requested.id, "waiting: boundary", at=at + timedelta(seconds=1))

    marks = await RolloverBook(store).marks_for((first, second, third, quiet))

    assert marks.latest[first].state is RolloverState.COMPLETED
    assert marks.latest[third].state is RolloverState.REQUESTED
    assert second not in marks.latest and quiet not in marks.latest
    assert [event.detail for event in marks.events[requested.id]][-1] == "waiting: boundary"
    assert [event.to_state for event in marks.events[opened.id]][-1] is RolloverState.COMPLETED
    assert marks.continued_as == {first: second}
    assert marks.continued_from == {second: first}


async def test_marks_for_no_sessions_reads_nothing(store: SQLiteRolloverStore) -> None:
    marks = await RolloverBook(store).marks_for(())

    assert (marks.latest, marks.events, marks.continued_from, marks.continued_as) == (
        {},
        {},
        {},
        {},
    )


# Rollover with a note (BL-119, OD-2) -------------------------------------------------------


def _session(profile: str = "claude", state=None):
    from dataclasses import replace

    from remote_agents.domain.models import SessionDisplayIdentity, SessionRecord, SessionState

    record = SessionRecord(
        session_id=SessionId.new(),
        project_id=PROJECT,
        profile_id=ProfileId(profile),
        display=SessionDisplayIdentity("probe", profile, "regular", 1),
        state=SessionState.RUNNING,
        created_at=NOW,
    )
    return record if state is None else replace(record, state=state)


class _Switch:
    def __init__(self, on: bool) -> None:
        self._on = on

    async def read(self) -> bool:
        return self._on


def _note_book(store: SQLiteRolloverStore) -> RolloverBook:
    return RolloverBook(
        store,
        rollable=frozenset({CLAUDE}),
        note_rollable=frozenset({CLAUDE, ProfileId("codex")}),
        now=lambda: NOW,
    )


@pytest.mark.parametrize("switch_on", [True, False])
async def test_a_note_press_writes_one_requested_note_row_and_a_second_writes_none(
    store: SQLiteRolloverStore, switch_on: bool
) -> None:
    from remote_agents.application.session_actions import NOTE_ROLLOVER, rollover_outcome
    from remote_agents.domain.rollover import RolloverKind

    book, record = _note_book(store), _session()
    assert NOTE_ROLLOVER in await book.offered(record, _Switch(switch_on))

    said = await book.press(NOTE_ROLLOVER, record, _Switch(switch_on))
    assert said == rollover_outcome(NOTE_ROLLOVER, done=True)
    opened = await book.open_for(record.session_id)
    assert opened is not None
    assert opened.kind is RolloverKind.NOTE and opened.state is RolloverState.REQUESTED

    said = await book.press(NOTE_ROLLOVER, record, _Switch(switch_on))
    assert said == rollover_outcome(NOTE_ROLLOVER, done=False)
    assert await book.open_rollovers() == (opened,)


async def test_a_stale_note_press_on_a_profile_that_declares_none_asks_for_nothing(
    store: SQLiteRolloverStore,
) -> None:
    from remote_agents.application.session_actions import (
        NOTE_ROLLOVER,
        NOTE_ROLLOVER_UNAVAILABLE,
    )

    book, record = _note_book(store), _session("opencode")
    assert NOTE_ROLLOVER not in await book.offered(record, _Switch(True))
    assert await book.press(NOTE_ROLLOVER, record, _Switch(True)) == NOTE_ROLLOVER_UNAVAILABLE
    assert await book.open_rollovers() == ()


async def test_a_note_request_is_cancelled_like_any_request(store: SQLiteRolloverStore) -> None:
    from remote_agents.application.session_actions import CANCEL_ROLLOVER, NOTE_ROLLOVER

    book, record = _note_book(store), _session()
    await book.press(NOTE_ROLLOVER, record, None)
    assert await book.offered(record, None) == (CANCEL_ROLLOVER,)
    assert await book.cancel(record.session_id) is True
    assert await book.open_for(record.session_id) is None


# --- R10: the owner's Stop, Force stop or Fresh ends an open rollover first ---------------


async def _ready(store: SQLiteRolloverStore, session: SessionId):
    return await store.open_for_ready(
        session, HANDOFF, project_id=PROJECT, profile_id=CLAUDE, plan=None, at=NOW
    )


@pytest.mark.parametrize("state", [RolloverState.REQUESTED, RolloverState.HANDOFF_READY])
async def test_R10_an_owner_cancel_ends_a_rollover_no_successor_started_for(
    store: SQLiteRolloverStore, state: RolloverState
) -> None:
    book, session = _book(store), SessionId.new()
    requested = await book.request(session, project_id=PROJECT, profile_id=CLAUDE)
    assert requested is not None
    if state is RolloverState.HANDOFF_READY:
        await _ready(store, session)

    assert await book.cancel_for_owner(session, "owner stopped the session") is True

    assert (await store.get(requested.id)).state is RolloverState.CANCELLED
    details = [event.detail for event in await store.events(requested.id)]
    assert details[-1] == "owner stopped the session"


async def test_R10_an_owner_cancel_leaves_a_rollover_whose_successor_is_starting(
    store: SQLiteRolloverStore,
) -> None:
    """A successor may already exist: only the pass ends the rollover from here."""
    book, session = _book(store), SessionId.new()
    requested = await book.request(session, project_id=PROJECT, profile_id=CLAUDE)
    assert requested is not None
    await _ready(store, session)
    await store.advance(requested.id, RolloverState.SUCCESSOR_STARTING, at=NOW)

    assert await book.cancel_for_owner(session, "owner stopped the session") is False
    assert (await store.get(requested.id)).state is RolloverState.SUCCESSOR_STARTING
    details = [event.detail for event in await store.events(requested.id)]
    assert details[-1] == "owner stopped the session", "its history names the owner's stop"


async def test_R10_an_owner_cancel_that_loses_the_race_to_ready_still_cancels(
    store: SQLiteRolloverStore,
) -> None:
    """Read REQUESTED; the pass read `ready` before the write. HANDOFF_READY started no
    successor, so the owner's stop still ends it."""
    book, session = _book(store), SessionId.new()
    requested = await book.request(session, project_id=PROJECT, profile_id=CLAUDE)
    assert requested is not None
    real_open_for = book.open_for
    raced: list[bool] = []

    async def read_then_lose_the_race(session_id: SessionId):
        seen = await real_open_for(session_id)
        if not raced:
            raced.append(True)
            await _ready(store, session)
        return seen

    book.open_for = read_then_lose_the_race  # type: ignore[method-assign]

    assert await book.cancel_for_owner(session, "owner stopped the session") is True
    assert (await store.get(requested.id)).state is RolloverState.CANCELLED


# R11: Retry rollover runs a failed rollover again from a handoff no session answered ------


class _Switch:
    def __init__(self, on: bool = True) -> None:
        self.on = on

    async def read(self) -> bool:
        return self.on

    async def write(self, value: bool) -> None:
        self.on = value


async def _failed(store: SQLiteRolloverStore, session: SessionId, *notes: str):
    from remote_agents.ports.rollover_store import HANDOFF_KEPT

    opened = await store.open_for_ready(
        session, HANDOFF, project_id=PROJECT, profile_id=CLAUDE, plan=None, at=NOW
    )
    assert opened is not None
    failed = await store.advance(
        opened.id, RolloverState.FAILED, at=NOW, failure_code="predecessor-not-idle"
    )
    for note in notes or (HANDOFF_KEPT,):
        await store.note(failed.id, note, at=NOW)
    return failed


def _running(session: SessionId):
    from remote_agents.domain.models import SessionDisplayIdentity, SessionRecord, SessionState

    return SessionRecord(
        session,
        PROJECT,
        CLAUDE,
        SessionDisplayIdentity("remote-agents", "claude", "regular", 1),
        SessionState.RUNNING,
        NOW,
    )


async def test_R11_a_kept_handoff_is_retried_once_back_to_handoff_ready(
    store: SQLiteRolloverStore,
) -> None:
    from remote_agents.application.session_actions import RETRY_ROLLOVER, rollover_outcome
    from remote_agents.ports.rollover_store import OWNER_RETRIED, attempts

    book = RolloverBook(store, rollable=frozenset({CLAUDE}), now=lambda: NOW)
    session = SessionId.new()
    failed = await _failed(store, session)
    record = _running(session)

    assert (await book.offered(record, _Switch()))[0] == RETRY_ROLLOVER
    assert await book.press(RETRY_ROLLOVER, record, _Switch()) == rollover_outcome(
        RETRY_ROLLOVER, done=True
    )
    again = await store.get(failed.id)
    assert (again.state, again.failure_code, again.successor_session_id) == (
        RolloverState.HANDOFF_READY,
        None,
        None,
    )
    events = await store.events(failed.id)
    assert events[-1].detail == OWNER_RETRIED and attempts(events) == 1
    assert RETRY_ROLLOVER not in await book.offered(record, _Switch()), "it is open now"
    assert await book.press(RETRY_ROLLOVER, record, _Switch()) == rollover_outcome(
        RETRY_ROLLOVER, done=False
    )


@pytest.mark.parametrize(
    "why",
    ["spent", "waits", "not kept", "switch off", "stopped", "another open"],
)
async def test_R11_retry_is_neither_offered_nor_run_when_it_must_not_be(
    store: SQLiteRolloverStore, why: str
) -> None:
    from dataclasses import replace

    from remote_agents.application.session_actions import RETRY_ROLLOVER, rollover_outcome
    from remote_agents.domain.models import SessionState
    from remote_agents.ports.rollover_store import HANDOFF_KEPT, HANDOFF_SPENT, HANDOFF_WAITS

    book = RolloverBook(store, rollable=frozenset({CLAUDE}), now=lambda: NOW)
    session = SessionId.new()
    notes = {
        "spent": (HANDOFF_KEPT, HANDOFF_SPENT + "accepted"),
        "waits": (HANDOFF_KEPT, HANDOFF_WAITS + "h-feedfacefeedfacefeed"),
        "not kept": ("restart: give up",),
    }.get(why, (HANDOFF_KEPT,))
    failed = await _failed(store, session, *notes)
    record = _running(session)
    switch = _Switch(on=why != "switch off")
    if why == "stopped":
        record = replace(record, state=SessionState.PRESERVED)
    if why == "another open":
        assert await book.request(session, project_id=PROJECT, profile_id=CLAUDE)

    assert RETRY_ROLLOVER not in await book.offered(record, switch)
    said = await book.press(RETRY_ROLLOVER, record, switch)
    assert said == rollover_outcome(RETRY_ROLLOVER, done=False)
    assert (await store.get(failed.id)).state is RolloverState.FAILED


async def test_R11_the_store_retries_only_a_failed_workflow_rollover(
    store: SQLiteRolloverStore,
) -> None:
    session = SessionId.new()
    opened = await store.open_for_ready(
        session, HANDOFF, project_id=PROJECT, profile_id=CLAUDE, plan=None, at=NOW
    )
    assert opened is not None
    assert await store.retry(opened.id, at=NOW) is None, "an open one is not retried"
    note = await store.request(
        SessionId.new(), project_id=PROJECT, profile_id=CLAUDE, at=NOW, kind=_note_kind()
    )
    assert note is not None
    await store.advance(note.id, RolloverState.FAILED, at=NOW, failure_code="note-unwritten")
    assert await store.retry(note.id, at=NOW) is None, "a note rollover is not retried"
    assert await store.retry("no-such-rollover", at=NOW) is None


def _note_kind():
    from remote_agents.domain.rollover import RolloverKind

    return RolloverKind.NOTE


@pytest.mark.parametrize("late", ["spent", "waits", "never kept"])
async def test_R11_the_store_re_reads_the_attempt_notes_in_its_own_write(
    store: SQLiteRolloverStore, late: str
) -> None:
    """Review S2: the console is another process. A note the pass writes between the press's
    check and the store's write still refuses the retry; one from before the last retry does
    not count."""
    from remote_agents.ports.rollover_store import HANDOFF_KEPT, HANDOFF_SPENT, HANDOFF_WAITS

    session = SessionId.new()
    notes = {"never kept": ("restart: give up",)}.get(late, (HANDOFF_KEPT,))
    failed = await _failed(store, session, *notes)
    if late == "spent":
        await store.note(failed.id, HANDOFF_SPENT + "accepted", at=NOW)
    elif late == "waits":
        await store.note(failed.id, HANDOFF_WAITS + "h-feedfacefeedfacefeed", at=NOW)
    assert await store.retry(failed.id, at=NOW) is None, "red if the store retries anyway"
    assert (await store.get(failed.id)).state is RolloverState.FAILED


async def test_R11_a_second_retry_reads_only_its_own_attempt(store: SQLiteRolloverStore) -> None:
    from remote_agents.ports.rollover_store import HANDOFF_KEPT

    session = SessionId.new()
    failed = await _failed(store, session)
    assert await store.retry(failed.id, at=NOW) is not None
    await store.advance(
        failed.id, RolloverState.FAILED, at=NOW, failure_code="predecessor-not-idle"
    )
    assert await store.retry(failed.id, at=NOW) is None, "the first attempt's kept note is old"
    await store.note(failed.id, HANDOFF_KEPT, at=NOW)
    assert await store.retry(failed.id, at=NOW) is not None
