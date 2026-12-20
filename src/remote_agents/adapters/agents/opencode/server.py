"""One OpenCode server per managed session, started and stopped by this service.

**Why this exists.** OpenCode 2 runs its turns in a server: with `--standalone` the pane's
client starts a private one, and by default every client joins one shared background service
on a fixed port. Neither is a server this service owns. The first hides its credential in a
child process's environment, which only `/proc` can read and only on Linux; the second is
machine-wide, so a private home collides with the owner's and one session cannot be stopped
without stopping them all. Measured 2026-12-14 (`docs/acceptance-2026-12-14-opencode-events.md`).

Starting it here instead gives the service three things at once: a port it chose, a credential
it minted, and a lifetime that follows the session. `opencode serve --port <n>` honours an
`OPENCODE_PASSWORD` handed to it, which is what makes the credential knowable rather than
discoverable.

**What it deliberately does not do.** It reads and answers nothing itself: this module owns a
process, and the server's own API is what a later stage asks. It also never guesses a port it
has not bound, never reuses a record whose process is gone, and treats a probe that does not
answer as a dead server rather than a slow one.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import logging
import os
import re
import secrets
import signal
import socket
import stat
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path

from remote_agents.adapters.agents.opencode.api import request_json_sync
from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileConversationOwners,
    FileTurnMarkers,
    UntrustedMark,
)
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.private_directory import open_private_directory

_LOG = logging.getLogger(__name__)

#: What the server reads its credential from; measured on 2.5.1.
PASSWORD_VARIABLE = "OPENCODE_PASSWORD"

#: The subdirectory of the private state directory these records live in.
RECORDS_DIRECTORY = "opencode-servers"

#: How long a server may take to answer its first probe. A measured start is about half a
#: second; this is the bound that turns "slow" into "refused" rather than a launch that hangs.
STARTUP_TIMEOUT_SECONDS = 15.0

#: How long a graceful stop is given before SIGKILL.
STOP_TIMEOUT_SECONDS = 5.0

#: One probe's own bound. The server answers `/api/info` from memory, so a probe slower than
#: this is a wedged process, not a busy one.
PROBE_TIMEOUT_SECONDS = 1.0

_PROBE_INTERVAL_SECONDS = 0.1

#: How much of a probe answer is read: enough for `/api/info`, never an unbounded body.
MAXIMUM_PROBE_BYTES = 64 * 1024

#: The generation that has a server this adapter can own. The same predicate the tmux
#: adapter's `_PRIVATE_SESSIONS` recipe uses, written here because this is where the server
#: lives and the two are read by different layers -- and duplicated deliberately: a v1 host
#: must not spawn `opencode serve`, which it does not have.
SERVABLE_VERSION = re.compile(r"^(?:opencode\s+)?v?2\.")


@dataclass(frozen=True, slots=True)
class ServerRecord:
    """What is kept on disk about one session's server. Contains the credential."""

    pid: int
    port: int
    password: str = field(repr=False)
    """The minted credential. `repr=False` so no log line, traceback or debug print carries it."""
    start_time: float | None = None
    executable: str | None = None
    owner: str | None = None
    folder: str | None = None
    """The project folder the server was started in, recorded so a resume can find it."""
    conversation: str | None = None
    """The provider conversation this server is serving, when the launch named one.

    **A resume reuses the predecessor's server on this field.** Measured 2026-12-16: after a
    pane loss the predecessor's server still holds the running turn and its pending ask, and a
    successor started on a second server under the same root sees neither. The launch
    environment already carries the conversation (`REMOTE_AGENTS_OPENCODE_SESSION`), so two
    records naming the same conversation are two panes on one engine -- which is exactly what
    a resume is.
    """

    folder_identity: tuple[int, int] | None = None

    def matches_folder(self, folder: Path) -> bool:
        return (
            self.folder == str(folder)
            and self.folder_identity is not None
            and self.folder_identity == _folder_identity(folder)
        )

    @property
    def address(self) -> AgentServerAddress:
        started = sha256(json.dumps((self.pid, self.start_time)).encode()).hexdigest()
        return AgentServerAddress(f"http://127.0.0.1:{self.port}", self.password, started)


#: How a server process is spawned, so a test can answer without one.
Spawn = Callable[
    [tuple[str, ...], Path, Mapping[str, str], Path],
    Awaitable[asyncio.subprocess.Process],
]

#: The variable a launch carries its provider conversation in (see `tmux/profiles.py`).
_CONVERSATION_VARIABLE = "REMOTE_AGENTS_OPENCODE_SESSION"

#: Whether a server on this port accepts this credential.
Probe = Callable[[int, str], Awaitable[bool]]


def _folder_identity(folder: Path) -> tuple[int, int] | None:
    """A directory moved away and replaced at the same path is a different worktree."""
    try:
        if folder.resolve(strict=True) != folder:
            return None
        info = folder.stat(follow_symlinks=False)
    except (OSError, ValueError, RuntimeError):
        return None
    return (info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else None


def _free_port() -> int:
    """A loopback port nobody holds at the moment we ask for it.

    Bound and released rather than scanned, so the kernel picks; the window between the close
    and the server's own bind is real and small, and a collision surfaces as a start that
    times out and is retried by the next `ensure` rather than as a server on someone else's
    port.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as opened:
        opened.bind(("127.0.0.1", 0))
        return int(opened.getsockname()[1])


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    """Enough about a process to signal it without hitting a recycled pid.

    The creation time is the process's own, so two processes that ever shared a pid differ
    here. The executable path and the owner are checked beside it. Any of the three being
    unreadable is `None` rather than a guess: this service signals only what it can identify.
    """

    pid: int
    created: float | None
    executable: str | None
    owner: str | None

    def matches(self, other: ProcessIdentity) -> bool:
        return (
            self.pid == other.pid
            and self.created is not None
            and self.created == other.created
            and self.executable is not None
            and self.executable == other.executable
            and self.owner is not None
            and self.owner == other.owner
        )


def process_identity(pid: int) -> ProcessIdentity | None:
    """The identity of a live process, or None when it is gone or cannot be identified.

    psutil rather than `/proc`, so a macOS host answers the same question the same way; a
    process this user may not inspect answers None, which refrains from signalling rather than
    guessing.

    The start time is the monotonic one. psutil's public `create_time` is on the wall clock, so
    a correction by the network time service would make a running server look like another
    process. Only its platform layer offers the other, and the psutil version is pinned.
    """
    try:
        import psutil

        process = psutil.Process(pid)
        created = process._proc.create_time(monotonic=True)
        return ProcessIdentity(pid, created, process.exe(), process.username())
    except Exception:
        return None


def holds_listener(pid: int, host: str, port: int) -> bool | None:
    """Whether this very process, run by this user, is what listens on the address.

    Asked before a recorded credential is sent: a record outlives its process, and by then the
    pid, the port or both can belong to somebody else. None when it could not be checked, which
    sends nothing either but accuses nobody of taking the port.
    """
    import psutil

    try:
        process = psutil.Process(pid)
        return process.username() == psutil.Process().username() and any(
            connection.status == psutil.CONN_LISTEN
            and connection.laddr.port == port
            and (host == "localhost" or connection.laddr.ip in (host, "0.0.0.0", "::"))  # noqa: S104
            for connection in process.net_connections(kind="tcp")
        )
    except psutil.NoSuchProcess:
        return False
    except Exception as error:
        _LOG.warning("could not check which process listens: %s", type(error).__name__)
        return None


def _alive(pid: int) -> bool:
    """Whether something holds this pid. Liveness only; identity is `process_identity`."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def probe_sync(record: ServerRecord) -> bool:
    """Check the authenticated listener belongs to the exact child we launched."""
    status, info = request_json_sync(
        record.address, "/api/info", PROBE_TIMEOUT_SECONDS, max_bytes=MAXIMUM_PROBE_BYTES
    )
    return (
        status == 200
        and isinstance(info, dict)
        and type(info.get("pid")) is int
        and info["pid"] == record.pid
    )


@contextlib.asynccontextmanager
async def _file_lock(path: Path):
    """Cancellation cannot leave a blocking flock in a background thread."""
    handle = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(0.05)
        yield
    finally:
        os.close(handle)


def recorded_sessions(directory: Path) -> frozenset[SessionId] | None:
    """The sessions that have a record in this folder, or None when one cannot be named."""
    try:
        names = [path.stem for path in directory.iterdir() if path.suffix == ".json"]
        return frozenset(SessionId.parse(str(uuid.UUID(name))) for name in names)
    except FileNotFoundError:
        # A link to nothing is not an empty folder.
        return None if os.path.lexists(directory) else frozenset()
    except (OSError, ValueError):
        return None


def transfer_owner(
    activity: Path, conversation: str, source: SessionId | None, target: SessionId
) -> bool:
    """Move the markers and owner together under the records lock, in either direction."""
    owners = FileConversationOwners(activity)
    if source is None:
        return owners.record(conversation, str(target))
    marks = FileConversationMarks(activity)
    turns = FileTurnMarkers(activity)
    old, new = str(source), str(target)
    try:
        previous = marks.latest_strict(old)
        if previous not in (None, conversation):
            return False
        # A previous unlink may have failed after a successful copy. Only
        # reconcile a byte-equivalent identity, never discard a different turn.
        existing = marks.latest_strict(new)
        if existing is not None and (existing != previous or not marks.forget(new)):
            return False
        started = turns.started_at(new)
        if started is not None and (
            started != turns.started_at(old)
            or turns.owner(new) != turns.owner(old)
            or not turns.forget(new)
        ):
            return False
    except UntrustedMark:
        return False
    if not marks.adopt(old, new, forget_source=False):
        return False
    if not turns.adopt(old, new, forget_source=False):
        marks.forget(new)
        return False
    if not owners.record(conversation, new):
        marks.forget(new)
        turns.forget(new)
        return False
    if marks.forget(old) and turns.forget(old):
        return True
    # Restore the old binding only when its
    # recoverable state is complete. Keep the verified copy on a double fault.
    if (
        previous is None or marks.latest(old) == previous or marks.record(old, previous)
    ) and owners.record(conversation, old):
        marks.forget(new)
        turns.forget(new)
        return False
    _LOG.error("Could not roll back marker cleanup for %s. Keeping the new owner.", source)
    return True


@dataclass
class OpenCodeServer:
    """The owned servers for one host, one per managed session."""

    executable: Path
    state_directory: Path
    environment: Mapping[str, str]
    activity_directory: Path | None = None
    """Where the hook spool lives, for conversation owner bindings and marker adoption.

    Defaults to the production sibling `<state>/activity`; callers with a split layout pass it.
    """
    startup_timeout: float = STARTUP_TIMEOUT_SECONDS
    stop_timeout: float = STOP_TIMEOUT_SECONDS
    spawn: Spawn | None = None
    probe: Probe | None = None
    identity: Callable[[int], ProcessIdentity | None] | None = None
    busy: Callable[[SessionId], Awaitable[bool | None]] | None = None
    """Whether a session has work running, or None when that cannot be learned.

    Injected by composition from the provider's ask control. A sweep may only stop a server
    whose session is provably NOT working: a busy session has no pane during a restart, and
    that is exactly the state an age-based sweep takes for an orphan.
    """

    def __post_init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._records_gate = asyncio.Lock()
        self._children: dict[str, asyncio.subprocess.Process] = {}
        self._identity = self.identity or process_identity
        self._activity = self.activity_directory or (self.state_directory / "activity")

    # -- reading ---------------------------------------------------------

    def _directory(self) -> Path | None:
        return open_private_directory(self.state_directory / RECORDS_DIRECTORY)

    def _path(self, session_id: SessionId) -> Path:
        return self.state_directory / RECORDS_DIRECTORY / f"{session_id.value.hex}.json"

    def _read(self, session_id: SessionId) -> ServerRecord | None:
        return self._read_path(self._path(session_id))

    def _read_path(self, path: Path) -> ServerRecord | None:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                meta = os.fstat(fd)
                if (
                    not stat.S_ISREG(meta.st_mode)
                    or meta.st_uid != os.geteuid()
                    or stat.S_IMODE(meta.st_mode) != 0o600
                    or meta.st_size > 65536
                ):
                    return None
                document = json.loads(stream.read(65537))
            if not isinstance(document, dict):
                return None
            pid = int(document["pid"])
            port = int(document["port"])
            password = document["password"]
            start_time = document.get("start_time")
            executable = document.get("executable")
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not isinstance(password, str) or not password or pid <= 0 or not 0 < port < 65536:
            return None
        if start_time is not None and not isinstance(start_time, (int, float)):
            return None
        if executable is not None and not isinstance(executable, str):
            return None
        owner = document.get("owner")
        if owner is not None and not isinstance(owner, str):
            return None
        folder = document.get("folder")
        if folder is not None and not isinstance(folder, str):
            return None
        conversation = document.get("conversation")
        if conversation is not None and not isinstance(conversation, str):
            return None
        identity = document.get("folder_identity")
        if identity is not None and (
            not isinstance(identity, list)
            or len(identity) != 2
            or any(type(n) is not int or n < 0 for n in identity)
        ):
            return None
        return ServerRecord(
            pid,
            port,
            password,
            start_time,
            executable,
            owner,
            folder,
            conversation,
            None if identity is None else (identity[0], identity[1]),
        )

    def _write(self, session_id: SessionId, record: ServerRecord) -> bool:
        """Write the record atomically: a reader never sees half of one.

        Temp-then-rename in the same directory, mode 0600 from the open, so a kill between the
        two leaves either the old record or the new one and never a truncated JSON that the
        next read would treat as "no server".
        """
        if self._directory() is None:
            return False
        path = self._path(session_id)
        temporary = path.with_suffix(".json.tmp")
        try:
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                os.fchmod(descriptor, 0o600)
                json.dump(
                    {
                        "pid": record.pid,
                        "port": record.port,
                        "password": record.password,
                        "start_time": record.start_time,
                        "executable": record.executable,
                        "owner": record.owner,
                        "folder": record.folder,
                        "folder_identity": record.folder_identity,
                        "conversation": record.conversation,
                    },
                    handle,
                )
            os.replace(temporary, path)
        except OSError:
            _LOG.exception("could not record the OpenCode server for a session")
            with contextlib.suppress(OSError):
                temporary.unlink()
            return False
        return True

    def _still_ours(self, record: ServerRecord) -> bool:
        """Whether the process this record names is the one this service started.

        A pid alone is never enough: the kernel reuses them. Creation time, executable and
        owner together are, and any of them unreadable answers no -- signalling nothing is
        always safer than signalling a stranger.
        """
        current = self._identity(record.pid)
        if current is None:
            return False
        recorded = ProcessIdentity(record.pid, record.start_time, record.executable, record.owner)
        return recorded.matches(current)

    def _settled(self, record: ServerRecord) -> ServerRecord:
        """The record with the executable the answering process runs now.

        A launcher that `exec`s OpenCode -- a shell shim, as a version manager installs -- is
        read at spawn as the shell, and is OpenCode once it answers. `exec` keeps the pid and the
        creation time, so those and the owner must still match; only the executable is taken
        from the process that answered. Measured 2026-12-20: a record naming `/usr/bin/dash`
        refused its own server, and the rollover's successor failed `server_unavailable`.
        """
        current = self._identity(record.pid)
        if (
            current is None
            or current.executable is None
            or record.start_time is None
            or record.owner is None
            or current.created != record.start_time
            or current.owner != record.owner
        ):
            return record
        return replace(record, executable=current.executable)

    def _forget(self, session_id: SessionId) -> None:
        with contextlib.suppress(OSError):
            self._path(session_id).unlink()

    def _lock(self, session_id: SessionId) -> asyncio.Lock:
        return self._locks.setdefault(session_id.value.hex, asyncio.Lock())

    @contextlib.asynccontextmanager
    async def _ownership_lock(self, session_id: SessionId):
        """Serialize all changes to aliases across sessions and processes."""
        directory = self._directory()
        if directory is None:
            yield False
            return
        async with self._lock(session_id), self._records_gate, contextlib.AsyncExitStack() as stack:
            try:
                for path in (self._path(session_id).with_suffix(".lock"), directory / ".lock"):
                    await stack.enter_async_context(_file_lock(path))
            except OSError:
                yield False
                return
            yield True

    def _gone(self, pid: int) -> bool:
        """An inaccessible process is not evidence of exit."""
        if self._identity(pid) is not None:
            return False
        return self.identity is not None or not _alive(pid)

    def set_work_probe(self, probe: Callable[[SessionId], Awaitable[bool | None]]) -> None:
        """The ask control's answer to "is this session working", used by the sweep."""
        self.busy = probe

    # -- the port --------------------------------------------------------

    async def address(self, session_id: SessionId) -> AgentServerAddress | None:
        record = self._read(session_id)
        if record is None or not self._still_ours(record):
            return None
        return record.address if await self._answers(record) else None

    async def _siblings(self) -> list[tuple[Path, ServerRecord]] | None:
        """Every other session's record that parses, with its path.

        `sweep` and `stop` both need the whole set to answer "is anything else using this
        process", and reading it in one place keeps the two answers the same.
        """
        directory = self._directory()
        if directory is None:
            return None
        found: list[tuple[Path, ServerRecord]] = []
        for path in directory.iterdir():
            if path.suffix != ".json":
                continue
            try:
                session = SessionId.parse(str(uuid.UUID(path.stem)))
            except (OSError, ValueError):
                return None
            record = self._read_path(path)
            if record is None or path != self._path(session):
                return None
            found.append((path, record))
        return found

    async def _adoption(
        self, session_id: SessionId, conversation: str, folder: Path
    ) -> tuple[str, ServerRecord | None, SessionId | None]:
        """Return (`adopt`, record, predecessor), (`none`, None, None) or (`hold`, None, None).

        **This is the resume path.** A successor adopts a live sibling only when both the
        conversation and the canonical folder match, the sibling record is readable, and its
        process is verified ours and answers its health probe. Anything ambiguous -- another
        candidate, a failed probe, an unreadable or malformed sibling, a mismatched folder --
        holds rather than falling through to a second engine or an unmanaged launch.
        """
        directory = self._directory()
        if directory is None:
            return "hold", None, None
        try:
            paths = sorted(p for p in directory.iterdir() if p.suffix == ".json")
        except OSError:
            return "hold", None, None
        candidates: list[tuple[SessionId, ServerRecord]] = []
        for path in paths:
            try:
                uuid.UUID(path.stem)
            except ValueError:
                return "hold", None, None
            if path.stem == session_id.value.hex:
                continue
            record = self._read_path(path)
            if record is None:
                return "hold", None, None
            if record.conversation != conversation:
                continue
            if not record.matches_folder(folder):
                return "hold", None, None
            try:
                predecessor = SessionId.parse(str(uuid.UUID(path.stem)))
            except ValueError:
                return "hold", None, None
            candidates.append((predecessor, record))
        if not candidates:
            return "none", None, None
        live: dict[tuple[int, int], list[tuple[SessionId, ServerRecord]]] = {}
        for predecessor, record in candidates:
            current = self._identity(record.pid)
            if current is None:
                if not self._gone(record.pid):
                    return "hold", None, None
                continue
            if not self._still_ours(record):
                return "hold", None, None
            live.setdefault((record.pid, record.port), []).append((predecessor, record))
        if not live:
            return "none", None, None
        if len(live) != 1:
            return "hold", None, None
        group = next(iter(live.values()))
        if len(group) == 1:
            predecessor, record = group[0]
        else:
            # Several old records can name one engine after repeated restarts. The current owner
            # is the one last adopted (our conversation owner binding), or a unique conversation
            # mark holder; no verified current owner means ambiguity and holds.
            owner = FileConversationOwners(self._activity).owner(conversation)
            owners = [pair for pair in group if str(pair[0]) == owner]
            if len(owners) != 1:
                marked = [
                    pair
                    for pair in group
                    if FileConversationMarks(self._activity).latest(str(pair[0])) == conversation
                ]
                if len(marked) != 1:
                    return "hold", None, None
                owners = marked
            predecessor, record = owners[0]
        if not await self._answers(record) or not record.matches_folder(folder):
            return "hold", None, None
        return "adopt", record, predecessor

    def recorded(self) -> frozenset[SessionId] | None:
        """Every session with a server record, readable or not. None when they cannot be named."""
        return recorded_sessions(self.state_directory / RECORDS_DIRECTORY)

    def records(self, session_id: SessionId) -> bool:
        """Whether this session has a server record, readable or not."""
        return os.path.lexists(self._path(session_id))

    async def serves(self, conversation: str) -> bool | None:
        """Whether a live server of this service holds the conversation, or None if unknown.

        Unknown is an unreadable record, which may name this conversation, or a recorded
        process that is neither provably gone nor provably the one started here.
        """
        recorded = await self._siblings()
        if recorded is None:
            return None
        holders = [record for _path, record in recorded if record.conversation == conversation]
        live = [record for record in holders if not self._gone(record.pid)]
        if not all(self._still_ours(record) for record in live):
            return None
        return bool(live)

    async def conversation(self, session_id: SessionId) -> str | None:
        """The conversation this session's server record was launched for, or None."""
        record = self._read(session_id)
        return None if record is None else record.conversation

    async def ensure(
        self,
        session_id: SessionId,
        folder: Path,
        environment: Mapping[str, str] | None = None,
    ) -> AgentServerAddress | None:
        async with self._ownership_lock(session_id) as locked:
            if not locked:
                _LOG.error("could not lock the OpenCode server records; holding")
                return None
            record = self._read(session_id)
            if record is None and os.path.lexists(self._path(session_id)):
                return None
            requested = (environment or {}).get(_CONVERSATION_VARIABLE)
            if record is not None and (
                record.conversation != requested
                or ((requested or record.folder is not None) and not record.matches_folder(folder))
            ):
                return None
            if record is not None and self._still_ours(record):
                if await self._answers(record):
                    if record.folder is not None and not record.matches_folder(folder):
                        return None
                    if record.conversation:
                        owners = FileConversationOwners(self._activity)
                        if owners.owner(record.conversation) not in (None, str(session_id)):
                            return None
                        if not owners.record(record.conversation, str(session_id)):
                            return None
                    return record.address
                # The process is ours and alive but its health read failed. Starting a second
                # server beside it would put two engines on one session; a wedged server is
                # the next pass's business, not a reason to guess.
                _LOG.error(
                    "the server for %s did not answer its health read; holding rather than "
                    "starting a second",
                    session_id,
                )
                return None
            if record is not None:
                if not self._gone(record.pid):
                    # Alive, but not the process this record describes: a recycled pid, or a
                    # record another build wrote. Starting a second server beside it would put
                    # two engines on one session, so this refuses instead of guessing.
                    _LOG.error(
                        "the recorded server for %s is alive but not ours; not replacing it",
                        session_id,
                    )
                    return None
                self._forget(session_id)
            conversation = (environment or {}).get(_CONVERSATION_VARIABLE)
            if conversation:
                status, adopted, predecessor = await self._adoption(
                    session_id, conversation, folder
                )
                if status == "hold":
                    _LOG.error(
                        "could not verify the server already serving %s's conversation; holding",
                        session_id,
                    )
                    return None
                if status == "adopt" and adopted is not None:
                    if not self._write(session_id, adopted):
                        _LOG.error(
                            "could not record the adopted server for %s; holding rather than "
                            "starting a second",
                            session_id,
                        )
                        return None
                    if not self._transfer_owner(conversation, predecessor, session_id):
                        self._forget(session_id)
                        _LOG.error("Could not transfer the server owner to %s", session_id)
                        return None
                    _LOG.info(
                        "session %s shares the server already serving its conversation",
                        session_id,
                    )
                    return adopted.address
            return await self._start(session_id, folder, environment or {})

    async def sweep(self, live: Collection[SessionId] | None, grace: float = 120.0) -> None:
        """Stop every recorded server whose session is not live, once the record is old.

        `live` is None when the caller could not take a trustworthy inventory; a destructive
        pass on an empty set would stop every server on the host, so that answers nothing.

        A launch starts its server before the pane exists, so a pass that ran in between must
        not take it for an orphan; the grace period is that window, and it is generous because
        the cost of missing one pass is another pass.
        """
        if live is None:
            return
        directory = self._directory()
        if directory is None:
            return
        live_names = {session_id.value.hex for session_id in live}
        cutoff = time.time() - grace
        for path in directory.glob("*.json"):
            try:
                if path.stat().st_mtime > cutoff:
                    continue
                session = SessionId.parse(str(uuid.UUID(path.stem)))
            except (OSError, ValueError):
                continue
            if session.value.hex in live_names:
                continue
            # **A session with work running is not an orphan, pane or no pane.** Measured
            # 2026-12-15: after tmux loss the provider still reports the root as running, and
            # an age-based sweep stopped it. An unreadable answer holds for the same reason a
            # readable "running" does: the cost of waiting is another pass.
            generation = self._read(session)
            if generation is not None:
                await self._stop(session, expected=generation, cutoff=cutoff)

    def _transfer_owner(
        self, conversation: str, source: SessionId | None, target: SessionId
    ) -> bool:
        return transfer_owner(self._activity, conversation, source, target)

    async def _aliases(self, session_id: SessionId, record: ServerRecord) -> list[SessionId] | None:
        """Only identical records can inherit a shared engine. Conflicts hold cleanup."""
        siblings = await self._siblings()
        if siblings is None:
            return None
        aliases = []
        for path, other in siblings:
            if path.stem == session_id.value.hex or other.pid != record.pid:
                continue
            if other != record:
                return None
            aliases.append(SessionId.parse(str(uuid.UUID(path.stem))))
        return aliases

    def _release_owner(self, session_id: SessionId, record: ServerRecord) -> None:
        if record.conversation:
            owners = FileConversationOwners(self._activity)
            if owners.owner(record.conversation) == str(session_id):
                owners.forget(record.conversation)

    async def stop(self, session_id: SessionId, *, failed_launch: bool = False) -> None:
        """End the private server and whatever runs on it, failed launch or not."""
        await self._stop(session_id)

    async def _stop(
        self,
        session_id: SessionId,
        *,
        expected: ServerRecord | None = None,
        cutoff: float | None = None,
    ) -> None:
        async with self._ownership_lock(session_id) as locked:
            if not locked:
                _LOG.error(
                    "could not lock the OpenCode server records; not stopping %s", session_id
                )
                return
            record = self._read(session_id)
            if record is None:
                return
            if expected is not None:
                if record != expected or self._path(session_id).stat().st_mtime > cutoff:
                    return
                if self.busy is not None and not self._gone(record.pid):
                    try:
                        if await self.busy(session_id) is not False:
                            return
                    except Exception:
                        return
            if self._gone(record.pid):
                # A new generation may already own the conversation. Never hand
                # ownership back to another stale alias of a confirmed dead engine.
                self._children.pop(session_id.value.hex, None)
                self._release_owner(session_id, record)
                self._forget(session_id)
                return
            shared = await self._aliases(session_id, record)
            if shared is None:
                return
            if shared:
                if record.conversation:
                    owner = FileConversationOwners(self._activity).owner(record.conversation)
                    if owner == str(session_id):
                        if len(shared) != 1 or not self._transfer_owner(
                            record.conversation, session_id, shared[0]
                        ):
                            return
                    elif owner not in {str(alias) for alias in shared}:
                        return
                self._children.pop(session_id.value.hex, None)
                # Another pane is attached to this engine (a resume shares it). Ending one
                # session must not take the other's server, so only this record goes.
                _LOG.info(
                    "session %s stopped; its server is still used by another session",
                    session_id,
                )
                self._forget(session_id)
                return
            self._children.pop(session_id.value.hex, None)
            current = self._identity(record.pid)
            if current is None:
                return
            if not self._still_ours(record):
                _LOG.error(
                    "not signalling %s for %s: the recorded process is not the one we started",
                    record.pid,
                    session_id,
                )
                self._release_owner(session_id, record)
                self._forget(session_id)
                return
            if await self._terminate(record):
                self._release_owner(session_id, record)
                self._forget(session_id)
            else:
                _LOG.error(
                    "the server for %s did not exit; its record is kept for the next pass",
                    session_id,
                )

    # -- starting and stopping ------------------------------------------

    async def _answers(self, record: ServerRecord) -> bool:
        try:
            if self.probe is None:
                return await asyncio.to_thread(probe_sync, record)
            return bool(await self.probe(record.port, record.password))
        except Exception:
            return False

    async def _start(
        self, session_id: SessionId, folder: Path, launch_environment: Mapping[str, str]
    ) -> AgentServerAddress | None:
        if self._directory() is None:
            _LOG.error("the OpenCode server directory is not private; refusing to start one")
            return None
        directory = _folder_identity(folder)
        if directory is None:
            return None
        port = _free_port()
        password = secrets.token_urlsafe(32)
        environment = (
            dict(self.environment) | dict(launch_environment) | {PASSWORD_VARIABLE: password}
        )
        log_path = self._path(session_id).with_suffix(".log")
        spawn = self.spawn or _spawn
        try:
            launching = asyncio.ensure_future(
                spawn(
                    (
                        str(self.executable),
                        "serve",
                        "--hostname",
                        "127.0.0.1",
                        "--port",
                        str(port),
                    ),
                    folder,
                    environment,
                    log_path,
                )
            )
            cancelled = False
            try:
                process = await asyncio.shield(launching)
            except asyncio.CancelledError:
                cancelled = True
                process = await launching
        except OSError:
            _LOG.exception("could not start an OpenCode server")
            return None
        self._children[session_id.value.hex] = process
        deadline = time.monotonic() + self.startup_timeout
        identity = self._identity(process.pid) if process.pid else None
        record = ServerRecord(
            pid=process.pid or 0,
            port=port,
            password=password,
            start_time=None if identity is None else identity.created,
            executable=None if identity is None else identity.executable,
            owner=None if identity is None else identity.owner,
            folder=str(folder),
            folder_identity=directory,
            conversation=launch_environment.get(_CONVERSATION_VARIABLE),
        )
        published = False
        try:
            if process.returncode is not None:
                return None
            if not self._write(session_id, record):
                return None
            if cancelled:
                raise asyncio.CancelledError
            while time.monotonic() < deadline:
                if process.returncode is not None:
                    return None
                if await self._answers(record):
                    settled = self._settled(record)
                    if settled != record:
                        record = settled
                        if not self._write(session_id, record):
                            return None
                    if not self._still_ours(record) or not record.matches_folder(folder):
                        return None
                    if record.conversation and not FileConversationOwners(self._activity).record(
                        record.conversation, str(session_id)
                    ):
                        return None
                    published = True
                    return record.address
                await asyncio.sleep(_PROBE_INTERVAL_SECONDS)
            return None
        finally:
            if not published:
                # A shim that has exec'd by now is OpenCode, not the shell the spawn-time
                # record names; stopping by that record would orphan a server for good.
                record = self._settled(record)
                if process.returncode is not None or await self._terminate(record):
                    self._forget(session_id)
                    self._children.pop(session_id.value.hex, None)
                else:
                    self._write(session_id, record)
                    _LOG.error("Unconfirmed server exit for %s, retaining ownership", session_id)

    async def _terminate(self, record: ServerRecord) -> bool:
        """Ask the recorded process to stop, then insist. True once it is confirmed gone.

        Identity is re-read before every signal, not once at the start: a process that exits
        between the two reads hands its pid to somebody else, and the SIGKILL that followed
        would land on a stranger. A process whose identity cannot be read is never signalled.
        """
        for signal_number, timeout in (
            (signal.SIGTERM, self.stop_timeout),
            (signal.SIGKILL, 2.0),
        ):
            if self._gone(record.pid):
                return True
            if not self._still_ours(record):
                return False
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.kill(record.pid, signal_number)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if self._gone(record.pid):
                    return True
                await asyncio.sleep(_PROBE_INTERVAL_SECONDS)
        return self._gone(record.pid)


async def _spawn(
    argv: tuple[str, ...], folder: Path, environment: Mapping[str, str], log_path: Path
) -> asyncio.subprocess.Process:
    """Start the server detached from this process's own lifetime.

    A new session rather than a child in this one's group, so a service restart does not take
    a session's server with it before the restart pass can decide what to do. Its output goes
    to a private file: the server may print paths and session ids, and never the credential,
    which is only ever in its environment.
    """
    descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as log:
        return await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(folder),
            env=dict(environment),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=log,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )


def servable_version(version: str | None) -> bool:
    """Whether the installed CLI is the generation this server belongs to."""
    return bool(SERVABLE_VERSION.match(version or ""))
