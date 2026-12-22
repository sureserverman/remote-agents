"""A test run that is killed leaves tmux servers; the next run ends them, and only them.

Until 2026-12-22 a session's start removed dead sockets alone, so a server whose run was killed
stayed until somebody stopped it by hand: eleven were found that day, up to nine days old. Real
pytest runs here, each its own owner, against real servers.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from owned_sockets import OWNER_VARIABLE, owned_socket

_REPOSITORY = Path(__file__).resolve().parents[2]

#: Starts a server as a test does, says its name, and then does what `THEN` says.
_PLUGIN = """
import os, pathlib, signal, subprocess, sys, time
from owned_sockets import owned_socket


def pytest_collection_finish(session):
    name = NAME or owned_socket("killed")
    subprocess.run(["tmux", "-L", name, "new-session", "-d", "sleep 600"], check=True)
    pathlib.Path(SAY).write_text(name)
    THEN
"""


@pytest.fixture
def run(tmp_path: Path) -> Iterator:
    if shutil.which("tmux") is None:
        pytest.skip("BLOCKED: tmux is not installed")
    started: list[subprocess.Popen[str]] = []
    said: list[Path] = []

    def start(then: str = "pass", name: str = "") -> tuple[subprocess.Popen[str], Path]:
        """An independent pytest run: nothing of this one's ownership reaches it."""
        folder = tmp_path / str(len(started))
        folder.mkdir()
        said.append(folder / "name")
        plugin = _PLUGIN.replace("NAME", repr(name)).replace("SAY", repr(str(said[-1])))
        (folder / "a_run.py").write_text(plugin.replace("THEN", then), encoding="utf-8")
        environment = os.environ | {"PYTHONPATH": str(folder)}
        del environment[OWNER_VARIABLE]
        command = [sys.executable, "-m", "pytest", "tests/unit/test_package.py", "--collect-only"]
        started.append(
            subprocess.Popen(
                [*command, "-q", "-p", "a_run", "-p", "no:xdist", "-p", "no:cacheprovider"],
                cwd=_REPOSITORY,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
        )
        return started[-1], said[-1]

    yield start
    for child in started:
        child.kill()
        child.communicate()
    for path in said:
        if path.is_file():
            _tmux(path.read_text(), "kill-server")


def _tmux(name: str, *command: str) -> bool:
    done = subprocess.run(["tmux", "-L", name, *command], capture_output=True, check=False)
    return done.returncode == 0


def _finished(started: tuple[subprocess.Popen[str], Path]) -> str:
    child, said = started
    output, _ = child.communicate(timeout=60)
    assert child.returncode == 0, output
    return said.read_text()


def _socket(name: str) -> Path:
    return Path(os.environ.get("TMUX_TMPDIR", "/tmp")) / f"tmux-{os.getuid()}" / name


def test_the_next_run_ends_the_server_a_killed_run_left(run) -> None:
    child, said = run("os.kill(os.getpid(), signal.SIGKILL)")
    child.communicate(timeout=60)
    left = said.read_text()
    assert child.returncode == -signal.SIGKILL
    assert _tmux(left, "has-session"), "nothing was left, so this proves nothing"

    _finished(run())

    assert not _tmux(left, "has-session")
    assert not _socket(left).exists()


def test_the_next_run_spares_the_server_of_a_run_still_going(run, tmp_path: Path) -> None:
    child, said = run("print('ready', flush=True); time.sleep(60)")
    assert child.stdout is not None
    while "ready" not in (line := child.stdout.readline()):
        assert line, "the run ended before it was ready"

    _finished(run())

    assert child.poll() is None
    assert _tmux(said.read_text(), "has-session")


def test_a_run_removes_its_own_sockets_when_the_test_already_ended_the_server(run) -> None:
    """tmux leaves the socket file behind, and each run used to leave a handful."""
    name = _finished(run('subprocess.run(["tmux", "-L", name, "kill-server"], check=True)'))

    assert not _socket(name).exists()


@pytest.mark.parametrize("prefix", ["ra-screen-check-", "ra-drill-"])
def test_a_server_the_product_named_is_reaped_by_the_owner_it_inherited(run, prefix: str) -> None:
    """The screen check names its own servers, `ra-screen-check-…`."""
    name = f"{prefix}{owned_socket()[-8:]}"
    child, _ = run("os.kill(os.getpid(), signal.SIGKILL)", name=name)
    child.communicate(timeout=60)
    assert _tmux(name, "has-session")

    _finished(run())

    assert not _tmux(name, "has-session")
