"""Agent activity becomes durable: an append-only record of observations, for the feed.

This records *observations* — what an agent was seen doing — never delivery state: the
Telegram notifier's queue and rate windows stay in memory by decision (DEC-026), and this
table is the local feed's source, not a second delivery ledger. Its standing messages moved
out of memory in migration 10, which is a different question — *which message is this
session's notification* — and has its own table. The reader is bounded and newest-first
because a feed is a glance, not an archive.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    BackgroundWork,
)


@pytest.fixture
def store(tmp_path: Path):
    connection = open_database(tmp_path / "state.sqlite3", migrations=MIGRATIONS)
    yield SQLiteActivityStore(connection)
    connection.close()


def _activity(kind: ActivityKind, *, minutes_ago: int = 0, detail: str | None = None):
    return AgentActivity(
        "01234567-89ab-cdef-0123-456789abcdef",
        kind,
        detail,
        datetime.now(UTC) - timedelta(minutes=minutes_ago),
        ActivityConfidence.REPORTED,
    )


async def test_the_migration_applies_over_an_existing_database(tmp_path: Path) -> None:
    """An operator's live database migrates forward; the new table starts empty."""
    path = tmp_path / "state.sqlite3"
    # By version, not by position: `MIGRATIONS[:-1]` stopped being "before agent_activity"
    # (migration 9) the day migration 10 was appended, and then migrated nothing it was about.
    old = open_database(path, migrations=tuple(m for m in MIGRATIONS if m[0] < 9))
    tables = {row[0] for row in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    old.close()
    assert "agent_activity" not in tables, "the old store already has the table"
    connection = open_database(path, migrations=MIGRATIONS)
    try:
        rows = connection.execute("SELECT COUNT(*) FROM agent_activity").fetchone()
        assert rows == (0,)
    finally:
        connection.close()


async def test_appended_observations_read_back_newest_first_and_bounded(store) -> None:
    await store.append(_activity(ActivityKind.COMPLETED, minutes_ago=3))
    await store.append(_activity(ActivityKind.NEEDS_ANSWER, minutes_ago=1, detail="push?"))
    await store.append(_activity(ActivityKind.LIMIT_REACHED, minutes_ago=0))

    recent = await store.recent(limit=2)
    assert [activity.kind for activity in recent] == [
        ActivityKind.LIMIT_REACHED,
        ActivityKind.NEEDS_ANSWER,
    ]
    # The agent's words persist deliberately (DEC-037, superseding DEC-013's storage
    # clause on the owner's decision): the question is most of the feed's news.
    assert recent[1].detail == "push?"
    assert all(activity.observed_at.tzinfo is not None for activity in recent)


async def test_the_round_trip_preserves_every_field(store) -> None:
    original = AgentActivity(
        "01234567-89ab-cdef-0123-456789abcdef",
        ActivityKind.LIMIT_REACHED,
        None,
        datetime.now(UTC),
        ActivityConfidence.INFERRED,
    )
    await store.append(original)
    (loaded,) = await store.recent(limit=10)
    assert loaded.session_id == original.session_id
    assert loaded.kind is original.kind
    assert loaded.detail is None
    assert loaded.confidence is ActivityConfidence.INFERRED


async def test_the_reader_refuses_a_nonpositive_bound(store) -> None:
    with pytest.raises(ValueError):
        await store.recent(limit=0)


async def test_a_poisoned_row_costs_itself_never_the_whole_glance(store, tmp_path: Path) -> None:
    """Retiring an ActivityKind is an expected evolution (its own docstring says so); a
    row written under the old vocabulary is skipped with a log line, and every row this
    build still speaks renders."""
    await store.append(_activity(ActivityKind.COMPLETED))
    store._connection.execute(
        "INSERT INTO agent_activity(session_id, kind, detail, confidence, observed_at)"
        " VALUES ('s', 'retired-kind', NULL, 'reported', '2026-08-19T00:00:00+00:00')"
    )
    store._connection.commit()
    recent = await store.recent(limit=10)
    assert [activity.kind for activity in recent] == [ActivityKind.COMPLETED]


def test_the_migration_count_is_pinned_by_hand() -> None:
    """`len(MIGRATIONS)` comparisons elsewhere are conveniences; this literal is the one
    assertion an accidentally dropped migration cannot pass. Bump this — and only this —
    when adding a migration."""
    assert len(MIGRATIONS) == 32  # 32: what still ran when a turn paused


async def test_a_retired_kind_among_the_newest_rows_does_not_shorten_the_glance(store) -> None:
    """`LIMIT n` then filter is not "the newest n", and the difference reaches the owner.

    Written from the requirement rather than from the reader: a feed asking for `n` readable
    observations must get `n` whenever the table holds that many, whatever unreadable rows sit
    among them. The old reader asked SQL for exactly `n`, dropped the unreadable ones in Python,
    and returned fewer — a glance that reads as "nothing else happened" rather than "something
    was hidden", with nothing anywhere saying which.

    Not a hypothetical cost of some future retirement. Retiring `quiet` on 2026-08-30 left 123
    unreadable rows in the owner's own database, two of them inside the newest fifty, against a
    feed that asks for twenty (`FEED_LIMIT`). The rows are written here as raw SQL because the
    whole point is a kind this build can no longer construct.
    """
    for index in range(6):
        await store.append(_activity(ActivityKind.COMPLETED, minutes_ago=20 - index))
    # Three rows in a vocabulary this build no longer speaks, newer than everything above.
    for index in range(3):
        store._connection.execute(
            "INSERT INTO agent_activity (session_id, kind, detail, confidence, observed_at)"
            " VALUES (?, 'quiet', NULL, 'inferred', ?)",
            ("01234567-89ab-cdef-0123-456789abcdef", datetime.now(UTC).isoformat()),
        )
    store._connection.commit()

    recent = await store.recent(limit=5)

    assert len(recent) == 5, (
        f"the feed asked for 5 readable rows and got {len(recent)}; the retired rows took the "
        "places of readable ones instead of being skipped past"
    )
    assert all(activity.kind is ActivityKind.COMPLETED for activity in recent)


async def test_a_glance_still_ends_when_there_is_genuinely_less_to_show(store) -> None:
    """The other direction: over-fetching must not invent rows or loop forever.

    A table holding fewer readable observations than asked for returns what it has. Paired with
    the case above because an over-fetch that satisfied it by scanning without bound would turn
    one bad upgrade into a full table scan on every repaint — the feed redraws on a timer.
    """
    await store.append(_activity(ActivityKind.COMPLETED))
    for _ in range(4):
        store._connection.execute(
            "INSERT INTO agent_activity (session_id, kind, detail, confidence, observed_at)"
            " VALUES (?, 'quiet', NULL, 'inferred', ?)",
            ("01234567-89ab-cdef-0123-456789abcdef", datetime.now(UTC).isoformat()),
        )
    store._connection.commit()

    recent = await store.recent(limit=20)

    assert len(recent) == 1
    assert recent[0].kind is ActivityKind.COMPLETED


async def test_a_session_s_newest_kind_is_its_last_row_by_insertion(store) -> None:
    """What the limit-screen watch asks at first sight: is a stop on screen already recorded?"""
    session = "01234567-89ab-cdef-0123-456789abcdef"
    assert await store.newest_kind(session) is None, "a session with no rows has no news"

    await store.append(_activity(ActivityKind.LIMIT_REACHED, minutes_ago=0))
    # Stamped earlier but written later: insertion order decides, as `recent` reads.
    await store.append(_activity(ActivityKind.NEEDS_ANSWER, minutes_ago=5))
    await store.append(
        AgentActivity(
            "other",
            ActivityKind.LIMIT_REACHED,
            None,
            datetime.now(UTC),
            ActivityConfidence.INFERRED,
        )
    )
    assert await store.newest_kind(session) is ActivityKind.NEEDS_ANSWER


async def test_a_retired_kind_as_the_newest_row_reads_as_no_news(store) -> None:
    session = "01234567-89ab-cdef-0123-456789abcdef"
    await store.append(_activity(ActivityKind.COMPLETED))
    store._connection.execute(
        "INSERT INTO agent_activity (session_id, kind, detail, confidence, observed_at)"
        " VALUES (?, 'quiet', NULL, 'inferred', ?)",
        (session, datetime.now(UTC).isoformat()),
    )
    store._connection.commit()
    assert await store.newest_kind(session) is None


async def test_a_session_s_newest_stop_detail_is_its_last_stop_s_words(store) -> None:
    session = "01234567-89ab-cdef-0123-456789abcdef"
    assert await store.newest_stop_detail(session) is None, "a session never stopped has none"

    await store.append(_activity(ActivityKind.LIMIT_REACHED, minutes_ago=9, detail="at 6:37 PM"))
    await store.append(_activity(ActivityKind.LIMIT_REACHED, minutes_ago=5, detail="at 11:38 PM"))
    await store.append(_activity(ActivityKind.COMPLETED, minutes_ago=1, detail="done"))
    await store.append(
        AgentActivity(
            "other",
            ActivityKind.LIMIT_REACHED,
            "elsewhere",
            datetime.now(UTC),
            ActivityConfidence.INFERRED,
        )
    )
    assert await store.newest_stop_detail(session) == "at 11:38 PM"


# --- Sub-plan 5 Task 1.3: each session's last words, in one read ------------------------------


def _said(session: str, kind: ActivityKind, detail: str | None, confidence=None) -> AgentActivity:
    return AgentActivity(
        session,
        kind,
        detail,
        datetime.now(UTC),
        confidence or ActivityConfidence.REPORTED,
    )


async def test_last_words_are_the_newest_reported_finished_turn_per_session(store) -> None:
    await store.append(_said("a", ActivityKind.COMPLETED, "first turn done"))
    await store.append(_said("a", ActivityKind.COMPLETED, "Tests pass; pushed the branch"))
    # A later question does not erase what the last finished turn said.
    await store.append(_said("a", ActivityKind.NEEDS_ANSWER, "push to main?"))
    await store.append(_said("b", ActivityKind.NEEDS_ANSWER, "which branch?"))
    await store.append(_said("c", ActivityKind.COMPLETED, "guessed", ActivityConfidence.INFERRED))
    await store.append(_said("d", ActivityKind.COMPLETED, None))
    await store.append(_said("e", ActivityKind.COMPLETED, ""))
    # The newest finished turn said nothing: an older turn's words are not shown as its own.
    await store.append(_said("g", ActivityKind.COMPLETED, "an older turn's words"))
    await store.append(_said("g", ActivityKind.COMPLETED, "   "))
    await store.append(_said("f", ActivityKind.LIMIT_REACHED, "limit hit"))

    words = await store.last_words(("a", "b", "c", "d", "e", "f", "g", "never-ran"))

    assert words == {"a": "Tests pass; pushed the branch"}


async def test_last_words_is_one_query_for_twenty_sessions(store) -> None:
    for index in range(20):
        await store.append(_said(f"s{index}", ActivityKind.COMPLETED, f"turn {index}"))
    statements: list[str] = []
    store._connection.set_trace_callback(statements.append)
    try:
        words = await store.last_words(tuple(f"s{index}" for index in range(20)))
    finally:
        store._connection.set_trace_callback(None)

    assert words == {f"s{index}": f"turn {index}" for index in range(20)}
    assert len([sql for sql in statements if sql.lstrip().upper().startswith("SELECT")]) == 1


async def test_last_words_of_no_sessions_reads_nothing(store) -> None:
    statements: list[str] = []
    store._connection.set_trace_callback(statements.append)
    try:
        assert await store.last_words(()) == {}
    finally:
        store._connection.set_trace_callback(None)
    assert statements == []


async def test_a_finished_turn_since_counts_only_reported_completions_at_or_after(store) -> None:
    """A note rollover's adoption (BL-119): the agent's own finished turn, compared as an
    instant -- the stored text drops a zero microsecond part, so text order would lie."""
    from datetime import UTC, datetime, timedelta

    from remote_agents.ports.agent_activity import (
        ActivityConfidence,
        ActivityKind,
        AgentActivity,
    )

    typed = datetime(2026, 11, 20, 9, 0, 0, 500_000, tzinfo=UTC)
    await store.append(
        AgentActivity("s1", ActivityKind.COMPLETED, "before", typed - timedelta(seconds=1))
    )
    await store.append(
        AgentActivity(
            "s1",
            ActivityKind.COMPLETED,
            "a guess",
            typed + timedelta(minutes=1),
            confidence=ActivityConfidence.INFERRED,
        )
    )
    await store.append(
        AgentActivity("s1", ActivityKind.NEEDS_ANSWER, "a question", typed + timedelta(minutes=2))
    )
    await store.append(
        AgentActivity("s2", ActivityKind.COMPLETED, "another session", typed + timedelta(minutes=3))
    )
    assert not await store.finished_turn_since("s1", typed)

    whole_second = datetime(2026, 11, 20, 9, 1, tzinfo=UTC)  # stored with no fraction
    await store.append(AgentActivity("s1", ActivityKind.COMPLETED, "after", whole_second))
    assert await store.finished_turn_since("s1", typed)


async def test_a_store_at_29_opens_with_every_old_row_not_exact(tmp_path: Path) -> None:
    """Migration 30 adds one nullable column; a row written before it carries no flag."""
    path = tmp_path / "state.sqlite3"
    old = open_database(path, migrations=tuple(m for m in MIGRATIONS if m[0] < 30))
    old.execute(
        "INSERT INTO agent_activity(session_id, kind, detail, confidence, observed_at)"
        " VALUES ('s1', 'completed', 'old row', 'reported', '2026-12-26T09:00:00+00:00')"
    )
    old.commit()
    old.close()

    connection = open_database(path, migrations=MIGRATIONS)
    try:
        store = SQLiteActivityStore(connection)
        (activity,) = await store.recent(limit=10)
        assert activity.exact is None
        assert not activity.exact
    finally:
        connection.close()


async def test_a_finished_turn_since_of_a_thread_filed_agent_counts_only_an_exact_turn(
    store,
) -> None:
    """BL-169: a predecessor's late turn filed under its Codex successor by the folder
    fallback is not exact, so it cannot adopt the note rollover."""
    typed = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)
    await store.append(
        AgentActivity(
            "successor",
            ActivityKind.COMPLETED,
            "the predecessor's late turn",
            typed + timedelta(seconds=1),
            exact=False,
        )
    )
    assert not await store.finished_turn_since("successor", typed)

    await store.append(
        AgentActivity(
            "successor",
            ActivityKind.COMPLETED,
            "its own turn",
            typed + timedelta(seconds=2),
            exact=True,
        )
    )
    assert await store.finished_turn_since("successor", typed)


async def test_for_an_agent_not_filed_by_thread_finished_turn_since_counts_as_before(
    store,
) -> None:
    typed = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)
    await store.append(
        AgentActivity("s1", ActivityKind.COMPLETED, "its own turn", typed + timedelta(seconds=1))
    )

    assert await store.finished_turn_since("s1", typed)


async def test_the_round_trip_keeps_the_exact_flag(store) -> None:
    at = datetime.now(UTC)
    for exact in (True, False, None):
        await store.append(AgentActivity("s1", ActivityKind.COMPLETED, None, at, exact=exact))

    recent = await store.recent(limit=10)

    assert [activity.exact for activity in recent] == [None, False, True]


async def test_R8_the_newest_finished_turn_is_the_agent_s_own_and_newest_by_insertion(
    store,
) -> None:
    """The rollover's idle look (R8): when the predecessor's agent last reported a finished
    turn. Only its own `REPORTED` `COMPLETED` rows count; a guess, another kind or another
    session's row says nothing about this turn."""
    from datetime import UTC, datetime, timedelta

    from remote_agents.ports.agent_activity import (
        ActivityConfidence,
        ActivityKind,
        AgentActivity,
    )

    ended = datetime(2026, 12, 4, 12, 23, 35, tzinfo=UTC)
    assert await store.newest_finished_turn("s1") is None
    await store.append(
        AgentActivity("s1", ActivityKind.COMPLETED, "earlier", ended - timedelta(minutes=8))
    )
    await store.append(AgentActivity("s1", ActivityKind.COMPLETED, "the end", ended))
    await store.append(
        AgentActivity(
            "s1",
            ActivityKind.COMPLETED,
            "a guess",
            ended + timedelta(minutes=1),
            confidence=ActivityConfidence.INFERRED,
        )
    )
    await store.append(
        AgentActivity("s1", ActivityKind.NEEDS_ANSWER, "a question", ended + timedelta(minutes=2))
    )
    await store.append(
        AgentActivity("s2", ActivityKind.COMPLETED, "another session", ended + timedelta(minutes=3))
    )

    assert await store.newest_finished_turn("s1") == ended


async def test_the_round_trip_keeps_what_still_ran_at_a_pause(store) -> None:
    at = datetime(2026, 12, 31, 19, 11, tzinfo=UTC)
    counts = BackgroundWork(shells=2, helpers=1, other=3)
    for background in (counts, None):
        await store.append(
            AgentActivity("s1", ActivityKind.PAUSED, None, at, background=background)
        )

    assert [row.background for row in await store.recent(limit=5)] == [None, counts]


async def test_a_pause_stands_until_another_turn_ends(store) -> None:
    at = datetime(2026, 12, 31, 19, 11, tzinfo=UTC)

    async def then(kind: ActivityKind, detail: str | None = None) -> AgentActivity | None:
        await store.append(AgentActivity("s1", kind, detail, at))
        return await store.standing_pause("s1")

    assert await store.standing_pause("s1") is None
    assert await then(ActivityKind.COMPLETED) is None
    pause = await then(ActivityKind.PAUSED, "a shell runs")
    assert pause is not None and pause.detail == "a shell runs"
    assert await then(ActivityKind.MODEL_CHANGED) == pause
    assert await then(ActivityKind.NEEDS_ANSWER) == pause, "a helper can ask while it stands"
    assert await store.standing_pause("s2") is None
    assert await then(ActivityKind.LIMIT_REACHED) is None


async def test_a_paused_turns_words_are_the_agents_last_words(store) -> None:
    at = datetime(2026, 12, 31, 19, 11, tzinfo=UTC)
    await store.append(AgentActivity("s1", ActivityKind.COMPLETED, "earlier", at))
    await store.append(AgentActivity("s1", ActivityKind.PAUSED, "the suite runs", at))

    assert await store.last_words(("s1",)) == {"s1": "the suite runs"}
