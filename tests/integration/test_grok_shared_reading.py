"""One reading of Grok's Remote Control for this computer, whichever process made it.

The service and the console are two processes over one switch. Each used to keep its own last
reading, so one of them could go on saying Off after the other had turned the switch on.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import grok_panel_pane
import pytest

from remote_agents.adapters.agents.cursor import remote_reading
from remote_agents.adapters.agents.cursor.remote_control import GrokRemoteControl
from remote_agents.application.host_remote_control import host_remote_control_directions
from remote_agents.domain.remote_control import HostConnection, RemoteControlState

_BOTH = (RemoteControlState.ACTIVE, RemoteControlState.INACTIVE)


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path]:
    folder = tmp_path / "state" / "remote-control"
    return folder / "cursor-agent.lock", folder / "cursor-agent.reading"


def _control(files: tuple[Path, Path], pane=None, **kwargs) -> GrokRemoteControl:
    lock, reading = files
    control = GrokRemoteControl(sleep=grok_panel_pane.no_wait, **kwargs)
    control.bind_pane(pane or grok_panel_pane.PanelPane(), lock=lock, reading=reading)
    return control


def _in_another_process(files: tuple[Path, Path], direction: str) -> str:
    lock, reading = files
    done = subprocess.run(
        [sys.executable, grok_panel_pane.__file__, str(lock), str(reading), direction],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


async def test_a_change_made_by_another_process_is_shown_here_with_its_age(files) -> None:
    pane = grok_panel_pane.PanelPane()
    control = _control(files, pane, clock=lambda: time.time() + 90)
    assert (await control.status()).reason == "Not read yet."

    assert _in_another_process(files, "on") == "connected"
    turned_on = await control.status()
    assert _in_another_process(files, "off") == "disabled"
    turned_off = await control.status()

    assert turned_on.connection is HostConnection.CONNECTED
    assert turned_on.age_seconds == pytest.approx(90, abs=30)
    assert turned_off.connection is HostConnection.DISABLED
    assert pane.keys == [], "reading what another process saw sends no key"


async def test_a_new_process_still_shows_the_last_reading_and_its_note(files) -> None:
    class Temporary(grok_panel_pane.PanelPane):
        async def idle_session(self):
            return None

        def temporary_session(self):
            from contextlib import nullcontext

            return nullcontext(self.session)

    await _control(files, Temporary()).set_state(RemoteControlState.ACTIVE)

    after_a_restart = await _control(files).status()

    assert after_a_restart.connection is HostConnection.CONNECTED
    assert "opened and closed" in (after_a_restart.note or "")


async def test_the_file_is_the_owners_alone(files) -> None:
    await _control(files).set_state(RemoteControlState.ACTIVE)

    _lock, reading = files
    assert reading.stat().st_mode & 0o777 == 0o600
    assert reading.parent.stat().st_mode & 0o777 == 0o700
    assert sorted(path.name for path in reading.parent.iterdir()) == [
        "cursor-agent.lock",
        "cursor-agent.reading",
    ]


def _linked(reading: Path) -> None:
    real = reading.with_name("elsewhere")
    reading.rename(real)
    reading.symlink_to(real)


def _without(field: str):
    def spoil(reading: Path) -> None:
        said = json.loads(reading.read_text())
        del said[field]
        reading.write_text(json.dumps(said))

    return spoil


def _with(**fields):
    def spoil(reading: Path) -> None:
        reading.write_text(json.dumps(json.loads(reading.read_text()) | fields))

    return spoil


def _a_folder(reading: Path) -> None:
    reading.unlink()
    reading.mkdir()


def _a_pipe(reading: Path) -> None:
    reading.unlink()
    os.mkfifo(reading, 0o600)


@pytest.mark.parametrize(
    "spoil",
    [
        pytest.param(_linked, id="a link"),
        pytest.param(lambda reading: reading.chmod(0o000), id="unreadable"),
        pytest.param(lambda reading: reading.chmod(0o644), id="readable by others"),
        pytest.param(lambda reading: reading.write_text("{"), id="half written"),
        pytest.param(lambda reading: reading.write_text("[]"), id="not a reading"),
        pytest.param(lambda reading: reading.write_text(" " * 100_000), id="too long"),
        pytest.param(_a_folder, id="a folder"),
        pytest.param(_a_pipe, id="a pipe"),
        pytest.param(_without("read_at"), id="no time"),
        pytest.param(_with(read_at="noon"), id="a time that is no number"),
        pytest.param(_with(read_at=float("nan")), id="a time that is not a time"),
        pytest.param(_with(read_at=10**400), id="a time past every clock"),
        pytest.param(_with(connection="perhaps"), id="a state nobody knows"),
        pytest.param(_with(note=7), id="a note that is no text"),
    ],
)
async def test_a_file_that_cannot_be_trusted_reads_as_unknown(files, spoil) -> None:
    control = _control(files)
    await control.set_state(RemoteControlState.INACTIVE)
    assert (await control.status()).connection is HostConnection.DISABLED

    spoil(files[1])
    status = await control.status()

    assert status.connection is HostConnection.UNREACHABLE
    assert status.age_seconds is None
    assert "could not be read" in (status.reason or "")
    assert host_remote_control_directions(status) == _BOTH


async def test_a_file_someone_else_owns_reads_as_unknown(files, monkeypatch) -> None:
    control = _control(files)
    await control.set_state(RemoteControlState.INACTIVE)
    somebody_else = os.getuid() + 1

    monkeypatch.setattr(remote_reading.os, "getuid", lambda: somebody_else)

    assert (await control.status()).connection is HostConnection.UNREACHABLE


async def test_a_press_replaces_a_link_and_never_writes_through_it(files, tmp_path) -> None:
    bait = tmp_path / "bait"
    bait.write_text("untouched")
    files[1].parent.mkdir(parents=True, mode=0o700)
    files[1].symlink_to(bait)

    control = _control(files)
    await control.set_state(RemoteControlState.ACTIVE)

    assert bait.read_text() == "untouched"
    assert (await control.status()).connection is HostConnection.CONNECTED
