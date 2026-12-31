"""What a session is doing is shown and never kept: its words are in its own file, and only there.

The words of a step are a command or a path of the owner's. They sit in one private file until the
turn ends, and never in a record of the spool, a row of the feed, a line of the log or the store.
"""

from __future__ import annotations

import io
import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.agents.activity_spool import spool_agent_event
from remote_agents.adapters.agents.current_steps import FileCurrentSteps
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.application.activity import drain_activity
from remote_agents.ports.current_step import CurrentStep, StepKind
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

_MARKER = "zq-step-5e1c07-never-kept"
_SESSION = "f4020001-e712-4832-9fc8-dd28d38d5b8a"


def _files_with_the_marker(root: Path) -> list[str]:
    return sorted(
        str(path.relative_to(root))
        for path in root.rglob("*")
        if path.is_file() and _MARKER.encode() in path.read_bytes()
    )


def _hook(activity: Path, event: str) -> None:
    payload = {"hook_event_name": event, "session_id": "own", "last_assistant_message": "Done."}
    spool_agent_event(
        io.BytesIO(json.dumps(payload).encode()),
        activity_directory=activity,
        environment={SESSION_ID_VARIABLE: _SESSION},
        licence=lambda: hook_licence("claude"),
    )


async def test_a_turn_of_steps_leaves_no_word_of_them(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    activity = tmp_path / "activity"
    activity.mkdir(mode=0o700)
    connection = open_database(tmp_path / "state.sqlite3", migrations=MIGRATIONS)
    store = SQLiteActivityStore(connection)
    steps = FileCurrentSteps(activity)

    _hook(activity, "UserPromptSubmit")
    for number in range(3):
        call = f"call-{number}"
        said = f"echo {_MARKER} {number}"
        steps.put(_SESSION, CurrentStep(StepKind.COMMAND, said, datetime.now(UTC), call))
        assert _files_with_the_marker(tmp_path) == [f"activity/steps/{_SESSION}"]
        work = steps.read(_SESSION)
        assert work is not None and _MARKER not in f"{work!r}{work.step!r}"
        if number < 2:
            steps.clear(_SESSION, call=call)
    _hook(activity, "Stop")
    drained = drain_activity(activity)
    assert drained, "the turn's end was not recorded, so nothing was looked at"
    for row in drained:
        await store.append(row)

    assert _files_with_the_marker(tmp_path) == []
    assert _MARKER not in "\n".join(connection.iterdump())
    assert _MARKER not in caplog.text
    connection.close()


def test_a_step_that_cannot_be_written_is_not_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    (tmp_path / "steps").write_text("a file where the folder belongs", encoding="utf-8")
    step = CurrentStep(StepKind.COMMAND, _MARKER, datetime.now(UTC), "call")
    FileCurrentSteps(tmp_path).put(_SESSION, step)
    assert caplog.text == ""
    assert _files_with_the_marker(tmp_path) == []
