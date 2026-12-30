"""Live: the owner's relay hands OpenCode a message once, through its server or its composer.

Opt-in only (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). The installed OpenCode runs in a throwaway home
with its own network, against the loopback model of `opencode_shared`, which asks for one shell
approval in every turn. The sessions, the relay and its queue are composed as the service composes
them. Nothing here reaches a provider or the owner's panes.

This file is also the drill itself: `run_isolated` runs it as a script inside the sandbox.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from opencode_shared import LabFailure, SharedServiceLab, run_isolated

pytestmark = pytest.mark.live_acceptance

SECONDS = 150
DRAFT = "half a thought"


def unavailable() -> str | None:
    """Unlike `opencode_shared.unavailable`, no one version: the route must hold on the one the
    owner has installed."""
    executable = shutil.which("opencode")
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or executable is None:
        return "requires live acceptance and installed OpenCode 2"
    found = subprocess.run(
        [executable, "--version"], capture_output=True, text=True, check=True, timeout=10
    ).stdout.strip()
    return None if found.startswith("opencode v2.") else f"requires OpenCode 2, found {found}"


@pytest.mark.parametrize("kind", ["shared", "private"])
def test_the_relay_hands_opencode_each_message_once(kind: str, tmp_path: Path) -> None:
    reason = unavailable()
    if reason:
        pytest.skip(reason)

    facts = run_isolated(Path(__file__).resolve(), kind, tmp_path, timeout=SECONDS)

    print(json.dumps(facts, indent=1))
    assert facts["on_the_shared_service"] is (kind == "shared")
    # OpenCode creates a conversation at its first prompt, so that one is typed. Whether a paste
    # is seen to land is not this test's: the model asks at once, and its question covers the input.
    typed = {"pastes": 1, "turns": 1}
    assert facts["first"].pop("outcome") in ("sent", "unconfirmed") and facts["first"] == typed
    assert facts["over_a_draft"] == {"outcome": "sent", "pastes": 0, "turns": 1}
    assert facts["during_a_question"] == ["queued", "dialog"]
    assert facts["held"] == {"outcome": "sent", "pastes": 0, "turns": 1}
    assert facts["the_queue_afterwards"] == {"pending": False, "retried_again": None}
    assert facts["the_draft_is_still_there"]
    # The pane tells the server which agent was picked in it only with a message typed there.
    assert facts["on_another_agent"].pop("outcome") in ("sent", "unconfirmed")
    assert facts["on_another_agent"] == typed
    assert facts["on_the_same_agent_again"] == {"outcome": "sent", "pastes": 0, "turns": 1}
    if kind == "shared":
        assert facts["after_new"].pop("outcome") in ("sent", "unconfirmed")
        assert facts["after_new"] == typed
        assert facts["the_pane_drew_it"]
    else:
        assert facts["server_stopped"]["pastes"] == 1


# ------------------------------------------------------------------------- the inside


@dataclass
class Relayed:
    """One composed OpenCode session, and the relay that hands it the owner's messages."""

    lab: SharedServiceLab
    rig: Any
    paths: Any
    launched: Any
    relay: Any
    pastes: list[str]


@contextlib.asynccontextmanager
async def relayed(kind: str, root: Path) -> AsyncIterator[Relayed]:
    from test_opencode_restart_pass_ownership import OPENCODE, _Rig, _running, _wait_composer
    from test_opencode_shared_service import _composed_home, _install_plugin

    from remote_agents.adapters.sqlite.database import (
        open_database,
        open_ui_database,
        ui_database_path,
    )
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
    from remote_agents.application.commands import LaunchCommand
    from remote_agents.application.prompt_relay import PromptRelay

    with SharedServiceLab(root / "lab") as lab:
        if kind == "private":
            lab.settings_path.write_text('{"disabled": true}', encoding="utf-8")
        # The folder above, because a socket path may hold only 107 bytes.
        os.environ.update(lab.environment | {"TMUX_TMPDIR": str(root)})
        paths = _composed_home(lab)
        _install_plugin(lab, paths, "plugin")
        rig = _Rig(paths, open_database(paths.database_path, migrations=MIGRATIONS))
        use, terminal = rig.backend.sessions, rig.terminal
        launched = await use.launch(LaunchCommand(rig.project_id, OPENCODE, "drill", "drill"))
        if launched.server_hold is not None:
            raise LabFailure(f"the session was held: {launched.server_hold}")
        await _running(rig, launched.record.session_id)
        await _wait_composer(rig, launched.record.session_id)

        pastes: list[str] = []
        paste = terminal.send_prompt

        async def counted(session_id, text):
            pastes.append(text)
            return await paste(session_id, text)

        terminal.send_prompt = counted
        relay = PromptRelay(
            terminal,
            SQLiteQueuedPromptStore(open_ui_database(ui_database_path(paths.database_path))),
            rig.store,
            queues_for=lambda profile: True,
            stuck=rig.backend.pane_reconnect.stale,
            turn_running=use.working,
            delivery=rig.backend.message_delivery,
        )
        yield Relayed(lab, rig, paths, launched, relay, pastes)


async def _drill(kind: str, root: Path) -> str:
    from test_opencode_shared_service import _soon

    from remote_agents.application.activity import drain_activity
    from remote_agents.ports.agent_activity import ActivityKind
    from remote_agents.ports.agent_control import PermissionAnswer

    async with relayed(kind, root) as up:
        lab, rig, paths, launched = up.lab, up.rig, up.paths, up.launched
        relay, pastes = up.relay, up.pastes
        use, terminal, session = rig.backend.sessions, rig.terminal, launched.record.session_id

        async def shows(words: str) -> bool:
            return words in await terminal.capture(session)

        async def finished() -> bool:
            events = drain_activity(paths.activity_directory)
            return any(event.kind is ActivityKind.COMPLETED for event in events)

        async def turn(marker: str) -> None:
            """The turn this message started: its one question, answered, and its end."""
            asked = await _soon(partial(use.pending_permission, session))
            if asked is None:
                raise LabFailure(f"{marker} started no turn:\n{await terminal.capture(session)}")
            drain_activity(paths.activity_directory)
            if not await use.answer_permission(
                session, asked.request_id, PermissionAnswer.ONCE, expected=asked
            ):
                raise LabFailure(f"the question of {marker} was not answered")
            if not await _soon(finished):
                raise LabFailure(f"the plugin never said that {marker} finished")

        async def idle() -> bool:
            return await use.working(session) is False

        async def settled(marker: str, result, before: int) -> dict[str, Any]:
            """What became of one message, once a second copy of it would have shown."""
            await _soon(idle)
            await asyncio.sleep(2)
            if await use.pending_permission(session) is not None:
                raise LabFailure(f"a second turn runs after {marker}")
            return {
                "outcome": result.outcome.value,
                "pastes": len(pastes) - before,
                "turns": lab.continuations(marker),
            }

        async def keys(*arguments: str) -> None:
            inventory = await terminal._gateway.inventory()
            (pane,) = (each.pane_id for each in inventory.managed if each.session_id == session)
            command = ("tmux", "-L", "remote-agents", "send-keys", "-t", pane, *arguments)
            subprocess.run(command, check=True, timeout=10)

        facts: dict[str, Any] = {
            "on_the_shared_service": rig.backend.shared_server(launched.record)
        }

        before, sent = len(pastes), await relay.submit(session, "MARKER_FIRST hello")
        await turn("MARKER_FIRST")
        facts["first"] = await settled("MARKER_FIRST", sent, before)

        await keys("-l", DRAFT)
        if not await _soon(partial(shows, DRAFT)):
            raise LabFailure("the draft was not drawn")
        before, sent = len(pastes), await relay.submit(session, "MARKER_DRAFT hello")
        if not await _soon(partial(use.pending_permission, session)):
            raise LabFailure(f"the message over a draft started no turn: {sent}")
        held = await relay.submit(session, "MARKER_HELD hello")
        facts["during_a_question"] = [held.outcome.value, held.reason and held.reason.value]
        await turn("MARKER_DRAFT")
        facts["over_a_draft"] = await settled("MARKER_DRAFT", sent, before)

        before, sent = len(pastes), await relay.retry(session)
        if sent is None:
            raise LabFailure("the held message was gone before its retry")
        await turn("MARKER_HELD")
        facts["held"] = await settled("MARKER_HELD", sent, before)
        facts["the_queue_afterwards"] = {
            "pending": relay.pending(session) is not None,
            "retried_again": await relay.retry(session),
        }
        facts["the_draft_is_still_there"] = await shows(DRAFT)
        await keys(*["BSpace"] * len(DRAFT))
        await asyncio.sleep(1)

        await keys("BTab")
        if not await _soon(partial(shows, "Plan · ")):
            raise LabFailure("Shift+Tab did not change the agent")
        for fact, marker in (
            ("on_another_agent", "MARKER_PLAN"),
            ("on_the_same_agent_again", "MARKER_AGAIN"),
        ):
            before, sent = len(pastes), await relay.submit(session, f"{marker} hello")
            await turn(marker)
            facts[fact] = await settled(marker, sent, before)

        if kind == "shared":
            # The pane leaves the conversation, and the message must follow the pane.
            await keys("-l", "/new")
            await asyncio.sleep(1)
            await keys("Enter")
            if not await _soon(partial(shows, "Ask anything")):
                raise LabFailure("/new opened no empty conversation")
            await asyncio.sleep(1)
            before, sent = len(pastes), await relay.submit(session, "MARKER_NEW hello")
            facts["the_pane_drew_it"] = bool(await _soon(partial(shows, "MARKER_NEW hello")))
            if not await asyncio.to_thread(_approve_any, lab):
                raise LabFailure("the message after /new started no turn")
            facts["the_pane_drew_it"] &= bool(await _soon(partial(shows, "verified MARKER_NEW")))
            facts["after_new"] = await settled("MARKER_NEW", sent, before)
        else:
            await rig.runtime.servers["opencode"].stop(session)
            before, sent = len(pastes), await relay.submit(session, "MARKER_GONE hello")
            facts["server_stopped"] = {
                "outcome": sent.outcome.value,
                "reason": sent.reason and sent.reason.value,
                "pastes": len(pastes) - before,
            }
        return lab.receipt(facts)


def _approve_any(lab: SharedServiceLab) -> bool:
    """Answer the one open question of the service, whichever conversation asks it."""
    from opencode_shared import http, wait_until

    service = lab.service()
    if service is None:
        return False
    ask = partial(http, password=service["password"])

    def answered() -> bool:
        _status, listing = ask("/api/session")
        for row in (listing or {}).get("data", []):
            path = f"/api/session/{row['id']}/permission"
            _status, asked = ask(path)
            for request in (asked or {}).get("data", []):
                body = {"decision": "once"}
                return ask(f"{path}/{request['id']}/reply", "POST", body)[0] == 204
        return False

    return bool(wait_until(answered, timeout=20))


if __name__ == "__main__":
    # The rigs it shares with its neighbours, found beside this file.
    Path(sys.argv[2]).write_text(asyncio.run(_drill(sys.argv[1], Path(os.environ["HOME"]))))
