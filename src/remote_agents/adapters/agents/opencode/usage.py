"""OpenCode's usage read: the opencode.db message table's token accounting."""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC
from pathlib import Path

from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import opencode_session_id
from remote_agents.ports.agent_usage import (
    AgentLimits,
    AgentUsage,
    ContextWindow,
    LimitsAbsence,
    UsageQuery,
)
from remote_agents.ports.agent_usage_support import (
    _START_TOLERANCE,
    _loads,
    _moment,
    _positive_int,
    _resolved,
)


class OpenCodeUsageReader:
    """Read one OpenCode session's context out of the single SQLite database it keeps.

    OpenCode does not publish rate-limit information, so this answers a context window and an empty
    window tuple — which `AgentUsage` distinguishes from "no answer" precisely so a reader like
    this one does not have to pretend the two are the same.

    The database is opened read-only through a URI, and never with a fallback to read-write:
    this is another program's live database, with a WAL beside it, and the one guarantee worth
    making about touching it is that this cannot be the process that writes to it.
    """

    profiles = frozenset({ProfileId("opencode")})

    limits_profile = ProfileId("opencode")

    def limits(self) -> AgentLimits:
        """OpenCode does not publish rate limits, which is an answer and not a gap.

        Named `NOT_REPORTED` so the gap has a word: permanent, complete, and distinct from the
        silence of a provider that does publish limits and had none to give today (DEC-061).
        """
        return AgentLimits(self.limits_profile, absence=LimitsAbsence.NOT_REPORTED)

    def __init__(self, *, database: Path | None = None, now: object = None) -> None:
        data_home = Path(os.environ.get("XDG_DATA_HOME", ""))
        if not data_home.is_absolute():
            data_home = Path.home() / ".local" / "share"
        self._database = database or data_home / "opencode" / "opencode.db"
        self._now = now

    def read(self, query: UsageQuery) -> AgentUsage | None:
        """This session's context, from the newest assistant message that counted any.

        **The newest message that carries a count, rather than the newest message.** OpenCode
        writes an assistant row as a turn opens and fills its `tokens` in as the turn runs, so
        the newest row is routinely a placeholder — `{"input": 0, "output": 0, "reasoning": 0,
        "cache": {...}}`, with no `total` key at all. Reading only that row reported "not
        reported by this agent" for a session that had counted every turn it ever took, and it
        did so *while the agent was working*, which is exactly when the owner looks. Found on a
        live host whose newest row was that placeholder and whose next one held 10285.

        Skipping such a row is not the same as inventing a reading: a turn that has produced no
        count yet has not produced one, and the previous turn's total is the last thing this
        conversation actually measured. The three outcomes `AgentUsage` distinguishes are all
        still reachable and still mean what they meant — no assistant message at all is `None`
        (no conversation matched), assistant messages that have *never* carried a total is the
        empty reading (matched, publishes nothing), and anything else is the newest count.
        """
        counts = self._assistant_counts(query)
        if not counts:
            return None
        total = next((count for count in counts if count is not None), None)
        if total is None:
            return AgentUsage()
        return AgentUsage(context=ContextWindow(total), observed_at=_moment(self._now))

    def _assistant_counts(self, query: UsageQuery) -> list[int | None]:
        workspace = str(_resolved(query.workspace))
        floor = int((query.started_at.astimezone(UTC) - _START_TOLERANCE).timestamp() * 1000)
        try:
            connection = sqlite3.connect(self._database.absolute().as_uri() + "?mode=ro", uri=True)
        except sqlite3.Error:
            return []
        try:
            if connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='session_v2'"
            ).fetchone():
                source = query.resume_source_id
                if source is None and query.session_id:
                    source = opencode_session_id(query.session_id)
                if source is not None:
                    condition = "s.id = ?"
                    values = (source,)
                else:
                    condition = "s.directory = ? AND m.time_created >= ? AND s.parent_id IS NULL"
                    values = (workspace, floor)
                counts = connection.execute(
                    # `json_valid` per row: one malformed message among the forty used to lose
                    # the whole reading (BL-159). An unreadable row is not a count.
                    "SELECT CASE WHEN json_valid(m.data) "
                    "THEN json_extract(m.data, '$.tokens') END FROM session_message m "
                    "JOIN session_v2 s ON s.id = m.session_id WHERE m.type = 'assistant' AND "
                    + condition
                    + " ORDER BY m.time_created DESC, m.seq DESC LIMIT 40",
                    values,
                ).fetchall()
                if counts:
                    return [_v2_total(tokens) for (tokens,) in counts]
                if (
                    source
                    and connection.execute(
                        "SELECT 1 FROM session_v2 WHERE id=?", (source,)
                    ).fetchone()
                ):
                    return []
            # The same database can still hold v1 conversations.
            return _legacy_counts(connection, workspace, floor, query.resume_source_id)
        except sqlite3.Error:
            return []
        finally:
            connection.close()


def _legacy_counts(
    connection: sqlite3.Connection, workspace: str, floor: int, source: str | None
) -> list[int | None]:
    if source is not None:
        clause, parameters = "m.session_id = ?", (source,)
    else:
        clause, parameters = "s.directory = ? AND m.time_created >= ?", (workspace, floor)
    rows = connection.execute(
        "SELECT CASE WHEN json_type(m.data, '$.tokens.total') IN ('integer','real') "
        "THEN json_extract(m.data, '$.tokens.total') END FROM message m "
        "JOIN session s ON s.id=m.session_id WHERE "
        + clause
        + " AND CASE WHEN json_valid(m.data) THEN json_extract(m.data, '$.role') END='assistant' "
        "ORDER BY m.time_created DESC LIMIT 40",
        parameters,
    )
    return [_positive_int(value) for (value,) in rows]


def _v2_total(raw: object) -> int | None:
    """Mirror OpenCode's TokenUsage.total for one assistant step."""
    tokens = _loads(raw) if isinstance(raw, str) else None
    if not isinstance(tokens, dict) or not isinstance(cache := tokens.get("cache"), dict):
        return None
    counts = [tokens.get(key) for key in ("input", "output", "reasoning")]
    counts.extend(cache.get(key) for key in ("read", "write"))
    if any(type(value) is not int or value < 0 for value in counts):
        return None
    return sum(counts) or None
