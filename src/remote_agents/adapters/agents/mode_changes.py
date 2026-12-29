"""`ModeChanges` as one private file per session, seen by the service and the console alike.

A file under `<state directory>/mode-changes/`, named after the session, holding the two modes.
The directory is opened as every spool of this project is (`open_private_directory`), and a file
is written beside its name and moved onto it, so a reader never sees half of one. Whatever stands
at the name holds the session, a link or an unreadable file too: the wrong answer there costs a
message a wait, and the other one types it into a mode that asks nothing.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.mode_changes import ModeChange
from remote_agents.ports.private_directory import open_private_directory

MODE_CHANGES_DIRECTORY = "mode-changes"

_LOG = logging.getLogger(__name__)
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
_WRITE = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
_MAX_BYTES = 256


class FileModeChanges:
    def __init__(self, state_directory: Path) -> None:
        self._directory = state_directory / MODE_CHANGES_DIRECTORY

    def held(self, session_id: SessionId) -> bool:
        try:
            os.lstat(self._directory / str(session_id))
        except FileNotFoundError:
            return False
        except OSError:
            _LOG.warning("cannot tell whether the mode of %s is being changed", session_id)
        return True

    def read(self, session_id: SessionId) -> ModeChange | None:
        try:
            descriptor = os.open(self._directory / str(session_id), _READ)
        except FileNotFoundError:
            return None
        except OSError:
            return ModeChange(None, None)
        try:
            held = json.loads(os.read(descriptor, _MAX_BYTES))
            earlier, requested = held["earlier"], held["requested"]
            return ModeChange(
                None if earlier is None else PermissionPreset(earlier),
                None if requested is None else PermissionPreset(requested),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return ModeChange(None, None)
        finally:
            os.close(descriptor)

    def begin(self, session_id: SessionId, change: ModeChange) -> bool:
        return self.held(session_id) or self.replace(session_id, change)

    def replace(self, session_id: SessionId, change: ModeChange) -> bool:
        directory = open_private_directory(self._directory)
        if directory is None:
            return False
        said = json.dumps({"earlier": change.earlier, "requested": change.requested})
        beside = directory / f".{session_id}"
        try:
            descriptor = os.open(beside, _WRITE, 0o600)
            try:
                os.write(descriptor, said.encode("ascii"))
            finally:
                os.close(descriptor)
            os.replace(beside, directory / str(session_id))
        except OSError:
            _LOG.exception("the mode change of %s could not be recorded", session_id)
            return False
        return True

    def end(self, session_id: SessionId) -> bool:
        try:
            (self._directory / str(session_id)).unlink(missing_ok=True)
        except OSError:
            _LOG.exception("the mode change of %s could not be ended", session_id)
            return False
        return True

    def sessions(self) -> tuple[SessionId, ...]:
        try:
            names = sorted(os.listdir(self._directory))
        except OSError:
            return ()
        found = []
        for name in names:
            try:
                found.append(SessionId.parse(name))
            except ValueError:
                continue
        return tuple(found)
