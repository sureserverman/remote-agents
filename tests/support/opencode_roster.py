"""Put a drill's sessions on the roster the service would have written before their panes start.

OpenCode's plugin reports only conversations that roster names, so a drill that launches without
the composed runtime has to write it itself.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from remote_agents.adapters.agents.hook_identity import RosterEntry, roster_path, write_roster
from remote_agents.domain.models import SessionId


def put_on_roster(spool: Path, folder: Path, conversations: Mapping[SessionId, str]) -> None:
    """Replace the OpenCode roster with these sessions, each owning its conversation."""
    write_roster(
        roster_path(spool, "opencode"),
        [
            RosterEntry(
                str(session),
                os.path.realpath(folder),
                datetime.now(UTC),
                conversation_id=conversation,
            )
            for session, conversation in conversations.items()
        ],
    )
