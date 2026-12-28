"""A mouse drag on the console's borders, sent by a real tmux client on a pseudo-terminal (BL-199).

A drag of the border under Sessions gave its rows to the limits pane; that pane then fitted
itself to its table and tmux handed the rest to the feed, so the sessions list stayed squeezed
until the window was next resized (the owner's console, 2026-12-26: 6/9/28 rows of 45).
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import pty
import struct
import subprocess
import termios
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from owned_sockets import owned_socket

from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner

_COLUMNS, _ROWS = 183, 46


class _Console:
    def __init__(self, runner: AsyncTmuxRunner, socket: str, session: str) -> None:
        self.runner, self.socket, self.session = runner, socket, session
        self.master = -1

    async def tmux(self, *arguments: str) -> str:
        return (await self.runner.run("tmux", "-L", self.socket, *arguments)).strip()

    async def panes(self) -> list[dict[str, int]]:
        names = ("pane_width", "pane_height", "pane_left", "pane_top")
        listing = await self.tmux(
            "list-panes", "-t", f"{self.session}:", "-F", " ".join(f"#{{{n}}}" for n in names)
        )
        return [
            dict(zip(names, map(int, line.split()), strict=True)) for line in listing.splitlines()
        ]

    async def until(
        self, holds: Callable[[list[dict[str, int]]], bool], what: str
    ) -> list[dict[str, int]]:
        """The panes once *holds* is true of them; a slow machine takes its input late."""
        for _ in range(100):
            panes = await self.panes()
            if holds(panes):
                return panes
            await asyncio.sleep(0.05)
        raise AssertionError(f"{what}: {panes}")

    async def drag(self, start: tuple[int, int], points: Sequence[tuple[int, int]]) -> None:
        """Press at *start* and move through *points* (0-based column, row), then let go."""

        def send(code: int, at: tuple[int, int], final: str) -> None:
            os.write(self.master, f"\x1b[<{code};{at[0] + 1};{at[1] + 1}{final}".encode())

        send(0, start, "M")
        await asyncio.sleep(0.1)
        for point in points:
            send(32, point, "M")
            await asyncio.sleep(0.05)
        send(0, points[-1], "m")
        await asyncio.sleep(0.3)


@asynccontextmanager
async def _attached(tmp_path: Path, *, session: str = "ra-console") -> AsyncIterator[_Console]:
    """Projects left, three panes right, the layout hooks installed, and one client attached.

    `ra-console` always exists, since the hooks are its own; *session* is the one attached to.
    """
    socket = owned_socket("drag")
    runner = AsyncTmuxRunner()
    gateway = TmuxGateway(socket, runner, intent_directory=tmp_path / "intents")
    console = _Console(runner, socket, session)
    client: subprocess.Popen[bytes] | None = None
    reading = False
    loop = asyncio.get_running_loop()
    try:
        for name in dict.fromkeys(("ra-console", session)):
            await console.tmux(
                "-f", "/dev/null", "new-session", "-d", "-s", name,
                "-x", str(_COLUMNS), "-y", str(_ROWS - 1), "cat",
            )  # fmt: skip
            await console.tmux("split-window", "-h", "-l", "40%", "-t", f"{name}:0.0", "cat")
            await console.tmux("split-window", "-v", "-t", f"{name}:0.1", "cat")
            await console.tmux("split-window", "-v", "-t", f"{name}:0.2", "cat")
        await console.tmux("set-option", "-g", "mouse", "on")
        sessions = await console.tmux("display-message", "-p", "-t", "ra-console:0.1", "#{pane_id}")
        await gateway.install_layout_hooks(60, ((sessions, 40),))

        console.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", _ROWS, _COLUMNS, 0, 0))
        environment = {key: value for key, value in os.environ.items() if key != "TMUX"}
        environment["TERM"] = "xterm-256color"
        try:
            client = subprocess.Popen(
                ["tmux", "-L", socket, "attach-session", "-t", f"{session}:"],
                stdin=slave, stdout=slave, stderr=slave, env=environment, start_new_session=True,
            )  # fmt: skip
        finally:
            os.close(slave)
        # Read what the client draws, or it blocks on a full terminal and stops taking input.
        os.set_blocking(console.master, False)
        loop.add_reader(console.master, _discard, console.master)
        reading = True
        for _ in range(100):
            if await console.tmux("list-clients", "-F", "#{client_name}"):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("no client attached")
        await asyncio.sleep(0.5)
        yield console
    finally:
        if client is not None:
            client.terminate()
            try:
                client.wait(timeout=5)
            except subprocess.TimeoutExpired:
                client.kill()
                client.wait(timeout=5)
        if reading:
            loop.remove_reader(console.master)
        if console.master >= 0:
            os.close(console.master)
        try:
            await console.tmux("kill-server")
        except RuntimeError:
            pass
        (Path(f"/tmp/tmux-{os.getuid()}") / socket).unlink(missing_ok=True)


def _discard(master: int) -> None:
    try:
        os.read(master, 65536)
    except OSError:
        pass


async def test_a_drag_on_a_border_between_rows_leaves_the_console_s_heights(
    tmp_path: Path,
) -> None:
    async with _attached(tmp_path) as console:
        before = await console.panes()
        column = before[1]["pane_left"] + 20
        under_sessions = before[2]["pane_top"] - 1
        under_limits = before[3]["pane_top"] - 1

        for border, last in (
            (under_sessions, under_sessions - 10),  # let go over the sessions pane
            (under_sessions, 0),
            (under_sessions, _ROWS - 1),  # let go over the status bar
            (under_limits, under_limits - 6),
        ):
            step = 1 if last > border else -1
            await console.drag(
                (column, border), [(column, row) for row in range(border + step, last + step, step)]
            )
            assert await console.panes() == before, f"border at {border} dragged to {last}"

        # The client was taking these events: the same kind of drag moves what may move.
        divider = before[1]["pane_left"] - 1
        await console.drag((divider, 30), [(divider - n, 30) for n in range(1, 5)])
        await console.until(
            lambda now: now[0]["pane_width"] < before[0]["pane_width"], "no drag reached tmux"
        )


async def test_a_drag_of_the_divider_moves_it_and_keeps_the_heights(tmp_path: Path) -> None:
    """tmux's `resize-pane -M` also moves a row border the pointer crosses, or began on, where the
    two meet, so the heights go back when the divider is let go (found by the release review)."""
    async with _attached(tmp_path) as console:
        first = await console.panes()
        heights = [pane["pane_height"] for pane in first]
        divider, junction = first[1]["pane_left"] - 1, first[2]["pane_top"] - 1
        await console.tmux("set-hook", "-g", "after-resize-pane", "set-option -ga @resized x")

        for start, up in ((30, 0), (junction + 4, 13), (junction, 10)):
            before = await console.panes()
            await console.tmux("set-option", "-g", "@resized", "")
            await console.drag(
                (divider, start), [(divider - n, start - min(n, up)) for n in range(1, 14)]
            )
            divider -= 13
            # Twice: tmux's own at the press, and ours at the release.
            for _ in range(100):
                if await console.tmux("show-options", "-gv", "@resized") == "xx":
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError(f"the drag from row {start} was never let go")
            now = await console.panes()
            assert now[0]["pane_width"] == before[0]["pane_width"] - 13
            assert [pane["pane_height"] for pane in now] == heights, f"from row {start}"


async def test_another_session_s_borders_still_drag(tmp_path: Path) -> None:
    """The bindings are the server's, and an agent's own session is not the console."""
    async with _attached(tmp_path, session="ra-other") as console:
        before = await console.panes()
        column, border = before[1]["pane_left"] + 20, before[2]["pane_top"] - 1
        # At a height that is not its share, so a release that reached the console would show.
        await console.tmux("resize-pane", "-t", "ra-console:0.1", "-y", "7")

        await console.drag((column, border), [(column, border - n) for n in range(1, 6)])

        await console.until(
            lambda now: now[1]["pane_height"] == before[1]["pane_height"] - 5,
            "the border did not follow the pointer",
        )
        await asyncio.sleep(0.3)
        height = await console.tmux(
            "display-message", "-p", "-t", "ra-console:0.1", "#{pane_height}"
        )
        assert height == "7", "a drag in another session resized the console"
