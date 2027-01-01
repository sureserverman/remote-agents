"""The ask files a hook and the service share, by asker: names, locks and acknowledgement.

These are wire details between the two adapters that may not import each other: the hook
(`adapters.agents.claude.ask_hook`) and the service's Claude adapter (`ask_answer`), plus the
fast check in `composition.service`. The main conversation's files are `<session>.ask` and
`<session>.answer`. A helper agent's are `<session>.<asker>.ask`, `<session>.<asker>.answer`
and `<session>.<asker>.ack`, where the asker is a digest of its `agent_id`, never the id
itself. A helper's hook waits for the service's acknowledgement before it waits for an
answer.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
from collections.abc import Callable
from pathlib import Path

from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.session_identity import safe_session_id

ASKS_DIRECTORY = "asks"
#: How long a helper's hook waits for an answer once the service has acknowledged its question.
HELPER_WAIT_SECONDS = 30
#: How long a helper's hook waits for the service's acknowledgement before it leaves at once.
HELPER_ACK_SECONDS = 3.0
_ASKER_NAME = re.compile(r"[0-9a-f]{16}")
_MAXIMUM_BYTES = 64 * 1024


def asker_name(agent_id: str) -> str:
    """A helper's name in its file names: a digest of its `agent_id`, never the id itself."""
    return hashlib.sha256(agent_id.encode("utf-8")).hexdigest()[:16]


def is_asker_name(value: str) -> bool:
    """Whether `value` is the shape `asker_name` returns."""
    return bool(_ASKER_NAME.fullmatch(value))


class _Absent:
    pass


#: No file at all, which is not the same as one that says nothing usable.
ABSENT = _Absent()


def private_document(path: Path) -> object:
    """The JSON in one owner-only regular file, `ABSENT` with no file, None for anything else."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return ABSENT
    except OSError:
        return None
    try:
        return document_in(descriptor)
    finally:
        os.close(descriptor)


def document_in(descriptor: int) -> object:
    status = os.fstat(descriptor)
    if (
        not stat.S_ISREG(status.st_mode)
        or status.st_uid != os.getuid()
        or status.st_mode & 0o077
        or status.st_size > _MAXIMUM_BYTES
    ):
        return None
    try:
        return json.loads(os.read(descriptor, _MAXIMUM_BYTES))
    except (OSError, ValueError, RecursionError):
        return None


def waiting_ask(path: Path) -> tuple[str, str, tuple[str, ...]] | None:
    """The ask a live hook is waiting on. One whose hook has died is emptied: what it held is
    no longer needed, and through its own descriptor a newer ask is never touched."""
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            os.ftruncate(descriptor, 0)
            return None
        asked = document_in(descriptor)
    except OSError:
        return None
    finally:
        os.close(descriptor)
    if not isinstance(asked, dict) or set(asked) != {"ask", "tool", "text"}:
        return None
    token, tool, text = asked["ask"], asked["tool"], asked["text"]
    if (
        safe_session_id(token) is None
        or not isinstance(tool, str)
        or not isinstance(text, list)
        or not all(isinstance(line, str) for line in text)
    ):
        return None
    return token, tool, tuple(text)


def acknowledge_helper_asks(
    activity_directory: Path,
    answerable: Callable[[str, tuple[str, ...]], bool] = lambda _tool, _text: True,
) -> tuple[Path, ...]:
    """Acknowledge every live helper ask under its own name, and return the live ask files.

    A helper's hook waits for its `<session>.<asker>.ack` before it waits for an answer. One
    whose hook has died is emptied by `waiting_ask` and acknowledges nothing. An ask that is not
    `answerable`, by its tool and its text, is returned and not acknowledged: its hook leaves,
    and the pane asks."""
    directory = activity_directory / ASKS_DIRECTORY
    try:
        names = sorted(entry.name for entry in os.scandir(directory))
    except OSError:
        return ()
    acknowledged: list[Path] = []
    for name in names:
        if not name.endswith(".ask"):
            continue
        session, sep, asker = name[: -len(".ask")].partition(".")
        if not sep or safe_session_id(session) is None or not is_asker_name(asker):
            continue
        path = directory / name
        asked = waiting_ask(path)
        if asked is None:
            continue
        token, tool, text = asked
        if answerable(tool, text) and not _acknowledge(path.with_suffix(".ack"), token):
            continue
        acknowledged.append(path)
    return tuple(acknowledged)


def _acknowledge(place: Path, token: str) -> bool:
    """Write the service's acknowledgement for one ask, whole and owner-only."""
    said = private_document(place)
    if isinstance(said, dict) and said == {"ask": token}:
        return True
    directory = open_private_directory(place.parent)
    if directory is None:
        return False
    pending = directory / f".pending-{os.urandom(16).hex()}"
    descriptor = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        os.write(descriptor, json.dumps({"ask": token}).encode())
    finally:
        os.close(descriptor)
    try:
        os.replace(pending, place)
    except OSError:
        try:
            os.unlink(pending)
        except OSError:
            pass
        return False
    return True
