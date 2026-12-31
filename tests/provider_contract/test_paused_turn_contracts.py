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
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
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
_SHELL = {"id": "b", "type": "shell", "status": "running", "description": "d", "command": "c"}


def _fixture(name: str) -> dict[str, object]:
    return json.loads((_FIXTURES / name).read_text(encoding="utf-8"))


#: The payload of a turn's end with work running, and of one with none, for each such licence.
_ENDS = {
    "claude": (
        lambda: {**_fixture("claude/stop.json"), "background_tasks": [_SHELL]},
        lambda: {**_fixture("claude/stop.json"), "background_tasks": []},
    ),
    "agy": (
        lambda: _fixture("agy/stop_background.json"),
        lambda: _fixture("agy/stop_after_background.json"),
    ),
}


def _declaring() -> dict[str, object]:
    return {
        str(descriptor.profile_id): descriptor.activity
        for descriptor in provider_descriptors()
        if descriptor.activity is not None and descriptor.activity.paused is not None
    }


def test_every_licence_that_declares_a_pause_has_its_payloads_here() -> None:
    assert set(_ENDS) == set(_declaring())


def test_a_licence_that_declares_a_pause_says_so_among_its_kinds() -> None:
    for profile, licence in _declaring().items():
        assert ActivityKind.PAUSED in licence.reports, profile


@pytest.mark.parametrize("profile", sorted(_ENDS))
async def test_a_paused_turn_is_a_paused_row_and_never_a_finish(
    profile: str, tmp_path: Path
) -> None:
    spool = tmp_path / "activity"
    spool.mkdir(mode=0o700)
    licence = _declaring()[profile]
    delivered: list[ActivityKind] = []

    class Notifier:
        async def deliver(self, activities) -> None:
            delivered.extend(activity.kind for activity in activities)

    def end(payload: dict[str, object]) -> None:
        spool_agent_event(
            io.BytesIO(json.dumps(payload).encode()),
            activity_directory=spool,
            licence=lambda: licence,
            environment={SESSION_ID_VARIABLE: _SESSION},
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
        paused, finished = _ENDS[profile]
        end(paused())
        await _watch_activity_once(composition)
        assert delivered == [ActivityKind.PAUSED]

        for held in composition.paused_turns.values():
            held.quiet_since -= _PAUSED_QUIET_SECONDS * 100
        await _watch_activity_once(composition)
        assert delivered == [ActivityKind.PAUSED]
        (row,) = await SQLiteActivityStore(connection).recent(limit=5)
        assert row.kind is ActivityKind.PAUSED
        assert row.background is not None and row.background.total > 0

        end(finished())
        await _watch_activity_once(composition)
        assert delivered == [ActivityKind.PAUSED, ActivityKind.COMPLETED]
    finally:
        connection.close()
