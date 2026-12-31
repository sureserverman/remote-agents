"""`scripts/dev/drill_tmux.sh` leaves no server and no socket, however the drill ends."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from remote_agents.ports.tmux_server import hosting_socket

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "dev"

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="BLOCKED: no tmux")

#: Says what the drill was given, once its server answers.
_SAY = 'tmux -L "$RA_DRILL_SOCKET" has-session && echo "$RA_DRILL_SOCKET"'


@pytest.fixture
def drill() -> Iterator[Callable[..., subprocess.Popen[str]]]:
    started: list[subprocess.Popen[str]] = []

    def start(command: str, name: str = "demo", **options) -> subprocess.Popen[str]:
        argv = [os.fspath(_SCRIPTS / "drill_tmux.sh"), name, "bash", "-c", command]

        # A script's background job starts deaf to SIGINT, and so does all it starts. Bash cannot
        # trap a signal that was ignored at its own start, so there the drill would not hear it.
        def hears() -> None:
            signal.signal(signal.SIGINT, signal.SIG_DFL)

        started.append(
            subprocess.Popen(argv, stdout=subprocess.PIPE, text=True, preexec_fn=hears, **options)
        )
        return started[-1]

    yield start
    for child in started:
        if child.poll() is None:
            child.terminate()
        child.wait(10)
        assert child.stdout is not None
        child.stdout.close()


def _socket(name: str) -> Path:
    return Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.getuid()}" / name


def _is_left(name: str) -> bool:
    asked = subprocess.run(["tmux", "-L", name, "has-session"], capture_output=True, check=False)
    return asked.returncode == 0 or _socket(name).exists()


def _until(done: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + 10
    while not done() and time.monotonic() < deadline:
        time.sleep(0.05)
    return done()


def _name(child: subprocess.Popen[str]) -> str:
    assert child.stdout is not None
    name = child.stdout.readline().strip()
    assert name, "the drill never reached its server"
    return name


def test_the_server_is_named_after_the_scripts_own_pid_and_the_name(drill) -> None:
    child = drill(_SAY)

    assert _name(child).removeprefix("ra-drill-") == f"{child.pid}-demo"


@pytest.mark.parametrize("status", [0, 7])
def test_a_drill_that_ends_leaves_nothing_and_its_status_is_passed_on(drill, status: int) -> None:
    child = drill(f"{_SAY}; exit {status}")
    name = _name(child)

    assert child.wait(10) == status
    assert not _is_left(name), "it returns only once the server is gone"


@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_drill_that_is_stopped_leaves_nothing_and_its_command_ends(drill, sent: int) -> None:
    child = drill(f"{_SAY}; echo $$; exec sleep 60")
    name = _name(child)
    command = int(_name(child))

    child.send_signal(sent)

    assert child.wait(10) == 128 + sent
    assert not _is_left(name)
    assert _until(lambda: not _runs(command))


@pytest.mark.skipif(shutil.which("setsid") is None, reason="needs setsid, which macOS lacks")
@pytest.mark.parametrize("whole_group", [False, True])
def test_a_drill_that_is_killed_outright_leaves_nothing(drill, whole_group: bool) -> None:
    """No trap runs then. An agent's own time limit kills the whole group like this."""
    child = drill(f"{_SAY}; echo $$; exec sleep 60", start_new_session=True)
    name = _name(child)
    command = int(_name(child))

    (os.killpg if whole_group else os.kill)(child.pid, signal.SIGKILL)

    assert _until(lambda: not _is_left(name))
    assert _until(lambda: not _runs(command))


def test_the_command_hears_an_interrupt_as_it_would_without_the_helper(drill) -> None:
    """A shell starts a background command deaf to SIGINT, and everything below it stays so."""
    shown = "import signal; print(signal.getsignal(signal.SIGINT) is signal.default_int_handler)"
    child = drill(f"exec {sys.executable} -c '{shown}'")

    assert _name(child) == "True"


def test_a_command_that_ignores_the_stop_is_ended_all_the_same(drill) -> None:
    child = drill(f"trap '' TERM; {_SAY}; echo $$; while :; do sleep 0.1; done")
    name = _name(child)
    command = int(_name(child))

    child.terminate()

    assert child.wait(20) == 143
    assert not _runs(command) and not _is_left(name)


def test_a_stop_before_the_commands_id_is_known_still_ends_it(tmp_path: Path) -> None:
    """A TERM between the background launch and `command_pid=$!` leaves `command_pid` empty.

    The helper must still end the job the shell knows about, or the command outlives it.
    """
    source = (_SCRIPTS / "drill_tmux.sh").read_text(encoding="utf-8")
    marker = "\ncommand_pid=$!\n"
    assert source.count(marker) == 1
    paused = tmp_path / "paused-drill.sh"
    paused.write_text(
        source.replace(
            marker,
            "\nuntil [ -e /nonexistent-pause ]; do sleep 0.02; done\ncommand_pid=$!\n",
            1,
        ),
        encoding="utf-8",
    )
    paused.chmod(0o755)
    pidfile = tmp_path / "command.pid"
    child = subprocess.Popen(
        [os.fspath(paused), "early", "bash", "-c", f"echo $$ > {pidfile}; exec sleep 60"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    command = None
    try:
        assert _until(lambda: pidfile.exists() and bool(pidfile.read_text().strip()))
        command = int(pidfile.read_text().strip())
        child.terminate()

        assert child.wait(10) == 143
        assert _until(lambda: command is not None and not _runs(command)), (
            "the command outlived the drill"
        )
        name = "".join(("ra-drill-", str(child.pid), "-early"))
        assert not _is_left(name)
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(10)
        if command is not None and _runs(command):
            os.kill(command, signal.SIGKILL)


def test_a_program_in_the_drill_that_ignores_the_closing_is_ended_with_it(drill) -> None:
    deaf = "trap '' HUP TERM; while :; do sleep 0.1; done"
    child = drill(
        f"{_SAY}; tmux -L $RA_DRILL_SOCKET new-window -P -F '#{{pane_pid}}' -t drill "
        f'"exec bash -c \\"{deaf}\\""; sleep 0.5'
    )
    name = _name(child)
    program = int(_name(child))

    assert child.wait(20) == 0
    assert not _runs(program) and not _is_left(name)


def test_what_was_typed_into_the_drills_shell_is_ended_with_it(drill, tmp_path: Path) -> None:
    """The way a drill is mostly used: the program is a child of the pane's shell, not the pane."""
    deaf = tmp_path / "deaf.sh"
    said = tmp_path / "pids"
    deaf.write_text(f"trap '' HUP TERM; echo $$ >> {said}; while :; do sleep 0.1; done\n")
    typed = f"tmux -L $RA_DRILL_SOCKET send-keys -t drill 'bash {deaf} & bash {deaf}' Enter"
    child = drill(f"{_SAY}; {typed}; until [ $(wc -l < {said}) = 2 ]; do sleep 0.1; done")
    name = _name(child)

    assert child.wait(20) == 0
    assert [pid for pid in said.read_text().split() if _runs(int(pid))] == []
    assert not _is_left(name)


def _runs(pid: int) -> bool:
    shown = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return shown.stdout.strip()[:1] not in ("", "Z")


def test_the_drill_knows_nothing_of_the_pane_it_was_started_from(drill) -> None:
    """From a managed pane these name the owner's console and the pane's own session."""
    outer = {
        "TMUX": "/tmp/tmux-1000/remote-agents,1,0",
        "TMUX_PANE": "%7",
        "REMOTE_AGENTS_SESSION_ID": "0" * 32,
    }
    inherited = 'env | grep -cE "^(TMUX|TMUX_PANE|REMOTE_AGENTS_SESSION_ID)="'
    child = drill(inherited, env=os.environ | outer)

    assert _name(child) == "0"


def test_a_drill_killed_while_its_server_starts_leaves_nothing_and_harms_nobody(
    drill, tmp_path: Path
) -> None:
    """There is no command to stop yet, and `kill 0` would be the caller's whole group."""
    real = shutil.which("tmux")
    slow = tmp_path / "tmux"
    until_killed = "while kill -0 $PPID 2>/dev/null; do sleep 0.1; done"
    slow.write_text(f'#!/bin/sh\n{real} "$@"\ncase "$*" in *new-session*) {until_killed};; esac\n')
    slow.chmod(0o755)
    child = drill(_SAY, env=os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}"})
    name = "".join(("ra-drill-", str(child.pid), "-demo"))
    assert _until(lambda: _is_left(name))

    child.kill()

    assert _until(lambda: not _is_left(name))


@pytest.mark.parametrize("name", ["", "../up", "a b", "-x"])
def test_a_name_that_is_no_file_name_is_refused(name: str) -> None:
    asked = subprocess.run(
        [_SCRIPTS / "drill_tmux.sh", name, "true"], capture_output=True, text=True, check=False
    )
    assert asked.returncode == 2
    assert "usage" in asked.stderr


@pytest.mark.parametrize("path", ["scripts/dev/drill_tmux.sh", "docs/operator-runbook.md"])
def test_a_drill_of_the_program_is_told_what_keeps_it_off_the_owners_server(path: str) -> None:
    """A drill's server is not one the program takes for its own, so a `remote-agents` started
    there acts on `-L remote-agents`. If that ever changes, these words are wrong."""
    assert hosting_socket({"TMUX": "/tmp/tmux-1000/ra-drill-1-console,1,0"}) is None
    text = (Path(__file__).resolve().parents[2] / path).read_text("utf-8")
    assert "a scratch `TMUX_TMPDIR`" in text or "a scratch TMUX_TMPDIR" in text


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="the reaper reads /proc")
def test_the_reaper_lists_a_drills_server_only_once_its_pid_is_gone(drill) -> None:
    child = drill(f"{_SAY}; exec sleep 60")
    name = _name(child)

    def listed() -> bool:
        reaper = [sys.executable, os.fspath(_SCRIPTS / "reap_drill_leftovers.py")]
        return name in subprocess.run(reaper, capture_output=True, text=True, check=True).stdout

    assert not listed()

    # The same name with a pid nobody has: what a drill leaves where nothing could clean up.
    gone = subprocess.Popen(["true"])
    gone.wait()
    orphan = name.replace(f"-{child.pid}-", f"-{gone.pid}-")
    subprocess.run(["tmux", "-L", orphan, "new-session", "-d", "sleep 60"], check=True)
    try:
        name = orphan
        assert listed()
    finally:
        subprocess.run(["tmux", "-L", orphan, "kill-server"], check=False)
        _socket(orphan).unlink(missing_ok=True)
