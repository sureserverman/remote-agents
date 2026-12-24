"""A surface fitting its own pane never takes rows from the pane above it, on a real tmux server.

`resize-pane -y` takes a grow from the pane below until that pane is one row high, then from the
pane above; a shrink gives its rows to the pane below. The limits pane fits itself between the
sessions list and the feed, so one fit larger than the feed could spare moved rows from sessions
to the feed for good. Repeated, it left the owner's sessions list one row high (2026-12-05).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from owned_sockets import owned_socket

from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner


def _socket() -> str:
    return owned_socket()


async def _stop(runner: AsyncTmuxRunner, socket: str) -> None:
    try:
        await runner.run("tmux", "-L", socket, "kill-server")
    except RuntimeError:
        pass
    (Path(f"/tmp/tmux-{os.getuid()}") / socket).unlink(missing_ok=True)


async def _read(runner: AsyncTmuxRunner, socket: str, pane: str, fmt: str) -> str:
    return (
        await runner.run("tmux", "-L", socket, "display-message", "-p", "-t", pane, fmt)
    ).strip()


async def _console_column(runner: AsyncTmuxRunner, socket: str) -> tuple[str, str, str]:
    """The live console's shape at 183x44: a main pane and a right column of sessions, limits
    and feed at 17/14/11 rows. Returns (sessions, limits, feed)."""
    tmux = ("tmux", "-L", socket)
    await runner.run(
        *tmux, "-f", "/dev/null", "new-session", "-d", "-s", "fit", "-x", "183", "-y", "44"
    )
    await runner.run(*tmux, "split-window", "-h", "-t", "fit")
    await runner.run(*tmux, "split-window", "-v", "-t", "fit:0.1")
    await runner.run(*tmux, "split-window", "-v", "-t", "fit:0.2")
    await runner.run(*tmux, "set-window-option", "-t", "fit", "main-pane-width", "60%")
    await runner.run(*tmux, "select-layout", "-t", "fit", "main-vertical")
    sessions, limits, feed = [
        await _read(runner, socket, f"fit:0.{index}", "#{pane_id}") for index in (1, 2, 3)
    ]
    await runner.run(*tmux, "resize-pane", "-t", sessions, "-y", "40%")
    await runner.run(*tmux, "resize-pane", "-t", limits, "-y", "14")
    return sessions, limits, feed


async def _heights(runner: AsyncTmuxRunner, socket: str, *panes: str) -> tuple[int, ...]:
    return tuple([int(await _read(runner, socket, pane, "#{pane_height}")) for pane in panes])


async def test_an_oversized_fit_and_its_shrink_leave_the_sessions_list_its_rows(
    tmp_path: Path,
) -> None:
    socket = _socket()
    runner = AsyncTmuxRunner()
    gateway = TmuxGateway(socket, runner, intent_directory=tmp_path / "intents")
    try:
        sessions, limits, feed = await _console_column(runner, socket)
        assert await _heights(runner, socket, sessions, limits, feed) == (17, 14, 11)

        most = await gateway.fit_pane_height(limits, 30)
        assert most == 24, "the surface is told how many rows it can have"
        assert await _heights(runner, socket, sessions, limits, feed) == (17, 24, 1), (
            "the fit took rows from the sessions list above it"
        )

        assert await gateway.fit_pane_height(limits, 14) == most, "a fit does not change it"
        assert await _heights(runner, socket, sessions, limits, feed) == (17, 14, 11)
    finally:
        await _stop(runner, socket)


async def test_a_fit_of_a_pane_that_is_gone_names_no_number_and_moves_nothing(
    tmp_path: Path,
) -> None:
    socket = _socket()
    runner = AsyncTmuxRunner()
    gateway = TmuxGateway(socket, runner, intent_directory=tmp_path / "intents")
    try:
        column = await _console_column(runner, socket)
        with pytest.raises(RuntimeError):
            await gateway.fit_pane_height("%999", 5)
        assert await _heights(runner, socket, *column) == (17, 14, 11)
    finally:
        await _stop(runner, socket)


async def test_a_fit_on_the_last_pane_of_a_column_never_grows_into_the_pane_above(
    tmp_path: Path,
) -> None:
    """The bottom pane has nothing below to take from; tmux would take from above instead."""
    socket = _socket()
    runner = AsyncTmuxRunner()
    gateway = TmuxGateway(socket, runner, intent_directory=tmp_path / "intents")
    try:
        sessions, limits, feed = await _console_column(runner, socket)

        await gateway.fit_pane_height(feed, 20)
        assert await _heights(runner, socket, sessions, limits, feed) == (17, 14, 11)

        await gateway.fit_pane_height(feed, 8)
        assert await _heights(runner, socket, sessions, limits, feed) == (17, 17, 8)
    finally:
        await _stop(runner, socket)
