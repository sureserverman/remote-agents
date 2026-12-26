"""A queued message reaches the Grok pane whose turn finished, once, and no other (Task 3.2).

On a real tmux server two disposable panes, A and B, draw Grok's measured busy screen until
their turn is let finish, then its idle composer. Each echoes typed text into the composer, so
the terminal reads its draft back as it would on Grok, and records what Enter submitted. The
hook events go through the real spool under Grok's licence, the real drain, the service's own
`_retry_waiting_messages`, the relay and the tmux terminal, with one set of turn markers.

A message is queued for A while it works. B finishing, A cancelling, A quitting and a duplicate
`Stop` release nothing. A's real `Stop` releases it once, into A alone.

Run alone: real-tmux tests fail spuriously beside another uv/pytest.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from owned_sockets import owned_socket
from owner_channels import recording_channels

from remote_agents.adapters.agents.activity_spool import spool_agent_event
from remote_agents.adapters.agents.cursor.generation import GROK as GROK_PROGRAM
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.registry import profile_composers, profile_trust_dialogs
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.adapters.sqlite.database import open_database, open_ui_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, LaunchProfile, TmuxTerminal
from remote_agents.application.activity import drain_activity
from remote_agents.application.prompt_relay import PromptRelay
from remote_agents.composition.service import _retry_waiting_messages
from remote_agents.domain.cli_generation import CliGeneration
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.state_machine import LifecycleEvent
from remote_agents.ports.message_relay import RelayOutcome
from remote_agents.ports.terminal import PromptReason

PROJECT = ProjectId("opaque-editor")
PROFILE = ProfileId("cursor-agent")
_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "grok_migration"

#: Busy until `flag` exists, then idle; echoes typed text into the composer; Enter submits it
#: to `submitted` (one line each) and starts a new turn on screen.
_AGENT = """\
import os, select, sys, tty
idle_path, busy_path, flag, submitted = sys.argv[1:5]
idle = open(idle_path, encoding="utf-8").read().rstrip("\\n").split("\\n")
busy = open(busy_path, encoding="utf-8").read().rstrip("\\n")
row = next(i for i, line in enumerate(idle) if "\\u276f" in line)
tty.setraw(sys.stdin.fileno())
def show(text):
    sys.stdout.write("\\x1b[2J\\x1b[H" + text.replace("\\n", "\\r\\n"))
    sys.stdout.flush()
def idle_with(draft):
    lines = list(idle)
    line = lines[row]
    start, end = line.index("\\u276f") + 2, line.rindex("\\u2502")
    lines[row] = line[:start] + draft.ljust(end - start)[: end - start] + line[end:]
    show("\\n".join(lines))
state, draft = "busy", ""
show(busy)
while True:
    if state == "busy" and os.path.exists(flag):
        os.unlink(flag)
        state, draft = "idle", ""
        idle_with(draft)
    ready, _, _ = select.select([sys.stdin], [], [], 0.05)
    if not ready:
        continue
    for ch in os.read(sys.stdin.fileno(), 4096).decode("utf-8", "replace"):
        if state != "idle":
            with open(submitted + ".stray", "a") as out:
                out.write(ch)
        elif ch == "\\r":
            with open(submitted, "a") as out:
                out.write(draft + "\\n")
            state, draft = "busy", ""
            show(busy)
        elif ch >= " ":
            draft += ch
            idle_with(draft)
"""


class Pane:
    def __init__(self, tmp_path: Path, name: str) -> None:
        self.session_id = SessionId.new()
        self.flag = tmp_path / f"{name}-finish"
        self.submitted = tmp_path / f"{name}-submitted.log"
        self.agent_id = str(uuid4())
        # Measured 2026-12-26: each pane's Grok runs its hooks in one terminal session, across
        # `/new`; a nested agent started by a command has another.
        self.terminal = {"a": 101, "b": 102}[name]

    def lines(self) -> list[str]:
        return self.submitted.read_text().splitlines() if self.submitted.exists() else []

    def stray(self) -> bytes:
        stray = Path(str(self.submitted) + ".stray")
        return stray.read_bytes() if stray.exists() else b""


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.socket = owned_socket()
        self.spool = tmp_path / "activity"
        self.spool.mkdir(mode=0o700)
        self.markers = FileTurnMarkers(self.spool)
        self.a, self.b = Pane(tmp_path, "a"), Pane(tmp_path, "b")
        agent = tmp_path / "grok_turns.py"
        agent.write_text(_AGENT, encoding="utf-8")
        profiles = {}
        for pane in (self.a, self.b):
            profiles[pane] = LaunchProfile(
                sys.executable,
                (
                    sys.executable,
                    str(agent),
                    str(_FIXTURES / "signed_in_idle_50.txt"),
                    str(_FIXTURES / "signed_in_busy_50.txt"),
                    str(pane.flag),
                    str(pane.submitted),
                ),
                {"PATH": os.environ["PATH"]},
                "[unified]",
                graceful_keys=("C-d", "C-d"),
            )
        self._profiles = profiles

        async def generation_of(_session_id: SessionId) -> CliGeneration:
            return GROK_PROGRAM

        self._generation_of = generation_of
        self._tmp = tmp_path
        self.domain = open_database(tmp_path / "sessions.sqlite3", migrations=MIGRATIONS)
        self.ui = open_ui_database(tmp_path / "ui.sqlite3")
        self.sessions = SQLiteSessionStore(self.domain)

    def terminal_for(self, pane: Pane) -> TmuxTerminal:
        return TmuxTerminal(
            TmuxGateway(self.socket, AsyncTmuxRunner(), intent_directory=self._tmp / "intents"),
            {PROJECT: self._tmp},
            {PROFILE: self._profiles[pane]},
            startup_timeout=5.0,
            composers=profile_composers(),
            trust_dialogs=profile_trust_dialogs(),
            generation_of=self._generation_of,
            turn_markers=self.markers,
        )

    async def start(self) -> None:
        for pane in (self.a, self.b):
            assert (await self.terminal_for(pane).launch(pane.session_id, PROJECT, PROFILE)).live
            await self.sessions.save(
                SessionRecord(
                    pane.session_id,
                    PROJECT,
                    PROFILE,
                    SessionDisplayIdentity("p", "cursor-agent", "regular", 1),
                    SessionState.RUNNING,
                    datetime.now(UTC),
                )
            )
            # Grok names the pane's conversation as it comes up.
            self.hook(pane, "SessionStart")
        # One terminal drives both panes, as the service's does: the profile only launches.
        self.terminal = self.terminal_for(self.a)
        self.relay = PromptRelay(
            self.terminal,
            SQLiteQueuedPromptStore(self.ui),
            self.sessions,
            queues_for=lambda profile: profile == PROFILE,
            turn_markers=self.markers,
        )
        self.composition = SimpleNamespace(
            prompt_relay=self.relay,
            relay_rechecks={},
            channels=recording_channels(),
        )

    def hook(self, pane: Pane, event: str, *, reason=None, turn=None, agent=None) -> None:
        agent = agent or pane.agent_id
        document = {
            "hook_event_name": event,
            "hookEventName": event[0].lower() + event[1:],
            "sessionId": agent,
            "session_id": agent,
            "cwd": str(self._tmp),
        }
        if reason is not None:
            document["reason"] = reason
        if turn is not None:
            document["promptId"] = f"{agent}-{turn}"
        spool_agent_event(
            io.BytesIO(json.dumps(document).encode()),
            activity_directory=self.spool,
            licence=lambda: hook_licence("grok"),
            hook_name="grok",
            environment={"REMOTE_AGENTS_SESSION_ID": str(pane.session_id)},
            terminal=lambda: (
                pane.terminal
                if agent == pane.agent_id
                else 900_000 + int(agent.replace("-", "")[:6], 16)
            ),
        )

    async def drain(self) -> list[str]:
        activities = list(drain_activity(self.spool))
        await _retry_waiting_messages(self.composition, activities)
        await asyncio.sleep(0.5)
        return [a.session_id for a in activities]

    async def finish_screen(self, pane: Pane) -> None:
        pane.flag.touch()
        for _ in range(50):
            if not pane.flag.exists():
                await asyncio.sleep(0.2)
                return
            await asyncio.sleep(0.05)
        raise AssertionError("the pane never finished its turn")

    def close(self) -> None:
        for pane in (self.a, self.b):
            subprocess.run(
                ("tmux", "-L", self.socket, "kill-session", "-t", f"=ra-{pane.session_id}"),
                capture_output=True,
            )
        self.domain.close()
        self.ui.close()


@pytest.fixture
async def rig(tmp_path: Path):
    rig = Rig(tmp_path)
    try:
        await rig.start()
        yield rig
    finally:
        rig.close()


async def test_one_queued_message_reaches_only_the_pane_whose_turn_finished(rig: Rig) -> None:
    a, b = rig.a, rig.b
    rig.hook(a, "UserPromptSubmit", turn=1)
    rig.hook(b, "UserPromptSubmit", turn=1)

    queued = await rig.relay.submit(a.session_id, "marker for A")
    assert queued.outcome is RelayOutcome.QUEUED

    # B finishes its own turn: a completion for B, and nothing typed anywhere.
    await rig.finish_screen(b)
    rig.hook(b, "Stop", reason="end_turn", turn=1)
    assert await rig.drain() == [str(b.session_id)]
    assert rig.relay.pending(a.session_id) is not None

    # A is cancelled: that is told, and is no completion, so nothing is typed.
    rig.hook(a, "StopCancelled", reason="user_interrupt", turn=1)
    assert await rig.drain() == [str(a.session_id)]
    assert rig.relay.pending(a.session_id) is not None
    assert a.lines() == [] and a.stray() == b""
    # It starts again.
    rig.hook(a, "UserPromptSubmit", turn=2)
    # A nested `grok` a tool started in A ends its own turn: not A's.
    child = str(uuid4())
    rig.hook(a, "UserPromptSubmit", turn=1, agent=child)
    rig.hook(a, "Stop", reason="end_turn", turn=1, agent=child)
    assert await rig.drain() == []
    assert rig.relay.pending(a.session_id) is not None

    # A finishes: one completion, one submission, into A.
    await rig.finish_screen(a)
    rig.hook(a, "Stop", reason="end_turn", turn=2)
    assert await rig.drain() == [str(a.session_id)]
    assert rig.relay.pending(a.session_id) is None
    assert a.lines() == ["marker for A"]

    # The same Stop again, and A's idle quit: nothing more.
    rig.hook(a, "Stop", reason="end_turn", turn=2)
    rig.hook(a, "Stop", reason="shutdown")
    assert await rig.drain() == []
    assert a.lines() == ["marker for A"]
    assert b.lines() == []
    assert a.stray() == b"" and b.stray() == b""


async def test_an_idle_quit_never_releases_the_queued_message(rig: Rig) -> None:
    a = rig.a
    rig.hook(a, "UserPromptSubmit", turn=1)
    assert (await rig.relay.submit(a.session_id, "held")).outcome is RelayOutcome.QUEUED
    await rig.finish_screen(a)
    rig.hook(a, "Stop", reason="shutdown")
    assert await rig.drain() == []
    assert rig.relay.pending(a.session_id) is not None
    assert a.lines() == [] and a.stray() == b""


async def test_an_owner_draft_in_the_finished_pane_gets_nothing_typed_onto_it(rig: Rig) -> None:
    a = rig.a
    told = []

    async def announce(session_id, result):
        told.append((session_id, result.outcome, result.reason))

    rig.composition.channels = recording_channels(announce=announce)
    rig.hook(a, "UserPromptSubmit", turn=1)
    assert (await rig.relay.submit(a.session_id, "queued")).outcome is RelayOutcome.QUEUED
    await rig.finish_screen(a)
    target = f"=ra-{a.session_id}:"
    subprocess.run(("tmux", "-L", rig.socket, "send-keys", "-t", target, "-l", "owner draft"))
    await asyncio.sleep(0.3)
    rig.hook(a, "Stop", reason="end_turn", turn=1)
    assert await rig.drain() == [str(a.session_id)]
    assert [(s, o) for s, o, _ in told] == [(str(a.session_id), RelayOutcome.REFUSED)]
    assert told[0][2] is PromptReason.COMPOSING
    # DEC-099: a composer holding text is refused, not queued, and the owner is told so.
    assert rig.relay.pending(a.session_id) is None
    screen = subprocess.run(
        ("tmux", "-L", rig.socket, "capture-pane", "-p", "-t", target),
        capture_output=True,
        text=True,
    ).stdout
    assert "❯ owner draft " in screen and "queued" not in screen
    assert a.lines() == [] and a.stray() == b""


async def test_a_completion_for_a_session_that_ended_types_nothing(rig: Rig) -> None:
    """A stale root: the pane's variable names a session the service no longer runs."""
    b = rig.b
    rig.hook(b, "UserPromptSubmit", turn=1)
    assert (await rig.relay.submit(b.session_id, "queued")).outcome is RelayOutcome.QUEUED
    await rig.sessions.record_event(b.session_id, LifecycleEvent.GRACEFUL_STOP_REQUESTED)
    assert (await rig.sessions.get(b.session_id)).state is not SessionState.RUNNING
    await rig.finish_screen(b)
    rig.hook(b, "Stop", reason="end_turn", turn=1)
    assert await rig.drain() == [str(b.session_id)]
    assert rig.relay.pending(b.session_id) is None
    assert b.lines() == [] and b.stray() == b""
