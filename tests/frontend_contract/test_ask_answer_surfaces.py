"""A permission ask, answered from both surfaces, for every agent that can be answered there.

The bot is the surface away from the pane, so its "needs your input" notice carries the request
and two answers. The console is the surface with the pane in it: it answers only what lives at an
agent's server or daemon, and draws no answer for one that asks in its pane alone (DEC-047). Driven
through the real bot boundary and the real answering rule; only the agent's own side of the ask is
a double.
"""

from __future__ import annotations

import html
import re
from dataclasses import replace

import pytest
from ask_phone import (
    ACCESS,
    ANSWERED,
    ASK,
    EDIT,
    IN_PANE,
    NEXT,
    ON_THE_CONSOLE,
    QUESTION,
    SERVED,
    AskingAgent,
    AskPhone,
    AskSessions,
    asked_phone,
    console,
)
from backends import backend_for
from textual.widgets import OptionList

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.telegram.labels import unmarked
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.tui.screens.sessions import PERMISSION_ENTRY
from remote_agents.application.ask_answers import AskOutcome, shown_whole
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.ports.agent_control import (
    FormField,
    FormOption,
    PendingPermission,
    PermissionAnswer,
    Touch,
    TouchKind,
)
from remote_agents.ports.ask_answer import AskDelivery

ANSWERS = {"✅ Allow once", "🚫 Deny"}


def test_every_curated_agent_is_answered_one_way_and_only_one() -> None:
    assert SERVED and IN_PANE
    asks_nothing = ["pi"]  # it has no permission modes (docs/acceptance-pi-events.md)
    assert sorted(ANSWERED + asks_nothing) == sorted(
        str(one.profile_id) for one in provider_descriptors()
    )


@pytest.mark.parametrize("profile", ANSWERED)
@pytest.mark.parametrize(
    ("label", "answer"),
    (
        ("✅ Allow once", PermissionAnswer.ONCE),
        ("♾️ Always allow", PermissionAnswer.ALWAYS),
        ("🚫 Deny", PermissionAnswer.REJECT),
    ),
)
async def test_the_notice_shows_the_request_and_a_press_answers_it(profile, label, answer) -> None:
    phone = await asked_phone(profile)
    assert "in /work\nrm -rf build" in phone.text
    assert ANSWERS <= set(phone.buttons)

    assert await phone.press(phone.buttons[label]) == [None]

    assert phone.sessions.agent.told == [("r1", answer)]
    assert f"✅ Answered: {label.partition(' ')[2]}" in phone.text
    assert not ANSWERS & set(phone.buttons)
    assert len(phone.chat.content_messages) == 1, "the notice did not become the chat's screen"


@pytest.mark.parametrize("profile", ANSWERED)
async def test_a_second_press_is_dropped(profile) -> None:
    phone = await asked_phone(profile)
    allow, deny = phone.buttons["✅ Allow once"], phone.buttons["🚫 Deny"]
    for token in (allow, allow, deny):
        await phone.press(token)

    assert phone.sessions.agent.told == [("r1", PermissionAnswer.ONCE)]
    assert "✅ Answered: Allow once" in phone.text


@pytest.mark.parametrize("profile", ANSWERED)
async def test_an_ask_answered_in_the_pane_says_so_and_loses_its_buttons(profile) -> None:
    phone = await asked_phone(profile)
    phone.sessions.agent.pending = None
    await phone.later()

    assert "Answered in the pane" in phone.text
    assert not ANSWERS & set(phone.buttons)


@pytest.mark.parametrize("profile", ANSWERED)
@pytest.mark.parametrize("now", (None, NEXT), ids=("gone", "replaced"))
async def test_a_press_on_an_ask_that_is_over_sends_nothing(profile, now) -> None:
    """Pressed before the notice was looked at again, so its buttons are still there."""
    phone = await asked_phone(profile)
    phone.sessions.agent.pending = now
    await phone.press(phone.buttons["✅ Allow once"])

    assert phone.sessions.agent.told == []
    assert "that request is no longer waiting" in phone.text


@pytest.mark.parametrize("profile", ANSWERED)
async def test_a_button_of_a_replaced_ask_does_not_answer_the_next(profile) -> None:
    phone = await asked_phone(profile)
    old = phone.buttons["✅ Allow once"]
    phone.sessions.agent.pending = NEXT
    await phone.later()
    said = await phone.press(old)

    assert "no longer waiting" in (said[0] or "")
    assert phone.sessions.agent.told == []
    await phone.press(phone.buttons["🚫 Deny"])
    assert phone.sessions.agent.told == [("r2", PermissionAnswer.REJECT)]


@pytest.mark.parametrize("profile", ANSWERED)
async def test_an_agent_that_cannot_be_reached_says_so_and_can_be_asked_again(profile) -> None:
    phone = await asked_phone(profile)
    phone.sessions.agent.reachable = False
    await phone.press(phone.buttons["✅ Allow once"])

    assert phone.sessions.agent.told == []
    assert "cannot be reached" in phone.text and "stays in its pane" in phone.text
    phone.sessions.agent.reachable = True
    await phone.press(phone.buttons["✅ Allow once"])
    assert phone.sessions.agent.told == [("r1", PermissionAnswer.ONCE)]


@pytest.mark.parametrize("profile", ANSWERED)
async def test_an_agent_without_the_control_keeps_the_notice_it_had(profile) -> None:
    phone = await asked_phone(profile, declared=False)

    assert "Permission request" not in phone.text
    assert len(phone.buttons) == 1


@pytest.mark.parametrize("profile", ANSWERED)
async def test_the_session_page_offers_the_same_ask(profile) -> None:
    phone = AskPhone(AskSessions(profile, AskingAgent()))
    detail = await phone.boundary.sessions._detail_reply(str(phone.sessions.record.session_id))
    labels = {unmarked(unpadded(button.text)) for row in detail.keyboard for button in row}

    assert {"Allow once", "Always allow", "Deny"} <= labels
    assert "rm -rf build" in html.unescape(detail.text)


@pytest.mark.parametrize("reaches", (True, False))
@pytest.mark.parametrize("profile", ANSWERED)
async def test_the_session_page_tells_the_notice_whether_the_agent_was_answered(
    profile, reaches
) -> None:
    phone = await asked_phone(profile)
    sessions = phone.boundary.sessions
    session_id = str(phone.sessions.record.session_id)
    await sessions._detail_reply(session_id)
    outcome = AskOutcome.ANSWERED if reaches else AskOutcome.NOT_SENT

    async def answer_ask(*_args):
        return outcome

    phone.sessions.answer_ask = answer_ask
    await sessions._answer_ask(next(iter(sessions.ask_bindings)), "session.ask.once")

    held = phone.boundary.notifier._asks._held[session_id]
    assert held.answered is reaches and not held.waiting


@pytest.mark.parametrize("profile", [one for one in ANSWERED if one not in ON_THE_CONSOLE])
async def test_the_console_leaves_the_ask_to_the_pane_it_shows(profile) -> None:
    async with console(AskSessions(profile, AskingAgent())) as page:
        rows = list(page.rows().values())

    assert rows
    assert not [row for row in rows if re.search(r"allow|deny|reject", row, re.IGNORECASE)]


KINDS = {"command": replace(ASK, save=()), "file edit": EDIT, "permissions": ACCESS}


async def _bot_page(sessions: AskSessions):
    phone = AskPhone(sessions)
    page = await phone.boundary.sessions._detail_reply(str(sessions.record.session_id))
    text = html.unescape(re.sub(r"</?(?:b|i|pre|code|blockquote)[^>]*>", "", page.text))
    return phone, text, {unmarked(unpadded(button.text)) for row in page.keyboard for button in row}


@pytest.mark.parametrize("profile", ON_THE_CONSOLE)
@pytest.mark.parametrize("ask", KINDS.values(), ids=KINDS)
async def test_both_surfaces_show_each_kind_in_the_same_words_with_the_same_answers(
    profile, ask
) -> None:
    sessions = AskSessions(profile, AskingAgent())
    sessions.agent.pending = ask
    words = shown_whole(ask)
    assert words is not None
    _, text, buttons = await _bot_page(sessions)
    async with console(sessions) as page:
        rows = page.rows()

    assert words in text and any(words in row for row in rows.values())
    answers = {"Allow once", "Always allow", "Deny"}
    assert buttons & answers == set(rows.values()) & answers == {"Allow once", "Deny"}


@pytest.mark.parametrize("profile", ON_THE_CONSOLE)
@pytest.mark.parametrize("ask", KINDS.values(), ids=KINDS)
@pytest.mark.parametrize(
    ("key", "answer"),
    (("ask.once", PermissionAnswer.ONCE), ("ask.reject", PermissionAnswer.REJECT)),
)
async def test_the_console_answers_each_kind_once(profile, ask, key, answer) -> None:
    sessions = AskSessions(profile, AskingAgent())
    sessions.agent.pending = ask
    async with console(sessions) as page:
        said = await page.choose(key)
        rows = page.rows()

    assert sessions.agent.told == [("r1", answer)] and "Answered: " in said
    assert "ask.once" not in rows


@pytest.mark.parametrize("profile", ON_THE_CONSOLE)
@pytest.mark.parametrize("now", (None, NEXT), ids=("answered in the pane", "replaced"))
async def test_a_console_answer_to_an_ask_that_is_over_sends_nothing(profile, now) -> None:
    sessions = AskSessions(profile, AskingAgent())
    async with console(sessions) as page:
        sessions.agent.pending = now
        said = await page.choose("ask.once")

    assert sessions.agent.told == []
    assert ("no longer waiting" if now is None else "changed since") in said


@pytest.mark.parametrize("profile", ON_THE_CONSOLE)
async def test_a_console_answer_to_an_agent_that_cannot_be_reached_says_so(profile) -> None:
    sessions = AskSessions(profile, AskingAgent())
    async with console(sessions) as page:
        sessions.agent.reachable = False
        said = await page.choose("ask.once")

    assert sessions.agent.told == []
    assert "cannot be reached" in said and "no longer waiting" not in said


async def test_the_console_does_not_wait_twice_on_an_agent_that_did_not_answer() -> None:
    sessions = AskSessions("codex", AskingAgent())
    sessions.agent.reachable = False
    asked = []

    async def pending_form(session_id):
        asked.append(session_id)

    sessions.pending_form = pending_form
    async with console(sessions):
        assert asked == []


@pytest.mark.parametrize("profile", ON_THE_CONSOLE)
async def test_a_question_with_the_longest_options_can_still_be_opened(profile) -> None:
    sessions = AskSessions(profile, AskingAgent())
    options = tuple(FormOption(f"{n}" * 200, f"{n}" * 200, "&" * 200) for n in range(8))
    field = replace(QUESTION.fields[0], description="?" * 800, options=options)
    sessions.agent.pending, sessions.agent.form = None, replace(QUESTION, fields=(field,))
    phone = AskPhone(sessions)
    page = await phone.boundary.sessions._form_open(str(sessions.record.session_id))
    assert "?" * 800 in page.text
    presses = [b.text for row in page.keyboard for b in row if b.text.startswith(tuple("01234567"))]
    shown = [n for n in range(8) if f"<b>{f'{n}' * 200}</b>: {'&amp;' * 200}" in page.text]
    assert 0 < len(shown) < 8 and len(presses) == len(shown)
    assert "do not fit here" in page.text


@pytest.mark.parametrize("profile", ON_THE_CONSOLE)
async def test_dismissing_a_question_that_is_over_says_so(profile) -> None:
    sessions = AskSessions(profile, AskingAgent())
    sessions.agent.pending, sessions.agent.form = None, QUESTION
    pages = AskPhone(sessions).boundary.sessions
    await pages._form_open(str(sessions.record.session_id))
    sessions.agent.form = None
    said = await pages._form_dismiss(next(iter(pages.form_progress)))
    assert "no longer waiting" in said.text and sessions.agent.told == []


@pytest.mark.parametrize("count", (1, 19))
async def test_the_console_opens_a_request_at_its_top_and_a_first_enter_answers_nothing(
    count,
) -> None:
    """On 80x24 a long edit's page rested on Allow with the file outside the project unseen."""
    outside = Touch(TouchKind.ADD, "/elsewhere/a.txt", outside=True)
    inside = (Touch(TouchKind.ADD, f"new-{n}.txt") for n in range(count - 1))
    sessions = AskSessions("codex", AskingAgent())
    sessions.agent.pending = replace(EDIT, touches=(outside, *inside))
    async with console(sessions) as page:
        rows = page.app.screen.query_one("#choices")
        assert rows.highlighted_option.id == PERMISSION_ENTRY
        assert rows.scroll_offset.y == 0
        await page.press("enter")
        await page.settle()
        assert sessions.agent.told == [] and "ask.once" in page.rows()


@pytest.mark.parametrize("profile", ON_THE_CONSOLE)
async def test_a_request_too_long_to_show_has_no_answer_on_either_surface(profile) -> None:
    files = tuple(Touch(TouchKind.CHANGE, f"{n}.py") for n in range(30))
    sessions = AskSessions(profile, AskingAgent())
    sessions.agent.pending = replace(EDIT, touches=files)
    phone, text, buttons = await _bot_page(sessions)
    await phone.notice()
    async with console(sessions) as page:
        rows = page.rows()

    for shown in (text, phone.text, " ".join(rows.values())):
        assert "Change (+0 -0): 0.py" in shown and "and 10 more" in shown
        assert "Cannot be shown whole here" in shown
    for offered in (buttons, set(map(unmarked, phone.buttons)), set(rows.values())):
        assert not {"Allow once", "Always allow", "Deny"} & offered


@pytest.mark.parametrize("profile", ON_THE_CONSOLE)
async def test_both_surfaces_open_the_same_question(profile) -> None:
    sessions = AskSessions(profile, AskingAgent())
    sessions.agent.pending, sessions.agent.form = None, QUESTION
    _, text, buttons = await _bot_page(sessions)
    async with console(sessions) as page:
        rows = page.rows()

    assert "Which <colour>?" in text and "Answer question" in buttons
    assert rows["form"] == "Answer question"


@pytest.mark.parametrize("profile", ON_THE_CONSOLE)
async def test_the_bot_writes_out_what_each_option_means(profile) -> None:
    """A phone cuts a long button short, so the words of a choice stand in the message too."""
    sessions = AskSessions(profile, AskingAgent())
    sessions.agent.pending, sessions.agent.form = None, QUESTION
    phone = AskPhone(sessions)
    page = await phone.boundary.sessions._form_open(str(sessions.record.session_id))
    assert "<b>Red</b>: Warm &amp; loud" in page.text and "<b>Blue</b>: Cold" in page.text


@pytest.mark.parametrize("profile", ON_THE_CONSOLE)
async def test_a_question_the_pane_answered_first_says_so_on_both(profile) -> None:
    sessions = AskSessions(profile, AskingAgent())
    sessions.agent.pending, sessions.agent.form = None, QUESTION
    phone = AskPhone(sessions)
    pages = phone.boundary.sessions
    await pages._form_open(str(sessions.record.session_id))
    async with console(sessions) as page:
        await page.choose("form")
        sessions.agent.form = None
        await page.choose("pick.0")
        status = str(page.app.screen.query_one("#status").content)
    picked = await pages._form_pick(next(iter(pages.form_progress)), 0)

    assert sessions.agent.told == []
    assert "no longer waiting" in status and "no longer waiting" in picked.text


HELPER_ASK = replace(ASK, asker="0123456789abcdef")


@pytest.mark.parametrize("profile", ANSWERED)
async def test_the_notice_and_session_page_show_the_same_helper_words(profile) -> None:
    from remote_agents.application.ask_text import HELPER_ASK_NOTE

    phone = AskPhone(AskSessions(profile, AskingAgent()))
    phone.sessions.agent.pending = HELPER_ASK
    await phone.notice()

    assert HELPER_ASK_NOTE in phone.text
    detail = await phone.boundary.sessions._detail_reply(str(phone.sessions.record.session_id))
    assert HELPER_ASK_NOTE in html.unescape(detail.text)


@pytest.mark.parametrize("profile", ON_THE_CONSOLE)
async def test_the_console_shows_the_same_helper_words(profile) -> None:
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.ask_text import HELPER_ASK_NOTE

    sessions = AskSessions(profile, AskingAgent())
    sessions.agent.pending = HELPER_ASK
    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=sessions,  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
            ),
            profiles=(ProfileAvailability(profile, True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        rows = [str(one.prompt) for one in app.screen.query_one("#choices", OptionList).options]

    assert rows and any(HELPER_ASK_NOTE in row for row in rows)


class _TwoHelpers(AskingAgent):
    """An agent whose older ask goes on waiting when a newer one is asked beside it."""

    def __init__(self) -> None:
        super().__init__()
        self.pending = HELPER_ASK
        self.older: PendingPermission | None = None

    async def waiting_permission(self, _session_id, shown) -> PendingPermission | None:
        waits = (one for one in (self.older, self.pending) if one is not None)
        return next((one for one in waits if one.request_id == shown.request_id), None)

    async def answer_permission(self, _session_id, request_id, answer, *, expected) -> AskDelivery:
        self.told.append((request_id, answer))
        self.older = None
        return AskDelivery.TAKEN


@pytest.mark.parametrize("profile", IN_PANE)
@pytest.mark.parametrize("where", ("notice", "page"))
@pytest.mark.parametrize("over", (False, True), ids=("still waits", "over"))
async def test_a_press_on_a_helpers_ask_is_not_dropped_for_a_newer_helpers(
    profile, where, over
) -> None:
    agent = _TwoHelpers()
    phone = AskPhone(AskSessions(profile, agent))
    await phone.notice()
    pages = phone.boundary.sessions
    await pages._detail_reply(str(phone.sessions.record.session_id))
    agent.older, agent.pending = None if over else HELPER_ASK, replace(NEXT, asker="f" * 16)

    if where == "notice":
        await phone.press(phone.buttons["✅ Allow once"])
        said = phone.text
    else:
        said = (await pages._answer_ask(next(iter(pages.ask_bindings)), "session.ask.once")).text

    assert agent.told == ([] if over else [("r1", PermissionAnswer.ONCE)])
    assert ("Answered: Allow once" in said) is not over


LONG_LABEL = "Keep the old reports folder and everything that is still in it"


def _asks_in_words(*fields: FormField) -> AskSessions:
    sessions = AskSessions("opencode", AskingAgent())
    sessions.agent.pending = None
    sessions.agent.form = replace(QUESTION, fields=fields)
    return sessions


def _choice(key: str, *labels: str, **more) -> FormField:
    options = tuple(FormOption(label, label) for label in labels)
    return FormField(key, "string", description=f"Which {key}?", options=options, **more)


async def test_an_option_too_long_for_its_button_stands_in_the_message() -> None:
    """On the page of a question with more to ask, and on the card where one press answers."""
    sessions = _asks_in_words(_choice("q0", LONG_LABEL, "No"), _choice("q1", "Yes"))
    page = await AskPhone(sessions).boundary.sessions._form_open(str(sessions.record.session_id))
    assert f"<b>{LONG_LABEL}</b>" in page.text and "<b>No</b>" not in page.text

    _, text, buttons = await _bot_page(_asks_in_words(_choice("q0", LONG_LABEL, "No")))
    assert LONG_LABEL in buttons, "one press still answers it"
    assert LONG_LABEL in text


def _drawn_rows(page) -> dict[str, str]:
    return {unmarked(unpadded(one.text)): one.callback_data for row in page.keyboard for one in row}


@pytest.mark.parametrize("raises", (True, False), ids=("says-so", "answers-none"))
async def test_a_read_that_fails_keeps_the_answers_given_so_far(raises) -> None:
    sessions = _asks_in_words(
        _choice("q0", "Red", "Blue"), _choice("q1", "Loud", "Quiet", custom=True)
    )
    agent, pages = sessions.agent, AskPhone(sessions).boundary.sessions
    agent.raises = raises
    await pages._form_open(str(sessions.record.session_id))
    (handle,) = pages.form_progress
    await pages._form_pick(handle, 1)

    agent.reachable = False
    once = await pages._form_typed(f"{handle}:1", "very quiet")
    assert "could not be read" in once.text and "answers so far are kept" in once.text
    assert "gone" not in once.text and "Try again" in _drawn_rows(once)
    twice = await pages._form_review(handle)
    assert "may be gone" in twice.text and "Try again" in _drawn_rows(twice)

    agent.reachable = True
    review = await pages._form_review(handle)
    assert "<b>Blue</b>" in review.text and "<b>very quiet</b>" in review.text
    agent.reachable = False
    for press in (pages._form_submit, pages._form_dismiss):
        held = await press(handle)
        assert "could not be read" in held.text or "may be gone" in held.text
    assert agent.told == []
    agent.reachable = True
    await pages._form_submit(handle)
    assert [answer for _, answer in agent.told] == [{"q0": "Blue", "q1": "very quiet"}]


@pytest.mark.parametrize("raises", (True, False), ids=("says-so", "answers-none"))
@pytest.mark.parametrize("press", ("_form_submit", "_form_dismiss"))
async def test_a_read_that_fails_as_the_answer_is_sent_keeps_the_answers(press, raises) -> None:
    """The form is read once for the page and once more right before the one try."""
    sessions = _asks_in_words(_choice("q0", "Red"), _choice("q1", "Loud"))
    agent, pages = sessions.agent, AskPhone(sessions).boundary.sessions
    agent.raises = raises
    await pages._form_open(str(sessions.record.session_id))
    (handle,) = pages.form_progress
    await pages._form_pick(handle, 0)
    await pages._form_pick(handle, 0)
    agent.lost_reads = {agent.form_reads + 2}
    page = await getattr(pages, press)(handle)
    assert "could not be read" in page.text and "answers so far are kept" in page.text
    assert agent.told == [] and "Try again" in _drawn_rows(page)
    agent.lost_reads = set()
    assert "<b>Red</b>" in (await pages._form_review(handle)).text
    await pages._form_submit(handle)
    assert [answer for _, answer in agent.told] == [{"q0": "Red", "q1": "Loud"}]


async def test_an_answer_the_agent_did_not_get_is_told_as_that() -> None:
    sessions = _asks_in_words(_choice("q0", "Red"), _choice("q1", "Loud"))
    pages = AskPhone(sessions).boundary.sessions

    async def answer_form(_session_id, _form_id, _answer, *, expected):
        return AskDelivery.NOT_SENT

    sessions.agent.answer_form = answer_form
    await pages._form_open(str(sessions.record.session_id))
    (handle,) = pages.form_progress
    await pages._form_pick(handle, 0)
    await pages._form_pick(handle, 0)
    page = await pages._form_submit(handle)
    assert "did not reach the agent" in page.text


async def test_options_too_long_for_the_card_open_the_question_instead() -> None:
    """The card would else lose every button to its size."""
    labels = [f"{n} " + "long words " * 120 for n in range(3)]
    _, text, buttons = await _bot_page(_asks_in_words(_choice("q0", *labels)))
    assert "Answer question" in buttons and "Which q0?" in text


async def test_a_question_that_cannot_be_read_at_first_is_not_called_answered() -> None:
    sessions = _asks_in_words(_choice("q0", "Red"), _choice("q1", "Loud"))
    sessions.agent.reachable = False
    pages = AskPhone(sessions).boundary.sessions
    page = await pages._form_open(str(sessions.record.session_id))
    assert "could not be read" in page.text


@pytest.mark.parametrize("count", (2, 9, 400))
async def test_a_review_of_long_answers_fits_one_message_and_says_what_it_cut(count) -> None:
    fields = tuple(_choice(f"q{n}", "Yes", custom=True) for n in range(count))
    sessions = _asks_in_words(*fields)
    pages = AskPhone(sessions).boundary.sessions
    await pages._form_open(str(sessions.record.session_id))
    (handle,) = pages.form_progress
    given = {field.key: "&" * 1000 for field in fields}
    pages.form_progress[handle] = pages.form_progress[handle].advanced(answers=given)
    page = await pages._form_review(handle)
    assert len(page.text.encode("utf-16-le")) // 2 <= 4096
    assert "…" in page.text and "sent whole" in page.text
    assert page.text.count("<b>") == page.text.count("</b>") and "&am…" not in page.text
    assert ("more answers" in page.text) == (count == 400)
    await pages._form_submit(handle)
    assert [answer for _, answer in sessions.agent.told] == [given]


async def test_a_question_no_page_can_answer_names_the_pane() -> None:
    sessions = _asks_in_words(_choice("q0", "Red", "Blue", multiple=True))
    phone = AskPhone(sessions)
    await phone.notice()
    assert "only be answered in its pane" in phone.text
    assert "Open the session to answer" not in phone.text

    _, text, buttons = await _bot_page(_asks_in_words(_choice("q0", "Red", multiple=True)))
    assert "only be answered in its pane" in text and "Answer question" not in buttons
