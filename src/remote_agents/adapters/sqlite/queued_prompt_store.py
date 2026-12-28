"""The relay's queue: one waiting message per session, in the UI store (DEC-090, DEC-099).

In `ui.sqlite3` and not the watched domain store, because a row here is the bot's own
bookkeeping: written into the watched file, every queued message would wake the store watcher
and redraw the bot on its own write -- the loop DEC-090 exists to prevent.

**A delivery claims its row rather than deleting it.** The row stays, marked in flight
(`claimed_at`), until the delivery settles it. The owner's cancel removes it even then -- it
cannot stop keys already being typed, but a refused delivery's `restore` can only un-mark the very
claim it made, so a message cancelled or replaced meanwhile never comes back, and `settle` answers
whether the claim was still there, so the delivery can say it was overtaken.

A claim abandoned by a crash is claimable again once it is older than `CLAIM_ABANDONED_AFTER`.
That is the one path left that can type a message twice -- a process killed mid-paste -- because
a clean stop settles its claim on the way out (`PromptRelay.retry`).
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime

from remote_agents.ports.queued_prompts import CLAIM_ABANDONED_AFTER, QueuedPrompt


class SQLiteQueuedPromptStore:
    """At most one waiting message per session; the newest one is the one that waits."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def queue(self, session_id: str, text: str) -> bool:
        with self._immediate():
            replaced = self._pending_row(session_id) is not None
            # A newer message is not in flight, whatever the one it replaces was.
            self._connection.execute(
                """
                INSERT INTO queued_prompts(session_id, text, queued_at, claimed_at)
                VALUES (?, ?, ?, NULL)
                ON CONFLICT(session_id) DO UPDATE SET
                    text = excluded.text, queued_at = excluded.queued_at, claimed_at = NULL
                """,
                (session_id, text, _now().isoformat()),
            )
        return replaced

    def pending(self, session_id: str) -> QueuedPrompt | None:
        row = self._pending_row(session_id)
        return None if row is None else _prompt(row)

    def claim(self, session_id: str, *, now: datetime | None = None) -> QueuedPrompt | None:
        moment = (now or _now()).astimezone(UTC)
        # One statement: the row is marked and returned together, so two claimers cannot both
        # take it.
        with self._connection:
            row = self._connection.execute(
                """
                UPDATE queued_prompts SET claimed_at = ?
                WHERE session_id = ? AND (claimed_at IS NULL OR claimed_at < ?)
                RETURNING session_id, text, queued_at, claimed_at
                """,
                (moment.isoformat(), session_id, (moment - CLAIM_ABANDONED_AFTER).isoformat()),
            ).fetchone()
        return None if row is None else _prompt(row)

    def restore(self, prompt: QueuedPrompt) -> bool:
        with self._connection:
            cursor = self._connection.execute(
                """
                UPDATE queued_prompts SET claimed_at = NULL
                WHERE session_id = ? AND queued_at = ? AND claimed_at = ?
                """,
                (prompt.session_id, prompt.queued_at.isoformat(), _claim(prompt)),
            )
        return cursor.rowcount == 1

    def settle(self, prompt: QueuedPrompt) -> bool:
        """Remove a claimed message whose delivery is over -- sent, or never to be retried.

        False when this claim's row was already gone: cancelled or replaced during delivery.
        """
        with self._connection:
            cursor = self._connection.execute(
                """
                DELETE FROM queued_prompts
                WHERE session_id = ? AND queued_at = ? AND claimed_at = ?
                """,
                (prompt.session_id, prompt.queued_at.isoformat(), _claim(prompt)),
            )
        return cursor.rowcount == 1

    def cancel(self, session_id: str) -> bool:
        with self._connection:
            cursor = self._connection.execute(
                "DELETE FROM queued_prompts WHERE session_id = ?", (session_id,)
            )
        return cursor.rowcount == 1

    def clear(self, session_id: str) -> None:
        self.cancel(session_id)

    def waiting(self) -> tuple[QueuedPrompt, ...]:
        """Every waiting message, in flight or not -- for the sweep that clears ended sessions."""
        rows = self._connection.execute(
            "SELECT session_id, text, queued_at, claimed_at FROM queued_prompts ORDER BY queued_at"
        ).fetchall()
        prompts: list[QueuedPrompt] = []
        for row in rows:
            try:
                prompts.append(_prompt(row))
            except (TypeError, ValueError):
                continue
        return tuple(prompts)

    def _pending_row(self, session_id: str) -> tuple[str, str, str, str | None] | None:
        return self._connection.execute(
            """
            SELECT session_id, text, queued_at, claimed_at FROM queued_prompts
            WHERE session_id = ?
            """,
            (session_id,),
        ).fetchone()

    @contextmanager
    def _immediate(self):
        """A write transaction taken before the read, so the read and the write are one.

        Depends on no transaction being open on this shared connection when it starts, which
        every store on it keeps by writing only inside `with connection:` -- a raw write left
        uncommitted by another adapter would make this raise "cannot start a transaction within
        a transaction". Loud rather than silent, but a convention every future adapter on the UI
        connection must keep.
        """
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._connection.rollback()
            raise
        self._connection.commit()


def _now() -> datetime:
    return datetime.now(UTC)


def _prompt(row: tuple[str, str, str, str | None]) -> QueuedPrompt:
    session_id, text, queued_at, claimed_at = row
    return QueuedPrompt(
        session_id,
        text,
        datetime.fromisoformat(queued_at),
        None if claimed_at is None else datetime.fromisoformat(claimed_at),
    )


def _claim(prompt: QueuedPrompt) -> str:
    """The claim a restore or settle must match; a message never claimed matches nothing."""
    return "" if prompt.claimed_at is None else prompt.claimed_at.isoformat()
