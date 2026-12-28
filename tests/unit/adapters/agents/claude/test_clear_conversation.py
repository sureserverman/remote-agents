"""Claude's `/clear` SessionStart ends a stale marker and records the new conversation."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path

from remote_agents.adapters.agents.activity_spool import spool_agent_event
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers

_SESSION = "ra-claude_1"
_OLD = "f4020001-e712-4832-9fc8-dd28d38d5b8a"
_NEW = "5b1d2e7a-0c3f-4a9e-8d21-6f4b9c0e1a77"
_OTHER = "6c2e3f8b-1d40-4b0f-9e32-7a5c0d1f2b88"


def _spool(tmp_path: Path) -> Path:
    directory = tmp_path / "activity"
    directory.mkdir(mode=0o700)
    return directory


def _hook(directory: Path, event: str, conversation: str, **extra: object) -> None:
    payload = {
        "session_id": conversation,
        "cwd": "/tmp/scratch",
        "hook_event_name": event,
        **extra,
    }
    spool_agent_event(
        io.BytesIO(json.dumps(payload).encode("utf-8")),
        activity_directory=directory,
        environment={"REMOTE_AGENTS_SESSION_ID": _SESSION},
        licence=lambda: hook_licence("claude"),
        hook_name="claude",
        now=lambda: datetime(2026, 12, 26, 9, 0, tzinfo=UTC),
    )


def test_a_cleared_conversation_ends_the_stale_marker_and_records_the_new_one(
    tmp_path: Path,
) -> None:
    directory = _spool(tmp_path)
    _hook(directory, "UserPromptSubmit", _OLD)
    markers, marks = FileTurnMarkers(directory), FileConversationMarks(directory)
    assert markers.owner(_SESSION) == _OLD and marks.latest(_SESSION) == _OLD

    # Interrupted: no Stop came. Then /clear fires SessionStart with source clear.
    _hook(directory, "SessionStart", _NEW, source="clear")

    assert markers.owner(_SESSION) is None, "the stale marker was ended"
    assert marks.latest(_SESSION) == _NEW, "a restart right after /clear resumes the new one"
    assert (directory / "started" / _SESSION).is_file(), "the started mark is still written"

    _hook(directory, "UserPromptSubmit", _NEW)
    assert markers.owner(_SESSION) == _NEW
    assert marks.latest(_SESSION) == _NEW


def test_a_nested_claude_startup_does_not_replace_the_conversation(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    _hook(directory, "UserPromptSubmit", _OLD)

    _hook(directory, "SessionStart", _OTHER, source="startup")

    assert FileTurnMarkers(directory).owner(_SESSION) == _OLD
    assert FileConversationMarks(directory).latest(_SESSION) == _OLD
