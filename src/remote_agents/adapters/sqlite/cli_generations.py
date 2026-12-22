"""Each `cursor-agent` session's verified CLI generation, in the domain store (migration 29)."""

from __future__ import annotations

import logging
import sqlite3

from remote_agents.domain.cli_generation import CliGeneration, GenerationSource, declared_programs
from remote_agents.domain.models import SessionId

_LOG = logging.getLogger(__name__)

#: Programs a session was bound to by a release that still drove them. The row is immutable and
#: outlives its session, so it is read on every listing and says nothing worth a warning.
_NO_LONGER_DRIVEN = frozenset({"cursor"})


class SQLiteCliGenerations:
    """`CliGenerations` over the domain database the session store writes."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    async def bind(
        self, session_id: SessionId, generation: CliGeneration, source: GenerationSource
    ) -> CliGeneration | None:
        """Keep the first reading for a known session, and answer what is now stored.

        A second, different reading is not believed: a pane's program cannot change, so a
        disagreement means one of the readings was not of this pane. A session the store
        does not know is not bound.
        """
        with self._connection:
            self._connection.execute(
                "INSERT OR IGNORE INTO session_cli_generations(session_id, generation, source)"
                " SELECT ?, ?, ? WHERE EXISTS (SELECT 1 FROM sessions WHERE session_id = ?)",
                (
                    str(session_id),
                    str(generation),
                    GenerationSource(source).value,
                    str(session_id),
                ),
            )
        return await self.generation_of(session_id)

    async def generation_of(self, session_id: SessionId) -> CliGeneration | None:
        row = self._connection.execute(
            "SELECT g.generation, s.profile_id FROM session_cli_generations g"
            " JOIN sessions s ON s.session_id = g.session_id WHERE g.session_id = ?",
            (str(session_id),),
        ).fetchone()
        return None if row is None else generation_from_row(row[0], row[1])


def generation_from_row(value: str | None, profile_id: str) -> CliGeneration | None:
    """A stored value, or None for no row and for one the session's profile does not declare.

    Unknown is a program the profile no longer drives (`cursor`, stored before 0.89.0), a
    downgrade or a hand edit. It reads as unverified, the conservative branch, rather
    than raising and costing every other session on the page.
    """
    if value is None:
        return None
    if not declared_programs().knows(profile_id, value):
        if value in _NO_LONGER_DRIVEN:
            return None
        _LOG.warning("a session has a cli generation its profile does not declare")
        return None
    return CliGeneration(value)
