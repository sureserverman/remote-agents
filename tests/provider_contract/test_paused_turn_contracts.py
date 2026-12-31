"""Every licence that declares a pause: its paused turn is a pause, and never a finish.

What each agent says when a turn ends with its own work running was measured in
docs/acceptance-paused-turns-claude.md, docs/acceptance-paused-turns-opencode.md and
docs/acceptance-paused-turns-others.md.
"""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from owner_channels import channels_over

from remote_agents.adapters.agents.activity_spool import spool_agent_event
from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.composition.service import (
    _PAUSED_QUIET_SECONDS,
    ServiceComposition,
    _watch_activity_once,
)
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

_FIXTURES = Path(__file__).parent / "fixtures"
_SESSION = "0b6f2c1e-5d7a-4c3b-9e8f-1a2b3c4d5e6f"
_NOW = datetime(2026, 12, 31, 19, 11, tzinfo=UTC)
#: Where a profile's payloads are, when the folder is not named for it.
_FOLDERS = {"cursor-agent": "cursor"}


def _payload(profile: str, name: str) -> dict[str, object]:
    path = _FIXTURES / _FOLDERS.get(profile, profile) / name
    return json.loads(path.read_text(encoding="utf-8"))


def _declaring() -> dict[str, object]:
    return {
        str(descriptor.profile_id): descriptor.activity
        for descriptor in provider_descriptors()
        if descriptor.activity is not None and descriptor.activity.paused is not None
    }


def test_a_licence_that_declares_a_pause_says_so_among_its_kinds() -> None:
    for profile, licence in _declaring().items():
        assert ActivityKind.PAUSED in licence.reports, profile


@pytest.mark.parametrize("profile", sorted(_declaring()))
async def test_a_paused_turn_is_a_paused_row_and_never_a_finish(
    profile: str, tmp_path: Path
) -> None:
    """From the profile's own `stop_background.json`, a turn's end with work running, and
    `stop_after_background.json`, the later end with none."""
    spool = tmp_path / "activity"
    spool.mkdir(mode=0o700)
    licence = _declaring()[profile]
    delivered: list[ActivityKind] = []

    class Notifier:
        async def deliver(self, activities) -> None:
            delivered.extend(activity.kind for activity in activities)

    def end(payload: dict[str, object]) -> None:
        environment = {SESSION_ID_VARIABLE: _SESSION}
        if licence.conversation_variable is not None:
            environment[licence.conversation_variable] = str(payload["session_id"])
        if licence.once_per_turn_field is not None:
            # Its ends count only from the conversation its session start named.
            FileConversationMarks(spool).record(_SESSION, str(payload["session_id"]))
        spool_agent_event(
            io.BytesIO(json.dumps(payload).encode()),
            activity_directory=spool,
            licence=lambda: licence,
            environment=environment,
            now=lambda: _NOW,
            markers=FileTurnMarkers(spool),
        )

    connection = open_database(tmp_path / "state.sqlite3")
    try:
        composition = ServiceComposition(
            channels_over(SimpleNamespace(notifier=Notifier())),
            None,
            None,
            activity_directory=spool,
            activity_store=SQLiteActivityStore(connection),
        )
        end(_payload(profile, "stop_background.json"))
        await _watch_activity_once(composition)
        assert delivered == [ActivityKind.PAUSED]

        for held in composition.paused_turns.values():
            held.quiet_since -= _PAUSED_QUIET_SECONDS * 100
        await _watch_activity_once(composition)
        assert delivered == [ActivityKind.PAUSED]
        (row,) = await SQLiteActivityStore(connection).recent(limit=5)
        assert row.kind is ActivityKind.PAUSED
        assert row.background is not None and row.background.total > 0

        end(_payload(profile, "stop_after_background.json"))
        await _watch_activity_once(composition)
        assert delivered == [ActivityKind.PAUSED, ActivityKind.COMPLETED]
    finally:
        connection.close()
