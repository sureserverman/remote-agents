"""Run one screen check: start an agent in a throwaway home and read its screens, pressing no Enter.

An agent update can change its screen so no pattern reads it, and then every message to it is
refused (Codex 0.174, 2026-12-04). This starts the installed agent where it can touch nothing of
the owner's -- a 0700 folder holding its own home and project, `env -i` with only the variables
named below, a tmux server of its own configured by `_TMUX_CONF` alone -- and reads its screens
with the very checks the relay and the binder make before they press `Enter`:

1. `idle`: `classify` reads IDLE.
2. `draft`: a fixed text typed key by key, which `enter_refusal` accepts.
3. `shell-start`, `shell-paste` (where the recipe asks): a fresh start on a fresh server, then a
   `!` line pasted bracketed, which `shell_line_refusal` accepts.

`Enter` is never pressed, so no turn runs, and no key reaches any pane but the check's own. A
step that ran and did not read is a FAIL, and keeps its captures in `<root>/<profile>-<version>/`
for the owner to read. A tmux that failed, or a check stopped with the service, is NOT_CHECKED:
nothing was learned about the screen. Every tmux call is bounded; the servers, their socket files
and the run folder are removed at the end, and what a killed service left behind is removed
before the next check. An agent that ignores the hangup is killed through a handle opened while
it was known to be the pane's, so a number since given to another process is never signalled; a
run folder names the process that owns it, and the sweep leaves one whose owner still runs.

**Linux only.** `env -i` hides the owner's logins there: Claude and Codex keep them in files under
the home this replaces, and with no `DBUS_SESSION_BUS_ADDRESS` no keyring is reachable. On macOS
the throwaway home hides the login keychain file, but not the per-user data-protection keychain:
measured 2026-12-20 on macOS 27.2.1 (docs/acceptance-2026-12-18-screen-check-macos.md), Claude
Code 2.1.205 sends an item query (`copy_matching`) there at every start, so the check does not
run on macOS. Codex 0.165 sent none.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import platform
import re
import secrets
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from remote_agents.adapters.tmux.composer import (
    PaneState,
    classify,
    enter_refusal,
    owner_dialog,
    shell_line_refusal,
    unstyled,
)
from remote_agents.adapters.tmux.profiles import private_session_launch, probe_profiles
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.provider_descriptor import ProviderDescriptor
from remote_agents.ports.screen_check import (
    NO_COMPOSER,
    NO_RECIPE,
    NOT_ON_THIS_PLATFORM,
    STOPPED,
    InstalledAgent,
    ScreenCheck,
    ScreenCheckOutcome,
    ScreenCheckRecord,
    ScreenCheckResult,
)

_LOG = logging.getLogger(__name__)

#: What step 2 types. Plain words: no `/`, `!`, `?` or `@`, each of which opens a menu or a mode
#: in some agent.
DRAFT_TEXT = "remote agents screen check"
#: What step 3 pastes, the way the thread binder pastes its own `!` line.
SHELL_LINE = "!" + shlex.join(["true", "remote-agents", "screen", "check"])
# The reasons a check is NOT_CHECKED are the port's (`NO_RECIPE`, `NOT_ON_THIS_PLATFORM`,
# `NO_COMPOSER`, `STOPPED`), so the pass deciding when to try again reads the same words.

_TMUX_SECONDS = 5
#: How long a killed agent may take to exit before its folder is removed anyway.
_EXIT_SECONDS = 3.0
_WIDTH, _HEIGHT = 120, 40
_SESSION = "check"
_SERVER_PREFIX = "ra-screen-check-"
#: The tmux server's whole configuration. A dead pane stays, so an agent that exits at once
#: leaves the screen it died on to be read and kept; no status line takes a row from the agent.
_TMUX_CONF = "set -g remain-on-exit on\nset -g status off\n"
#: The run folder's list of the servers it started, read by the next check's sweep.
_SERVERS = "servers"
#: The run folder's owner: the pid and start time of the process running the check.
_OWNER = "owner"
#: The run folder's agents, one `<pid> <start time>` line each, read by the sweep to kill one
#: a killed service left running.
_AGENTS = "agents"
#: Linux's `pidfd_open` and `pidfd_send_signal` on x86-64 and arm64 (MIPS, for one, offsets its
#: numbers). A Python built without `os.pidfd_open` (uv's 3.14) reaches them through `syscall`.
_SYS_PIDFD_OPEN, _SYS_PIDFD_SEND_SIGNAL = 434, 424
_PIDFD_MACHINES = frozenset({"x86_64", "amd64", "aarch64", "arm64"})
_SAFE_VERSION = re.compile(r"[^A-Za-z0-9._-]+")


class _Failed(Exception):
    """A step ran and its screen did not read."""

    def __init__(self, step: str, reason: str) -> None:
        super().__init__(reason)
        self.step = step
        self.reason = reason


class _Unavailable(Exception):
    """The check itself could not run: tmux failed or did not answer in time."""


class _Cancelled(Exception):
    """The service is stopping."""


class TmuxScreenChecker:
    """Runs one check at a time; `root` is `$XDG_STATE_HOME/remote-agents/screen-checks`."""

    def __init__(
        self,
        root: Path,
        *,
        tmux: str = "tmux",
        idle_seconds: float = 60.0,
        step_seconds: float = 10.0,
        poll_seconds: float = 0.5,
        key_seconds: float = 0.05,
        platform: str = sys.platform,
    ) -> None:
        self._root = root
        self._tmux = tmux
        self._idle_seconds = idle_seconds
        self._step_seconds = step_seconds
        self._poll_seconds = poll_seconds
        self._key_seconds = key_seconds
        self._platform = platform
        self._cancelled = threading.Event()
        #: The run folders of checks this checker is running: never swept.
        self._running_runs: set[Path] = set()

    def cancel(self) -> None:
        """Stop a running check at its next poll, and refuse later ones. Called from the event
        loop while the check runs in a thread, so the service's stop does not wait it out."""
        self._cancelled.set()

    def check(
        self, descriptor: ProviderDescriptor, executable: Path, version: str
    ) -> ScreenCheckResult:
        recipe = descriptor.screen_check
        if recipe is None:
            return ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, NO_RECIPE)
        if not self._platform.startswith("linux"):
            return ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, NOT_ON_THIS_PLATFORM)
        if descriptor.composer is None:
            return ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, NO_COMPOSER)
        if self._cancelled.is_set():
            return ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, STOPPED)
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._sweep()
        run = Path(tempfile.mkdtemp(prefix="run-", dir=self._root))
        self._running_runs.add(run)
        servers: list[_Server] = []
        try:
            _write_owner(run, os.getpid())
            home, project, captures = run / "home", run / "project", run / "captures"
            for folder in (home, project, captures):
                folder.mkdir(mode=0o700)
            (run / "tmux.conf").write_text(_TMUX_CONF, encoding="utf-8")
            _write_files(recipe, home, project)
            # A shared provider daemon would outlive the throwaway home.
            command, _ = private_session_launch(
                descriptor.profile_id,
                version,
                (str(executable), *recipe.arguments),
                {},
                SessionId.new(),
            )
            argv = _agent_argv(replace(recipe, arguments=command[1:]), executable, home, project)
            try:
                self._steps(run, servers, descriptor, recipe, argv, project, captures)
            except _Failed as failure:
                kept = self._keep(captures, descriptor, version, failure)
                return ScreenCheckResult(
                    ScreenCheckOutcome.FAIL, failure.reason, failure.step, kept
                )
            except _Unavailable as unavailable:
                return ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, str(unavailable))
            except _Cancelled:
                return ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, STOPPED)
            self._forget_kept(descriptor)
            return ScreenCheckResult(ScreenCheckOutcome.PASS)
        finally:
            try:
                for server in servers:
                    server.remove()
            finally:
                shutil.rmtree(run, ignore_errors=True)
                self._running_runs.discard(run)

    def _start(self, run: Path, servers: list[_Server], argv: list[str], project: Path) -> _Server:
        """A fresh server for each start: reusing a name straight after the old server was told
        to stop races its exit (`server exited unexpectedly`)."""
        server = _Server(self._tmux, f"{_SERVER_PREFIX}{secrets.token_hex(4)}", run, record=True)
        servers.append(server)
        with (run / _SERVERS).open("a", encoding="utf-8") as listed:
            listed.write(server.name + "\n")
        server.start(argv, project)
        return server

    def _steps(
        self,
        run: Path,
        servers: list[_Server],
        descriptor: ProviderDescriptor,
        recipe: ScreenCheck,
        argv: list[str],
        project: Path,
        captures: Path,
    ) -> None:
        server = self._start(run, servers, argv, project)
        self._open(server, captures, descriptor, recipe, "open")
        self._await(
            server,
            captures,
            "idle",
            self._idle_seconds,
            lambda capture, title: reads_idle(capture, title, descriptor, recipe),
            "never showed an empty composer",
        )
        for key in DRAFT_TEXT:
            if self._cancelled.is_set():
                raise _Cancelled
            server.tmux("send-keys", "-t", _SESSION, "-l", key)
            time.sleep(self._key_seconds)
        self._await(
            server,
            captures,
            "draft",
            self._step_seconds,
            lambda capture, _title: enter_refusal(capture, descriptor, DRAFT_TEXT) is None,
            "did not show the typed draft as one that may be sent",
        )
        if not recipe.shell_mode:
            return
        server.remove()
        server = self._start(run, servers, argv, project)
        self._open(server, captures, descriptor, recipe, "shell-open")
        self._await(
            server,
            captures,
            "shell-start",
            self._idle_seconds,
            lambda capture, title: reads_idle(capture, title, descriptor, recipe),
            "never showed an empty composer on its second start",
        )
        server.paste(SHELL_LINE)
        self._await(
            server,
            captures,
            "shell-paste",
            self._step_seconds,
            lambda capture, _title: shell_line_refusal(capture, descriptor, SHELL_LINE) is None,
            "did not show the pasted `!` line in shell mode",
        )

    def _open(
        self,
        server: _Server,
        captures: Path,
        descriptor: ProviderDescriptor,
        recipe: ScreenCheck,
        step: str,
    ) -> None:
        """Wait for the opening screen the recipe's keys answer, then press them, once each.

        A recipe with no opening keys does nothing here, as every agent did before Grok Build.
        The keys go only to an owner dialog other than the one standing in for idle -- the
        sign-in screen -- so the step proves the agent still opens on the screen they answer."""
        if not recipe.opening_keys:
            return
        self._await(
            server,
            captures,
            step,
            self._idle_seconds,
            lambda capture, _title: (
                owner_dialog(capture, descriptor) not in (None, recipe.idle_dialog)
            ),
            "never showed the opening screen its keys answer",
        )
        for key in recipe.opening_keys:
            if self._cancelled.is_set():
                raise _Cancelled
            server.tmux("send-keys", "-t", _SESSION, key)
            time.sleep(self._key_seconds)

    def _await(
        self,
        server: _Server,
        captures: Path,
        step: str,
        seconds: float,
        reads: Callable[[str, str], bool],
        failure: str,
    ) -> None:
        deadline = time.monotonic() + seconds
        while True:
            if self._cancelled.is_set():
                raise _Cancelled
            capture = server.tmux("capture-pane", "-p", "-e", "-t", _SESSION)
            title = server.tmux("display-message", "-p", "-t", _SESSION, "#{pane_title}")
            _save(captures, step, capture)
            if reads(capture, title.rstrip("\n")):
                return
            if server.tmux("display-message", "-p", "-t", _SESSION, "#{pane_dead}").strip() == "1":
                # Read again, scroll-back included: tmux 3.4 scrolls a dead pane's screen to draw
                # "Pane is dead" at its foot, which pushes the agent's last words off the screen
                # (measured 2026-12-06: `echo hi; sleep 0.3` left only the notice on screen).
                _save(
                    captures,
                    step,
                    server.tmux("capture-pane", "-p", "-e", "-S", "-", "-t", _SESSION),
                )
                raise _Failed(step, "the agent exited")
            if time.monotonic() >= deadline:
                raise _Failed(step, f"{failure} within {seconds:g} s")
            time.sleep(self._poll_seconds)

    def _kept(self, descriptor: ProviderDescriptor, version: str) -> Path:
        return self._root / f"{descriptor.profile_id}-{_SAFE_VERSION.sub('_', version)}"

    def _keep(
        self, captures: Path, descriptor: ProviderDescriptor, version: str, failure: _Failed
    ) -> Path | None:
        kept = self._kept(descriptor, version)
        try:
            shutil.rmtree(kept, ignore_errors=True)
            shutil.copytree(captures, kept)
            (kept / "result.txt").write_text(
                f"step: {failure.step}\nreason: {failure.reason}\n", encoding="utf-8"
            )
        except OSError:
            _LOG.exception("could not keep the screen-check captures in %s", kept)
            return None
        return kept

    def _forget_kept(self, descriptor: ProviderDescriptor) -> None:
        """A PASS retires the captures an earlier failure of this agent kept."""
        for kept in self._root.glob(f"{descriptor.profile_id}-*"):
            if kept.is_dir() and not kept.is_symlink():
                shutil.rmtree(kept, ignore_errors=True)

    def _sweep(self) -> None:
        """Remove what a check killed mid-run left: its servers, their sockets, its folder.

        A service stopped harder than its stop budget never reaches a check's `finally`. Only
        run folders under this root are swept, and only the servers they list, so a second
        checker on another root (a test beside the service) is never touched. A folder of a
        check this checker is running is never swept, nor one whose recorded owner is another
        process still running; one this process left behind is. An agent a killed check left
        running is killed if its recorded start time still matches."""
        for run in self._root.glob("run-*"):
            if run in self._running_runs or _owner_runs_elsewhere(run):
                continue
            _kill_recorded_agents(run)
            listed = run / _SERVERS
            names = listed.read_text(encoding="utf-8").split() if listed.is_file() else []
            for name in names:
                if name.startswith(_SERVER_PREFIX):
                    _Server(self._tmux, name, run).remove()
            shutil.rmtree(run, ignore_errors=True)
            _LOG.warning("removed a screen check left behind in %s", run)


class _Server:
    """A tmux server of the check's own, configured by nothing but `_TMUX_CONF`."""

    def __init__(self, tmux: str, name: str, run: Path, *, record: bool = False) -> None:
        self._tmux = tmux
        self.name = name
        self._run = run if record else None
        self._conf = run / "tmux.conf"
        self._agent: _AgentHandle | None = None
        # The client never inherits the caller's tmux: a `TMUX` variable would point it at the
        # server the caller runs in.
        self._environment = {
            key: value for key, value in os.environ.items() if key not in ("TMUX", "TMUX_PANE")
        }

    def tmux(self, *argv: str, data: str | None = None) -> str:
        try:
            completed = subprocess.run(
                [self._tmux, "-u", "-L", self.name, "-f", str(self._conf), *argv],
                input=data,
                capture_output=True,
                text=True,
                timeout=_TMUX_SECONDS,
                env=self._environment,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise _Unavailable(f"tmux {argv[0]} did not run: {error}") from error
        if completed.returncode != 0:
            raise _Unavailable(f"tmux {argv[0]} failed: {completed.stderr.strip()}")
        return completed.stdout

    def start(self, argv: list[str], project: Path) -> None:
        self.tmux(
            "new-session", "-d", "-s", _SESSION, "-x", str(_WIDTH), "-y", str(_HEIGHT),
            "-c", str(project), *argv,
        )  # fmt: skip
        try:
            pid = int(self.tmux("display-message", "-p", "#{pane_pid}").strip())
        except ValueError:
            _LOG.warning(
                "the screen-check server %s named no agent pid; it cannot be killed", self.name
            )
            return
        if self._run is not None:
            _record_agent(self._run, pid)
        agent = _AgentHandle.open(pid)
        if agent is None:
            return
        try:
            # Opened while tmux still holds that number as its live pane: the agent's, not a
            # later process's.
            held = self.tmux("display-message", "-p", "#{pane_pid} #{pane_dead}").split()
        except _Unavailable:
            agent.close()
            raise
        if held != [str(pid), "0"]:
            agent.close()
            return
        self._agent = agent

    def paste(self, text: str) -> None:
        buffer = "ra-screen-check"
        self.tmux("load-buffer", "-b", buffer, "-", data=text)
        self.tmux("paste-buffer", "-d", "-p", "-r", "-b", buffer, "-t", _SESSION)

    def remove(self) -> None:
        """Stop the server, wait for its agent to go, kill it if it ignored the hangup, and
        unlink the socket tmux 3.4 leaves.

        Ending its one session stops the server: tmux exits when no session is left. (The way
        `feature_probe` ends its own private server; this module names no command that could
        stop a server it was not given.)"""
        try:
            subprocess.run(
                [self._tmux, "-L", self.name, "kill-session", "-t", _SESSION],
                capture_output=True,
                timeout=_TMUX_SECONDS,
                env=self._environment,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            _LOG.exception("could not stop the screen-check tmux server %s", self.name)
        agent, self._agent = self._agent, None
        if agent is not None:
            try:
                if not agent.exited_within(_EXIT_SECONDS):
                    _LOG.warning("the screen-check agent %d ignored the hangup; killed", agent.pid)
                    agent.kill()
                    if not agent.exited_within(_EXIT_SECONDS):
                        _LOG.warning("the screen-check agent %d outlived its kill", agent.pid)
            finally:
                agent.close()
        _socket_path(self.name).unlink(missing_ok=True)


def _socket_path(name: str) -> Path:
    """Where tmux puts the socket of `-L name`: `$TMUX_TMPDIR/tmux-<uid>/name`, `/tmp` default."""
    return Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.getuid()}" / name


class _AgentHandle:
    """A check's agent, held so a signal reaches that process and never a later one given its
    number: a pidfd on Linux; elsewhere its start time, compared before the signal."""

    def __init__(self, pid: int, fd: int | None, started: str | None) -> None:
        self.pid = pid
        self._fd = fd
        self._started = started

    @classmethod
    def open(cls, pid: int) -> _AgentHandle | None:
        """A handle on the process `pid` names now; None if it has already gone."""
        fd = _pidfd_open(pid)
        if fd is not None:
            return cls(pid, fd, None)
        started = _started(pid)
        return None if started is None else cls(pid, None, started)

    def exited_within(self, seconds: float) -> bool:
        if self._fd is not None:
            poller = select.poll()
            poller.register(self._fd, select.POLLIN)
            return bool(poller.poll(seconds * 1000))
        deadline = time.monotonic() + seconds
        while _started(self.pid) == self._started:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)
        return True

    def kill(self) -> None:
        if self._fd is not None:
            _pidfd_kill(self._fd)
            return
        if _started(self.pid) != self._started:
            return
        try:
            os.kill(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


def _pidfd_open(pid: int) -> int | None:
    """A pidfd for `pid`, or None where the platform has none or the process has gone."""
    if not sys.platform.startswith("linux"):
        return None
    opener = getattr(os, "pidfd_open", None)
    if opener is not None:
        try:
            return opener(pid)
        except OSError:
            return None
    if platform.machine().lower() not in _PIDFD_MACHINES:
        return None
    fd = ctypes.CDLL(None, use_errno=True).syscall(
        _SYS_PIDFD_OPEN, ctypes.c_int(pid), ctypes.c_uint(0)
    )
    return None if fd < 0 else fd


def _pidfd_kill(fd: int) -> None:
    """SIGKILL through the pidfd; a process already gone is left alone."""
    sender = getattr(signal, "pidfd_send_signal", None)
    if sender is not None:
        try:
            sender(fd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        return
    ctypes.CDLL(None, use_errno=True).syscall(
        _SYS_PIDFD_SEND_SIGNAL,
        ctypes.c_int(fd),
        ctypes.c_int(signal.SIGKILL),
        None,
        ctypes.c_uint(0),
    )


def _started(pid: int) -> str | None:
    """When `pid` started, telling it from a later process given the same number; None once it
    has exited (a zombie included)."""
    if sys.platform.startswith("linux"):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
            fields = stat.rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            return None
        # After the command come field 3 (the state) onwards; field 22 is the start time.
        return None if fields[0] == "Z" else fields[19]
    try:
        completed = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=_TMUX_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout.strip() or None


def _write_owner(run: Path, pid: int) -> None:
    (run / _OWNER).write_text(json.dumps({"pid": pid, "started": _started(pid)}), encoding="utf-8")


def _owner_runs_elsewhere(run: Path) -> bool:
    """Whether `run` names as its owner another process that still runs. A folder naming none
    (left by an older version), or naming this process, is a leftover."""
    try:
        owner = json.loads((run / _OWNER).read_text(encoding="utf-8"))
        pid, started = int(owner["pid"]), owner["started"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return pid != os.getpid() and started is not None and _started(pid) == started


def _record_agent(run: Path, pid: int) -> None:
    started = _started(pid)
    if started is not None:
        with (run / _AGENTS).open("a", encoding="utf-8") as agents:
            agents.write(f"{pid} {started}\n")


def _kill_recorded_agents(run: Path) -> None:
    """SIGKILL each agent `run` recorded whose start time still matches: a number since given
    to another process is never signalled."""
    try:
        lines = (run / _AGENTS).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    for line in lines:
        pid_text, _, started = line.partition(" ")
        try:
            pid = int(pid_text)
        except ValueError:
            continue
        if started and _started(pid) == started:
            _LOG.warning("killing the screen-check agent %d a stopped check left running", pid)
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def _fill(text: str, home: Path, project: Path) -> str:
    return text.replace("{home}", str(home)).replace("{project}", str(project))


def _write_files(recipe: ScreenCheck, home: Path, project: Path) -> None:
    for relative, contents in recipe.files.items():
        path = (home / relative).resolve()
        if not path.is_relative_to(home.resolve()):
            raise ValueError(f"a screen-check file outside its home: {relative}")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(_fill(contents, home, project), encoding="utf-8")
        path.chmod(0o600)


def _agent_argv(recipe: ScreenCheck, executable: Path, home: Path, project: Path) -> list[str]:
    """`env -i` and only what the agent needs: its folders all point into the throwaway home."""
    path = os.pathsep.join([str(executable.parent), os.environ.get("PATH", os.defpath)])
    environment = {
        "PATH": path,
        "TERM": "xterm-256color",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        **{name: _fill(value, home, project) for name, value in recipe.environment.items()},
    }
    return [
        "env",
        "-i",
        *(f"{name}={value}" for name, value in environment.items()),
        str(executable),
        *(_fill(argument, home, project) for argument in recipe.arguments),
    ]


def reads_idle(
    capture: str, title: str, descriptor: ProviderDescriptor, recipe: ScreenCheck
) -> bool:
    """An empty composer with no dialog and no turn -- or, where the recipe names one, a screen
    that reads exactly that once the dialog's own line is taken away (Grok Build's signed-out
    notice). The dialog alone, or with any other dialog or a running turn, never reads idle."""
    if classify(capture, descriptor, title) is PaneState.IDLE:
        return True
    dialog = recipe.idle_dialog
    if dialog is None or owner_dialog(capture, descriptor) != dialog:
        return False
    without = "\n".join(
        line for line in capture.split("\n") if not re.search(dialog.marker, unstyled(line))
    )
    return classify(without, descriptor, title) is PaneState.IDLE


def _save(captures: Path, step: str, capture: str) -> None:
    """The step's last screen, styled (what the patterns read) and plain (what the owner reads)."""
    (captures / f"{step}.ansi").write_text(capture, encoding="utf-8")
    (captures / f"{step}.txt").write_text(unstyled(capture), encoding="utf-8")


#: The version number in a `--version` line: `codex-cli 0.174.0`, `2.1.337 (Claude Code)`.
_VERSION_NUMBER = re.compile(r"\d+(?:\.\d+)+[\w.+-]*")


def installed_agents(
    resolve: Callable[[str], Path | None],
    *,
    run_version: Callable[[tuple[str, ...]], str] | None = None,
) -> dict[str, InstalledAgent]:
    """Each curated agent found by `resolve`, with the version number its `--version` prints.

    Blocking (each probe is bounded at 5 s); an agent not found, or whose version cannot be
    read, is left out, and so is not checked."""
    found: dict[str, InstalledAgent] = {}
    for definition in closed_profiles():
        executable = resolve(definition.executable)
        if executable is None:
            continue
        (probed,) = probe_profiles(
            (definition,), resolve=lambda _name, path=executable: path, run_version=run_version
        )
        if probed.version is not None:
            number = _VERSION_NUMBER.search(probed.version)
            version = probed.version if number is None else number.group(0)
            found[str(definition.profile_id)] = InstalledAgent(executable, version, probed.version)
    return found


class JsonScreenCheckLedger:
    """`ports.screen_check.ScreenCheckLedger` in one JSON file, written whole and replaced."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> Mapping[str, ScreenCheckRecord]:
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
            return {
                profile: ScreenCheckRecord(
                    profile=profile,
                    agent_version=entry["agent_version"],
                    remote_agents_version=entry["remote_agents_version"],
                    outcome=ScreenCheckOutcome(entry["outcome"]),
                    checked_at=datetime.fromisoformat(entry["checked_at"]),
                    reason=entry.get("reason"),
                    step=entry.get("step"),
                    captures=entry.get("captures"),
                    agent_name=entry.get("agent_name"),
                )
                for profile, entry in document.items()
            }
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # Unreadable is the same as empty: every agent is checked again, which is the safe
            # side of a lost record.
            _LOG.warning("the screen-check record %s is unreadable; starting afresh", self._path)
            return {}

    def write(self, record: ScreenCheckRecord) -> None:
        records = dict(self.read())
        records[record.profile] = record
        document = {
            profile: {
                "agent_version": entry.agent_version,
                "remote_agents_version": entry.remote_agents_version,
                "outcome": entry.outcome.value,
                "checked_at": entry.checked_at.isoformat(),
                "reason": entry.reason,
                "step": entry.step,
                "captures": entry.captures,
                "agent_name": entry.agent_name,
            }
            for profile, entry in records.items()
        }
        self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = self._path.with_name(f".{self._path.name}.{secrets.token_hex(4)}")
        try:
            temporary.write_text(json.dumps(document, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(temporary, self._path)
        finally:
            temporary.unlink(missing_ok=True)
