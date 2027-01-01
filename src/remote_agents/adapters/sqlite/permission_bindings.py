"""Launch permission snapshots and their apply state, outside positional session projections."""

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime

from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.permission_bindings import PermissionState

#: One column holds both reasons, so no migration was needed to keep them apart: a refused
#: default model is its first line, under this prefix, and the permissions' own reason is the
#: rest. 0.103.0 to 0.105.0 wrote the same prefix, so a row of theirs reads the same.
_MODEL_PREFIX = "default model: "
_IS_MODEL = f"failure LIKE '{_MODEL_PREFIX}%'"
_LINE_END = "instr(failure || char(10), char(10))"
_MODEL_LINE = f"CASE WHEN {_IS_MODEL} THEN substr(failure, 1, {_LINE_END} - 1) END"
PERMISSION_REASON = (
    f"CASE WHEN {_IS_MODEL} THEN NULLIF(substr(failure, {_LINE_END} + 1), '') ELSE failure END"
)
"""SQL for why a session's permissions were not applied, or NULL; never a refused model."""
#: The `applied` column keeps the last confirmed preset through a failure and an undone change.
#: A NULL `daemon` says it must be applied again, and outlives the failure a new request clears;
#: a confirmation always writes one, if only an empty one.
_UNSETTLED_DAEMON = f"CASE WHEN {PERMISSION_REASON} IS NULL THEN daemon END"


def _reasons(stored: str | None) -> tuple[str | None, str | None]:
    """The permissions' reason and the default model's, off the one column."""
    if stored is None or not stored.startswith(_MODEL_PREFIX):
        return stored, None
    model, _, permission = stored.removeprefix(_MODEL_PREFIX).partition("\n")
    return permission or None, model


class SQLitePermissionBindings:
    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._connection = connection
        self._clock = clock

    async def for_session(self, session_id: SessionId) -> PermissionPreset | None:
        row = self._connection.execute(
            "SELECT preset FROM session_permissions WHERE session_id = ?",
            (str(session_id),),
        ).fetchone()
        return None if row is None else PermissionPreset(row[0])

    async def requested(self, session_id: SessionId) -> PermissionPreset | None:
        state = await self.state(session_id)
        return None if state is None else state.requested

    async def state(self, session_id: SessionId) -> PermissionState | None:
        row = self._connection.execute(
            """SELECT requested, applied, daemon, failure, model_decided
               FROM session_permission_state WHERE session_id = ?""",
            (str(session_id),),
        ).fetchone()
        if row is None:
            return None
        failure, model_failure = _reasons(row[3])
        confirmed = None if row[1] is None else PermissionPreset(row[1])
        return PermissionState(
            requested=PermissionPreset(row[0]),
            applied=confirmed if failure is None and row[2] is not None else None,
            daemon=row[2],
            failure=failure,
            model_decided=bool(row[4]),
            model_failure=model_failure,
            confirmed=confirmed,
        )

    async def applied_at(self, session_id: SessionId) -> datetime | None:
        row = self._connection.execute(
            f"""SELECT updated_at FROM session_permission_state
               WHERE session_id = ? AND applied IS NOT NULL AND daemon IS NOT NULL
                   AND {PERMISSION_REASON} IS NULL""",
            (str(session_id),),
        ).fetchone()
        if row is None or not isinstance(row[0], str):
            return None
        try:
            return datetime.fromisoformat(row[0]).astimezone(UTC)
        except ValueError:
            return None

    async def mark_applied(
        self, session_id: SessionId, preset: PermissionPreset, daemon: str
    ) -> bool:
        # An UPDATE, never an upsert: a session with no row was launched by an older build.
        # Checked and written in one statement, as `mark_failed` is.
        preset = PermissionPreset(preset)
        with self._connection:
            changed = self._connection.execute(
                f"""UPDATE session_permission_state
                   SET applied = ?, daemon = ?, failure = {_MODEL_LINE}, updated_at = ?
                   WHERE session_id = ? AND requested = ?""",
                (preset.value, daemon, self._stamp(), str(session_id), preset.value),
            ).rowcount
        return bool(changed)

    async def mark_failed(
        self,
        session_id: SessionId,
        reason: str,
        *,
        requested: PermissionPreset,
        daemon: str | None = None,
    ) -> bool:
        # One statement checks the request and writes the failure: an apply runs for seconds,
        # and a preset asked for meanwhile must not inherit the old one's failure. `daemon` is
        # the server the failure happened under, so a later run of the service can tell a new
        # one from it even when both restarted together.
        with self._connection:
            changed = self._connection.execute(
                f"""UPDATE session_permission_state
                   SET failure = COALESCE({_MODEL_LINE} || char(10), '') || ?,
                       daemon = ?, updated_at = ?
                   WHERE session_id = ? AND requested = ?""",
                (
                    reason,
                    daemon,
                    self._stamp(),
                    str(session_id),
                    PermissionPreset(requested).value,
                ),
            ).rowcount
        return bool(changed)

    async def mark_model_failed(
        self, session_id: SessionId, reason: str, *, requested: PermissionPreset
    ) -> bool:
        with self._connection:
            changed = self._connection.execute(
                f"""UPDATE session_permission_state
                   SET model_decided = 1, updated_at = ?,
                       failure = ? || COALESCE(char(10) || {PERMISSION_REASON}, '')
                   WHERE session_id = ? AND requested = ?""",
                (
                    self._stamp(),
                    _MODEL_PREFIX + " ".join(reason.split()),
                    str(session_id),
                    PermissionPreset(requested).value,
                ),
            ).rowcount
        return bool(changed)

    async def mark_model_applied(
        self, session_id: SessionId, *, requested: PermissionPreset
    ) -> bool:
        with self._connection:
            changed = self._connection.execute(
                f"""UPDATE session_permission_state
                   SET model_decided = 1, failure = {PERMISSION_REASON}, updated_at = ?
                   WHERE session_id = ? AND requested = ?""",
                (self._stamp(), str(session_id), PermissionPreset(requested).value),
            ).rowcount
        return bool(changed)

    async def mark_model_decided(
        self, session_id: SessionId, *, requested: PermissionPreset
    ) -> bool:
        with self._connection:
            changed = self._connection.execute(
                """UPDATE session_permission_state
                   SET model_decided = 1, updated_at = ?
                   WHERE session_id = ? AND requested = ?""",
                (self._stamp(), str(session_id), PermissionPreset(requested).value),
            ).rowcount
        return bool(changed)

    async def set_requested(self, session_id: SessionId, preset: PermissionPreset) -> None:
        with self._connection:
            changed = self._connection.execute(
                f"""UPDATE session_permission_state
                   SET requested = ?, daemon = {_UNSETTLED_DAEMON}, failure = {_MODEL_LINE},
                       updated_at = ?
                   WHERE session_id = ?""",
                (PermissionPreset(preset).value, self._stamp(), str(session_id)),
            ).rowcount
        if not changed:
            raise LookupError("session has no permission state")

    async def seed_requested(self, session_id: SessionId, preset: PermissionPreset) -> None:
        with self._connection:
            self._connection.execute(
                f"""INSERT INTO session_permission_state(
                       session_id, requested, updated_at, model_decided
                   )
                   VALUES (?, ?, ?, 1)
                   ON CONFLICT(session_id) DO UPDATE SET
                       requested = excluded.requested, daemon = {_UNSETTLED_DAEMON},
                       failure = {_MODEL_LINE},
                       updated_at = excluded.updated_at""",
                (str(session_id), PermissionPreset(preset).value, self._stamp()),
            )

    async def restore_requested(
        self, session_id: SessionId, preset: PermissionPreset, *, replacing: PermissionPreset
    ) -> bool:
        # One statement checks and writes, as `mark_failed` does: another surface's change made
        # meanwhile is never overwritten by this one's undo.
        with self._connection:
            changed = self._connection.execute(
                f"""UPDATE session_permission_state
                   SET requested = ?, applied = NULLIF(applied, ?), daemon = NULL,
                       failure = {_MODEL_LINE}, updated_at = ?
                   WHERE session_id = ? AND requested = ?""",
                (
                    PermissionPreset(preset).value,
                    # Confirmed too late: the owner is told it was not changed.
                    PermissionPreset(replacing).value,
                    self._stamp(),
                    str(session_id),
                    PermissionPreset(replacing).value,
                ),
            ).rowcount
        return bool(changed)

    async def ask_again(self, session_id: SessionId, preset: PermissionPreset) -> bool:
        # `updated_at` stays: it still says when the kept confirmation was made.
        value = PermissionPreset(preset).value
        with self._connection:
            changed = self._connection.execute(
                f"""UPDATE session_permission_state SET daemon = NULL
                   WHERE session_id = ? AND requested = ? AND applied = ?
                       AND {PERMISSION_REASON} IS NULL""",
                (str(session_id), value, value),
            ).rowcount
        return bool(changed)

    async def keep_confirmed(
        self,
        session_id: SessionId,
        preset: PermissionPreset,
        *,
        daemon: str,
        applied_at: datetime | None,
    ) -> bool:
        value = PermissionPreset(preset).value
        at = None if applied_at is None else applied_at.astimezone(UTC).isoformat()
        with self._connection:
            changed = self._connection.execute(
                f"""UPDATE session_permission_state
                   SET daemon = ?, failure = {_MODEL_LINE}, updated_at = COALESCE(?, updated_at)
                   WHERE session_id = ? AND requested = ? AND applied = ?
                       AND (daemon IS NULL OR {PERMISSION_REASON} IS NOT NULL)""",
                (daemon, at, str(session_id), value, value),
            ).rowcount
        return bool(changed)

    def _stamp(self) -> str:
        return self._clock().astimezone(UTC).isoformat()
