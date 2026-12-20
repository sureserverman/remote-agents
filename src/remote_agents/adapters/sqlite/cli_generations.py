"""Each `cursor-agent` session's verified CLI generation, in the domain store (migration 29)."""

from __future__ import annotations

import logging
import sqlite3

from remote_agents.domain.cli_generation import CliGeneration, GenerationSource, declared_programs
from remote_agents.domain.models import SessionId

_LOG = logging.getLogger(__name__)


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
            "SELECT generation FROM session_cli_generations WHERE session_id = ?",
            (str(session_id),),
        ).fetchone()
        return None if row is None else generation_from_row(row[0])


def generation_from_row(value: str | None) -> CliGeneration | None:
    """A stored value, or None for no row and for one this build does not know.

    Unknown is a downgrade or a hand edit. It reads as unverified, the conservative branch,
    rather than raising and costing every other session on the page.
    """
    if value is None:
        return None
    if value not in declared_programs().names():
        _LOG.warning("a session has a cli generation this build does not know")
        return None
    return CliGeneration(value)
