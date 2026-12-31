"""Every licence that declares a pause: its paused turn is a pause, and never a finish.

What each agent says when a turn ends with its own work running was measured in
docs/acceptance-paused-turns-claude.md, docs/acceptance-paused-turns-opencode.md and
docs/acceptance-paused-turns-others.md.
"""

from __future__ import annotations

import io
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from owner_channels import channels_over

from remote_agents.adapters.agents.activity_spool import _observed, spool_agent_event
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

_ROOT = Path(__file__).parents[2]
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


#: The agents whose verdict stands in the record of the others, by the name it has there.
_OTHERS = {"Codex": "codex", "Grok": "cursor-agent", "Pi": "pi", "Antigravity": "agy"}


def _measured() -> dict[str, bool]:
    """Whether each agent was measured to end a turn with its work running, as recorded."""
    said = re.findall(
        r"^Verdict \((\w+)[^)]*\): (yes|no), ",
        (_ROOT / "docs" / "acceptance-paused-turns-others.md").read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    return {
        _OTHERS[name]: all(verdict == "yes" for each, verdict in said if each == name)
        for name, _verdict in said
    }


def test_a_pause_is_declared_where_it_was_measured_and_nowhere_else() -> None:
    measured = _measured()
    assert set(measured) == set(_OTHERS.values()), "each verdict of the record is read"
    declared = {
        str(descriptor.profile_id): descriptor.activity for descriptor in provider_descriptors()
    }
    for profile, licence in declared.items():
        if licence is None:
            continue
        says = measured.get(profile, profile in ("claude", "opencode"))
        assert (ActivityKind.PAUSED in licence.reports) is says, profile
        assert says or licence.paused is None, f"{profile} has a predicate and no measurement"


def test_codex_says_a_pause_through_its_server_and_not_its_hook() -> None:
    (codex,) = [each for each in provider_descriptors() if str(each.profile_id) == "codex"]
    assert codex.activity is not None and codex.activity.paused is None
    assert codex.thread_watch is not None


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
        # Antigravity says that something runs, and neither what nor how much.
        assert row.background is not None
        assert (row.background.total > 0) is (profile != "agy")

        end(_payload(profile, "stop_after_background.json"))
        await _watch_activity_once(composition)
        assert delivered == [ActivityKind.PAUSED, ActivityKind.COMPLETED]
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("profile", "payload"),
    [
        ("claude", {"hook_event_name": "StopFailure", "error": "server_error"}),
        ("cursor-agent", {"hook_event_name": "StopFailure", "promptId": "another"}),
        ("opencode", {"hook_event_name": "session.execution.failed"}),
    ],
)
def test_a_turn_that_failed_ends_a_pause_and_is_no_finish(
    profile: str, payload: dict[str, object]
) -> None:
    """An event with no meaning of its own, but for a session that is paused: the woken turn is
    over, and nothing else would say so."""
    observed = _observed(payload, _SESSION, _NOW, _declaring()[profile])

    assert observed is not None
    assert (observed.kind, observed.ends_pause) == (ActivityKind.INTERRUPTED, True)


def test_a_failure_that_has_a_meaning_is_told_paused_or_not() -> None:
    payload = {"hook_event_name": "StopFailure", "error": "rate_limit"}
    observed = _observed(payload, _SESSION, _NOW, _declaring()["claude"])

    assert observed is not None
    assert (observed.kind, observed.ends_pause) == (ActivityKind.LIMIT_REACHED, False)
