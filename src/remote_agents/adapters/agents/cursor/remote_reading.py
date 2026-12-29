"""The last reading of Grok's Remote Control, kept where the service and the console both look.

One private file for this computer. It is written only under the lock that serialises changes,
beside its name and then moved onto it, so a reader never sees half of one and a link standing at
the name is replaced rather than followed. Times are the wall clock's, the one clock two processes
and a restart share.

A file that is there and cannot be trusted is `UNREADABLE`, never "nothing read yet" and never
whatever it says: the wrong answer here is an "off" over a computer a phone can control.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from remote_agents.domain.remote_control import HostConnection, HostRemoteControlStatus
from remote_agents.ports.private_directory import open_private_directory

_LOG = logging.getLogger(__name__)
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_WRITE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
_MAX_BYTES = 4096


@dataclass(frozen=True, slots=True)
class Reading:
    status: HostRemoteControlStatus
    at: float


class Unreadable:
    """What `RemoteReading.read` answers for a file that is there and cannot be trusted."""


UNREADABLE = Unreadable()


class RemoteReading:
    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> Reading | Unreadable | None:
        """The reading kept, None when there is none."""
        try:
            descriptor = os.open(self._path, _READ)
        except FileNotFoundError:
            return None
        except OSError:
            return UNREADABLE
        try:
            found = os.fstat(descriptor)
            if (
                not stat.S_ISREG(found.st_mode)
                or found.st_uid != os.getuid()
                or found.st_mode & 0o077
                or found.st_size > _MAX_BYTES
            ):
                return UNREADABLE
            return _decoded(json.loads(os.read(descriptor, _MAX_BYTES)))
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            return UNREADABLE
        finally:
            os.close(descriptor)

    def write(self, reading: Reading) -> bool:
        """Keep this reading. False when it could not be kept; the earlier one is dropped then,
        since it is no longer the last."""
        status = reading.status
        said = {
            "read_at": reading.at,
            "connection": status.connection.value,
            "reason": status.reason,
            "note": status.note,
        }
        beside = self._path.with_name(f".{self._path.name}")
        try:
            if open_private_directory(self._path.parent) is None:
                raise OSError("its folder is not this service's own")
            beside.unlink(missing_ok=True)
            descriptor = os.open(beside, _WRITE, 0o600)
            try:
                os.write(descriptor, json.dumps(said).encode("ascii"))
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            os.replace(beside, self._path)
        except OSError:
            _LOG.exception("the reading of Grok's Remote Control could not be kept")
            with contextlib.suppress(OSError):
                self._path.unlink(missing_ok=True)
            return False
        return True


def _decoded(said: dict[str, object]) -> Reading:
    at, reason, note = said["read_at"], said["reason"], said["note"]
    if not isinstance(at, int | float) or not math.isfinite(at):
        raise ValueError("a reading needs the time it was taken")
    if not all(text is None or isinstance(text, str) for text in (reason, note)):
        raise ValueError("a reading's words must be text")
    status = HostRemoteControlStatus.observed(
        HostConnection(said["connection"]), server_name=None, reason=reason, note=note
    )
    return Reading(status, float(at))
