"""The answers the redesign draws on a notice: a lasting grant, and the agent's own question."""

from __future__ import annotations

from dataclasses import replace

import pytest
from ask_phone import ASK, QUESTION, AskingAgent, AskPhone, AskSessions, asked_phone

from remote_agents.adapters.telegram.ask_notice import ANSWER_UNCONFIRMED
from remote_agents.application.session_form import QUESTION_CHANGED, QUESTION_GONE
from remote_agents.ports.agent_control import FormField, FormOption, PermissionAnswer

ONE = replace(QUESTION, fields=(replace(QUESTION.fields[0], custom=False),))
TWO = replace(
    QUESTION,
    fields=(
        *QUESTION.fields,
        FormField("size", "string", "Size", "How big?", (FormOption("s", "Small"),)),
    ),
)


async def _asked(form) -> AskPhone:  # noqa: ANN001
    phone = AskPhone(AskSessions("opencode", AskingAgent()))
    phone.sessions.agent.pending, phone.sessions.agent.form = None, form
    await phone.notice()
    return phone


async def _press(phone: AskPhone, label: str):
    notice = phone.message.message_id
    await phone.press(phone.buttons[label])
    return notice


async def test_always_allow_is_offered_beside_what_it_would_permit() -> None:
    phone = await asked_phone("opencode")

    assert "Always allow would permit rm *" in phone.text
    await phone.press(phone.buttons["♾️ Always allow"])

    assert phone.sessions.agent.told == [("r1", PermissionAnswer.ALWAYS)]
    assert "✅ Answered: Always allow" in phone.text and "would permit" not in phone.text


@pytest.mark.parametrize(
    "save", [(), ("rm \u202e*",), ("x" * 1501,)], ids=["none", "unseen", "long"]
)
async def test_a_grant_that_is_not_there_or_not_whole_is_not_offered(save) -> None:
    agent = AskingAgent()
    agent.pending = replace(ASK, save=save)
    phone = AskPhone(AskSessions("opencode", agent))
    await phone.notice()

    assert list(phone.buttons) == ["✅ Allow once", "🚫 Deny", "↗ Open #1"]
    assert "Always" not in phone.text


async def test_one_press_on_an_option_answers_the_one_question() -> None:
    phone = await _asked(ONE)
    assert list(phone.buttons) == ["Red", "Blue", "↗ Open #1"]
    assert "Red: Warm & loud" in phone.text and "Blue: Cold" in phone.text
    assert "Open the session to answer it." not in phone.text

    red, blue = phone.buttons["Red"], phone.buttons["Blue"]
    for token in (red, red, blue):
        await phone.press(token)

    assert phone.sessions.agent.told == [("f1", {"colour": "Red"})]
    assert "✅ Answered: Red" in phone.text and list(phone.buttons) == ["↗ Open #1"]
    await phone.later()
    assert "✅ Answered: Red" in phone.text, "the answer stays what became of it"
    assert phone.boundary.view.anchor() is None, "the notice did not become the chat's screen"


@pytest.mark.parametrize(
    ("now", "said"),
    [(None, QUESTION_GONE), (replace(ONE, title="Another"), QUESTION_CHANGED)],
    ids=["gone", "changed"],
)
async def test_an_option_of_a_question_that_is_over_sends_nothing(now, said) -> None:
    phone = await _asked(ONE)
    phone.sessions.agent.form = now
    await phone.press(phone.buttons["Red"])

    assert phone.sessions.agent.told == []
    assert said in phone.text


async def test_an_answer_the_agent_did_not_confirm_is_not_offered_again() -> None:
    phone = await _asked(ONE)

    async def refused(*_args, **_kwargs) -> bool:
        return False

    phone.sessions.answer_form = refused
    await phone.press(phone.buttons["Red"])
    await phone.later()

    assert ANSWER_UNCONFIRMED in phone.text and list(phone.buttons) == ["↗ Open #1"]


async def test_an_option_of_the_first_of_two_goes_on_with_the_second_on_the_screen() -> None:
    phone = await _asked(TWO)
    assert "question 1 of 2" in phone.text
    notice = await _press(phone, "Red")

    assert phone.message.message_id == phone.boundary.view.anchor() != notice
    assert "Question 2 of 2" in phone.text and "How big?" in phone.text
    await phone.press(phone.buttons["Small"])
    assert "Review your answers" in phone.text and phone.sessions.agent.told == []
    await phone.press(phone.buttons["✅ Submit answers"])
    assert phone.sessions.agent.told == [("f1", {"colour": "Red", "size": "s"})]


async def test_type_your_own_answer_opens_the_typed_step() -> None:
    phone = await _asked(QUESTION)
    await _press(phone, "⌨️ Type your own answer")

    assert phone.text.startswith("⌨️ Your answer · question 1 of 1\nSend your answer")
    await phone.boundary.text(phone.chat.message_update("Green"), None)
    assert "Review your answers" in phone.text and "Green" in phone.text
    await phone.press(phone.buttons["✅ Submit answers"])
    assert phone.sessions.agent.told == [("f1", {"colour": "Green"})]


async def test_a_first_answer_to_a_question_that_is_over_leaves_the_notice_saying_so() -> None:
    phone = await _asked(TWO)
    phone.sessions.agent.form = None
    notice = await _press(phone, "Red")

    assert phone.message.message_id == notice
    assert "Answered, or no longer waiting." in phone.text
    assert phone.sessions.agent.told == [] and phone.boundary.view.anchor() is None


@pytest.mark.parametrize(
    "form",
    [
        replace(ONE, generation=""),
        replace(ONE, fields=(replace(ONE.fields[0], multiple=True),)),
        replace(
            ONE,
            fields=(
                replace(ONE.fields[0], options=tuple(FormOption(f"{n}", f"{n}") for n in range(9))),
            ),
        ),
        replace(ONE, fields=(replace(ONE.fields[0], options=(FormOption("a", "a" * 41),)),)),
        replace(ONE, fields=(replace(ONE.fields[0], options=(FormOption("a", "a", "&" * 900),)),)),
        replace(ONE, fields=(replace(ONE.fields[0], whole=False),)),
    ],
    ids=[
        "no generation",
        "several values",
        "nine options",
        "a long label",
        "a long meaning",
        "cut",
    ],
)
async def test_a_question_the_notice_cannot_offer_whole_is_answered_on_the_page(form) -> None:
    phone = await _asked(form)

    assert list(phone.buttons) == ["↗ Open #1"]
    assert "Which <colour>?" in phone.text and "Open the session to answer it." in phone.text


async def test_a_question_that_changes_as_it_is_opened_leaves_its_notice() -> None:
    phone = await _asked(TWO)
    form_from_notice = phone.boundary.sessions.form_from_notice

    async def then_it_changed(_screens, session_value, shown):
        handle = await form_from_notice(session_value, shown)
        phone.sessions.agent.form = replace(TWO, title="Another")
        return handle

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(type(phone.boundary.sessions), "form_from_notice", then_it_changed)
        notice = await _press(phone, "Red")

    assert phone.sessions.agent.told == []
    assert notice in phone.chat.messages, "a question nobody answered keeps its notice"


@pytest.mark.parametrize("form", [ONE, TWO], ids=["one", "two"])
async def test_an_agent_out_of_reach_is_offered_the_question_again(form) -> None:
    phone = await _asked(form)
    phone.sessions.agent.reachable = False
    await phone.press(phone.buttons["Red"])
    assert phone.sessions.agent.told == [] and phone.boundary.view.anchor() is None

    phone.sessions.agent.reachable = True
    await phone.later()
    await phone.press(phone.buttons["Red"])
    if form is ONE:
        assert phone.sessions.agent.told == [("f1", {"colour": "Red"})]
    else:
        assert "Question 2 of 2" in phone.text
