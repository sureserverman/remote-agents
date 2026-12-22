"""Parameterized SQLite persistence for session projections and append-only events."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from pathlib import Path

from remote_agents.adapters.sqlite.cli_generations import generation_from_row
from remote_agents.domain.cli_generation import agent_token
from remote_agents.domain.models import (
    OrphanProvenance,
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import RemoteControlState
from remote_agents.domain.state_machine import TERMINAL_STATES, LifecycleEvent, transition
from remote_agents.ports.session_store import (
    FreshOrigin,
    LaunchClaimTaken,
    ProjectUsage,
    SessionEvent,
)

_LOG = logging.getLogger(__name__)


class SQLiteSessionStore:
    """Store durable metadata only; terminal pane content never enters this adapter."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    async def next_sequence(self, project_id: ProjectId, profile_id: ProfileId) -> int:
        """Allocate the next persisted display sequence for one project/profile pair."""
        result = self._connection.execute(
            "SELECT COUNT(*) FROM sessions WHERE project_id = ? AND profile_id = ?",
            (str(project_id), str(profile_id)),
        ).fetchone()
        return int(result[0]) + 1

    async def save(
        self,
        record: SessionRecord,
        *,
        permissions: PermissionPreset | None = None,
        permissions_owed: bool = True,
        project_root: Path | None = None,
        fresh_origin: FreshOrigin | None = None,
        launch_claim: str | None = None,
    ) -> None:
        """Insert a session projection using bound values rather than SQL interpolation."""
        with self._connection:
            if launch_claim is not None and not self._claim_key(launch_claim):
                raise LaunchClaimTaken("launch callback was already handled")
            self._connection.execute(
                """
                INSERT INTO sessions(
                    session_id, project_id, profile_id, display_identity, state, created_at,
                    resume_profile_id, resume_source_id, terminal_reason, orphan_provenance,
                    remote_control_state
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(record.session_id),
                    str(record.project_id),
                    str(record.profile_id),
                    record.display.rendered,
                    record.state.value,
                    record.created_at.astimezone(UTC).isoformat(),
                    str(record.resume_profile_id) if record.resume_profile_id else None,
                    record.resume_source_id,
                    record.terminal_reason,
                    record.orphan_provenance.value if record.orphan_provenance else None,
                    record.remote_control_state.value if record.remote_control_state else None,
                ),
            )

            self._connection.execute(
                "INSERT INTO session_handoff_capabilities(session_id, versions) VALUES (?, '1,2')",
                (str(record.session_id),),
            )
            if permissions is not None:
                preset = PermissionPreset(permissions).value
                self._connection.execute(
                    "INSERT INTO session_permissions(session_id, preset) VALUES (?, ?)",
                    (str(record.session_id), preset),
                )
            if permissions is not None and permissions_owed:
                # Pending until the daemon confirms it: `applied` stays NULL. Not written for an
                # agent told at launch: nothing would ever confirm it.
                self._connection.execute(
                    "INSERT INTO session_permission_state(session_id, requested, updated_at)"
                    " VALUES (?, ?, ?)",
                    (
                        str(record.session_id),
                        preset,
                        record.created_at.astimezone(UTC).isoformat(),
                    ),
                )

            if project_root is not None:
                self._connection.execute(
                    "INSERT INTO session_project_roots(session_id, project_root) VALUES (?, ?)",
                    (str(record.session_id), str(project_root)),
                )

            if fresh_origin is not None:
                self._insert_fresh_origin(record.session_id, fresh_origin)

    def _insert_fresh_origin(self, successor: SessionId, origin: FreshOrigin) -> None:
        self._connection.execute(
            "INSERT OR IGNORE INTO fresh_replacements(successor, source, folder, permissions)"
            " VALUES (?, ?, ?, ?)",
            (
                str(successor),
                str(origin.source),
                str(origin.folder),
                origin.permissions.value if origin.permissions else None,
            ),
        )

    async def bind_legacy_fresh(self, successor: SessionId, origin: FreshOrigin) -> None:
        with self._connection:
            self._insert_fresh_origin(successor, origin)
        if await self.fresh_origin(successor) != origin:
            raise ValueError("The replacement already has a different confirmed source.")

    async def latest_fresh_replacement(self, source: SessionId) -> SessionId | None:
        row = self._connection.execute(
            "SELECT successor FROM fresh_replacements WHERE source = ? ORDER BY rowid DESC LIMIT 1",
            (str(source),),
        ).fetchone()
        return SessionId.parse(row[0]) if row else None

    async def fresh_origin(self, successor: SessionId) -> FreshOrigin | None:
        row = self._connection.execute(
            "SELECT source, folder, permissions FROM fresh_replacements WHERE successor = ?",
            (str(successor),),
        ).fetchone()
        if row is None:
            return None
        try:
            permissions = PermissionPreset(row[2]) if row[2] else None
        except ValueError:
            # A preset this build does not know (a newer release's, or a damaged row). Every
            # session's detail asks for its origin, so a raise here broke them all; an unknown
            # origin instead makes Fresh refuse this one replacement, which fails closed.
            _LOG.warning("fresh replacement %s has an unknown permission preset", successor)
            return None
        return FreshOrigin(SessionId.parse(row[0]), Path(row[1]), permissions)

    async def project_root_for(self, session_id: SessionId) -> Path | None:
        row = self._connection.execute(
            "SELECT project_root FROM session_project_roots WHERE session_id = ?",
            (str(session_id),),
        ).fetchone()
        return None if row is None else Path(row[0])

    async def handoff_versions(self, session_id: SessionId) -> tuple[int, ...]:
        row = self._connection.execute(
            "SELECT versions FROM session_handoff_capabilities WHERE session_id = ?",
            (str(session_id),),
        ).fetchone()
        return (1, 2) if row is not None and row[0] == "1,2" else (1,)

    async def get(self, session_id: SessionId) -> SessionRecord | None:
        """Load one immutable projection by its opaque session identifier."""
        row = self._connection.execute(
            """
            SELECT session_id, project_id, profile_id, display_identity, state, created_at,
                   resume_profile_id, resume_source_id, terminal_reason, orphan_provenance,
                   remote_control_state, (
                       SELECT generation FROM session_cli_generations g
                       WHERE g.session_id = sessions.session_id
                   )
            FROM sessions WHERE session_id = ?
            """,
            (str(session_id),),
        ).fetchone()
        return _record_from_row(row) if row is not None else None

    async def get_by_resume_source(
        self, profile_id: ProfileId, source_id: str
    ) -> SessionRecord | None:
        row = self._connection.execute(
            """
            SELECT session_id, project_id, profile_id, display_identity, state, created_at,
                   resume_profile_id, resume_source_id, terminal_reason, orphan_provenance,
                   remote_control_state, (
                       SELECT generation FROM session_cli_generations g
                       WHERE g.session_id = sessions.session_id
                   )
            FROM sessions
            WHERE resume_profile_id = ? AND resume_source_id = ? AND state <> ?
            """,
            (str(profile_id), source_id, SessionState.ENDED.value),
        ).fetchone()
        return _record_from_row(row) if row is not None else None

    async def list(self, states: Collection[SessionState] | None = None) -> Sequence[SessionRecord]:
        """Return durable projections in insertion order, optionally filtered by state.

        **The order is a promise now, where it used to be a coincidence.** This was a bare
        `SELECT`, so the row order was whatever the query planner chose — and what it chose,
        on a rowid table with no index worth using, was a full scan, which emits rowid order.
        Every reader has therefore been seeing insertion order since the table existed, and
        none of them was ever told so. That agreement is a property of the plan rather than of
        the SQL, and it is not this adapter's to keep: an index added by a later migration, or
        a build of SQLite that costs the choice differently, reorders these rows without a line
        of this file changing.

        The cost of that landing wrong is specific, not hypothetical. The local surface
        restores its highlight by session id rather than by index (`tui/screens/base.py`), so a
        reorder does not move the *session* the cursor is on — it moves the *line* it sits on.
        DEC-052 named a cursor moving on its own as the central hazard of a timed reload and
        DEC-062 closed the index-based half of it; this closes the half underneath, where the
        ids are stable and the rows they name are not. On a ten-second refresh nobody pressed,
        with `s` and `c` bound under the cursor, the owner reads that as the wrong row lighting
        up.

        `rowid` and not `created_at`: the timestamps are ISO strings written per record and two
        sessions launched inside one second sort arbitrarily against each other, whereas the
        rowid *is* the insertion order — monotonic, assigned by the write, and never rewritten
        by an UPDATE. So the contract this states is the one every caller already relies on:
        insertion order, growing at the tail. Appended after the `WHERE` rather than baked into
        the base string, because the other way round is a syntax error on exactly the filtered
        branch the dashboard uses.
        """
        query = (
            "SELECT session_id, project_id, profile_id, display_identity, state, created_at, "
            "resume_profile_id, resume_source_id, terminal_reason, orphan_provenance, "
            "remote_control_state, (SELECT generation FROM session_cli_generations g "
            "WHERE g.session_id = sessions.session_id) "
            "FROM sessions"
        )
        values: tuple[str, ...] = ()
        if states:
            values = tuple(state.value for state in states)
            query += f" WHERE state IN ({', '.join('?' for _ in values)})"
        query += " ORDER BY rowid"
        rows = self._connection.execute(query, values).fetchall()
        return tuple(_record_from_row(row) for row in rows)

    async def record_event(
        self, session_id: SessionId, event: LifecycleEvent, *, error_code: str | None = None
    ) -> SessionRecord:
        """Append a lifecycle event and atomically refresh its session projection."""
        current = await self.get(session_id)
        if current is None:
            raise KeyError(f"unknown session: {session_id}")
        to_state = transition(current.state, event).to_state
        # Only a terminal state gets a reason: the matrix offers no way out of ENDED, so the
        # event that landed there is the whole answer to why the session stopped.
        #
        # ORPHANED used to qualify and no longer does, and nothing here was edited to change
        # that — `TERMINAL_STATES` is derived from the transition table, and DEC-020's one new
        # row made ORPHANED an origin. The result is right: a held-aside record has not
        # stopped, so claiming an ending for it would be false, and an adopted one that is
        # later force-stopped gets `verified_force_stop` as its reason at the moment it
        # actually ends. The `else current.terminal_reason` branch carries an existing reason
        # forward rather than clearing it — though no reachable transition lands there with a
        # non-None value today: ENDED is the only state that can hold one, and ENDED has no
        # way out, so `transition` raises before this line is reached. It is written as the
        # honest general form rather than as `None`, because the alternative encodes "no
        # non-terminal state ever follows a terminal one" as a silent assumption.
        terminal_reason = event.value if to_state in TERMINAL_STATES else current.terminal_reason
        # The second of ORPHANED's two producers. `reconcile._save_trusted_orphan` stamps
        # ADOPTED when it *creates* a record; the ambiguous producer never creates one, it
        # transitions an existing record, and this is the method that lands it. Stamping here
        # is what lets a NULL provenance mean one thing (a row older than migration 6) rather
        # than three. Existing provenance is never overwritten, because it is durable history:
        # a record moving to ENDED under DEC-020's force stop has to carry out of ORPHANED
        # which kind of ORPHANED it was, or the audit trail loses what was killed.
        orphan_provenance = current.orphan_provenance
        if to_state is SessionState.ORPHANED and orphan_provenance is None:
            orphan_provenance = OrphanProvenance.AMBIGUOUS
        updated = SessionRecord(
            current.session_id,
            current.project_id,
            current.profile_id,
            current.display,
            to_state,
            current.created_at,
            current.resume_profile_id,
            current.resume_source_id,
            terminal_reason,
            orphan_provenance,
            current.remote_control_state,
            cli_generation=current.cli_generation,
        )
        with self._connection:
            self._append_event(str(session_id), event, error_code=error_code)
            self._connection.execute(
                """
                UPDATE sessions SET state = ?, terminal_reason = ?, orphan_provenance = ?
                WHERE session_id = ?
                """,
                (
                    updated.state.value,
                    updated.terminal_reason,
                    updated.orphan_provenance.value if updated.orphan_provenance else None,
                    str(session_id),
                ),
            )
        return updated

    def append_event(
        self,
        session_id: str,
        event: LifecycleEvent,
        *,
        idempotency_key: str | None = None,
        error_code: str | None = None,
    ) -> None:
        """Append a sanitized lifecycle event without pane, prompt, token, or environment data."""
        with self._connection:
            self._append_event(
                session_id,
                event,
                idempotency_key=idempotency_key,
                error_code=error_code,
            )

    async def events(self, session_id: SessionId) -> tuple[SessionEvent, ...]:
        """Read back the append-only lifecycle history for one session (BL-030).

        The table has carried this since migration 1 with nothing able to read it, so the
        runbook described an audit trail retrievable only by opening sqlite by hand. Ordered
        by `event_id` rather than `created_at`: the timestamps are second-resolution strings
        and two events inside one operation routinely share one, while the primary key is the
        actual write order.

        `idempotency_key` is deliberately not returned. It is a callback token, which is
        exactly the class `check_surface.py` keeps off any reporting surface; `error_code` is
        returned because `_append_event` already refuses to store an unsanitized one.
        """
        rows = self._connection.execute(
            """
            SELECT event_type, created_at, error_code
            FROM session_events WHERE session_id = ? ORDER BY event_id
            """,
            (str(session_id),),
        ).fetchall()
        # Positional, like `_record_from_row` below: this connection has no `row_factory`,
        # so rows are plain tuples and name access raises.
        return tuple(SessionEvent(row[0], datetime.fromisoformat(row[1]), row[2]) for row in rows)

    def _append_event(
        self,
        session_id: str,
        event: LifecycleEvent,
        *,
        idempotency_key: str | None = None,
        error_code: str | None = None,
    ) -> None:
        """Write a validated event within the caller's transaction boundary."""
        if error_code and any(
            fragment in error_code.casefold() for fragment in ("token", "prompt", "pane", "env")
        ):
            raise ValueError("event error code must be sanitized")
        self._connection.execute(
            """
            INSERT INTO session_events(
                session_id, event_type, created_at, idempotency_key, error_code
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                session_id,
                event.value,
                datetime.now(UTC).isoformat(),
                idempotency_key,
                error_code,
            ),
        )

    async def release_resume_source(self, session_id: SessionId) -> SessionRecord:
        with self._connection:
            self._connection.execute(
                # Both, as a record carries a resume identity whole or not at all.
                "UPDATE sessions SET resume_profile_id = NULL, resume_source_id = NULL"
                " WHERE session_id = ?",
                (str(session_id),),
            )
        record = await self.get(session_id)
        if record is None:
            raise KeyError(f"unknown session: {session_id}")
        return record

    async def set_label(self, session_id: SessionId, label: str | None) -> SessionRecord:
        """Rename a session, or clear its name, by rewriting the identity it already stores.

        The label is the optional fifth part of `display_identity`, not a column of its own, so
        this is an UPDATE of an existing column rather than a migration. `SessionDisplayIdentity`
        re-validates on construction, which is what makes the write safe: an invalid label
        raises here, before the UPDATE, so a rejected rename leaves the row exactly as it was.

        Raises `KeyError` for a session that is not stored. Answering "renamed" for a session
        that does not exist would let a stale button report success against nothing — the same
        fail-dangerous default the stop path removed.
        """
        current = await self.get(session_id)
        if current is None:
            raise KeyError(f"unknown session: {session_id}")
        # The record shows a verified `cursor-agent` pane's program (`grok`); the row keeps the
        # profile id, so what is stored never depends on a reading (v0.81.1 release review).
        agent_label = current.display.agent_label
        if agent_label == agent_token(current.cli_generation):
            agent_label = str(current.profile_id)
        display = SessionDisplayIdentity(
            current.display.project_slug,
            agent_label,
            current.display.mode,
            current.display.sequence,
            label,
        )
        updated = SessionRecord(
            current.session_id,
            current.project_id,
            current.profile_id,
            display,
            current.state,
            current.created_at,
            current.resume_profile_id,
            current.resume_source_id,
            current.terminal_reason,
            current.orphan_provenance,
            current.remote_control_state,
            cli_generation=current.cli_generation,
        )
        with self._connection:
            self._connection.execute(
                "UPDATE sessions SET display_identity = ? WHERE session_id = ?",
                (display.rendered, str(session_id)),
            )
        return updated

    async def set_remote_control_state(
        self, session_id: SessionId, state: RemoteControlState
    ) -> SessionRecord:
        """Record what a Remote Control press read off the pane afterwards.

        `UNKNOWN` **clears** rather than stores. It is the runtime saying it could not read the
        pane, and writing it as a value would let a confirmation name a direction on the strength
        of something nobody observed — the same reasoning that keeps migration 7 unbackfilled.
        A *refused* press never reaches here: it raises `RemoteControlRefused` and the stored
        reading stays, because the pane was left as it was (BL-109).

        Raises `KeyError` for a session that is not stored, like `set_label`: answering
        "recorded" for a session that does not exist lets a stale button report success
        against nothing.
        """
        current = await self.get(session_id)
        if current is None:
            raise KeyError(f"unknown session: {session_id}")
        stored = None if state is RemoteControlState.UNKNOWN else state
        updated = SessionRecord(
            current.session_id,
            current.project_id,
            current.profile_id,
            current.display,
            current.state,
            current.created_at,
            current.resume_profile_id,
            current.resume_source_id,
            current.terminal_reason,
            current.orphan_provenance,
            stored,
            cli_generation=current.cli_generation,
        )
        with self._connection:
            self._connection.execute(
                "UPDATE sessions SET remote_control_state = ? WHERE session_id = ?",
                (stored.value if stored else None, str(session_id)),
            )
        return updated

    async def project_usage(self) -> tuple[ProjectUsage, ...]:
        """Summarize every project's whole launch history in one aggregate, not one per project.

        A ranking is drawn for a page of projects, so the naive shape — count the rows for the
        project you are about to render — is a query per rendered row, paid again on every
        refresh. This is one GROUP BY over the table instead: the statement count does not move
        when the catalogue grows.

        Projects with no sessions are simply absent. There is no row to group, and inventing a
        zero would be a claim this table cannot make — the sessions table knows nothing about
        which projects exist, so an absent project here means "never launched from here", not
        "not a project".

        `MAX(created_at)` is a lexicographic max over the ISO strings `save` writes. That is
        the chronological max because every one of them is normalized to UTC before it is
        stored, so they share an offset and a field order; it would not be, were a local offset
        ever written into this column.
        """
        rows = self._connection.execute(
            """
            SELECT project_id, COUNT(*), MAX(created_at)
            FROM sessions
            GROUP BY project_id
            ORDER BY project_id
            """
        ).fetchall()
        return tuple(
            ProjectUsage(ProjectId(row[0]), int(row[1]), _instant_from_row(row[2])) for row in rows
        )

    async def idempotency_key_claimed(self, key: str) -> bool:
        """Whether `key` was claimed, without claiming it: the restart resume pass asks after a
        failed resume, to tell an error before the claim from one after it."""
        row = self._connection.execute(
            "SELECT 1 FROM idempotency_claims WHERE key = ?", (key,)
        ).fetchone()
        return row is not None

    async def claim_idempotency_key(self, key: str) -> bool:
        """Atomically claim a callback key without creating a fake session event."""
        with self._connection:
            return self._claim_key(key)

    def _claim_key(self, key: str) -> bool:
        cursor = self._connection.execute(
            "INSERT INTO idempotency_claims(key, created_at) VALUES (?, ?) "
            "ON CONFLICT(key) DO NOTHING",
            (key, datetime.now(UTC).isoformat()),
        )
        return cursor.rowcount == 1


def _instant_from_row(value: str) -> datetime:
    """Read a stored timestamp back as an aware instant, even if the row predates the rule.

    Everything `save` writes is UTC, so a column value without an offset is an old or
    hand-edited row rather than a local time — reading it as UTC is the honest interpretation,
    and `astimezone` would instead silently reinterpret it in the machine's zone.
    """
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _record_from_row(
    row: tuple[
        str,
        str,
        str,
        str,
        str,
        str,
        str | None,
        str | None,
        str | None,
        str | None,
        str | None,
        str | None,
    ],
) -> SessionRecord:
    """Rebuild a validated domain record from one trusted SQLite projection row."""
    display_parts = row[3].split(" · ", 4)
    if len(display_parts) not in {4, 5} or not display_parts[3].startswith("#"):
        raise ValueError("stored display identity is invalid")
    display = SessionDisplayIdentity(
        display_parts[0],
        display_parts[1],
        display_parts[2],
        int(display_parts[3][1:]),
        display_parts[4] if len(display_parts) == 5 else None,
    )
    return SessionRecord(
        SessionId.parse(row[0]),
        ProjectId(row[1]),
        ProfileId(row[2]),
        display,
        SessionState(row[4]),
        datetime.fromisoformat(row[5]),
        ProfileId(row[6]) if row[6] is not None else None,
        row[7],
        row[8],
        _provenance_from_row(row[9]),
        _remote_control_from_row(row[10]),
        cli_generation=generation_from_row(row[11], row[2]),
    )


def _remote_control_from_row(value: str | None) -> RemoteControlState | None:
    """Read a stored Remote Control state, falling to unknown on anything unrecognized.

    Same shape as `_provenance_from_row` and for the same reason: a conservative reading
    exists. `None` makes a surface offer *both* actions, which is strictly less claim than
    either real value and is what every surface did before this column existed — so falling
    to it costs nothing and cannot hide an action the owner needs.

    `UNKNOWN` is treated as unrecognized on the way in as well as on the way out: nothing
    writes it (`set_remote_control_state` clears instead), so a row carrying it was
    hand-edited or written by a build that disagreed, and `None` is the same answer.
    """
    if value is None:
        return None
    try:
        state = RemoteControlState(value)
    except ValueError:
        _LOG.warning("unrecognized remote control state %r; treating it as unknown", value)
        return None
    return None if state is RemoteControlState.UNKNOWN else state


def _provenance_from_row(value: str | None) -> OrphanProvenance | None:
    """Read a stored provenance, falling to the conservative branch on anything unknown.

    An unrecognized value is a hand-edited row, a partial write, or — the realistic case — a
    member written by a newer build and read back after a downgrade.

    The blast radius is real but is **not** what distinguishes this column: `_record_from_row`
    already raises for a malformed display identity, a non-UUID id and an unknown state, so
    "one bad row costs the whole page" is this function's existing behaviour for four other
    columns, and claiming otherwise would describe a policy this file does not hold. What is
    different here is that a *conservative reading exists*. There is no safe substitute for an
    unparseable `state`, but there is one for provenance — `None` offers strictly less than
    either real value, so falling to it is exactly as safe as refusing and costs nothing.

    Refusing is not the only alternative to guessing permissively, which is how this was first
    written. This column decides whether a destructive action is offered, and `None` is the
    branch that offers *less*, so falling to it is exactly as safe as refusing and keeps the
    session visible and actionable in every other respect. The value is logged rather than
    swallowed, because a row nobody can explain is worth knowing about.
    """
    if value is None:
        return None
    try:
        return OrphanProvenance(value)
    except ValueError:
        _LOG.warning(
            "unrecognized orphan provenance %r; treating it as the conservative branch", value
        )
        return None
