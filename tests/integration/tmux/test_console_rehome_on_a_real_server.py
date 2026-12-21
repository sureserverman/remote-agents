"""An agent whose own window is gone goes home, never into the console's column.

Read off the owner's console on 2026-12-21. The console was showing agent A, so the projects
surface was parked in A's window. oomd killed the surface (its process group held OpenCode's
shared server at 12.8 GB), A's window lost its only pane and tmux destroyed it. `ensure` then
rebuilt the surface in the console's column. The next `show` traded A with that surface, so A
landed in the column with no window of its own, and every later pass reported "its own window
holds 0 panes, so it was left where it is".

Real tmux, because the defect is about what `join-pane`, `swap-pane` and session destruction
do to window membership, which a fake port only restates.
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from remote_agents.adapters.tmux.codec import CONSOLE_SESSION_NAME, pane_mark_args
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner
from remote_agents.application.console import ConsoleComposer
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.console import ConsolePaneSlot

_IDLE = ("sleep", "600")


class _Server:
    def __init__(self, cwd: Path) -> None:
        self.socket = f"remote-agents-test-rehome-{uuid4().hex}"
        self.cwd = cwd

    def tmux(self, *args: str) -> str:
        return subprocess.run(
            ["tmux", "-L", self.socket, *args], capture_output=True, text=True, check=True
        ).stdout

    def composer(self) -> ConsoleComposer:
        return ConsoleComposer(
            TmuxGateway(self.socket, AsyncTmuxRunner()),
            _IDLE,
            self.cwd,
            projects_command=_IDLE,
            panes_command=_IDLE,
            pane_commands=dict.fromkeys(ConsolePaneSlot, _IDLE),
            reserved_keys={},
        )

    def agent(self) -> SessionId:
        session_id = SessionId.new()
        self.tmux("new-session", "-d", "-s", f"ra-{session_id}", "-x", "80", "-y", "24", *_IDLE)
        for mark in pane_mark_args(session_id, ProjectId("opaque-x"), ProfileId("opencode")):
            self.tmux(*mark)
        return session_id

    def panes(self) -> list[tuple[str, str, int, str, str]]:
        """(session, pane id, index, identity mark, slot mark) for every pane on the server."""
        rows = self.tmux(
            "list-panes",
            "-a",
            "-F",
            "#{session_name}|#{pane_id}|#{pane_index}|#{@remote_agents_id}"
            "|#{@remote_agents_console_slot}",
        )
        out = []
        for line in rows.splitlines():
            session, pane, index, identity, slot = line.split("|")
            out.append((session, pane, int(index), identity, slot))
        return out

    def pane_of(self, session_id: SessionId) -> tuple[str, str, int, str, str]:
        (row,) = [row for row in self.panes() if row[3] == str(session_id)]
        return row

    def surface(self) -> tuple[str, str, int, str, str]:
        (row,) = [row for row in self.panes() if row[4] == ConsolePaneSlot.PROJECTS.value]
        return row

    def kill(self) -> None:
        subprocess.run(["tmux", "-L", self.socket, "kill-session", "-a"], capture_output=True)
        subprocess.run(
            ["tmux", "-L", self.socket, "kill-session", "-t", f"={CONSOLE_SESSION_NAME}"],
            capture_output=True,
        )


@pytest.fixture
def server(tmp_path: Path):
    built = _Server(tmp_path)
    yield built
    built.kill()


def _record(session_id: SessionId) -> SessionRecord:
    return SessionRecord(
        session_id,
        ProjectId("opaque-x"),
        ProfileId("opencode"),
        SessionDisplayIdentity("opaque-x", "opencode", "regular", 1),
        SessionState.RUNNING,
        datetime(2026, 12, 21, 18, 52, tzinfo=UTC),
    )


async def _the_surface_dies_while_a_is_shown(server: _Server) -> tuple[ConsoleComposer, SessionId]:
    """Show A, kill the surface parked in A's window, let `ensure` rebuild it in the column."""
    composer = server.composer()
    assert await composer.ensure()
    a = server.agent()
    assert await composer.show(a) is None
    parked = server.surface()
    assert parked[0] == f"ra-{a}", "the surface was not parked in A's window"
    server.tmux("kill-pane", "-t", parked[1])
    assert f"ra-{a}" not in {row[0] for row in server.panes()}, "A's window survived"
    assert await composer.ensure()
    assert server.pane_of(a)[0] == CONSOLE_SESSION_NAME
    assert server.surface()[0] == CONSOLE_SESSION_NAME
    return composer, a


async def test_showing_another_session_sends_a_home_instead_of_into_the_column(
    server: _Server,
) -> None:
    composer, a = await _the_surface_dies_while_a_is_shown(server)
    b = server.agent()

    assert await composer.show(b) is None

    assert server.pane_of(a)[0] == f"ra-{a}", "A was not given its own window back"
    assert [row for row in server.panes() if row[0] == f"ra-{a}"] == [server.pane_of(a)], (
        "A's recreated window holds more than A"
    )
    shown = server.pane_of(b)
    assert (shown[0], shown[2]) == (CONSOLE_SESSION_NAME, 0), "B is not in the left slot"
    assert server.surface()[0] == f"ra-{b}", "the surface was not parked in B's window"
    console = [row for row in server.panes() if row[0] == CONSOLE_SESSION_NAME]
    assert sorted(row[4] for row in console if row[4]) == sorted(
        slot.value for slot in ConsolePaneSlot if slot is not ConsolePaneSlot.PROJECTS
    )
    assert [row[3] for row in console if row[3]] == [str(b)], "an agent is in the column"


async def test_the_sessions_reload_sends_a_stranded_agent_home_and_leaves_the_shown_one(
    server: _Server,
) -> None:
    """The owner's end state: A in the column, B in the slot, the surface in B's window."""
    composer, a = await _the_surface_dies_while_a_is_shown(server)
    b = server.agent()
    # The old exchange, by hand: A traded with the column's surface, then B into the slot.
    server.tmux("swap-pane", "-d", "-s", server.pane_of(a)[1], "-t", server.surface()[1])
    server.tmux("swap-pane", "-d", "-s", server.pane_of(b)[1], "-t", server.surface()[1])
    assert server.pane_of(a)[0] == CONSOLE_SESSION_NAME and server.pane_of(a)[2] != 0
    assert server.surface()[0] == f"ra-{b}"

    await composer.sync((_record(a), _record(b)))

    assert server.pane_of(a)[0] == f"ra-{a}", "A is still stranded in the console"
    shown = server.pane_of(b)
    assert (shown[0], shown[2]) == (CONSOLE_SESSION_NAME, 0), "the shown session was moved"
    assert server.surface()[0] == f"ra-{b}"
