"""Opt-in: a whole session of the real Antigravity, driven by the terminal the service uses.

It spends two short turns of the owner's quota (`agy_terminal`).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from agy_terminal import AGY, PROJECT, agy_drill

from remote_agents.domain.models import SessionId
from remote_agents.domain.trust import TrustState
from remote_agents.ports.terminal import PromptOutcome

pytestmark = pytest.mark.live_acceptance


def _answers(shown: str, word: str) -> int:
    """How many rows of the transcript are the answer `word` alone."""
    return sum(row.strip() == word for row in shown.splitlines())


async def test_a_session_is_trusted_told_stopped_listed_and_resumed(tmp_path: Path) -> None:
    async with agy_drill(tmp_path) as drill:
        first = SessionId.new()
        launched = await drill.terminal.launch(first, PROJECT, AGY)
        assert launched.awaiting_trust, launched.detail
        answer = await drill.terminal.answer_trust(first)
        assert answer.pressed and answer.observed is not TrustState.AWAITING
        await drill.screen(first, lambda _: True)
        assert await drill.history() == []

        # Named last, the file opens a list that would take the `Enter`.
        (drill.project / "word.txt").write_text("hello")
        sent = await drill.terminal.send_prompt(first, "Reply with only the word in @word.txt")
        assert sent.outcome is PromptOutcome.SENT, sent
        await drill.screen(first, lambda shown: _answers(shown, "hello") == 1)

        stopped = await drill.terminal.graceful_stop(first, AGY)
        assert stopped.preserved, stopped.detail
        await drill.terminal.cleanup(first)

        (kept,) = await drill.history()
        assert kept.summary.description

        second = SessionId.new()
        resumed = await drill.terminal.resume(second, PROJECT, AGY, kept.provider_conversation_id)
        assert resumed.live and not resumed.awaiting_trust, resumed.detail
        await drill.screen(second, lambda shown: _answers(shown, "hello") == 1)

        sent = await drill.terminal.send_prompt(second, "Say that word again in capital letters")
        assert sent.outcome is PromptOutcome.SENT, sent
        await drill.screen(second, lambda shown: _answers(shown, "HELLO") == 1)
        assert len(await drill.history()) == 1, "the resume began another conversation"
