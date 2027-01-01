"""A panel-driven host switch's panes: one already managed, or a short-lived one of its own.

`RemoteControlPane` is implemented here for a provider whose switch lives in a panel rather
than on a command line. An idle managed session is used as it is. When none is open, a
temporary pane is started on its own tmux server, in one fixed folder, under the owner's own
login, and ended whether the reading succeeded or failed:

- **Invisible to managed sessions.** The temporary server has its own socket, so no pane it
  holds carries a managed identity, appears in inventory, or becomes a session record.
- **No prompt is ever typed.** The temporary pane runs the same executable in one fixed folder
  and receives only the keys a screen it just read allowed. A trust or sign-in screen is left
  for its owner.
- **Its own server is swept before and after use.** A failed reading closes the server in a
  `finally`, so no pane is left running behind a refused change. A killed process closes
  nothing, so the service ends what it finds on the socket at its next start (BL-209).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import signal
import subprocess
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from remote_agents.adapters.tmux.composer import PaneState, classify, main_area
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, TmuxTerminal
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.ports.provider_descriptor import ProviderDescriptor

_SESSION = "control"
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PANE_ID = re.compile(r"^%\d+$")
_POLL_SECONDS = 0.1
_PROCESS_END_SECONDS = 2.0
_LOG = logging.getLogger(__name__)


def _proc_program(pid: int) -> str | None:
    return f"/proc/{pid}/exe"


@dataclass(frozen=True, slots=True)
class TemporaryPaneSettings:
    """Where and how the short-lived pane for a panel-driven switch starts."""

    socket_name: str
    working_directory: Path
    argv: tuple[str, ...]
    environment: Mapping[str, str] = field(default_factory=dict)
    verify: Callable[[int], Awaitable[bool]] | None = None
    ready_seconds: float = 15.0
    program_of: Callable[[int], str | None] = _proc_program
    """A path that runs what a process runs, or None. The composition root binds the one that
    knows macOS too."""


class TemporaryControlPane:
    """One short-lived agent pane on a dedicated tmux server, used for one panel reading."""

    def __init__(
        self,
        settings: TemporaryPaneSettings,
        descriptor: ProviderDescriptor,
        *,
        runner: AsyncTmuxRunner | None = None,
    ) -> None:
        self._settings = settings
        self._descriptor = descriptor
        self._runner = runner if runner is not None else AsyncTmuxRunner()
        self._pane_id: str | None = None
        self._pid: int | None = None
        self._started: str | None = None
        self._verified = False
        self._lock = asyncio.Lock()
        self._socket_path = (
            Path(os.environ.get("TMUX_TMPDIR") or "/tmp")
            / f"tmux-{os.getuid()}"
            / settings.socket_name
        )

    def _base(self) -> tuple[str, ...]:
        return ("tmux", "-L", self._settings.socket_name)

    async def _run(self, *arguments: str) -> str:
        return await self._runner.run(*self._base(), *arguments)

    async def _quiet(self, *arguments: str) -> None:
        with contextlib.suppress(Exception):
            await self._run(*arguments)

    async def start(self) -> bool:
        try:
            return await self._start()
        except BaseException:
            await self.close()
            raise

    async def _start(self) -> bool:
        folder = self._settings.working_directory
        if not self._settings.argv or not Path(self._settings.argv[0]).is_absolute():
            return False
        try:
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not folder.is_dir():
                return False
        except OSError:
            return False
        await self._quiet("kill-session", "-t", f"={_SESSION}")
        try:
            output = await self._run(
                "new-session",
                "-d",
                "-s",
                _SESSION,
                "-x",
                "120",
                "-y",
                "50",
                "-c",
                str(folder),
                "-P",
                "-F",
                "#{pane_id}",
                *self._command(),
            )
        except Exception:
            await self.close()
            return False
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        pane_id = lines[-1] if lines else ""
        if not _PANE_ID.fullmatch(pane_id):
            await self.close()
            return False
        self._pane_id = pane_id
        try:
            pid_text = await self._run("display-message", "-p", "-t", pane_id, "#{pane_pid}")
            self._pid = int(pid_text.strip())
            info = _proc_info(self._pid)
            self._started = info[1] if info is not None else None
        except Exception:
            await self.close()
            return False
        if not await self._wait_ready():
            await self.close()
            return False
        return True

    def _command(self) -> tuple[str, ...]:
        environment = dict(self._settings.environment)
        if environment.get("TERM", "").strip().lower() in {"", "dumb", "unknown"}:
            environment["TERM"] = "xterm-256color"
        assignments = [
            f"{name}={value}"
            for name, value in sorted(environment.items())
            if _ENV_NAME.fullmatch(name)
        ]
        env = "/usr/bin/env"
        return (env, "-i", *assignments, *self._settings.argv)

    async def _wait_ready(self) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._settings.ready_seconds
        while True:
            capture = await self._capture()
            if capture is not None:
                if not self._verified and self._pid is not None:
                    self._verified = await self._verify(self._pid)
                if self._verified and classify(capture, self._descriptor) in {
                    PaneState.IDLE,
                    PaneState.DIALOG,
                }:
                    return True
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(_POLL_SECONDS)

    async def _verify(self, pid: int) -> bool:
        if self._settings.verify is not None:
            try:
                return bool(await self._settings.verify(pid))
            except Exception:
                return False
        program = self._descriptor.program
        if program is None:
            return False
        return await asyncio.to_thread(
            _runs_program, pid, program.version_line, self._settings.program_of
        )

    async def _capture(self) -> str | None:
        if self._pane_id is None:
            return None
        try:
            return await self._run("capture-pane", "-p", "-e", "-t", self._pane_id)
        except Exception:
            return None

    def _usable(self, capture: str | None) -> bool:
        return self._verified and self._pane_id is not None and capture is not None

    async def screen(self) -> str | None:
        capture = await self._capture()
        if not self._usable(capture):
            return None
        assert capture is not None
        return main_area(capture, self._descriptor)

    async def pane_idle(self) -> bool:
        capture = await self._capture()
        if not self._usable(capture):
            return False
        assert capture is not None
        return classify(capture, self._descriptor) is PaneState.IDLE

    async def press_when(self, key: str, allowed: Callable[[str], bool]) -> bool:
        async with self._lock:
            capture = await self._capture()
            if not self._usable(capture):
                return False
            assert capture is not None
            if not allowed(main_area(capture, self._descriptor)):
                return False
            try:
                await self._run("send-keys", "-t", self._pane_id or "", key)
            except Exception:
                return False
            return True

    async def open_command_menu(
        self,
        command: str,
        allowed: Callable[[str], bool],
        between: Callable[[str], bool],
    ) -> bool:
        async with self._lock:
            capture = await self._capture()
            if not self._usable(capture):
                return False
            assert capture is not None
            if not allowed(main_area(capture, self._descriptor)):
                return False
            try:
                await self._run("send-keys", "-t", self._pane_id or "", command)
            except Exception:
                return False
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 1.0
            while True:
                capture = await self._capture()
                if self._usable(capture):
                    assert capture is not None
                    if between(main_area(capture, self._descriptor)):
                        break
                if loop.time() >= deadline:
                    return False
                await asyncio.sleep(0.05)
            try:
                await self._run("send-keys", "-t", self._pane_id or "", "Enter")
            except Exception:
                return False
            return True

    def has_leftover(self) -> bool:
        """Whether a server's socket is there. One that is in use looks the same."""
        return self._socket_path.exists()

    async def end_leftover(self) -> bool:
        """End a session that a killed process left, and say whether there was one. The caller
        holds the change lock: nothing here tells a leftover from a pane in use."""
        if not self.has_leftover():
            return False
        try:
            listed = await self._run("list-panes", "-s", "-t", f"={_SESSION}", "-F", "#{pane_pid}")
            self._pid = int(listed.split()[0])
        except Exception:
            self._pid = None
        found = self._pid is not None
        if self._pid is not None:
            info = _proc_info(self._pid)
            self._started = info[1] if info is not None else None
        await self.close()
        return found

    async def close(self) -> None:
        pid, started = self._pid, self._started
        self._pane_id = None
        self._pid = None
        self._started = None
        self._verified = False
        await self._quiet("kill-session", "-t", f"={_SESSION}")
        with contextlib.suppress(OSError):
            self._socket_path.unlink(missing_ok=True)
        if pid is not None:
            ignored = await asyncio.to_thread(_end_after_hangup, pid, started)
            if ignored:
                _LOG.warning("temporary pane process %s outlived its session", pid)


def _proc_info(pid: int) -> tuple[str, str] | None:
    """The process state and start tick, when /proc reports them."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    end = stat.rfind(")")
    if end < 0:
        return None
    fields = stat[end + 2 :].split()
    if len(fields) < 20:
        return None
    return fields[0], fields[19]


def _still_running(pid: int, started: str | None) -> bool:
    info = _proc_info(pid)
    if info is None:
        if Path("/proc").is_dir():
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    state, start = info
    if state in {"Z", "X"}:
        return False
    return started is None or start == started


def _end_after_hangup(pid: int, started: str | None) -> bool:
    """Wait briefly for a pane process to exit, kill it if not; True if it ignored the hangup."""
    deadline = time.monotonic() + _PROCESS_END_SECONDS
    while _still_running(pid, started) and time.monotonic() < deadline:
        time.sleep(0.05)
    if not _still_running(pid, started):
        return False
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)
    deadline = time.monotonic() + 1.0
    while _still_running(pid, started) and time.monotonic() < deadline:
        time.sleep(0.05)
    return True


def _runs_program(
    pid: int, version_line: str, program_of: Callable[[int], str | None] = _proc_program
) -> bool:
    """Whether the process behind `pid` runs a program whose `--version` names it."""
    program = program_of(pid)
    if program is None:
        return False
    try:
        completed = subprocess.run(
            (program, "--version"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            timeout=5.0,
            env={},
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    lines = completed.stdout.decode("utf-8", "replace").splitlines()
    return (
        completed.returncode == 0
        and bool(lines)
        and re.match(version_line, lines[0].strip()) is not None
    )


class PanelControlPane:
    """`RemoteControlPane` over an idle managed pane or a temporary one of its own."""

    def __init__(
        self,
        *,
        terminal: TmuxTerminal,
        profile_id: ProfileId,
        descriptor: ProviderDescriptor,
        temporary: TemporaryPaneSettings | None = None,
    ) -> None:
        self._terminal = terminal
        self._profile_id = profile_id
        self._descriptor = descriptor
        self._temporary = temporary
        self._temp_session: SessionId | None = None
        self._temp: TemporaryControlPane | None = None

    async def idle_session(self) -> SessionId | None:
        try:
            observations = await self._terminal.managed_observations()
        except Exception:
            return None
        for observation in observations:
            if observation.profile_id != self._profile_id or not observation.live:
                continue
            if await self._terminal.screen(observation.session_id) is None:
                continue
            if await self._terminal.pane_idle(observation.session_id):
                return observation.session_id
        return None

    @asynccontextmanager
    async def temporary_session(self) -> AsyncIterator[SessionId | None]:
        if self._temporary is None:
            yield None
            return
        pane = TemporaryControlPane(self._temporary, self._descriptor)
        if not await pane.start():
            await pane.close()
            yield None
            return
        session = SessionId.new()
        self._temp = pane
        self._temp_session = session
        try:
            yield session
        finally:
            self._temp_session = None
            self._temp = None
            await pane.close()

    def has_leftover(self) -> bool:
        if self._temporary is None:
            return False
        return TemporaryControlPane(self._temporary, self._descriptor).has_leftover()

    async def end_leftover(self) -> bool:
        if self._temporary is None:
            return False
        return await TemporaryControlPane(self._temporary, self._descriptor).end_leftover()

    async def screen(self, session_id: SessionId) -> str | None:
        if session_id == self._temp_session and self._temp is not None:
            return await self._temp.screen()
        return await self._terminal.screen(session_id)

    def temporary_folder(self) -> str | None:
        if self._temporary is None:
            return None
        return str(self._temporary.working_directory)

    async def pane_idle(self, session_id: SessionId) -> bool:
        if session_id == self._temp_session and self._temp is not None:
            return await self._temp.pane_idle()
        return await self._terminal.pane_idle(session_id)

    async def press_when(
        self, session_id: SessionId, key: str, allowed: Callable[[str], bool]
    ) -> bool:
        if session_id == self._temp_session and self._temp is not None:
            return await self._temp.press_when(key, allowed)
        return await self._terminal.press_when(session_id, key, allowed)

    async def open_command_menu(
        self,
        session_id: SessionId,
        command: str,
        allowed: Callable[[str], bool],
        between: Callable[[str], bool],
    ) -> bool:
        if session_id == self._temp_session and self._temp is not None:
            return await self._temp.open_command_menu(command, allowed, between)
        return await self._terminal.open_command_menu(session_id, command, allowed, between)
