"""A Grok Build pane whose screen changes between the look and the keys gets no key (Task 2.2).

On a real tmux server, a disposable pane draws Grok's measured idle composer. The terminal looks
at it and reads it idle. Then the pane redraws, as a running turn for the prompt and as a
permission card for the stop and for the interrupt of a marked turn. Each send judges the screen
again, under the key lock it types under, so none types anything: every byte the pane receives is
recorded, and none arrives. The same record shows the one key an interrupt of a running turn does
send.

Run alone: real-tmux tests fail spuriously beside another uv/pytest.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
from owned_sockets import owned_socket

from remote_agents.adapters.agents.cursor.generation import GROK as GROK_PROGRAM
from remote_agents.adapters.agents.registry import profile_composers, profile_trust_dialogs
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, LaunchProfile, TmuxTerminal
from remote_agents.domain.cli_generation import CliGeneration
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.ports.terminal import AGENT_ASKING, PromptOutcome
from remote_agents.ports.turn_interrupt import InterruptOutcome

PROJECT = ProjectId("opaque-editor")
PROFILE = ProfileId("cursor-agent")
_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "grok_migration"

#: Draws one screen, then another once `flag` exists, and records every byte it is sent.
_AGENT = """\
import os, select, sys, termios, tty
idle, busy, flag, typed = sys.argv[1:5]
tty.setraw(sys.stdin.fileno())
def draw(path):
    text = open(path, encoding="utf-8").read().rstrip("\\n")
    sys.stdout.write("\\x1b[2J\\x1b[H" + text.replace("\\n", "\\r\\n"))
    sys.stdout.flush()
draw(idle)
shown = False
while True:
    if not shown and os.path.exists(flag):
        draw(busy)
        shown = True
    ready, _, _ = select.select([sys.stdin], [], [], 0.05)
    if ready:
        data = os.read(sys.stdin.fileno(), 4096)
        with open(typed, "ab") as out:
            out.write(data)
"""


class Rig:
    def __init__(self, tmp_path: Path, then: str = "signed_in_busy_50.txt") -> None:
        self.socket = owned_socket()
        self.flag = tmp_path / "turn-started"
        self.typed = tmp_path / "typed.log"
        agent = tmp_path / "grok_screens.py"
        agent.write_text(_AGENT, encoding="utf-8")
        profile = LaunchProfile(
            sys.executable,
            (
                sys.executable,
                str(agent),
                str(_FIXTURES / "signed_in_idle_50.txt"),
                str(_FIXTURES / then),
                str(self.flag),
                str(self.typed),
            ),
            {"PATH": os.environ["PATH"]},
            "[unified]",
            graceful_keys=("C-d", "C-d"),
        )

        async def generation_of(_session_id: SessionId) -> CliGeneration:
            return GROK_PROGRAM

        self.terminal = TmuxTerminal(
            TmuxGateway(self.socket, AsyncTmuxRunner(), intent_directory=tmp_path / "intents"),
            {PROJECT: tmp_path},
            {PROFILE: profile},
            startup_timeout=5.0,
            composers=profile_composers(),
            trust_dialogs=profile_trust_dialogs(),
            generation_of=generation_of,
            turn_markers=FileTurnMarkers(tmp_path),
        )
        self.session_id = SessionId.new()
        self.markers = FileTurnMarkers(tmp_path)

    def capture(self) -> str:
        return subprocess.run(
            ("tmux", "-L", self.socket, "capture-pane", "-p", "-t", f"=ra-{self.session_id}:"),
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def close(self) -> None:
        subprocess.run(
            ("tmux", "-L", self.socket, "kill-session", "-t", f"=ra-{self.session_id}"),
            capture_output=True,
        )


@pytest.fixture
async def rig(tmp_path: Path, request: pytest.FixtureRequest):
    rig = Rig(tmp_path, *getattr(request, "param", ()))
    try:
        yield rig
    finally:
        rig.close()


async def _looked_idle_then_changed(rig: Rig, drawn: str) -> None:
    assert (await rig.terminal.launch(rig.session_id, PROJECT, PROFILE)).live
    for _ in range(50):
        if await rig.terminal.pane_idle(rig.session_id):
            break
        await asyncio.sleep(0.1)
    else:
        raise AssertionError(f"the pane never read idle:\n{rig.capture()}")
    rig.flag.touch()
    for _ in range(50):
        if drawn in rig.capture():
            return
        await asyncio.sleep(0.1)
    raise AssertionError("the second screen never drew")


async def test_a_prompt_onto_a_screen_that_changed_after_the_look_types_nothing(rig: Rig) -> None:
    await _looked_idle_then_changed(rig, "[stop]")

    delivery = await rig.terminal.send_prompt(rig.session_id, "hello")
    await asyncio.sleep(0.5)

    assert delivery.outcome is PromptOutcome.REFUSED
    assert not rig.typed.exists(), rig.typed.read_bytes()


@pytest.mark.parametrize("rig", [("signed_in_permission_50.txt",)], indirect=True)
async def test_a_stop_onto_a_screen_that_changed_after_the_look_types_nothing(rig: Rig) -> None:
    await _looked_idle_then_changed(rig, ":select")

    observation = await rig.terminal.graceful_stop(rig.session_id, PROFILE)
    await asyncio.sleep(0.5)

    assert observation.detail == AGENT_ASKING and observation.live
    assert not rig.typed.exists(), rig.typed.read_bytes()


def _marked(rig: Rig) -> datetime:
    rig.markers.start(str(rig.session_id), owner="the-agent")
    started = rig.markers.started_at(str(rig.session_id))
    assert started is not None
    return started


async def test_an_interrupt_of_the_running_turn_types_one_ctrl_c(rig: Rig) -> None:
    await _looked_idle_then_changed(rig, "[stop]")
    started = _marked(rig)
    assert await rig.terminal.running_turn(rig.session_id) == started

    # This stand-in goes on drawing its turn, so nothing confirms the key and none follows it.
    said = await rig.terminal.interrupt_turn(rig.session_id, started)

    assert said is InterruptOutcome.UNAVAILABLE
    assert rig.typed.read_bytes() == b"\x03"


@pytest.mark.parametrize("rig", [("signed_in_permission_50.txt",)], indirect=True)
async def test_an_interrupt_onto_a_question_that_arrived_types_nothing(rig: Rig) -> None:
    await _looked_idle_then_changed(rig, ":select")

    said = await rig.terminal.interrupt_turn(rig.session_id, _marked(rig))
    await asyncio.sleep(0.5)

    assert said is InterruptOutcome.ASKING
    assert not rig.typed.exists(), rig.typed.read_bytes()
