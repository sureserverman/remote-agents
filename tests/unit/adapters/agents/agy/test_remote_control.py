"""Antigravity's Remote Control for this computer: three fixed commands and what they mean.

The program is a stand-in that answers as the real one was measured to
(`docs/acceptance-agy-remote-control.md`) and keeps the commands it was given.
"""

from __future__ import annotations

import asyncio
import fcntl
import subprocess
import time
from pathlib import Path

import pytest

from remote_agents.adapters.agents.agy import remote_control
from remote_agents.adapters.agents.agy.remote_control import AgyRemoteControl
from remote_agents.domain.remote_control import HostConnection, RemoteControlState
from remote_agents.ports.provider_errors import ProviderUnavailable

FIXTURES = Path(__file__).resolve().parents[4] / "provider_contract" / "fixtures" / "agy"
PROGRAM = "/opt/example/agy"
NAME = "example-host-quiet-river"
ACCOUNT, LINK = "someone@example.com", "https://antigravity.google.com/r/abc123"

STATUS, START, STOP = ("status",), ("start", "--session"), ("stop",)
PRINTED = f"{ACCOUNT} {LINK}".encode()


def _saved(state: str) -> bytes:
    text = (FIXTURES / f"remote_control_status_{state}.txt").read_text(encoding="utf-8")
    return text.replace("<link>", LINK).replace("<account>", ACCOUNT).encode()


class Program:
    """`agy`, as measured: `start` turns the daemon on and `stop` turns it off.

    `status` replaces every reading's output; `fails` and `late` name the commands that exit 1 or
    never answer. `deaf` names those that exit 0 and change nothing. `then` is what every command
    after the first change does instead: `fails` or `late`. Each command takes `slow` seconds.
    """

    def __init__(
        self,
        *,
        on=False,
        status=None,
        fails=(),
        late=(),
        signed_out=False,
        deaf=(),
        then=None,
        slow=0.0,
    ) -> None:
        self.on, self.status = on, status
        self.fails, self.late, self.signed_out = fails, late, signed_out
        self.deaf, self.then, self.slow = deaf, then, slow
        self.ran: list[tuple[str, ...]] = []
        self.limits: list[float] = []

    def __call__(self, argv, timeout, env):
        assert argv[:2] == (PROGRAM, "remote-control")
        verb = argv[2:]
        self.ran.append(verb)
        self.limits.append(timeout)
        time.sleep(self.slow)
        changed = {START, STOP} & set(self.ran[:-1])
        if verb in self.late or (changed and self.then == "late"):
            raise subprocess.TimeoutExpired(argv, timeout, output=PRINTED, stderr=PRINTED)
        if verb in self.fails or (changed and self.then == "fails"):
            return 1, PRINTED, PRINTED
        if verb in self.deaf:
            return 0, PRINTED, b""
        if verb == START:
            if self.signed_out:
                return 1, b"", b"Error: not signed in: run `agy`, sign in, then run it again\n"
            self.on = True
        elif verb == STOP:
            self.on = False
        elif self.status is not None:
            return 0, self.status, b""
        else:
            return 0, _saved("active" if self.on else "inactive"), b"Check logs with: journalctl\n"
        return 0, PRINTED, b""


#: No test reads the real home: there the owner's own daemon may be set to start.
NO_HOME = Path("/nonexistent/home")


def _control(
    program: Program, *, installed: bool = True, lock=None, home: Path = NO_HOME
) -> AgyRemoteControl:
    return AgyRemoteControl(
        run=program, locate=lambda: PROGRAM if installed else None, lock=lock, home=home
    )


def _says_nothing_private(status) -> None:
    for private in (ACCOUNT, LINK, "antigravity.google", "@"):
        assert private not in repr(status)


def _unknown(status, *words: str) -> None:
    assert status.connection is HostConnection.UNREACHABLE
    assert status.state is RemoteControlState.UNKNOWN
    assert status.reason
    for word in words:
        assert word in status.reason, status.reason
    _says_nothing_private(status)


# --- status ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("on", "expected"), [(False, HostConnection.DISABLED), (True, HostConnection.CONNECTED)]
)
async def test_a_known_first_line_is_its_state(on, expected) -> None:
    program = Program(on=on)
    status = await _control(program).status()
    assert (status.connection, status.server_name, status.reason) == (expected, NAME, None)
    assert program.ran == [STATUS]
    _says_nothing_private(status)


@pytest.mark.parametrize(
    "output",
    [
        _saved("no_systemd"),
        b"",
        b"Daemon status: failed\nDaemon status: active\n",
        b"Daemon status: activating\n",
        b"Daemon status: inactive (dead)\n",
        b"\nDaemon status: active\n",
        b"daemon status: active\n",
        b"\xff\xfe\n",
        b"Daemon status: active\n" + b"x" * 1_000_000,
    ],
)
async def test_any_other_first_line_is_unknown(output) -> None:
    _unknown(await _control(Program(status=output)).status(), "does not know")


async def test_a_failed_status_is_unknown_and_quotes_nothing() -> None:
    _unknown(await _control(Program(on=True, fails=(STATUS,))).status(), "failed")


async def test_a_late_status_is_unknown() -> None:
    _unknown(await _control(Program(on=True, late=(STATUS,))).status(), "in time")


async def test_a_missing_program_is_unknown_and_runs_nothing() -> None:
    program = Program()
    _unknown(await _control(program, installed=False).status(), "agy", "not found")
    assert program.ran == []


async def test_a_program_that_cannot_be_run_is_unknown() -> None:
    def refuse(argv, timeout, env):
        raise PermissionError(PRINTED.decode())

    status = await AgyRemoteControl(run=refuse, locate=lambda: PROGRAM).status()
    _unknown(status, "could not be run")


async def test_a_signed_out_status_reads_off() -> None:
    status = await _control(Program(signed_out=True)).status()
    assert status.connection is HostConnection.DISABLED


@pytest.mark.parametrize(
    "line",
    [
        f"Instance name: {NAME} {LINK}",
        f"Instance name: {LINK} (find it at {LINK})",
        f"Instance name: {ACCOUNT} (find it at {LINK})",
        "Instance name:  (find it at x)",
        f"Instance name: a\x1b[2Jb (find it at {LINK})",
        f"Instance name: {'n' * 200} (find it at {LINK})",
        "Something else",
    ],
)
async def test_a_name_line_in_another_shape_gives_no_name(line) -> None:
    program = Program(status=f"Daemon status: active\n{line}\n".encode())
    status = await _control(program).status()
    assert (status.connection, status.server_name) == (HostConnection.CONNECTED, None)
    _says_nothing_private(status)


# --- on ----------------------------------------------------------------------------------


async def test_on_from_off_starts_once_for_this_login_and_reads_again() -> None:
    program = Program()
    status = await _control(program).set_state(RemoteControlState.ACTIVE)
    assert status.connection is HostConnection.CONNECTED
    assert program.ran == [STATUS, START, STATUS]


async def test_on_when_on_starts_nothing() -> None:
    program = Program(on=True)
    status = await _control(program).set_state(RemoteControlState.ACTIVE)
    assert status.connection is HostConnection.CONNECTED
    assert program.ran == [STATUS]


@pytest.mark.parametrize(
    "program",
    [
        Program(status=_saved("no_systemd")),
        Program(fails=(STATUS,)),
        Program(late=(STATUS,)),
    ],
)
async def test_on_from_an_unknown_reading_starts_nothing(program) -> None:
    status = await _control(program).set_state(RemoteControlState.ACTIVE)
    _unknown(status, "Nothing was started")
    assert program.ran == [STATUS]


async def test_a_failed_start_is_unknown_and_not_tried_again() -> None:
    program = Program(fails=(START,))
    status = await _control(program).set_state(RemoteControlState.ACTIVE)
    _unknown(status, "failed", "may be on")
    assert program.ran == [STATUS, START]


def _set_to_start(home: Path) -> Path:
    """The link that `start` was measured to leave, here to a unit that is not there."""
    wants = home / ".config" / "systemd" / "user" / "default.target.wants"
    wants.mkdir(parents=True)
    link = wants / "antigravity-cli-daemon.service"
    link.symlink_to(home / "gone.service")
    return link


async def test_one_that_is_down_and_set_to_start_again_is_not_off(tmp_path) -> None:
    """It died, or was stopped by hand: `status` reads inactive, and the next login starts it."""
    link = _set_to_start(tmp_path)
    program = Program()
    control = _control(program, home=tmp_path)
    _unknown(await control.status(), "not running", "starts again")
    _unknown(await control.set_state(RemoteControlState.ACTIVE), "Nothing was started")
    assert START not in program.ran
    _unknown(await control.set_state(RemoteControlState.INACTIVE), "systemctl --user disable")
    link.unlink()  # as a stop was measured to do beside a running daemon
    status = await control.set_state(RemoteControlState.INACTIVE)
    assert status.connection is HostConnection.DISABLED
    assert STOP in program.ran


async def test_one_that_runs_and_is_set_to_start_again_is_on(tmp_path) -> None:
    _set_to_start(tmp_path)
    status = await _control(Program(on=True), home=tmp_path).status()
    assert status.connection is HostConnection.CONNECTED


async def test_a_late_start_says_it_may_have_started() -> None:
    program = Program(late=(START,))
    _unknown(await _control(program).set_state(RemoteControlState.ACTIVE), "may have started")
    assert program.ran == [STATUS, START]


async def test_on_with_no_program_starts_nothing() -> None:
    program = Program()
    status = await _control(program, installed=False).set_state(RemoteControlState.ACTIVE)
    _unknown(status, "agy", "not found")
    assert program.ran == []


async def test_a_start_with_no_login_says_to_sign_in() -> None:
    program = Program(signed_out=True)
    _unknown(await _control(program).set_state(RemoteControlState.ACTIVE), "Sign in")
    assert program.ran == [STATUS, START]


# --- off ---------------------------------------------------------------------------------


@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("signed_out", [False, True])
async def test_off_stops_once_and_reads_again(on, signed_out) -> None:
    program = Program(on=on, signed_out=signed_out)
    status = await _control(program).set_state(RemoteControlState.INACTIVE)
    assert status.connection is HostConnection.DISABLED
    assert program.ran == [STOP, STATUS]


async def test_off_stops_even_where_the_state_cannot_be_read() -> None:
    program = Program(status=_saved("no_systemd"))
    _unknown(await _control(program).set_state(RemoteControlState.INACTIVE), "does not know")
    assert program.ran == [STOP, STATUS]


async def test_a_failed_stop_is_unknown() -> None:
    program = Program(on=True, fails=(STOP,))
    _unknown(await _control(program).set_state(RemoteControlState.INACTIVE), "failed")
    assert program.ran == [STOP]


async def test_a_late_stop_says_it_may_still_be_on() -> None:
    program = Program(on=True, late=(STOP,))
    _unknown(await _control(program).set_state(RemoteControlState.INACTIVE), "may still be on")
    assert program.ran == [STOP]


async def test_off_with_no_program_is_unknown() -> None:
    program = Program(on=True)
    status = await _control(program, installed=False).set_state(RemoteControlState.INACTIVE)
    _unknown(status, "agy", "not found", "may still be on")
    assert program.ran == []


# --- a change whose result is not what was asked -----------------------------------------------


@pytest.mark.parametrize("then", ["fails", "late"])
async def test_an_accepted_start_that_cannot_be_read_says_it_may_be_on(then) -> None:
    program = Program(then=then)
    _unknown(await _control(program).set_state(RemoteControlState.ACTIVE), "started", "may be on")
    assert program.ran == [STATUS, START, STATUS]


async def test_an_accepted_start_that_still_reads_off_is_not_off() -> None:
    """The unit was just enabled and restarts by itself, so "off" is not known."""
    program = Program(deaf=(START,))
    _unknown(await _control(program).set_state(RemoteControlState.ACTIVE), "started", "may be on")
    assert program.ran == [STATUS, START, STATUS]


@pytest.mark.parametrize("then", ["fails", "late"])
async def test_an_accepted_stop_that_cannot_be_read_says_it_may_still_be_on(then) -> None:
    program = Program(on=True, then=then)
    _unknown(await _control(program).set_state(RemoteControlState.INACTIVE), "may still be on")


async def test_an_accepted_stop_that_still_reads_on_is_on() -> None:
    program = Program(on=True, deaf=(STOP,))
    status = await _control(program).set_state(RemoteControlState.INACTIVE)
    assert status.connection is HostConnection.CONNECTED


# --- two changes at once: the bot and the console are two processes --------------------------


@pytest.mark.parametrize("where", ["one process", "two processes"])
async def test_two_presses_of_on_start_once(tmp_path, monkeypatch, where) -> None:
    program = Program(slow=0.05)
    lock = tmp_path / "agy.lock"
    if where == "two processes":
        _without_the_lock_of_this_process(monkeypatch)
    readings = await asyncio.gather(
        *(_control(program, lock=lock).set_state(RemoteControlState.ACTIVE) for _ in range(2))
    )
    assert program.ran.count(START) == 1
    assert {r.connection for r in readings} == {HostConnection.CONNECTED}


async def test_with_no_lock_file_only_off_runs(tmp_path) -> None:
    """The other process could then start it too, so on is refused; off is always safe."""
    program = Program(on=True)
    (tmp_path / "file").write_text("")
    control = _control(program, lock=tmp_path / "file" / "agy.lock")
    _unknown(await control.set_state(RemoteControlState.ACTIVE), "Nothing was started")
    assert program.ran == []
    status = await control.set_state(RemoteControlState.INACTIVE)
    assert status.connection is HostConnection.DISABLED


@pytest.mark.parametrize(
    ("desired", "ran"),
    [(RemoteControlState.ACTIVE, []), (RemoteControlState.INACTIVE, [STOP, STATUS])],
)
async def test_a_press_cancelled_while_it_waits_starts_nothing_and_still_stops(
    tmp_path, desired, ran
) -> None:
    """The bot or the console that asked is gone, so nobody would say that it went on."""
    program, lock = Program(), tmp_path / "agy.lock"
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        waiting = asyncio.create_task(_control(program, lock=lock).set_state(desired))
        await asyncio.sleep(0.1)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
    await asyncio.sleep(0.2)
    assert program.ran == ran


async def test_a_press_cancelled_during_its_first_reading_starts_nothing(tmp_path) -> None:
    program = Program(slow=0.1)
    pressing = asyncio.create_task(
        _control(program, lock=tmp_path / "agy.lock").set_state(RemoteControlState.ACTIVE)
    )
    while not program.ran:
        await asyncio.sleep(0.005)
    pressing.cancel()
    await asyncio.sleep(0.3)
    assert program.ran == [STATUS]


def test_the_longest_change_ends_within_the_services_stop_budget() -> None:
    """A thread cannot be cancelled: the service that is stopped waits for it, for 30 s at most."""
    status, change = remote_control._STATUS_SECONDS, remote_control._CHANGE_SECONDS
    on = remote_control._TURN_SECONDS + status + change + status
    off = remote_control._OFF_TURN_SECONDS + change + status
    assert max(on, off) < 25


async def test_off_waits_for_a_start_under_way_and_ends_it(tmp_path) -> None:
    program = Program(slow=0.05)
    lock = tmp_path / "agy.lock"
    turning_on = asyncio.create_task(
        _control(program, lock=lock).set_state(RemoteControlState.ACTIVE)
    )
    while not program.ran:
        await asyncio.sleep(0.005)
    status = await _control(program, lock=lock).set_state(RemoteControlState.INACTIVE)
    await turning_on
    assert program.ran == [STATUS, START, STATUS, STOP, STATUS]
    assert status.connection is HostConnection.DISABLED and not program.on


async def test_a_cancelled_press_still_keeps_the_next_one_out(tmp_path) -> None:
    program = Program(slow=0.05)
    control = _control(program, lock=tmp_path / "agy.lock")
    first = asyncio.create_task(control.set_state(RemoteControlState.ACTIVE))
    while START not in program.ran:
        await asyncio.sleep(0.005)
    first.cancel()
    status = await control.set_state(RemoteControlState.ACTIVE)
    assert status.connection is HostConnection.CONNECTED
    assert program.ran.count(START) == 1


async def test_off_waits_longer_for_its_turn_than_on(tmp_path, monkeypatch) -> None:
    """The change before it may be a slow start, which off is there to end."""
    monkeypatch.setattr(remote_control, "_TURN_SECONDS", 0.05)
    program, lock = Program(on=True), tmp_path / "agy.lock"
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        control = _control(program, lock=lock)
        turning_off = asyncio.create_task(control.set_state(RemoteControlState.INACTIVE))
        await asyncio.sleep(0.3)
    assert (await turning_off).connection is HostConnection.DISABLED


@pytest.mark.parametrize("desired", [RemoteControlState.ACTIVE, RemoteControlState.INACTIVE])
async def test_a_change_that_never_gets_its_turn_runs_nothing(
    tmp_path, monkeypatch, desired
) -> None:
    monkeypatch.setattr(remote_control, "_TURN_SECONDS", 0.05)
    monkeypatch.setattr(remote_control, "_OFF_TURN_SECONDS", 0.05, raising=False)
    program, lock = Program(), tmp_path / "agy.lock"
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        _unknown(await _control(program, lock=lock).set_state(desired), "Nothing was changed")
    assert program.ran == []


def _without_the_lock_of_this_process(monkeypatch) -> None:
    """Each control gets a lock of its own for this process, so only the file keeps them apart."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    monkeypatch.setattr(
        remote_control,
        "_IN_THIS_PROCESS",
        SimpleNamespace(acquire=lambda timeout: True, release=nullcontext),
    )


# --- the rest ----------------------------------------------------------------------------


async def test_a_direction_that_is_none_runs_nothing() -> None:
    program = Program()
    with pytest.raises(ValueError):
        await _control(program).set_state(RemoteControlState.UNKNOWN)
    assert program.ran == []


async def test_pairing_is_refused_without_asking_the_program() -> None:
    program = Program(on=True)
    with pytest.raises(ProviderUnavailable):
        await _control(program).pair()
    assert program.ran == []


async def test_every_command_has_a_time_limit() -> None:
    program = Program()
    control = _control(program)
    await control.set_state(RemoteControlState.ACTIVE)
    await control.set_state(RemoteControlState.INACTIVE)
    assert program.limits and all(0 < limit <= 30 for limit in program.limits)


async def test_the_program_can_reach_the_user_s_systemd_and_little_else(monkeypatch) -> None:
    """Without the address of the user's bus `status` is unreadable, and nothing else of the
    service's environment is given: it holds the bot's credential."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/7")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/7/bus")
    monkeypatch.setenv("REMOTE_AGENTS_SECRET", "private")
    given: list[dict[str, str]] = []

    def keep(argv, timeout, env):
        given.append(env)
        return 0, _saved("inactive"), b""

    await AgyRemoteControl(home=Path("/home/x"), run=keep, locate=lambda: PROGRAM).status()
    assert given == [
        {
            "HOME": "/home/x",
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "XDG_RUNTIME_DIR": "/run/user/7",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/7/bus",
        }
    ]
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS")
    await AgyRemoteControl(home=Path("/home/x"), run=keep, locate=lambda: PROGRAM).status()
    assert set(given[1]) == {"HOME", "PATH", "LANG"}


async def test_the_program_is_the_one_a_launch_runs(tmp_path) -> None:
    installed = tmp_path / ".local" / "bin" / "agy"
    installed.parent.mkdir(parents=True)
    installed.write_text("")
    installed.chmod(0o700)
    ran = []

    def keep(argv, timeout, env):
        ran.append(argv[0])
        return 0, _saved("inactive"), b""

    await AgyRemoteControl(home=tmp_path, run=keep).status()
    assert ran == [str(installed)]
