"""Antigravity's Remote Control for this computer: its own daemon, by its own three commands.

While that daemon runs, whoever is signed in to the owner's Google account can open a folder on this
computer and start work in it (`docs/acceptance-agy-remote-control.md`). This module turns it on and
off and says which it is.

**Three commands and no other** (`_COMMANDS`), each a fixed argv, with no shell, a time limit and a
plain environment. The address of the user's bus is added, because without it the program cannot ask
systemd and the state cannot be read.

**Only the measured first line is a state.** `status` exits 0 whatever it found, so any other first
line is unknown, never off. On starts the daemon only from a reading of off: a second start restarts
a running one, and each start can resume conversations that were cut off. Off runs `stop` whatever
the state is, because an owner who turns this off means it, and with no daemon it does nothing.

**One change at a time on this computer.** The bot and the console are two processes. Two presses of
on would both read off and both start. An off beside an on would read off just before the start
lands. So a change holds a lock file from its first command to its last reading. It is taken on the
thread that runs the commands, because a cancelled press does not stop that thread. Where the file
cannot be opened, on is refused and off still runs.

**A cancelled on starts nothing more.** The surface that asked is gone, so nobody would say that
this computer was opened. Once the start itself runs it is let through. The service that is stopped
waits for the thread, so the time limits below add up to less than its stop budget.

**Down and still set to start is unknown too.** `status` reads inactive for a daemon that died or
was stopped by hand while its unit is enabled, and it then comes back at the next login. So the link
that enables the unit is looked for. This is read from the unit and was not seen to happen. Whether
`stop` clears the link there was not measured either, so where it is still there the owner is told
the command that does. systemd only: what another system would start again is not known here.

**A change that was accepted and cannot be seen is unknown.** After a start, "off" is not believed
either: the unit was just enabled and comes back by itself.

**What the program prints is private** (DEC-037): the account's address and a link that opens this
computer. The instance name is the one thing taken from it. A failure is told in words written here,
nothing is logged, and no exception that carries the output leaves this module.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import MappingProxyType

from remote_agents.adapters.agents.executables import resolve_profile_executable
from remote_agents.adapters.agents.usage_command import (
    MAX_OUTPUT_BYTES,
    Runner,
    plain_environment,
    run_bounded,
)
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    PairingCode,
    RemoteControlState,
)
from remote_agents.ports.host_remote_control import HostRemoteControlSpec
from remote_agents.ports.provider_errors import ProviderUnavailable

#: `--session` is the form that was measured. It enables a unit of the user's own systemd, which
#: starts the daemon again at each login until `stop` removes it.
_COMMANDS = MappingProxyType(
    {
        "status": ("remote-control", "status"),
        "start": ("remote-control", "start", "--session"),
        "stop": ("remote-control", "stop"),
    }
)

#: Measured at 0.3 s for `status`, 1.3 s for a start and 1.0 s for a stop.
_STATUS_SECONDS = 3.0
_CHANGE_SECONDS = 10.0

#: How long a change waits for the one before it: two whole changes as they were measured.
_TURN_SECONDS = 5.0
#: Off waits longer: what it waits for may be a slow start, which it is there to end.
_OFF_TURN_SECONDS = 9.0
_TURN_POLL_SECONDS = 0.02

_IN_THIS_PROCESS = threading.Lock()

_BUS = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")

_STATES = MappingProxyType(
    {
        b"Daemon status: active": HostConnection.CONNECTED,
        b"Daemon status: inactive": HostConnection.DISABLED,
    }
)

#: What `start` leaves and `stop` removes, under the owner's home, while the unit is enabled.
_ENABLED = Path(".config/systemd/user/default.target.wants/antigravity-cli-daemon.service")

_NAME_STARTS, _NAME_ENDS = "Instance name: ", " (find it at "
_LONGEST_NAME = 100

_SIGNED_OUT = b"not signed in"

_NOTHING_STARTED = "Nothing was started."
_MAY_BE_ON = "It was started and may be on."
_MAY_STILL_BE_ON = "It may still be on."


class _Failed(Exception):
    """The program gave no answer to use. It carries this project's words and none of its own."""


class AgyRemoteControl:
    """Read, start and stop the daemon that makes this computer reachable from Antigravity."""

    def __init__(
        self,
        *,
        home: Path | None = None,
        locate: Callable[[], str | None] | None = None,
        run: Runner | None = None,
        lock: Path | None = None,
    ) -> None:
        self._home = home if home is not None else Path.home()
        self._locate = locate if locate is not None else self._launched
        self._run = run if run is not None else run_bounded
        self._lock = lock

    async def status(self) -> HostRemoteControlStatus:
        return await asyncio.to_thread(self._status)

    async def set_state(self, desired: RemoteControlState) -> HostRemoteControlStatus:
        if desired is RemoteControlState.ACTIVE:
            gone = threading.Event()
            try:
                return await asyncio.to_thread(
                    self._in_turn, lambda: self._turn_on(gone), alone=True
                )
            except asyncio.CancelledError:
                gone.set()
                raise
        if desired is RemoteControlState.INACTIVE:
            return await asyncio.to_thread(self._in_turn, self._turn_off, alone=False)
        raise ValueError(f"{desired!r} is not a direction to set")

    async def pair(self) -> PairingCode:
        raise ProviderUnavailable("Antigravity's Remote Control has no pairing code")

    def _launched(self) -> str | None:
        found = resolve_profile_executable("agy", self._home)
        return str(found) if found is not None else None

    def _in_turn(
        self, change: Callable[[], HostRemoteControlStatus], *, alone: bool
    ) -> HostRemoteControlStatus:
        """Run `change` in its turn. `alone` refuses it where the lock file cannot be opened."""
        try:
            with _alone(self._lock, _TURN_SECONDS if alone else _OFF_TURN_SECONDS) as sure:
                if alone and not sure:
                    return _unknown(f"The lock file could not be opened. {_NOTHING_STARTED}")
                return change()
        except _Failed as failed:
            return _unknown(str(failed))

    def _status(self) -> HostRemoteControlStatus:
        try:
            code, out, _err = self._ask(
                "status", _STATUS_SECONDS, late="It did not answer in time."
            )
        except _Failed as failed:
            return _unknown(str(failed))
        if code != 0:
            return _unknown("`agy remote-control status` failed.")
        first, _newline, rest = out.partition(b"\n")
        connection = _STATES.get(first)
        if connection is None or len(out) > MAX_OUTPUT_BYTES:
            return _unknown("It answered something this version does not know.")
        if connection is HostConnection.DISABLED and self._set_to_start():
            return _unknown("It is not running now, and starts again at the next login.")
        return HostRemoteControlStatus.observed(connection, server_name=_name(rest))

    def _turn_on(self, gone: threading.Event) -> HostRemoteControlStatus:
        if gone.is_set():
            return _unknown(_NOTHING_STARTED)
        before = self._status()
        if before.connection is HostConnection.CONNECTED:
            return before
        if before.connection is not HostConnection.DISABLED:
            return _unknown(f"{before.reason} {_NOTHING_STARTED}")
        if gone.is_set():
            return _unknown(_NOTHING_STARTED)
        code, out, err = self._ask(
            "start", _CHANGE_SECONDS, late="It did not answer in time and may have started."
        )
        if code != 0:
            if _SIGNED_OUT in out or _SIGNED_OUT in err:
                return _unknown("Antigravity has no login here. Sign in with `agy` first.")
            return _unknown("`agy remote-control start` failed. It may be on all the same.")
        after = self._status()
        if after.connection is HostConnection.CONNECTED:
            return after
        return _unknown(f"{after.reason or 'It does not say that it is on.'} {_MAY_BE_ON}")

    def _turn_off(self) -> HostRemoteControlStatus:
        try:
            code, _out, _err = self._ask("stop", _CHANGE_SECONDS, late="It did not answer in time.")
        except _Failed as failed:
            return _unknown(f"{failed} {_MAY_STILL_BE_ON}")
        if code != 0:
            return _unknown(f"`agy remote-control stop` failed. {_MAY_STILL_BE_ON}")
        after = self._status()
        if after.connection is not HostConnection.UNREACHABLE:
            return after
        if self._set_to_start():
            return _unknown(
                "It is still set to start at the next login. To end that, run "
                f"`systemctl --user disable {_ENABLED.name}`."
            )
        return _unknown(f"{after.reason} {_MAY_STILL_BE_ON}")

    def _set_to_start(self) -> bool:
        return os.path.lexists(self._home / _ENABLED)

    def _ask(self, verb: str, seconds: float, *, late: str) -> tuple[int, bytes, bytes]:
        """One command's exit status and output, or `_Failed`, raised outside each `except` so
        that no exception holding the output is chained to it."""
        program = self._locate()
        if program is None:
            raise _Failed("`agy` was not found on this computer.")
        try:
            return self._run((program, *_COMMANDS[verb]), seconds, self._environment())
        except subprocess.TimeoutExpired:
            problem = late
        except (OSError, subprocess.SubprocessError):
            problem = "`agy` could not be run."
        raise _Failed(problem)

    def _environment(self) -> dict[str, str]:
        given = plain_environment(self._home)
        return given | {name: os.environ[name] for name in _BUS if os.environ.get(name)}


@contextlib.contextmanager
def _alone(path: Path | None, patience: float) -> Iterator[bool]:
    """Hold this process's lock and then the file's, or raise `_Failed` after `patience`.

    It gives False where there is a file to hold and it cannot be opened."""
    deadline = time.monotonic() + patience
    busy = "Another change is still running. Nothing was changed."
    if not _IN_THIS_PROCESS.acquire(timeout=patience):
        raise _Failed(busy)
    try:
        descriptor = _opened(path)
        try:
            while descriptor is not None and not _locked(descriptor):
                if time.monotonic() >= deadline:
                    raise _Failed(busy)
                time.sleep(_TURN_POLL_SECONDS)
            yield path is None or descriptor is not None
        finally:
            if descriptor is not None:
                os.close(descriptor)
    finally:
        _IN_THIS_PROCESS.release()


def _opened(path: Path | None) -> int | None:
    if path is None:
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # O_NOFOLLOW: a link planted at the lock's name is refused, not followed.
        return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        return None


def _locked(descriptor: int) -> bool:
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _unknown(reason: str) -> HostRemoteControlStatus:
    return HostRemoteControlStatus.observed(
        HostConnection.UNREACHABLE, server_name=None, reason=reason
    )


def _name(output: bytes) -> str | None:
    """The instance name, or None where its line has another shape than the measured one: the rest
    of that line is a link that opens this computer."""
    for line in output.decode("utf-8", errors="replace").splitlines():
        if line.startswith(_NAME_STARTS):
            name, ends, _link = line.removeprefix(_NAME_STARTS).partition(_NAME_ENDS)
            plain = name.isprintable() and not {"/", "@"} & set(name)
            return name if ends and plain and 0 < len(name) <= _LONGEST_NAME else None
    return None


def host_remote_control(
    *, home: Path | None = None, lock: Path | None = None
) -> HostRemoteControlSpec:
    """Antigravity's switch for this computer, in the words both surfaces draw (DEC-167).

    The owner asked for the three warnings, before the press and in its result: old work can go on,
    it uses quota, and a restart does not end it (OD-44). "Off" does not say that this computer
    cannot be reached, because a session that was started connected has a connection of its own.
    """
    return HostRemoteControlSpec(
        control=AgyRemoteControl(home=home, lock=lock),
        title="Antigravity Remote Control",
        row="Antigravity · this computer",
        summary="Antigravity's, while on, opens this whole computer to your Google account.",
        cautions=MappingProxyType(
            {
                RemoteControlState.ACTIVE: (
                    "Turning it on lets whoever is signed in to your Google account open any "
                    "folder on this computer and start Antigravity in it. It can also resume "
                    "conversations that were cut off, which may run commands and use quota. It "
                    "stays on after a restart, until you turn it off."
                ),
                RemoteControlState.INACTIVE: (
                    "Turning it off ends the work that was started from Antigravity's app or "
                    "website. Antigravity sessions running here go on, and one that was started "
                    "connected may stay reachable."
                ),
            }
        ),
        explanations=MappingProxyType(
            {
                HostConnection.CONNECTED: (
                    "Whoever is signed in to your Google account can reach this computer from "
                    "Antigravity's app or website until you turn this off; a restart does not end "
                    "it. Old conversations that were cut off may go on by themselves and use "
                    "quota. Conversations started there are not shown or managed here."
                ),
                HostConnection.DISABLED: (
                    "Antigravity's own connection for this computer is off. Antigravity sessions "
                    "running here go on, and one that was started connected may stay reachable."
                ),
                HostConnection.UNREACHABLE: "Nothing could be read, so it may be on.",
            }
        ),
    )
