"""Opt-in: a whole session of the real Pi, driven by the terminal the service uses (`pi_drill`)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pi_drill import PI, PROJECT, pi_drill
from pi_stand_in import ANSWER, TAKE_YOUR_TIME

from remote_agents.domain.models import SessionId
from remote_agents.domain.trust import TrustState
from remote_agents.ports.terminal import PromptOutcome, PromptReason

pytestmark = pytest.mark.live_acceptance

TWO_LINES = "hello from the relay\nand its second line"


async def test_a_session_is_launched_told_stopped_listed_and_resumed(tmp_path: Path) -> None:
    async with pi_drill(tmp_path) as drill:
        first = SessionId.new()
        launched = await drill.terminal.launch(first, PROJECT, PI)
        assert launched.live and not launched.awaiting_trust, launched.detail
        await drill.screen(first, lambda _: True)
        assert await drill.history() == []

        sent = await drill.terminal.send_prompt(first, TWO_LINES)
        assert sent.outcome is PromptOutcome.SENT, sent
        await drill.screen(first, lambda shown: ANSWER in shown)
        assert drill.model.prompts == [TWO_LINES]

        await drill.terminal.send_prompt(first, "/name the stand-in session")
        await drill.screen(first, lambda shown: "the stand-in session" in shown)
        assert drill.model.prompts == [TWO_LINES], "the command went to the model"

        stopped = await drill.terminal.graceful_stop(first, PI)
        assert stopped.preserved, stopped.detail
        await drill.terminal.cleanup(first)

        (kept,) = await drill.history()
        assert kept.summary.description == "the stand-in session"

        second = SessionId.new()
        resumed = await drill.terminal.resume(second, PROJECT, PI, kept.provider_conversation_id)
        assert resumed.live and not resumed.awaiting_trust, resumed.detail
        await drill.screen(second, lambda shown: ANSWER in shown)
        assert drill.model.prompts == [TWO_LINES], "a resume asked the model something"


async def test_a_message_sent_into_a_running_turn_is_refused_and_not_typed(tmp_path: Path) -> None:
    async with pi_drill(tmp_path) as drill:
        session_id = SessionId.new()
        await drill.terminal.launch(session_id, PROJECT, PI)
        await drill.screen(session_id, lambda _: True)
        await drill.terminal.send_prompt(session_id, TAKE_YOUR_TIME)

        for _ in range(5):
            sent = await drill.terminal.send_prompt(session_id, "typed too early")
            assert (sent.outcome, sent.reason) == (PromptOutcome.REFUSED, PromptReason.BUSY)
            assert "typed too early" not in await drill.gateway.capture(session_id)
            await asyncio.sleep(1)

        await drill.screen(session_id, lambda shown: ANSWER in shown)
        assert (await drill.terminal.send_prompt(session_id, "now")).outcome is PromptOutcome.SENT
        await drill.screen(session_id, lambda shown: shown.count(ANSWER) == 2)
        assert drill.model.prompts == [TAKE_YOUR_TIME, "now"]


async def test_the_trust_question_is_seen_and_answered_from_outside(tmp_path: Path) -> None:
    async with pi_drill(tmp_path) as drill:
        drill.ask_about_trust()
        session_id = SessionId.new()

        launched = await drill.terminal.launch(session_id, PROJECT, PI)
        assert launched.awaiting_trust
        answer = await drill.terminal.answer_trust(session_id)

        assert answer.pressed and answer.observed is not TrustState.AWAITING
        await drill.screen(session_id, lambda _: True)
        saved = (drill.home / ".pi" / "agent" / "trust.json").read_text()
        assert str(drill.project.resolve()) in saved and "true" in saved


async def test_a_resume_that_meets_the_question_says_so_and_a_no_ends_it(tmp_path: Path) -> None:
    async with pi_drill(tmp_path) as drill:
        first = SessionId.new()
        await drill.terminal.launch(first, PROJECT, PI)
        await drill.screen(first, lambda _: True)
        await drill.terminal.send_prompt(first, "hello")
        await drill.screen(first, lambda shown: ANSWER in shown)
        await drill.terminal.graceful_stop(first, PI)
        await drill.terminal.cleanup(first)
        (kept,) = await drill.history()
        drill.ask_about_trust()

        second = SessionId.new()
        resumed = await drill.terminal.resume(second, PROJECT, PI, kept.provider_conversation_id)
        assert resumed.awaiting_trust, "the question came later than the resume waited for it"
        declined = await drill.terminal.decline_trust(second)

        assert not declined.live
        assert await drill.terminal.inspect(second) is None
        assert not (drill.home / ".pi" / "agent" / "trust.json").exists()
