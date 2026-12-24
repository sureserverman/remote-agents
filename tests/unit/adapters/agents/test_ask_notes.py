"""The notes of an agent's last tool calls: private, and nothing planted is trusted or followed."""

from __future__ import annotations

import fcntl
import os
import stat
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.agents.ask_notes import FileAskNotes
from remote_agents.ports.ask_notes import MAXIMUM_COMMAND_CHARACTERS, AskNote

_SESSION = "f4020001-e712-4832-9fc8-dd28d38d5b8a"
_NOTE = AskNote(datetime(2026, 12, 24, 1, 2, 3, 456, tzinfo=UTC), "$ echo “ü”", "shell")


def _place(root: Path) -> Path:
    directory = root / "ask-notes"
    directory.mkdir(mode=0o700)
    return directory


def test_the_last_notes_are_kept_in_order_and_can_be_forgotten(tmp_path: Path) -> None:
    notes = FileAskNotes(tmp_path)
    assert notes.latest(_SESSION) == ()
    later = AskNote(datetime(2026, 12, 25, tzinfo=UTC), None, None, aside=True)

    notes.keep(_SESSION, _NOTE)
    assert notes.latest(_SESSION) == (_NOTE,)
    notes.keep(_SESSION, later)

    assert notes.latest(_SESSION) == (_NOTE, later)
    (file,) = (tmp_path / "ask-notes").iterdir()
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert stat.S_IMODE(file.parent.stat().st_mode) == 0o700
    notes.forget(_SESSION)
    notes.forget(_SESSION)
    assert notes.latest(_SESSION) == ()


@pytest.mark.parametrize("name", ["", "../x", "a/b", ".", None])
def test_a_name_that_is_no_session_is_never_written(tmp_path: Path, name) -> None:
    notes = FileAskNotes(tmp_path)

    notes.keep(name, _NOTE)

    assert notes.latest(name) == ()
    assert not list(tmp_path.rglob("*x*"))


def test_a_link_is_replaced_and_never_followed(tmp_path: Path) -> None:
    theirs = tmp_path / "theirs"
    theirs.write_text("mine")
    link = _place(tmp_path) / _SESSION
    link.symlink_to(theirs)
    notes = FileAskNotes(tmp_path)
    assert notes.latest(_SESSION) == ()

    notes.keep(_SESSION, _NOTE)

    assert theirs.read_text() == "mine"
    assert notes.latest(_SESSION) == (_NOTE,)


def test_a_linked_directory_is_never_written_through(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "ask-notes").symlink_to(elsewhere)
    notes = FileAskNotes(tmp_path)

    notes.keep(_SESSION, _NOTE)

    assert list(elsewhere.iterdir()) == []
    assert notes.latest(_SESSION) == ()


def test_a_fifo_never_hangs(tmp_path: Path) -> None:
    os.mkfifo(_place(tmp_path) / _SESSION)
    notes = FileAskNotes(tmp_path)
    read: list[object] = []

    reader = threading.Thread(target=lambda: read.append(notes.latest(_SESSION)), daemon=True)
    reader.start()
    reader.join(5.0)

    assert read == [()]


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"[]",
        b"\xff",
        b'{"at": "2026-12-24T00:00:00", "detail": "x", "ask": null}',
        b'{"at": 7, "detail": "x", "ask": null}',
        b'{"at": "2026-12-24T00:00:00+00:00", "detail": "", "ask": null}',
        b'{"at": "2026-12-24T00:00:00+00:00", "detail": 7, "ask": null}',
        b'{"at": "2026-12-24T00:00:00+00:00", "detail": "x", "ask": 7}',
        b'{"at": "2026-12-24T00:00:00+00:00", "detail": "x", "ask": "a b"}',
        # Not as this module writes it: two lines, and one past the bound.
        b'{"at": "2026-12-24T00:00:00+00:00", "detail": "x\\ny", "ask": null}',
        b'{"at": "2026-12-24T00:00:00+00:00", "ask": null, "detail": "' + b"x" * 241 + b'"}',
        b"[" * 60_000,
        b'{"at": "2026-12-24T00:00:00+00:00", "ask": null, "detail": "' + b"x" * 90_000 + b'"}',
    ],
)
def test_what_is_not_a_note_reads_as_none(tmp_path: Path, content: bytes) -> None:
    file = _place(tmp_path) / _SESSION
    file.write_bytes(content)
    file.chmod(0o600)

    assert FileAskNotes(tmp_path).latest(_SESSION) == ()


def test_a_sweep_keeps_the_running_sessions_and_a_note_being_written(tmp_path: Path) -> None:
    notes = FileAskNotes(tmp_path)
    notes.sweep({_SESSION})
    assert not (tmp_path / "ask-notes").exists()
    notes.keep(_SESSION, _NOTE)
    notes.keep("ended", _NOTE)
    folder = tmp_path / "ask-notes"
    for name, age in ((".pending-new", 0), (".pending-old", 7200)):
        (folder / name).write_text("$ a command")
        os.utime(folder / name, (time.time() - age,) * 2)

    notes.sweep({_SESSION})

    assert {path.name for path in folder.iterdir()} == {_SESSION, ".pending-new"}


def test_a_sweep_never_follows_a_linked_directory(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "theirs").write_text("mine")
    (tmp_path / "ask-notes").symlink_to(elsewhere)

    FileAskNotes(tmp_path).sweep(())

    assert (elsewhere / "theirs").exists()


def test_a_line_that_is_no_note_costs_only_itself(tmp_path: Path) -> None:
    notes = FileAskNotes(tmp_path)
    notes.keep(_SESSION, _NOTE)
    with (tmp_path / "ask-notes" / _SESSION).open("ab") as file:
        file.write(b"half a li\n")
    notes.keep(_SESSION, _NOTE)

    assert notes.latest(_SESSION) == (_NOTE, _NOTE)


def test_two_hooks_at_once_lose_nothing(tmp_path: Path) -> None:
    notes = [AskNote(_NOTE.at, f"$ {index}", None) for index in range(24)]
    hooks = [
        threading.Thread(target=FileAskNotes(tmp_path).keep, args=(_SESSION, note))
        for note in notes
    ]
    for hook in hooks:
        hook.start()
    for hook in hooks:
        hook.join()

    kept = FileAskNotes(tmp_path).latest(_SESSION)
    assert sorted(note.detail or "" for note in kept) == sorted(note.detail or "" for note in notes)


def test_a_long_session_keeps_its_last_calls_alone(tmp_path: Path) -> None:
    notes = FileAskNotes(tmp_path)
    for index in range(40):
        notes.keep(_SESSION, AskNote(_NOTE.at, f"$ {index}", None))

    (file,) = (tmp_path / "ask-notes").iterdir()
    assert len(file.read_bytes().splitlines()) == 32
    kept = [note.detail for note in notes.latest(_SESSION)]
    assert kept == [f"$ {index}" for index in range(8, 40)]


def test_the_longest_calls_are_all_read_back(tmp_path: Path) -> None:
    notes = FileAskNotes(tmp_path)
    widest = AskNote(
        _NOTE.at,
        "\U0001f600" * 240,
        "a" * 64,
        aside=True,
        command="\U0001f600" * MAXIMUM_COMMAND_CHARACTERS,
    )
    for _ in range(33):
        notes.keep(_SESSION, widest)

    assert notes.latest(_SESSION) == (widest,) * 32


@pytest.mark.parametrize("command", ["x" * (MAXIMUM_COMMAND_CHARACTERS + 1), " \n", 7, ["ls"]])
def test_a_command_is_read_back_whole_or_the_call_is_not(tmp_path: Path, command: object) -> None:
    notes = FileAskNotes(tmp_path)
    notes.keep(_SESSION, replace(_NOTE, command=command))
    assert notes.latest(_SESSION) == ()

    notes.keep(_SESSION, replace(_NOTE, command="a  b\n\tc \ud800"))
    assert [note.command for note in notes.latest(_SESSION)] == ["a  b\n\tc \ud800"]


def test_a_note_of_an_older_hook_has_no_command(tmp_path: Path) -> None:
    notes = FileAskNotes(tmp_path)
    notes.keep(_SESSION, _NOTE)
    file = tmp_path / "ask-notes" / _SESSION
    file.write_text(file.read_text().replace(', "command": null', ""))
    assert "command" not in file.read_text()
    assert notes.latest(_SESSION) == (_NOTE,)


def test_only_the_conversations_own_calls_are_forgotten(tmp_path: Path) -> None:
    notes = FileAskNotes(tmp_path)
    notes.forget_own(_SESSION)
    aside = replace(_NOTE, aside=True)
    for note in (_NOTE, aside, _NOTE):
        notes.keep(_SESSION, note)
    notes.forget_own(_SESSION)
    assert notes.latest(_SESSION) == (aside,)
    notes.keep(_SESSION, _NOTE)
    assert notes.latest(_SESSION) == (aside, _NOTE)

    notes.forget(_SESSION)
    notes.keep(_SESSION, _NOTE)
    notes.forget_own(_SESSION)
    assert list((tmp_path / "ask-notes").iterdir()) == []


def test_a_hook_that_cannot_have_the_lock_forgets_every_call(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("remote_agents.adapters.agents.ask_notes._LOCK_SECONDS", 0.02)
    notes = FileAskNotes(tmp_path)
    notes.keep(_SESSION, replace(_NOTE, aside=True))
    held = os.open(tmp_path / "ask-notes", os.O_RDONLY)
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        notes.forget_own(_SESSION)
    finally:
        os.close(held)
    assert notes.latest(_SESSION) == ()


def test_a_hook_that_cannot_have_the_lock_adds_adds_its_call(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("remote_agents.adapters.agents.ask_notes._LOCK_SECONDS", 0.02)
    notes = FileAskNotes(tmp_path)
    notes.keep(_SESSION, _NOTE)
    file = (tmp_path / "ask-notes" / _SESSION).stat().st_ino
    held = os.open(tmp_path / "ask-notes", os.O_RDONLY)
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        notes.keep(_SESSION, _NOTE)
        assert notes.latest(_SESSION) == (_NOTE, _NOTE)
        # A new file here would drop what the lock's holder is writing.
        assert (tmp_path / "ask-notes" / _SESSION).stat().st_ino == file
    finally:
        os.close(held)
