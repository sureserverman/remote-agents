"""The console's attach hook, driven by a real tmux client attached through a pty.

The layout hooks were pinned by their argv only: nothing attached a client, so whether
`client-attached[0]` leaves a folded console folded, and lays out an unfolded one, rested on
the shape of the command (BL-148). Here a real `tmux attach-session` runs on a pseudo-terminal
of its own size, on a throwaway server whose socket carries the reaped test prefix.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import pty
import struct
import subprocess
import termios
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from uuid import uuid4

from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner

_CLIENT_COLUMNS = 100
_CLIENT_ROWS = 31


def _socket() -> str:
    return f"remote-agents-test-attach-{uuid4().hex[:8]}"


async def _read(runner: AsyncTmuxRunner, socket: str, target: str, fmt: str) -> str:
    return (
        await runner.run("tmux", "-L", socket, "display-message", "-p", "-t", target, fmt)
    ).strip()


@asynccontextmanager
async def _server(
    tmp_path: Path,
) -> AsyncIterator[tuple[AsyncTmuxRunner, TmuxGateway, str, str, str]]:
    """A three-pane `ra-console` at 183x44 with the layout hooks installed, left pane hand-sized."""
    socket = _socket()
    runner = AsyncTmuxRunner()
    gateway = TmuxGateway(socket, runner, intent_directory=tmp_path / "intents")
    tmux = ("tmux", "-L", socket)
    try:
        await runner.run(
            *tmux, "-f", "/dev/null", "new-session", "-d", "-s", "ra-console",
            "-x", "183", "-y", "44",
        )  # fmt: skip
        await runner.run(*tmux, "split-window", "-h", "-t", "ra-console:")
        await runner.run(*tmux, "split-window", "-v", "-t", "ra-console:0.1")
        left = await _read(runner, socket, "ra-console:0.0", "#{pane_id}")
        right = await _read(runner, socket, "ra-console:0.1", "#{pane_id}")
        await gateway.install_layout_hooks(60, ((right, 30),))
        await runner.run(*tmux, "resize-pane", "-t", left, "-x", "20")
        yield runner, gateway, socket, left, right
    finally:
        try:
            await runner.run(*tmux, "kill-server")
        except RuntimeError:
            pass
        (Path(f"/tmp/tmux-{os.getuid()}") / socket).unlink(missing_ok=True)


@contextmanager
def _client(socket: str) -> Iterator[subprocess.Popen[bytes]]:
    """`tmux attach-session` on a pseudo-terminal `_CLIENT_COLUMNS` x `_CLIENT_ROWS` wide."""
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", _CLIENT_ROWS, _CLIENT_COLUMNS, 0, 0))
    environment = {key: value for key, value in os.environ.items() if key != "TMUX"}
    environment["TERM"] = "xterm-256color"
    try:
        client = subprocess.Popen(
            ["tmux", "-L", socket, "attach-session", "-t", "ra-console:"],
            stdin=slave, stdout=slave, stderr=slave, env=environment, start_new_session=True,
        )  # fmt: skip
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)
    try:
        yield client
    finally:
        client.terminate()
        try:
            client.wait(timeout=5)
        except subprocess.TimeoutExpired:
            client.kill()
            client.wait(timeout=5)
        os.close(master)


async def _attached(runner: AsyncTmuxRunner, socket: str) -> None:
    """Until the client is attached and the window has taken its size, and the hooks ran."""
    for _ in range(100):
        clients = await runner.run("tmux", "-L", socket, "list-clients", "-F", "#{client_name}")
        width = await _read(runner, socket, "ra-console:", "#{window_width}")
        if clients.strip() and width == str(_CLIENT_COLUMNS):
            await asyncio.sleep(0.3)
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"no client attached at {_CLIENT_COLUMNS} columns (window {width})")


async def test_a_real_client_attaching_to_a_folded_console_leaves_it_folded(tmp_path: Path) -> None:
    async with _server(tmp_path) as (runner, _gateway, socket, left, _right):
        await runner.run("tmux", "-L", socket, "resize-pane", "-Z", "-t", left)
        assert await _read(runner, socket, left, "#{window_zoomed_flag}") == "1"

        with _client(socket):
            await _attached(runner, socket)

            assert await _read(runner, socket, left, "#{window_zoomed_flag}") == "1", (
                "attaching a client unzoomed the folded console"
            )


async def test_a_real_client_attaching_to_an_unfolded_console_lays_it_out(tmp_path: Path) -> None:
    async with _server(tmp_path) as (runner, _gateway, socket, left, right):
        assert await _read(runner, socket, left, "#{pane_width}") == "20"

        with _client(socket):
            await _attached(runner, socket)
            laid_out = (
                await _read(runner, socket, left, "#{pane_width}"),
                await _read(runner, socket, right, "#{pane_height}"),
            )
            await asyncio.sleep(0.5)

            # 60% of the client's 100 columns, give or take tmux's own rounding and divider.
            assert 58 <= int(laid_out[0]) <= 61, f"left pane {laid_out[0]} of {_CLIENT_COLUMNS}"
            assert await _read(runner, socket, left, "#{window_zoomed_flag}") == "0"
            # Once: nothing moves after the attach's own layout has landed.
            assert (
                await _read(runner, socket, left, "#{pane_width}"),
                await _read(runner, socket, right, "#{pane_height}"),
            ) == laid_out
