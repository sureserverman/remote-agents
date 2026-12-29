"""Live drill: the built Grok Remote Control path turns the real switch on and off.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1` and `REMOTE_AGENTS_GROK_REMOTE_LIVE=1`): it uses the
owner's own Grok login, opens the real `/remote` panel in the service's short-lived Grok pane
because no idle Grok session is open, turns Remote Control on, reads On, turns it off, reads Off,
and closes the pane. The reading each press leaves is kept in a scratch file, which a second
control reads as the other surface would. A switch that was on already is left on and fails the
drill, since turning it off resets the owner's pairing. The owner's `~/.grok/config.toml` is
checked unchanged and the drill runs on `scripts/dev/drill_tmux.sh`'s private server and leaves
nothing behind.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.live_acceptance

_ROOT = Path(__file__).resolve().parents[2]


def _owner_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def test_the_built_path_turns_the_real_grok_remote_control_on_and_off(tmp_path: Path) -> None:
    if (
        os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1"
        or os.environ.get("REMOTE_AGENTS_GROK_REMOTE_LIVE") != "1"
    ):
        pytest.skip(
            "BLOCKED: requires REMOTE_AGENTS_LIVE_ACCEPTANCE=1 and "
            "REMOTE_AGENTS_GROK_REMOTE_LIVE=1; it turns the owner's Grok Remote Control on once"
        )
    for needed in ("cursor-agent", "tmux"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    owner_config = Path.home() / ".grok" / "config.toml"
    before = _owner_bytes(owner_config)
    sockets = Path(tempfile.mkdtemp(prefix="ra-grok-remote-", dir="/tmp"))
    (sockets / f"tmux-{os.getuid()}").mkdir(mode=0o700, exist_ok=True)
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in {"TMUX", "TMUX_PANE", "REMOTE_AGENTS_SESSION_ID", "RA_DRILL_SOCKET"}
    }
    env |= {"TMUX_TMPDIR": str(sockets), "RA_DRILL_READING": str(tmp_path / "kept" / "reading")}
    try:
        done = subprocess.run(
            [
                str(_ROOT / "scripts/dev/drill_tmux.sh"),
                "grok-remote",
                sys.executable,
                __file__,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    finally:
        shutil.rmtree(sockets, ignore_errors=True)
    after = _owner_bytes(owner_config)
    assert after == before, "the owner's ~/.grok/config.toml changed"
    reap = subprocess.run(
        [sys.executable, "scripts/dev/reap_drill_leftovers.py", "--check"],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    print(done.stdout)
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"
    ours = ("ra-drill-", "remote-agents-test-")
    assert not any(prefix in reap.stdout + reap.stderr for prefix in ours), (
        reap.stdout + reap.stderr
    )


# --- run by the drill, with its server in $RA_DRILL_SOCKET -----------------------------------


class _Store:
    async def claim_idempotency_key(self, _key: str) -> bool:
        return True


def _tmux(socket: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ("tmux", "-L", socket, *arguments),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _session_exists(socket: str) -> bool:
    return _tmux(socket, "has-session", "-t", "=control").returncode == 0


def _folder_trusted(owner_trust: Path, folder: Path) -> bool:
    try:
        text = owner_trust.read_text(encoding="utf-8")
    except OSError:
        return False
    return f'[folders."{folder}"]' in text


def _trust_folder(
    socket: str,
    folder: Path,
    executable: str,
    environment: dict[str, str],
    descriptor: object,
) -> None:
    """Trust the fixed service folder once in Grok itself, when the owner's file lacks it.

    The service reports a trust screen and answers nothing. This one-off Grok pane verifies its
    process as Grok before pressing the measured trust answer, as the owner would, then ends.
    Nothing else is pressed.
    """
    from remote_agents.adapters.tmux.control_pane import _runs_program

    owner_trust = Path.home() / ".grok" / "trusted_folders.toml"
    if _folder_trusted(owner_trust, folder):
        return
    dialog = descriptor.trust_dialog
    program = descriptor.program
    assert dialog is not None and program is not None
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        started = _tmux(
            socket,
            "new-session",
            "-d",
            "-s",
            "grok-trust",
            "-x",
            "120",
            "-y",
            "50",
            "-c",
            str(folder),
            "/usr/bin/env",
            "-i",
            *[f"{key}={value}" for key, value in sorted(environment.items())],
            executable,
        )
        assert started.returncode == 0, started.stderr
        deadline = time.monotonic() + 40.0
        while time.monotonic() < deadline:
            screen = _tmux(socket, "capture-pane", "-p", "-t", "=grok-trust:").stdout
            if dialog.question in screen:
                pid_text = _tmux(
                    socket, "display-message", "-p", "-t", "=grok-trust:", "#{pane_pid}"
                ).stdout.strip()
                assert pid_text.isdigit()
                assert _runs_program(int(pid_text), program.version_line), (
                    "the trust pane is not verified to run Grok"
                )
                _tmux(socket, "send-keys", "-t", "=grok-trust:", "y")
                break
            time.sleep(0.5)
        else:
            raise AssertionError("Grok did not show its folder-trust question")
        while time.monotonic() < deadline:
            if _folder_trusted(owner_trust, folder):
                return
            time.sleep(0.25)
        raise AssertionError("Grok did not record the fixed folder as trusted")
    finally:
        with contextlib.suppress(Exception):
            _tmux(socket, "kill-session", "-t", "=grok-trust:")


async def _drill_async() -> None:
    sys.path.insert(0, str(_ROOT))
    sys.path.insert(0, str(_ROOT / "tests" / "support"))

    from owned_sockets import owned_socket

    from remote_agents.adapters.agents.cursor.remote_control import GrokRemoteControl
    from remote_agents.adapters.agents.cursor.remote_reading import Reading, RemoteReading
    from remote_agents.adapters.agents.registry import (
        profile_composers,
        profile_trust_dialogs,
        program_table,
        provider_descriptors,
    )
    from remote_agents.adapters.tmux.control_pane import (
        PanelControlPane,
        TemporaryPaneSettings,
    )
    from remote_agents.adapters.tmux.gateway import TmuxGateway
    from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, TmuxTerminal
    from remote_agents.application.host_remote_control import (
        HostRemoteControlCommand,
        HostRemoteControlService,
    )
    from remote_agents.application.reconcile import SessionLocks
    from remote_agents.domain.models import ProfileId
    from remote_agents.domain.remote_control import (
        HostConnection,
        RemoteControlState,
    )
    from remote_agents.production import ProductionPaths

    socket = os.environ["RA_DRILL_SOCKET"]
    home = Path.home()
    paths = ProductionPaths.for_home(home)
    profile = ProfileId("cursor-agent")
    descriptors = provider_descriptors()
    descriptor = next(d for d in descriptors if d.profile_id == profile)
    spec = descriptor.remote_control
    assert spec is not None
    executable = shutil.which("cursor-agent")
    assert executable is not None
    folder = paths.state_directory / "remote-control" / str(profile)
    lock = paths.state_directory / "remote-control" / f"{profile}.lock"
    control_socket = f"{socket}-control"
    environment = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", os.defpath),
        "TERM": "xterm-256color",
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "GROK_DISABLE_AUTOUPDATER": "1",
        "NO_OPEN_BROWSER": "1",
    }
    if descriptor.program is not None:
        environment.update(descriptor.program.environment)
    _trust_folder(socket, folder, executable, environment, descriptor)

    # An empty managed server means no idle Grok session exists: the service must open and close
    # its own short-lived pane in the fixed folder.
    terminal = TmuxTerminal(
        TmuxGateway(owned_socket("managed"), AsyncTmuxRunner()),
        {},
        {},
        startup_timeout=1,
        composers=profile_composers(),
        trust_dialogs=profile_trust_dialogs(),
        programs=program_table(descriptors),
    )
    pane = PanelControlPane(
        terminal=terminal,
        profile_id=profile,
        descriptor=descriptor,
        temporary=TemporaryPaneSettings(
            socket_name=control_socket,
            working_directory=folder,
            argv=(executable,),
            environment=environment,
            ready_seconds=40.0,
        ),
    )
    reading = Path(os.environ["RA_DRILL_READING"])
    spec.control.bind_pane(pane, lock=lock, reading=reading)
    service = HostRemoteControlService(spec, _Store(), SessionLocks())
    other_surface = GrokRemoteControl()
    other_surface.bind_pane(pane, reading=reading)
    kept: list[HostConnection] = []
    write = RemoteReading.write

    def written(self: RemoteReading, said: Reading) -> bool:
        kept.append(said.status.connection)
        return write(self, said)

    RemoteReading.write = written

    initial = await service.status()
    assert initial.connection is HostConnection.UNREACHABLE
    assert "not read yet" in (initial.reason or "").lower()

    turned_off = False
    try:
        on = await service.set_state(HostRemoteControlCommand(RemoteControlState.ACTIVE, "live-on"))
        if "trust" in (on.reason or "").lower():
            _trust_folder(socket, folder, executable, environment, descriptor)
            on = await service.set_state(
                HostRemoteControlCommand(RemoteControlState.ACTIVE, "live-on-again")
            )
        assert on.connection is HostConnection.CONNECTED, (on.connection, on.reason)
        # Off as the panel opened, unknown before the key, on once it was read back.
        assert kept == [
            HostConnection.DISABLED,
            HostConnection.UNREACHABLE,
            HostConnection.CONNECTED,
        ], kept
        assert (await other_surface.status()).connection is HostConnection.CONNECTED
        assert on.state is RemoteControlState.ACTIVE
        assert "pane was opened and closed" in (on.note or "")
        read_on = await service.status()
        assert read_on.connection is HostConnection.CONNECTED
        assert read_on.age_seconds is not None

        off = await service.set_state(
            HostRemoteControlCommand(RemoteControlState.INACTIVE, "live-off")
        )
        turned_off = off.connection is HostConnection.DISABLED
        assert turned_off, (off.connection, off.reason)
        assert off.state is RemoteControlState.INACTIVE
        read_off = await service.status()
        assert read_off.connection is HostConnection.DISABLED
        assert (await other_surface.status()).connection is HostConnection.DISABLED
        assert HostConnection.UNREACHABLE in kept[3:-1], kept
        print("kept:", *(connection.value for connection in kept))
        assert not _session_exists(control_socket), "the temporary Grok pane was left running"
    finally:
        was_on_already = kept[:1] == [HostConnection.CONNECTED]
        if not turned_off and not was_on_already:
            with contextlib.suppress(Exception):
                await service.set_state(
                    HostRemoteControlCommand(RemoteControlState.INACTIVE, "live-restore")
                )


if __name__ == "__main__":
    asyncio.run(_drill_async())
