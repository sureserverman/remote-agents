"""An unfold after the terminal was resized while folded, on a real tmux server.

While the console is folded its layout hooks skip the layout (a layout call unzooms the window),
so a resize meanwhile leaves the right column's rows as tmux rescaled them. The unfold re-applies
them: the sessions and feed panes have the heights the layout gives for the new size at once,
without the owner having to resize again (BL-148).
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

from remote_agents.adapters.tmux.codec import console_target
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner
from remote_agents.application.console import (
    CONSOLE_LAYOUT,
    ConsoleComposer,
    _column_resizes,
    _projects_width,
)
from remote_agents.ports.console import ConsolePaneSlot


@pytest.fixture
async def console(tmp_path: Path):
    socket = f"remote-agents-test-fold-{uuid.uuid4().hex[:8]}"
    runner = AsyncTmuxRunner()
    gateway = TmuxGateway(socket, runner)
    composer = ConsoleComposer(
        gateway,
        ("sleep", "600"),
        tmp_path,
        panes_command=("sleep", "600"),
        projects_command=("sleep", "600"),
        pane_commands={slot: ("sleep", "600") for slot in ConsolePaneSlot},
        reserved_keys={},
    )
    try:
        assert await composer.ensure() is True
        await _resize(runner, socket, 183, 44)
        yield composer, gateway, runner, socket
    finally:
        try:
            await runner.run("tmux", "-L", socket, "kill-server")
        except RuntimeError:
            pass
        (Path(f"/tmp/tmux-{os.getuid()}") / socket).unlink(missing_ok=True)


async def _resize(runner: AsyncTmuxRunner, socket: str, width: int, height: int) -> None:
    await runner.run(
        "tmux", "-L", socket, "resize-window", "-t", console_target(),
        "-x", str(width), "-y", str(height),
    )  # fmt: skip


async def _heights(gateway: TmuxGateway) -> dict[str, int]:
    """Each column pane's height, by its slot."""
    arrangement = await gateway.pane_arrangement()
    output = await gateway._runner.run(  # noqa: SLF001 -- a test reads the real server
        "tmux", "-L", gateway._socket_name, "list-panes", "-t", console_target(),  # noqa: SLF001
        "-F", "#{pane_id} #{pane_height}",
    )  # fmt: skip
    rows = dict(line.split() for line in output.splitlines() if line.strip())
    return {
        pane.console_slot: int(rows[pane.pane_id])
        for pane in arrangement
        if pane.on_console and pane.pane_id in rows and pane.console_slot
        and pane.console_slot != ConsolePaneSlot.PROJECTS.value
    }  # fmt: skip


async def _window(runner: AsyncTmuxRunner, socket: str) -> str:
    return (
        await runner.run(
            "tmux", "-L", socket, "display-message", "-p", "-t", console_target(),
            "#{window_width}x#{window_height} #{window_zoomed_flag}",
        )
    ).strip()  # fmt: skip


async def _as_the_layout_gives(gateway: TmuxGateway) -> dict[str, int]:
    """The column's heights once the layout is applied at the window's present size."""
    main = next(pane.percent for pane in CONSOLE_LAYOUT if pane.slot is ConsolePaneSlot.PROJECTS)
    await gateway.normalize_console_layout(main, _column_resizes(await gateway.pane_arrangement()))
    return await _heights(gateway)


async def test_an_unfold_after_a_folded_resize_gives_the_column_its_new_rows(console) -> None:
    composer, gateway, runner, socket = console
    await composer.hide_panes()
    assert (await _window(runner, socket)).endswith(" 1")
    await _resize(runner, socket, 140, 60)
    assert await _window(runner, socket) == "140x60 1"

    await composer.show_panes()

    assert await _window(runner, socket) == "140x60 0"
    left = dict(await gateway.console_pane_geometry())
    surface = next(
        p.pane_id
        for p in await gateway.pane_arrangement()
        if p.console_slot == ConsolePaneSlot.PROJECTS.value
    )
    assert left[surface] == _projects_width(140), "the layout moved the slide's endpoint"
    unfolded = await _heights(gateway)
    assert set(unfolded) >= {ConsolePaneSlot.SESSIONS.value, ConsolePaneSlot.FEED.value}
    assert unfolded == await _as_the_layout_gives(gateway)


@pytest.mark.parametrize("size", [(183, 44), (140, 60)])
async def test_an_unfold_with_no_resize_between_changes_nothing(console, size) -> None:
    composer, gateway, runner, socket = console
    await _resize(runner, socket, *size)
    before = (await _heights(gateway), await gateway.console_pane_geometry())

    await composer.hide_panes()
    await composer.show_panes()

    assert await _window(runner, socket) == f"{size[0]}x{size[1]} 0"
    assert (await _heights(gateway), await gateway.console_pane_geometry()) == before
