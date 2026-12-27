"""A permission ask, answered from the bot's notice, for every agent that can be answered there.

The bot is the surface away from the pane, so its "needs your input" notice carries the request
and two answers. The console is the surface with the pane in it: it draws no answer for an agent
that asks in its pane (DEC-047). Driven through the real bot boundary and the real answering rule;
only the agent's own side of the ask is a double.
"""

from __future__ import annotations

import html
import re
from dataclasses import replace

import pytest
from ask_phone import (
    ANSWERED,
    ASK,
    IN_PANE,
    NEXT,
    SERVED,
    AskingAgent,
    AskPhone,
    AskSessions,
    asked_phone,
)
from backends import backend_for
from textual.widgets import OptionList

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.application.ask_answers import AskOutcome
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.ports.agent_control import PermissionAnswer


def test_every_curated_agent_is_answered_one_way_and_only_one() -> None:
    assert SERVED and IN_PANE
    asks_nothing = ["pi"]  # it has no permission modes (docs/acceptance-pi-events.md)
    assert sorted(ANSWERED + asks_nothing) == sorted(
        str(one.profile_id) for one in provider_descriptors()
    )


@pytest.mark.parametrize("profile", ANSWERED)
@pytest.mark.parametrize(
    ("label", "answer"), (("Allow", PermissionAnswer.ONCE), ("Deny", PermissionAnswer.REJECT))
)
async def test_the_notice_shows_the_request_and_a_press_answers_it(profile, label, answer) -> None:
    phone = await asked_phone(profile)
    assert "in /work\nrm -rf build" in phone.text
    assert {"Allow", "Deny"} <= set(phone.buttons)

    assert await phone.press(phone.buttons[label]) == [None]

    assert phone.sessions.agent.told == [("r1", answer)]
    assert f"Answered: {label}." in phone.text
    assert not {"Allow", "Deny"} & set(phone.buttons)
    assert len(phone.chat.content_messages) == 1, "the notice did not become the chat's screen"


@pytest.mark.parametrize("profile", ANSWERED)
async def test_a_second_press_is_dropped(profile) -> None:
    phone = await asked_phone(profile)
    allow, deny = phone.buttons["Allow"], phone.buttons["Deny"]
    for token in (allow, allow, deny):
        await phone.press(token)

    assert phone.sessions.agent.told == [("r1", PermissionAnswer.ONCE)]
    assert "Answered: Allow." in phone.text


@pytest.mark.parametrize("profile", ANSWERED)
async def test_an_ask_answered_in_the_pane_says_so_and_loses_its_buttons(profile) -> None:
    phone = await asked_phone(profile)
    phone.sessions.agent.pending = None
    await phone.later()

    assert "Answered in the pane" in phone.text
    assert not {"Allow", "Deny"} & set(phone.buttons)


@pytest.mark.parametrize("profile", ANSWERED)
@pytest.mark.parametrize("now", (None, NEXT), ids=("gone", "replaced"))
async def test_a_press_on_an_ask_that_is_over_sends_nothing(profile, now) -> None:
    """Pressed before the notice was looked at again, so its buttons are still there."""
    phone = await asked_phone(profile)
    phone.sessions.agent.pending = now
    await phone.press(phone.buttons["Allow"])

    assert phone.sessions.agent.told == []
    assert "that request is no longer waiting" in phone.text


@pytest.mark.parametrize("profile", ANSWERED)
async def test_a_button_of_a_replaced_ask_does_not_answer_the_next(profile) -> None:
    phone = await asked_phone(profile)
    old = phone.buttons["Allow"]
    phone.sessions.agent.pending = NEXT
    await phone.later()
    said = await phone.press(old)

    assert "no longer waiting" in (said[0] or "")
    assert phone.sessions.agent.told == []
    await phone.press(phone.buttons["Deny"])
    assert phone.sessions.agent.told == [("r2", PermissionAnswer.REJECT)]


@pytest.mark.parametrize("profile", ANSWERED)
async def test_an_agent_that_cannot_be_reached_says_so_and_can_be_asked_again(profile) -> None:
    phone = await asked_phone(profile)
    phone.sessions.agent.reachable = False
    await phone.press(phone.buttons["Allow"])

    assert phone.sessions.agent.told == []
    assert "cannot be reached" in phone.text and "stays in its pane" in phone.text
    phone.sessions.agent.reachable = True
    await phone.press(phone.buttons["Allow"])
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
    labels = {unpadded(button.text) for row in detail.keyboard for button in row}

    assert {"Allow once", "Always allow", "Reject"} <= labels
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


@pytest.mark.parametrize("profile", IN_PANE)
async def test_the_console_leaves_the_ask_to_the_pane_it_shows(profile) -> None:
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext

    sessions = AskSessions(profile, AskingAgent())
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

    assert rows
    assert not [row for row in rows if re.search(r"allow|deny|reject", row, re.IGNORECASE)]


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


@pytest.mark.parametrize("profile", SERVED)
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
