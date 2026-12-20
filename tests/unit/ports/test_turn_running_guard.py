"""The one rule every unattended send follows: a provider that says a turn runs is not typed
into; anything short of that answer leaves the screen to decide (BL-166)."""

from __future__ import annotations

import asyncio

import pytest

from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import guarded_send, says_running
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

_SENT = PromptDelivery(PromptOutcome.SENT)


def _asker(answer):
    async def turn_running(session_id):
        if isinstance(answer, Exception):
            raise answer
        return answer

    return turn_running


def test_a_running_answer_refuses_as_busy_and_types_nothing() -> None:
    typed: list[str] = []

    async def send(session_id, text):
        typed.append(text)
        return _SENT

    delivery = asyncio.run(guarded_send(send, _asker(True))(SessionId.new(), "carry on"))

    assert typed == []
    assert delivery == PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)


@pytest.mark.parametrize("answer", [False, None, OSError("the server went away")])
def test_no_running_answer_sends(answer) -> None:
    typed: list[str] = []

    async def send(session_id, text):
        typed.append(text)
        return _SENT

    delivery = asyncio.run(guarded_send(send, _asker(answer))(SessionId.new(), "carry on"))

    assert typed == ["carry on"] and delivery == _SENT


def test_no_control_at_all_never_says_running() -> None:
    assert asyncio.run(says_running(None, SessionId.new())) is False
