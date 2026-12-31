"""The file that holds what a session does now: one, private, replaced, and gone with the turn."""

from __future__ import annotations

import io
import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.agents.activity_spool import spool_agent_event
from remote_agents.adapters.agents.current_steps import FileCurrentSteps
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.composition.backend import _usage_record_sweep, current_work_reader
from remote_agents.domain.models import ProfileId, SessionId, SessionState
from remote_agents.ports.agent_activity import ActivityConfidence, ActivityKind, AgentActivity
from remote_agents.ports.current_step import CurrentStep, PlanProgress, StepKind
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

_SESSION = "f4020001-e712-4832-9fc8-dd28d38d5b8a"
_BEGAN = datetime(2026, 12, 31, 20, 15, 0, 250_000, tzinfo=UTC)


def _command(text: str = "make test", call: str = "call-1") -> CurrentStep:
    return CurrentStep(StepKind.COMMAND, text, _BEGAN, call)


def _file(activity: Path) -> Path:
    return activity / "steps" / _SESSION


def test_a_step_is_read_back_as_it_was_put(tmp_path: Path) -> None:
    steps = FileCurrentSteps(tmp_path)
    assert steps.read(_SESSION) is None

    steps.put(_SESSION, _command())

    work = steps.read(_SESSION)
    assert work is not None
    assert (work.step, work.plan) == (_command(), None)


def test_one_private_file_a_session_replaced_whole(tmp_path: Path) -> None:
    steps = FileCurrentSteps(tmp_path)
    steps.put(_SESSION, _command("x" * 150))
    first = _file(tmp_path).stat().st_ino
    steps.put(_SESSION, CurrentStep(StepKind.FILE, "a.py", _BEGAN, "call-2"))

    assert [path.name for path in (tmp_path / "steps").iterdir()] == [_SESSION]
    assert stat.S_IMODE(_file(tmp_path).stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "steps").stat().st_mode) == 0o700
    assert _file(tmp_path).stat().st_ino != first, "written in place, a reader can see half of it"
    assert b"xxx" not in _file(tmp_path).read_bytes()


@pytest.mark.parametrize(
    ("said", "read"),
    [
        ("\x1b[31mrm\x1b[0m -r build", "rm -r build"),
        ("\x1b]0;a title\x07ls", "ls"),
        ("cd /tmp &&\n\tmake   test\r\necho done", "cd /tmp && make test echo done"),
        ("a\rb", "a b"),
        ("ls \u202egnp.exe\u200b \x9b31m", "ls gnp.exe 31m"),
        ("y" * 161, "y" * 159 + "…"),
        ("y" * 160, "y" * 160),
        ("\ud800x", "�x"),
        ("\x1b[31m", ""),
    ],
)
@pytest.mark.parametrize("writer", ["ours", "another program"])
def test_the_text_is_one_clean_line(tmp_path: Path, said: str, read: str, writer: str) -> None:
    """Cleaned as it is read too: the plugin and the extension write the file themselves."""
    steps = FileCurrentSteps(tmp_path)
    steps.put(_SESSION, _command("a" if writer == "another program" else said))
    if writer == "another program":
        document = json.loads(_file(tmp_path).read_text(encoding="utf-8"))
        document["step"]["text"] = said
        _file(tmp_path).write_text(json.dumps(document), encoding="utf-8")

    work = steps.read(_SESSION)

    assert work is not None and work.step is not None
    assert work.step.text == read


def test_an_end_clears_its_own_step_and_no_newer_one(tmp_path: Path) -> None:
    steps = FileCurrentSteps(tmp_path)
    steps.put(_SESSION, _command(call="call-1"))
    steps.put(_SESSION, _command("sleep 5", call="call-2"))

    steps.clear(_SESSION, call="call-1")
    work = steps.read(_SESSION)
    assert work is not None and work.step == _command("sleep 5", call="call-2")

    steps.clear(_SESSION, call="call-2")
    assert not _file(tmp_path).exists()


def test_the_plan_stays_between_two_steps_and_goes_with_the_turn(tmp_path: Path) -> None:
    steps = FileCurrentSteps(tmp_path)
    steps.put(_SESSION, PlanProgress(3, 7))
    steps.put(_SESSION, _command())
    work = steps.read(_SESSION)
    assert work is not None and (work.step, work.plan) == (_command(), PlanProgress(3, 7))

    steps.clear(_SESSION, call="call-1")
    work = steps.read(_SESSION)
    assert work is not None and (work.step, work.plan) == (None, PlanProgress(3, 7))

    steps.clear(_SESSION)
    assert not _file(tmp_path).exists()


def test_a_late_end_makes_no_file(tmp_path: Path) -> None:
    FileCurrentSteps(tmp_path).clear(_SESSION, call="call-1")
    assert not (tmp_path / "steps").exists()


@pytest.mark.parametrize(
    "written",
    [
        b"",
        b"{",
        b"[]",
        b'{"step": 1}',
        b'{"step": {"kind": "thought", "text": "a", "began_ms": 1, "call": "c"}}',
        b'{"step": {"kind": "command", "text": 5, "began_ms": 1, "call": "c"}}',
        b'{"step": {"kind": "command", "text": "a", "began_ms": "now", "call": "c"}}',
        b'{"step": {"kind": "command", "text": "a", "began_ms": 1e300, "call": "c"}}',
        b'{"step": {"kind": "command", "text": "a", "began_ms": true, "call": "c"}}',
        b'{"plan": {"done": 8, "total": 7}}',
        b'{"plan": {"done": 0, "total": 0}}',
        b'{"plan": {"done": "3", "total": 7}}',
        b'{"step": {"kind": "command", "text": "' + b"a" * 20_000 + b'"}}',
    ],
)
def test_a_file_that_makes_no_sense_is_no_step(tmp_path: Path, written: bytes) -> None:
    steps = FileCurrentSteps(tmp_path)
    steps.put(_SESSION, _command())
    _file(tmp_path).write_bytes(written)
    assert steps.read(_SESSION) is None


def test_nothing_planted_is_followed_or_read(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    steps = FileCurrentSteps(tmp_path / "activity")
    steps.put(_SESSION, _command())
    file = _file(tmp_path / "activity")
    outside.write_bytes(file.read_bytes())
    file.unlink()

    file.symlink_to(outside)
    assert steps.read(_SESSION) is None
    steps.put(_SESSION, _command("ls"))
    assert not file.is_symlink() and b"make test" in outside.read_bytes()

    file.unlink()
    os.mkfifo(file)
    assert steps.read(_SESSION) is None

    file.unlink()
    file.write_bytes(outside.read_bytes())
    file.chmod(0o644)
    assert steps.read(_SESSION) is None


def test_a_linked_folder_takes_no_step_and_loses_no_file(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    (elsewhere / _SESSION).write_text("keep", encoding="utf-8")
    activity = tmp_path / "activity"
    activity.mkdir(mode=0o700)
    (activity / "steps").symlink_to(elsewhere)

    steps = FileCurrentSteps(activity)
    steps.put(_SESSION, _command())
    steps.clear(_SESSION)
    steps.forget_except(frozenset())
    FileTurnMarkers(activity).end(_SESSION)

    assert steps.read(_SESSION) is None
    assert (elsewhere / _SESSION).read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("name", ["../escape", "", "a/b", "x" * 200])
def test_a_malformed_session_writes_nothing(tmp_path: Path, name: str) -> None:
    steps = FileCurrentSteps(tmp_path / "activity")
    steps.put(name, _command())
    steps.clear(name)
    assert steps.read(name) is None
    assert list(tmp_path.rglob("*")) == []


def _hook(activity: Path, event: str, conversation: str = "own") -> None:
    payload = {"hook_event_name": event, "session_id": conversation, "prompt": "go"}
    spool_agent_event(
        io.BytesIO(json.dumps(payload).encode()),
        activity_directory=activity,
        environment={SESSION_ID_VARIABLE: _SESSION},
        licence=lambda: hook_licence("claude"),
    )


def test_the_turns_end_removes_the_file(tmp_path: Path) -> None:
    steps = FileCurrentSteps(tmp_path)
    _hook(tmp_path, "UserPromptSubmit")
    steps.put(_SESSION, _command())

    _hook(tmp_path, "Stop", conversation="nested")
    assert steps.read(_SESSION) is not None, "an agent inside the turn ended its parent's step"

    _hook(tmp_path, "Stop")
    assert not _file(tmp_path).exists()


def _age(activity: Path, seconds: float) -> None:
    written = datetime.now(UTC).timestamp() - seconds
    os.utime(_file(activity), (written, written))


def test_a_turn_cut_off_with_no_hook_leaves_nothing_to_the_next_one(tmp_path: Path) -> None:
    steps = FileCurrentSteps(tmp_path)
    _hook(tmp_path, "UserPromptSubmit")
    steps.put(_SESSION, PlanProgress(3, 7))
    steps.put(_SESSION, _command())
    _age(tmp_path, 60)

    _hook(tmp_path, "UserPromptSubmit", conversation="nested")
    assert steps.read(_SESSION) is not None, "an agent inside the turn ended its parent's step"

    _hook(tmp_path, "UserPromptSubmit")
    assert steps.read(_SESSION) is None
    steps.put(_SESSION, _command("ls"))
    work = steps.read(_SESSION)
    assert work is not None and work.plan is None, "the plan of the turn before came back"


def test_a_step_told_before_the_hook_of_its_own_turn_ran_stays(tmp_path: Path) -> None:
    """The plugin writes its step at once, and its hook command takes a moment to start."""
    steps = FileCurrentSteps(tmp_path)
    steps.put(_SESSION, _command())
    _hook(tmp_path, "UserPromptSubmit")
    assert steps.read(_SESSION) is not None


def test_the_screens_end_of_a_turn_removes_the_file_with_no_marker_there(tmp_path: Path) -> None:
    steps = FileCurrentSteps(tmp_path)
    steps.put(_SESSION, _command())
    FileTurnMarkers(tmp_path).end(_SESSION)
    assert not _file(tmp_path).exists()


class _Record:
    def __init__(self, session_id: str, state: SessionState, profile: str = "codex") -> None:
        self.session_id, self.state, self.profile_id = session_id, state, ProfileId(profile)


class _Sessions:
    def __init__(self, *records: _Record) -> None:
        self._records = {record.session_id: record for record in records}

    async def list(self) -> list[_Record]:
        return list(self._records.values())

    async def get(self, session_id: SessionId) -> _Record | None:
        return self._records.get(str(session_id))


async def test_the_sessions_end_removes_the_file(tmp_path: Path) -> None:
    class _Readers:
        def forget_except(self, kept: frozenset[str]) -> None: ...

    steps = FileCurrentSteps(tmp_path)
    running = "f4020001-e712-4832-9fc8-dd28d38d5b8b"
    for session in (_SESSION, running):
        steps.put(session, _command())
    sessions = _Sessions(
        _Record(_SESSION, SessionState.ENDED), _Record(running, SessionState.RUNNING)
    )

    await _usage_record_sweep(sessions, _Readers(), steps)()  # type: ignore[arg-type]

    assert [path.name for path in (tmp_path / "steps").iterdir()] == [running]


@pytest.fixture
def store(tmp_path: Path):
    connection = open_database(tmp_path / "state.sqlite3", migrations=MIGRATIONS)
    yield SQLiteActivityStore(connection)
    connection.close()


def _row(kind: ActivityKind, at: datetime) -> AgentActivity:
    return AgentActivity(_SESSION, kind, None, at, ActivityConfidence.REPORTED)


@pytest.mark.parametrize(
    ("kind", "after", "shown"),
    [
        (ActivityKind.COMPLETED, 1, False),
        (ActivityKind.PAUSED, 1, False),
        (ActivityKind.INTERRUPTED, 1, False),
        (ActivityKind.COMPLETED, -1, True),
        (ActivityKind.NEEDS_ANSWER, 1, True),
        (ActivityKind.MODEL_CHANGED, 1, True),
    ],
)
async def test_a_file_older_than_the_last_turn_end_is_not_read(
    tmp_path: Path, store: SQLiteActivityStore, kind: ActivityKind, after: int, shown: bool
) -> None:
    steps = FileCurrentSteps(tmp_path)
    steps.put(_SESSION, _command())
    await store.append(_row(kind, datetime.now(UTC) + timedelta(minutes=after)))
    read = current_work_reader(
        _Sessions(_Record(_SESSION, SessionState.RUNNING)),  # type: ignore[arg-type]
        steps,
        store.newest_turn_end,
        frozenset({"codex"}),
    )
    assert (await read(SessionId.parse(_SESSION)) is not None) is shown


@pytest.mark.parametrize(
    ("record", "sources"),
    [
        (None, {"codex"}),
        (_Record(_SESSION, SessionState.ENDED), {"codex"}),
        (_Record(_SESSION, SessionState.RUNNING), {"claude"}),
    ],
)
async def test_no_step_of_a_session_that_ended_or_whose_agent_declares_none(
    tmp_path: Path, store: SQLiteActivityStore, record: _Record | None, sources: set[str]
) -> None:
    steps = FileCurrentSteps(tmp_path)
    steps.put(_SESSION, _command())
    sessions = _Sessions(*([] if record is None else [record]))
    read = current_work_reader(
        sessions,  # type: ignore[arg-type]
        steps,
        store.newest_turn_end,
        frozenset(sources),
    )
    assert await read(SessionId.parse(_SESSION)) is None
