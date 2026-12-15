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
import base64
import contextlib
import json
import logging
import os
import re
import secrets
import signal
import socket
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path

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
    password: str

    @property
    def address(self) -> AgentServerAddress:
        return AgentServerAddress(f"http://127.0.0.1:{self.port}", self.password)


#: How a server process is spawned, so a test can answer without one.
Spawn = Callable[
    [tuple[str, ...], Path, Mapping[str, str], Path],
    Awaitable[asyncio.subprocess.Process],
]

#: Whether a server on this port accepts this credential.
Probe = Callable[[int, str], Awaitable[bool]]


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


def _alive(pid: int) -> bool:
    """Whether a process with this pid exists. Signal 0 asks without touching it.

    A recycled pid can answer yes for the wrong process. The record is short-lived and this
    service started it as its own child, so the alternative -- a pidfd or a start-time check --
    buys a case the credential check below already refuses: the probe must also accept the
    password minted for that session.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def probe_sync(port: int, password: str, timeout: float = PROBE_TIMEOUT_SECONDS) -> bool:
    """One `GET /api/info`, authenticated the way the server documents it.

    HTTP Basic with the user `opencode`; measured 2026-12-14. `Authorization: Bearer` and a
    password header are both refused by 2.5.1, so the scheme is not a guess.
    """
    credential = base64.b64encode(f"opencode:{password}".encode()).decode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/info",
        headers={"Authorization": f"Basic {credential}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return answer.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


@dataclass
class OpenCodeServer:
    """The owned servers for one host, one per managed session."""

    executable: Path
    state_directory: Path
    environment: Mapping[str, str]
    startup_timeout: float = STARTUP_TIMEOUT_SECONDS
    stop_timeout: float = STOP_TIMEOUT_SECONDS
    spawn: Spawn | None = None
    probe: Probe | None = None

    def __post_init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._children: dict[str, asyncio.subprocess.Process] = {}

    # -- reading ---------------------------------------------------------

    def _directory(self) -> Path | None:
        return open_private_directory(self.state_directory / RECORDS_DIRECTORY)

    def _path(self, session_id: SessionId) -> Path:
        return self.state_directory / RECORDS_DIRECTORY / f"{session_id.value.hex}.json"

    def _read(self, session_id: SessionId) -> ServerRecord | None:
        try:
            document = json.loads(self._path(session_id).read_text(encoding="utf-8"))
            pid = int(document["pid"])
            port = int(document["port"])
            password = document["password"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not isinstance(password, str) or not password or not 0 < port < 65536:
            return None
        return ServerRecord(pid, port, password)

    def _write(self, session_id: SessionId, record: ServerRecord) -> bool:
        if self._directory() is None:
            return False
        path = self._path(session_id)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(
                    {"pid": record.pid, "port": record.port, "password": record.password},
                    handle,
                )
        except OSError:
            _LOG.exception("could not record the OpenCode server for a session")
            return False
        return True

    def _forget(self, session_id: SessionId) -> None:
        with contextlib.suppress(OSError):
            self._path(session_id).unlink()

    def _lock(self, session_id: SessionId) -> asyncio.Lock:
        return self._locks.setdefault(session_id.value.hex, asyncio.Lock())

    # -- the port --------------------------------------------------------

    async def address(self, session_id: SessionId) -> AgentServerAddress | None:
        record = self._read(session_id)
        if record is None or not _alive(record.pid):
            return None
        return record.address if await self._answers(record) else None

    async def ensure(
        self,
        session_id: SessionId,
        folder: Path,
        environment: Mapping[str, str] | None = None,
    ) -> AgentServerAddress | None:
        async with self._lock(session_id):
            record = self._read(session_id)
            if record is not None and _alive(record.pid) and await self._answers(record):
                return record.address
            if record is not None:
                # A record whose process is gone, or whose credential it no longer accepts,
                # describes a server this service cannot use. Forget it before starting, so a
                # failed start leaves nothing that a later ensure would trust.
                self._forget(session_id)
            return await self._start(session_id, folder, environment or {})

    async def sweep(self, live: Collection[SessionId], grace: float = 120.0) -> None:
        """Stop every recorded server whose session is not live, once the record is old.

        A launch starts its server before the pane exists, so a pass that ran in between must
        not take it for an orphan; the grace period is that window, and it is generous because
        the cost of missing one pass is another pass.
        """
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
            await self.stop(session)

    async def stop(self, session_id: SessionId) -> None:
        async with self._lock(session_id):
            record = self._read(session_id)
            self._children.pop(session_id.value.hex, None)
            self._forget(session_id)
            if record is not None and _alive(record.pid):
                await self._terminate(record.pid)

    # -- starting and stopping ------------------------------------------

    async def _answers(self, record: ServerRecord) -> bool:
        probe = self.probe or (lambda port, password: asyncio.to_thread(probe_sync, port, password))
        try:
            return bool(await probe(record.port, record.password))
        except Exception:
            return False

    async def _start(
        self, session_id: SessionId, folder: Path, launch_environment: Mapping[str, str]
    ) -> AgentServerAddress | None:
        if self._directory() is None:
            _LOG.error("the OpenCode server directory is not private; refusing to start one")
            return None
        port = _free_port()
        password = secrets.token_urlsafe(32)
        environment = (
            dict(self.environment) | dict(launch_environment) | {PASSWORD_VARIABLE: password}
        )
        log_path = self._path(session_id).with_suffix(".log")
        spawn = self.spawn or _spawn
        try:
            process = await spawn(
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
        except OSError:
            _LOG.exception("could not start an OpenCode server")
            return None
        self._children[session_id.value.hex] = process
        deadline = time.monotonic() + self.startup_timeout
        record = ServerRecord(process.pid or 0, port, password)
        while time.monotonic() < deadline:
            if process.returncode is not None:
                _LOG.error("the OpenCode server exited before answering (%s)", process.returncode)
                self._children.pop(session_id.value.hex, None)
                return None
            if await self._answers(record):
                if not self._write(session_id, record):
                    await self._terminate(record.pid)
                    self._children.pop(session_id.value.hex, None)
                    return None
                return record.address
            await asyncio.sleep(_PROBE_INTERVAL_SECONDS)
        _LOG.error("the OpenCode server did not answer within %ss", self.startup_timeout)
        await self._terminate(record.pid)
        self._children.pop(session_id.value.hex, None)
        return None

    async def _terminate(self, pid: int) -> None:
        if pid <= 0:
            return
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + self.stop_timeout
        while time.monotonic() < deadline:
            if not _alive(pid):
                return
            await asyncio.sleep(_PROBE_INTERVAL_SECONDS)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)


async def _spawn(
    argv: tuple[str, ...], folder: Path, environment: Mapping[str, str], log_path: Path
) -> asyncio.subprocess.Process:
    """Start the server detached from this process's own lifetime.

    A new session rather than a child in this one's group, so a service restart does not take
    a session's server with it before the restart pass can decide what to do. Its output goes
    to a private file: the server may print paths and session ids, and never the credential,
    which is only ever in its environment.
    """
    descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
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
