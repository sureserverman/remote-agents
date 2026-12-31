"""Durable, append-only record of agent observations, read newest-first for the feed.

Deliberately not a delivery ledger: DEC-026 keeps the Telegram notifier's queue and rate
state in memory, and nothing here changes that — a row says "this was observed", never
"this was delivered". The reader is bounded because a feed is a glance, not an archive.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime

from remote_agents.ports.agent_activity import (
    FEED_ONLY,
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    BackgroundWork,
    LimitHit,
    background_work,
)

_LOG = logging.getLogger(__name__)


#: How many extra rows a page asks for beyond what it still needs, so the common case — a
#: handful of unreadable rows among readable ones — is answered in one query rather than two.
_OVERFETCH = 8

#: The ceiling on one `recent` call's sweep. A database whose recent history is *entirely*
#: unreadable must cost a bounded read per repaint, not a full table scan: the feed repaints on
#: a timer, so an unbounded loop here would turn one bad upgrade into a permanent load problem.
#: Reaching it means returning fewer rows than asked for, which is the honest answer at that
#: point — there genuinely are not that many readable observations within reach.
_MAXIMUM_SCAN = 500

#: What a query passes over when it asks for a session's newest news.
FEED_ONLY_VALUES = tuple(sorted(kind.value for kind in FEED_ONLY))
FEED_ONLY_MARKS = ",".join("?" * len(FEED_ONLY_VALUES))

#: The kinds that end a turn of the agent's own accord.
_TURN_ENDS = (ActivityKind.COMPLETED.value, ActivityKind.PAUSED.value)


class SQLiteActivityStore:
    """Append observations and read the newest few; nothing here is ever updated."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    async def append(self, activity: AgentActivity) -> None:
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO agent_activity(
                    session_id, kind, detail, confidence, observed_at, ask,
                    limit_window, limit_resets_at, exact, background
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    activity.session_id,
                    activity.kind.value,
                    # The agent's own words, persisted deliberately (DEC-037, the owner's
                    # decision closing BL-005 — it supersedes exactly the storage clause of
                    # DEC-013). Bounded once at the drain (`bounded_detail_line`), rendered
                    # inert at the feed, never reaching the status flash; retention is
                    # indefinite by migration 9's own never-delete invariant, and that pair
                    # is DEC-037's stated, accepted cost.
                    activity.detail,
                    activity.confidence.value,
                    activity.observed_at.astimezone(UTC).isoformat(),
                    # The provider's ask token, not a class. Storing the classification would
                    # freeze today's vocabulary into every historical row, so a token later
                    # recognised would still read as unknown in the feed (DEC-074).
                    activity.ask,
                    # A provider's window label and instant, never its words (migration 15).
                    None if activity.limit is None else activity.limit.window,
                    _stored_instant(None if activity.limit is None else activity.limit.resets_at),
                    # NULL is "no claim": an agent not filed by thread, or a row from before
                    # migration 30. Only a boolean the hook wrote is stored (BL-169).
                    None if activity.exact is None else int(activity.exact),
                    # Three counts, and never what runs (migration 32).
                    None
                    if activity.background is None
                    else json.dumps(activity.background.counts()),
                ),
            )

    async def recent(self, *, limit: int) -> tuple[AgentActivity, ...]:
        """The newest `limit` observations, newest first, by insertion order.

        **Paged, because `LIMIT n` then filter is not "the newest n".** A row written under a
        vocabulary this build no longer speaks is skipped below, and a single query asking the
        database for exactly `limit` rows has already thrown away the older rows that should
        have taken their places. The glance then shows fewer than it asked for and says nothing
        about why -- which reads as "nothing else happened" rather than "something was hidden".

        Not hypothetical, and not a cost only a future retirement pays: retiring `quiet` on
        2026-08-30 left 123 unreadable rows in the owner's own database, two of them inside the
        newest fifty, against a feed that asks for twenty. The pattern predates that change --
        `ended` was retired the same way -- so this is the first read that actually notices.

        So it pages backwards by `activity_id` until it has `limit` readable rows or the table
        runs out, bounded by `_MAXIMUM_SCAN` so a table whose recent history is entirely
        unreadable costs one bounded sweep rather than a full scan on every repaint.
        """
        if limit < 1:
            raise ValueError("the feed reads at least one row")
        activities: list[AgentActivity] = []
        before: int | None = None
        scanned = 0
        while len(activities) < limit and scanned < _MAXIMUM_SCAN:
            batch = min(limit - len(activities) + _OVERFETCH, _MAXIMUM_SCAN - scanned)
            if before is None:
                rows = self._connection.execute(
                    """
                    SELECT activity_id, session_id, kind, detail, confidence, observed_at, ask,
                        limit_window, limit_resets_at, exact, background
                    FROM agent_activity ORDER BY activity_id DESC LIMIT ?
                    """,
                    (batch,),
                ).fetchall()
            else:
                rows = self._connection.execute(
                    """
                    SELECT activity_id, session_id, kind, detail, confidence, observed_at, ask,
                        limit_window, limit_resets_at, exact, background
                    FROM agent_activity WHERE activity_id < ?
                    ORDER BY activity_id DESC LIMIT ?
                    """,
                    (before, batch),
                ).fetchall()
            if not rows:
                break
            scanned += len(rows)
            before = rows[-1][0]
            for row in rows:
                if len(activities) == limit:
                    break
                try:
                    activities.append(
                        AgentActivity(
                            row[1],
                            ActivityKind(row[2]),
                            row[3],
                            _instant(row[5]),
                            ActivityConfidence(row[4]),
                            # NULL on every row written before migration 11, which is most of
                            # them and stays that way -- the column is additive and nothing
                            # backfills it, because nothing knows what those rows were asking
                            # about.
                            row[6],
                            limit=_limit(ActivityKind(row[2]), row[7], row[8]),
                            # NULL reads as not exact: an old row or an agent not filed by
                            # thread carries no claim about whose thread this turn was.
                            exact=_exact_flag(row[9]),
                            background=_background(row[10]),
                        )
                    )
                except ValueError:
                    # A row written under a vocabulary this build no longer speaks — the enum
                    # docstrings call retiring a kind an expected evolution. One poisoned row
                    # costs itself, never the whole glance.
                    _LOG.warning("skipping an activity row with an unknown kind or confidence")
        return tuple(activities)

    async def newest_kind(self, session_id: str) -> ActivityKind | None:
        """The kind of the session's newest observation by insertion, or `None` with none.

        A row in a vocabulary this build no longer speaks also answers `None`: it says nothing
        about what the session is doing now.
        """
        report = await self.newest(session_id)
        return None if report is None else report[0]

    async def newest(self, session_id: str) -> tuple[ActivityKind, int] | None:
        """`newest_kind` with the row's own id, which a later row's exceeds. A `FEED_ONLY` row
        is passed over: it is no word on what the session is doing."""
        row = self._connection.execute(
            "SELECT kind, activity_id FROM agent_activity WHERE session_id = ?"
            f" AND kind NOT IN ({FEED_ONLY_MARKS}) ORDER BY activity_id DESC LIMIT 1",
            (session_id, *FEED_ONLY_VALUES),
        ).fetchone()
        if row is None:
            return None
        try:
            return ActivityKind(row[0]), row[1]
        except ValueError:
            return None

    async def standing_pause(self, session_id: str) -> AgentActivity | None:
        """The session's pause, while no later row says that it did anything else, or None.

        A question does not end a pause: a helper can ask while the main turn is over. A turn
        started since writes no row, so the caller asks the session's turn marker for that."""
        passed = (*FEED_ONLY_VALUES, ActivityKind.NEEDS_ANSWER.value)
        row = self._connection.execute(
            "SELECT kind, detail, confidence, observed_at, background FROM agent_activity"
            f" WHERE session_id = ? AND kind NOT IN ({','.join('?' * len(passed))})"
            " ORDER BY activity_id DESC LIMIT 1",
            (session_id, *passed),
        ).fetchone()
        if row is None or row[0] != ActivityKind.PAUSED.value:
            return None
        return AgentActivity(
            session_id,
            ActivityKind.PAUSED,
            row[1],
            _instant(row[3]),
            ActivityConfidence(row[2]),
            background=_background(row[4]),
        )

    async def standing_pauses(self, session_ids: Sequence[str]) -> dict[str, AgentActivity]:
        """`standing_pause` of each session that has one."""
        found = {session: await self.standing_pause(session) for session in session_ids}
        return {session: pause for session, pause in found.items() if pause is not None}

    async def last_words(self, session_ids: Sequence[str]) -> dict[str, str]:
        """Each session's newest finished-turn words the agent itself reported, in one query.

        A finished turn is a `COMPLETED` row, or a `PAUSED` one, whose turn ended too. Only
        `REPORTED` ones count, because an inferred row is this service's guess and the line these
        feed is the agent's own claim (BL-122).
        A later question or limit stop does not hide the last finished turn's words. The newest
        finished turn is the one read even when it carried no words, so an older turn's words
        are never shown as the latest: such a session is absent from the answer. The detail
        was bounded to one line at the drain (DEC-037), so nothing here truncates it.
        """
        wanted = tuple(dict.fromkeys(session_ids))
        if not wanted:
            return {}
        marks = ",".join("?" * len(wanted))
        rows = self._connection.execute(
            f"""
            SELECT activity.session_id, activity.detail
            FROM agent_activity AS activity
            JOIN (
                SELECT session_id, MAX(activity_id) AS newest
                FROM agent_activity
                WHERE session_id IN ({marks})
                    AND kind IN (?, ?) AND confidence = ?
                GROUP BY session_id
            ) AS latest ON activity.activity_id = latest.newest
            """,  # noqa: S608 -- only `?` placeholders are interpolated, one per session id
            (*wanted, *_TURN_ENDS, ActivityConfidence.REPORTED.value),
        ).fetchall()
        return {row[0]: row[1] for row in rows if isinstance(row[1], str) and row[1].strip()}

    async def finished_turn_since(
        self, session_id: str, since: datetime, *, quiet_before: datetime | None = None
    ) -> bool:
        """Whether the agent itself reported a finished turn of `session_id` at or after `since`.

        A note rollover's adoption (BL-119): the successor finished the turn its first message
        began. Only `REPORTED` rows count -- the record's own meaning (DEC-143), never this
        service's guess. For an agent whose hooks are filed by thread, only an exact turn
        counts (BL-169): one the folder-and-time fallback placed here is not the session's own.
        A row with no claim (`exact` NULL: another agent, or a row from before migration 30)
        counts as before. Compared as instants, not as text: the stored form drops a zero
        microsecond part. The newest rows are the ones after a typing, so a bounded few are read.
        """
        ends = self._turn_ends(session_id, quiet_before, " AND (exact IS NULL OR exact = 1)")
        return any(ended >= since for ended in ends)

    async def newest_finished_turn(
        self, session_id: str, *, quiet_before: datetime | None = None
    ) -> datetime | None:
        """When the agent itself last reported a finished turn of `session_id`, or None.

        The rollover's idle look (R8): its predecessor's own Stop hook after `ready` decides
        over a screen that reads busy. Only `REPORTED` rows count, as in `finished_turn_since`;
        newest by insertion, since that is the order the hook wrote them.
        """
        return next(iter(self._turn_ends(session_id, quiet_before)), None)

    async def newest_turn_end(self, session_id: str) -> datetime | None:
        """When the session's last turn was over, however it ended, or None with none known.

        What a session was doing before that is not what it does now. A pause counts at once: its
        turn is over, whatever still runs."""
        over = (
            *_TURN_ENDS,
            ActivityKind.INTERRUPTED.value,
            ActivityKind.LIMIT_REACHED.value,
            ActivityKind.OUTPUT_LIMIT.value,
        )
        row = self._connection.execute(
            "SELECT observed_at FROM agent_activity WHERE session_id = ?"
            f" AND kind IN ({','.join('?' * len(over))}) ORDER BY activity_id DESC LIMIT 1",
            (session_id, *over),
        ).fetchone()
        try:
            return None if row is None else _instant(row[0])
        except (TypeError, ValueError):
            return None

    def _turn_ends(
        self, session_id: str, quiet_before: datetime | None, also: str = ""
    ) -> list[datetime]:
        """The session's last reported turn ends, newest first by insertion.

        A `COMPLETED` row is one. A `PAUSED` one is too, once it is the newest and older than
        `quiet_before`: a rollover does not wait for good on a server its agent left running."""
        rows = self._connection.execute(
            "SELECT kind, observed_at FROM agent_activity WHERE session_id = ?"
            f" AND kind IN (?, ?) AND confidence = ?{also}"  # noqa: S608 -- our own clause
            " ORDER BY activity_id DESC LIMIT 20",
            (session_id, *_TURN_ENDS, ActivityConfidence.REPORTED.value),
        ).fetchall()
        ends = []
        for index, (kind, observed_at) in enumerate(rows):
            try:
                ended = _instant(observed_at)
            except (TypeError, ValueError):
                continue
            if kind == ActivityKind.PAUSED.value and (
                index or quiet_before is None or ended > quiet_before
            ):
                continue
            ends.append(ended)
        return ends

    async def newest_stop_detail(self, session_id: str) -> str | None:
        """The words of the session's newest recorded limit stop, or `None` with none."""
        row = self._connection.execute(
            "SELECT detail FROM agent_activity WHERE session_id = ? AND kind = ?"
            " ORDER BY activity_id DESC LIMIT 1",
            (session_id, ActivityKind.LIMIT_REACHED.value),
        ).fetchone()
        return None if row is None else row[0]


def _instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _background(stored: str | None) -> BackgroundWork | None:
    """The counts a paused row holds; one that cannot be read is a pause with none known."""
    if stored is None:
        return None
    try:
        return background_work(json.loads(stored))
    except ValueError:
        return None


def _exact_flag(value: object) -> bool | None:
    """NULL is no claim: not exact, and a finished turn that counts as before (BL-169)."""
    return None if value is None else bool(value)


def _stored_instant(value: datetime | None) -> str | None:
    """UTC ISO text, reading a zone-less instant as UTC -- the same assumption `_instant` makes
    reading one back, so a value can never shift by the host's offset on the way through."""
    if value is None:
        return None
    return (
        (value if value.tzinfo is not None else value.replace(tzinfo=UTC))
        .astimezone(UTC)
        .isoformat()
    )


def _limit(kind: ActivityKind, window: str | None, resets_at: str | None) -> LimitHit | None:
    """The hit a row recorded, and a limit stop always has one.

    A `LIMIT_REACHED` written before migration 15 has no window anyone measured, and that is
    the same fact as a stop nothing could classify, so both read back as `LimitHit(None, None)`.
    Any other kind reads back what it recorded, which is nothing.
    """
    if window is not None or resets_at is not None:
        return LimitHit(window, None if resets_at is None else _instant(resets_at))
    return LimitHit(None, None) if kind is ActivityKind.LIMIT_REACHED else None
