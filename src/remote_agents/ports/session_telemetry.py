"""What an agent's own telemetry says of a session, and who may say it.

An agent that can export events as it works sends them to the service, on this computer only. The
launch gives the pane the address and a token, `<session id>.<HMAC of the id>`, made from one random
key. So the service needs no list of tokens, and a token is good for its own session alone. Any
program of the owner's can read a pane's environment, and with it that one session's token.

The console launches sessions too, from another process. So the service holds a lock on a file that
names its port for as long as it listens, and a launch asks the file: a port that another program
holds, or a service that is stopped, gives a pane no export.

Measured on Claude in docs/acceptance-claude-telemetry.md.
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import os
import stat
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

from remote_agents.domain.models import SessionId
from remote_agents.ports.session_identity import safe_session_id

TELEMETRY_HEADER = "x-remote-agents-session"
"""The request header that carries a session's token."""

LOWEST_PORT, HIGHEST_PORT = 1024, 65535

_KEY_BYTES = 32
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
_HOLD = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


@dataclass(frozen=True, slots=True)
class TelemetryLaunchContext:
    """What a vertical needs to say how its agent exports to this service."""

    port: int
    token: str = field(repr=False)
    home: Path
    folder: Path
    """Where the session's pane starts."""


@dataclass(frozen=True, slots=True)
class TelemetryLaunch:
    """What one launch gains."""

    environment: Mapping[str, str] = field(repr=False)
    arguments: tuple[str, ...] = ()
    """Added to the command line, which other users can read: never the token."""


TelemetryLaunchFactory = Callable[[TelemetryLaunchContext], TelemetryLaunch | None]
"""None where this session must not export here."""

SessionTelemetryLaunch = Callable[[SessionId, Path], TelemetryLaunch | None]
"""The same for one session in its folder, or None while the service does not listen."""


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """One thing an agent said it did. Nothing that was typed, run or answered is in it."""

    name: str
    at: datetime
    conversation: str = field(default="", repr=False)
    """The agent's own id of the conversation."""
    tool: str = ""
    begins: str = field(default="", repr=False)
    """The agent's id of the call that begins with this event, or empty."""
    ends: str = field(default="", repr=False)
    tokens_in: int = 0
    """Counted as `SessionSpend` counts them, for this event alone."""
    tokens_out: int = 0
    cost_usd: float = 0.0


ReadTelemetryEvent = Callable[[str, datetime, Mapping[str, object]], AgentEvent | None]
"""One exported event, by its name, its time and its attributes, or None where it is no work."""


@dataclass(frozen=True, slots=True)
class AgentTelemetry:
    """How one agent is told to export, and how what it sends is read."""

    launch: TelemetryLaunchFactory
    event: ReadTelemetryEvent


@dataclass(frozen=True, slots=True)
class SessionTelemetry:
    """What a session's export said last, and what it added up to in this conversation."""

    event: str
    at: datetime
    tool: str
    """The last tool it named, or empty."""
    tokens_in: int
    tokens_out: int
    cost_usd: float
    conversation: str = field(repr=False)
    """A digest: the id itself is not kept."""

    def is_of(self, conversation: str | None) -> bool:
        return conversation is not None and self.conversation == conversation_digest(conversation)


class TelemetryRecords(Protocol):
    """One private record for each session; never raises."""

    def add(self, session_id: str, events: Sequence[AgentEvent]) -> None: ...

    def read(self, session_id: str) -> SessionTelemetry | None: ...


def conversation_digest(conversation: str) -> str:
    return hashlib.sha256(conversation.encode("utf-8", "replace")).hexdigest()[:32]


class TelemetryPaths(Protocol):
    """Where the service keeps its key and says its port, and the home its agents read."""

    @property
    def home(self) -> Path: ...

    @property
    def telemetry_key_path(self) -> Path: ...

    @property
    def telemetry_port_path(self) -> Path: ...


def make_key(path: Path) -> bytes | None:
    """The key in `path`, made first where there is none. None where it cannot be trusted."""
    if not os.path.lexists(path):
        pending = path.with_name(f".pending-{os.urandom(6).hex()}")
        try:
            file = os.open(pending, _CREATE, 0o600)
            try:
                os.fchmod(file, 0o600)
                os.write(file, os.urandom(_KEY_BYTES))
                os.fsync(file)
            finally:
                os.close(file)
            # A link, not a rename: a key another process made meanwhile stays.
            os.link(pending, path)
        except FileExistsError:
            pass
        except OSError:
            return None
        finally:
            pending.unlink(missing_ok=True)
    return read_key(path)


def read_key(path: Path) -> bytes | None:
    """The key, or None where there is none or someone else could have read or written it."""
    try:
        file = os.open(path, _READ)
    except OSError:
        return None
    try:
        about = os.fstat(file)
        private = stat.S_ISREG(about.st_mode) and not stat.S_IMODE(about.st_mode) & 0o077
        if not private or about.st_uid != os.getuid():
            return None
        key = os.read(file, _KEY_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(file)
    return key if len(key) == _KEY_BYTES else None


def session_token(key: bytes, session_id: str) -> str:
    return f"{session_id}.{hmac.new(key, session_id.encode(), hashlib.sha256).hexdigest()}"


def session_told(key: bytes, token: str) -> str | None:
    """The session `token` was made for, or None where this key did not make it."""
    name, _, digest = token.partition(".")
    if safe_session_id(name) is None:
        return None
    made = session_token(key, name).partition(".")[2]
    given = digest.encode("utf-8", "replace")
    return name if hmac.compare_digest(given, made.encode()) else None


class HeldPort:
    """The service's hold on the file that names its port. The kernel ends it with the process."""

    def __init__(self, file: int) -> None:
        self._file: int | None = file

    def close(self) -> None:
        if self._file is not None:
            os.close(self._file)
            self._file = None


def hold_port(path: Path, port: int) -> HeldPort | None:
    """Say in `path` that this process listens on `port`, or None where that cannot be said."""
    try:
        file = os.open(path, _HOLD, 0o600)
    except OSError:
        return None
    try:
        os.fchmod(file, 0o600)
        if _locked(file):
            os.ftruncate(file, 0)
            os.write(file, str(port).encode())
            return HeldPort(file)
    except OSError:
        pass
    os.close(file)
    return None


def _locked(file: int) -> bool:
    """A launch that asks holds the file for an instant, so one refusal is no answer."""
    for _ in range(5):
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            time.sleep(0.01)
    return False


def port_held(path: Path) -> int | None:
    """The port the service listens on now, or None when it does not."""
    try:
        file = os.open(path, _READ)
    except OSError:
        return None
    try:
        try:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            said = os.read(file, 8)
        else:
            return None
    except OSError:
        return None
    finally:
        os.close(file)
    if not said.isdigit() or not LOWEST_PORT <= int(said) <= HIGHEST_PORT:
        return None
    return int(said)
