"""`AskNotes` as one 0600 file per session, under `<activity directory>/ask-notes/`.

Under the turn markers' rules, for their reasons: a name is accepted only as a session id, the
directory is opened through `open_private_directory`, a link is never followed, a FIFO never
waited on, and nothing here raises. The hook writes it inside the agent's process, so the file
appears whole or not at all. Two calls of one step are told at once by two hooks, so each takes the
folder's lock first; one that cannot have it in time adds its line to the file as it stands.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import tempfile
import time
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from remote_agents.ports.agent_activity import bounded_detail_line
from remote_agents.ports.ask_notes import AskNote
from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.session_identity import safe_session_id

NOTES_DIRECTORY = "ask-notes"
_PENDING = ".pending-"
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
_ADD = os.O_WRONLY | os.O_APPEND | os.O_CREAT | _READ
#: The calls kept of a session, one to a line. No line of ours is longer than `_LINE_BYTES`.
_KEPT_LINES = 32
_LINE_BYTES = 4096
_MAXIMUM_BYTES = 2 * _KEPT_LINES * _LINE_BYTES
_LOCK_SECONDS = 0.5
#: No hook is still writing a note this old.
_ABANDONED_SECONDS = 3600
_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,64}")


class FileAskNotes:
    def __init__(self, activity_directory: Path) -> None:
        self._directory = activity_directory / NOTES_DIRECTORY

    def keep(self, session_id: str, note: AskNote) -> None:
        name = safe_session_id(session_id)
        if name is None:
            return
        document = {
            "at": note.at.isoformat(),
            "detail": note.detail,
            "ask": note.ask,
            "aside": note.aside,
        }
        line = json.dumps(document).encode("ascii") + b"\n"
        try:
            if open_private_directory(self._directory) is None:
                return
            with self._alone() as alone:
                if alone:
                    self._replace(name, line)
                else:
                    self._append(name, line)
        except (OSError, ValueError):
            return

    @contextmanager
    def _alone(self) -> Iterator[bool]:
        """Whether this hook holds the folder's lock. It goes with its holder, however that ends."""
        folder = os.open(self._directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            deadline = time.monotonic() + _LOCK_SECONDS
            while True:
                try:
                    fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        yield False
                        return
                    time.sleep(0.005)
                else:
                    yield True
                    return
        finally:
            os.close(folder)

    def _replace(self, name: str, line: bytes) -> None:
        kept = self._content(name).splitlines()[1 - _KEPT_LINES :]
        descriptor, pending = tempfile.mkstemp(dir=self._directory, prefix=_PENDING)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(b"\n".join([*kept, line]))
            # Over a link of that name, this replaces the link and not what it points at.
            os.replace(pending, self._directory / name)
        except OSError:
            _unlink(Path(pending))

    def _append(self, name: str, line: bytes) -> None:
        descriptor = os.open(self._directory / name, _ADD, 0o600)
        try:
            if stat.S_ISREG(os.fstat(descriptor).st_mode):
                os.write(descriptor, line)
        finally:
            os.close(descriptor)

    def latest(self, session_id: str) -> tuple[AskNote, ...]:
        name = safe_session_id(session_id)
        if name is None or not self._is_real_directory():
            return ()
        lines = self._content(name).splitlines()[-_KEPT_LINES:]
        return tuple(note for note in map(_note, lines) if note is not None)

    def _content(self, name: str) -> bytes:
        try:
            descriptor = os.open(self._directory / name, _READ)
        except OSError:
            return b""
        try:
            status = os.fstat(descriptor)
            if not stat.S_ISREG(status.st_mode):
                return b""
            with os.fdopen(os.dup(descriptor), "rb") as handle:
                handle.seek(max(0, status.st_size - _MAXIMUM_BYTES))
                return handle.read(_MAXIMUM_BYTES)
        except OSError:
            return b""
        finally:
            os.close(descriptor)

    def forget(self, session_id: str) -> None:
        name = safe_session_id(session_id)
        if name is not None and self._is_real_directory():
            _unlink(self._directory / name)

    def sweep(self, kept: Collection[str]) -> None:
        if not self._is_real_directory():
            return
        horizon = time.time() - _ABANDONED_SECONDS
        try:
            for entry in list(os.scandir(self._directory)):
                if entry.name.startswith(_PENDING):
                    if entry.stat(follow_symlinks=False).st_mtime < horizon:
                        _unlink(Path(entry.path))
                elif safe_session_id(entry.name) is not None and entry.name not in kept:
                    _unlink(Path(entry.path))
        except OSError:
            return

    def _is_real_directory(self) -> bool:
        try:
            return stat.S_ISDIR(os.lstat(self._directory).st_mode)
        except OSError:
            return False


def _unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return


def _note(content: bytes) -> AskNote | None:
    try:
        document = json.loads(content)
        at = datetime.fromisoformat(document["at"])
        detail, ask = document["detail"], document["ask"]
    except (ValueError, TypeError, KeyError, RecursionError):
        return None
    # Held to the bounds it was written under, since anything of this user can write here.
    if at.tzinfo is None or (detail is not None and bounded_detail_line(detail) != detail):
        return None
    if ask is not None and not (isinstance(ask, str) and _TOKEN.fullmatch(ask)):
        return None
    return AskNote(at, detail, ask, aside=document.get("aside") is not False)
