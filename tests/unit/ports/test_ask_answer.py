"""What every way to answer an agent offers, forms included."""

from __future__ import annotations

import inspect
from dataclasses import replace
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import ask_answers, provider_descriptors
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import FormField, FormOption, PendingForm
from remote_agents.ports.ask_answer import AskAnswerContext, AskAnswers, AskDelivery, NoForms

SESSION = SessionId.new()
FORM = PendingForm("f1", "Question", (FormField("q", "string", options=(FormOption("a", "a"),)),))
_CALLS = [name for name, _ in inspect.getmembers(AskAnswers, inspect.isfunction) if name[0] != "_"]


def _declared() -> dict:
    async def nobody(*_args):
        return None

    context = AskAnswerContext(Path("/nowhere"), nobody, object(), nobody)  # type: ignore[arg-type]
    return ask_answers(context, provider_descriptors())


def test_the_port_reads_and_answers_a_form_beside_a_permission() -> None:
    assert sorted(_CALLS) == [
        "answer_form",
        "answer_permission",
        "pending_form",
        "pending_permission",
    ]


@pytest.mark.parametrize("profile", _declared(), ids=str)
@pytest.mark.parametrize("call", _CALLS)
def test_every_agent_that_is_answered_offers_the_whole_port(profile, call) -> None:
    offered = getattr(_declared()[profile], call)
    assert inspect.iscoroutinefunction(offered)
    wanted = inspect.signature(getattr(AskAnswers, call)).parameters
    assert len(inspect.signature(offered).parameters) == len(wanted) - 1  # less `self`


async def test_an_agent_with_no_forms_has_none_and_takes_no_answer() -> None:
    agent = NoForms()
    assert await agent.pending_form(SESSION) is None
    said = await agent.answer_form(SESSION, "f1", {"q": "a"}, expected=replace(FORM))
    assert said is AskDelivery.NOT_SENT
