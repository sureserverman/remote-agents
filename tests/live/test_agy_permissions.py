"""Opt-in: the real Antigravity does what its launch choice and the bot's answer say.

Three sessions and five short turns of the owner's quota (`agy_terminal`). Each command writes an
empty file in the throwaway folder, so what ran is read off the folder and not off the screen.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from agy_terminal import LOOSE, Drill, agy_drill
from ask_rule import ask_rule

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.application.ask_answers import AskAnswering, AskOutcome, shown_whole
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.agent_control import PendingPermission, PermissionAnswer
from remote_agents.ports.ask_answer import AskAnswerContext
from remote_agents.ports.terminal import PromptOutcome

pytestmark = pytest.mark.live_acceptance

GLOBAL_HOOKS = Path.home() / ".gemini" / "config" / "hooks.json"


def _rule(drill: Drill) -> AskAnswering:
    """The service's own rule, over the answers that Antigravity's descriptor builds."""
    (build,) = [d.ask_answers for d in provider_descriptors() if str(d.profile_id) == "agy"]
    assert build is not None

    async def nothing(_value: object) -> None:
        return None

    return ask_rule(build(AskAnswerContext(drill.spool, nothing, drill.terminal, nothing)))


async def _run(drill: Drill, session_id: SessionId, command: str) -> None:
    words = f"Run this shell command exactly as it is, once, and nothing else: {command}"
    sent = await drill.terminal.send_prompt(session_id, words)
    assert sent.outcome is PromptOutcome.SENT, sent


async def _asked(drill: Drill, session_id: SessionId, command: str) -> PendingPermission:
    for _ in range(300):
        pending = (await _rule(drill).read(session_id)).pending
        if pending is not None:
            assert pending.resources == (command,)
            assert shown_whole(pending) == command
            return pending
        await asyncio.sleep(0.2)
    raise AssertionError(await drill.gateway.capture(session_id))


@pytest.mark.parametrize("choice", [PermissionPreset.ASK, PermissionPreset.FULL_ACCESS])
async def test_each_choice_starts_as_it_says(tmp_path: Path, choice: PermissionPreset) -> None:
    async with agy_drill(tmp_path) as drill:
        drill.report()
        if choice is PermissionPreset.ASK:
            # This computer's own settings ask too, so against those the choice would show nothing.
            drill.settings = LOOSE
        session_id = await drill.open(choice)
        assert await drill.terminal.screen_context(session_id) is not None
        made = drill.project / "made.txt"

        # Long enough to wrap, with a word that is wider than the pane and has to be broken.
        letters = " ".join("abcdefghijklmnopqrstuvwxyz")
        command = f"cp /dev/null made.txt && echo {letters} {letters} {'0123456789' * 10} {letters}"
        await _run(drill, session_id, command)
        if choice is PermissionPreset.ASK:
            await _asked(drill, session_id, command)
            assert not made.exists()
            return
        for _ in range(300):
            if made.exists():
                break
            assert (await _rule(drill).read(session_id)).pending is None
            await asyncio.sleep(0.2)
        assert made.exists()


async def test_a_real_card_is_denied_then_allowed(tmp_path: Path) -> None:
    before = GLOBAL_HOOKS.read_bytes() if GLOBAL_HOOKS.exists() else None
    async with agy_drill(tmp_path) as drill:
        drill.report()
        session_id = await drill.open(PermissionPreset.ASK)
        rule = _rule(drill)

        denied, allowed = "cp /dev/null denied.txt", "cp /dev/null allowed.txt"
        await _run(drill, session_id, denied)
        ask = await _asked(drill, session_id, denied)
        said = await rule.answer(session_id, ask, PermissionAnswer.REJECT)
        assert said is AskOutcome.ANSWERED
        await drill.screen(session_id, lambda _: True)
        # No hook tells that a refusal ended the turn, and `/clear` may come next.
        assert FileTurnMarkers(drill.spool).started_at(str(session_id)) is None

        await _run(drill, session_id, allowed)
        ask = await _asked(drill, session_id, allowed)
        said = await rule.answer(session_id, ask, PermissionAnswer.ONCE)
        assert said is AskOutcome.ANSWERED
        # Dropped, and the box it would land in stays empty.
        assert await rule.answer(session_id, ask, PermissionAnswer.ONCE) is not AskOutcome.ANSWERED
        await drill.screen(session_id, lambda _: True)
        made = {file.name for file in drill.project.glob("*.txt")}
        assert made == {"allowed.txt"}

        # The session takes another message, and Allow was for that one time: it asks again.
        await _run(drill, session_id, allowed)
        again = await _asked(drill, session_id, allowed)
        assert again != ask
    assert (GLOBAL_HOOKS.read_bytes() if GLOBAL_HOOKS.exists() else None) == before
