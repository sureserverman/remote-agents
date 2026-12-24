"""`AskNotes` as one 0600 file per session, under `<activity directory>/ask-notes/`.

Under the turn markers' rules, for their reasons: a name is accepted only as a session id, the
directory is opened through `open_private_directory`, a link is never followed, a FIFO never
waited on, and nothing here raises. The hook writes it inside the agent's process, so a note
appears whole or not at all.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
import time
from collections.abc import Collection
from datetime import datetime
from pathlib import Path

from remote_agents.ports.agent_activity import bounded_detail_line
from remote_agents.ports.ask_notes import AskNote
from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.session_identity import safe_session_id

NOTES_DIRECTORY = "ask-notes"
_PENDING = ".pending-"
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
#: More than any note this writes, whose detail is one bounded line.
_MAXIMUM_BYTES = 32_768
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
        pending: str | None = None
        try:
            if open_private_directory(self._directory) is None:
                return
            content = json.dumps(
                {
                    "at": note.at.isoformat(),
                    "detail": note.detail,
                    "ask": note.ask,
                    "aside": note.aside,
                }
            ).encode("ascii")
            descriptor, pending = tempfile.mkstemp(dir=self._directory, prefix=_PENDING)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content)
            # Over a link of that name, this replaces the link and not what it points at.
            os.replace(pending, self._directory / name)
        except (OSError, ValueError):
            if pending is not None:
                _unlink(Path(pending))

    def latest(self, session_id: str) -> AskNote | None:
        name = safe_session_id(session_id)
        if name is None or not self._is_real_directory():
            return None
        try:
            descriptor = os.open(self._directory / name, _READ)
        except OSError:
            return None
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return None
            with os.fdopen(os.dup(descriptor), "rb") as handle:
                return _note(handle.read(_MAXIMUM_BYTES + 1))
        except OSError:
            return None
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
    if len(content) > _MAXIMUM_BYTES:
        return None
    try:
        document = json.loads(content)
        at = datetime.fromisoformat(document["at"])
        detail, ask = document["detail"], document["ask"]
    except (ValueError, TypeError, KeyError, RecursionError):
        return None
    # Held to the bounds it was written under, since anything of this user can write here.
    if at.tzinfo is None or detail is None or bounded_detail_line(detail) != detail:
        return None
    if ask is not None and not (isinstance(ask, str) and _TOKEN.fullmatch(ask)):
        return None
    return AskNote(at, detail, ask, aside=document.get("aside") is not False)
