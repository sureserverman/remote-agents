"""OpenCode host pairing agrees across both frontends on facts, actions and guards.

Each surface words its buttons and screens in its own voice, but both read the same shared
status/reachability line, the same state and scope facts, the same action set from one policy,
and the same confirmation requirements. A loopback link is local-only on both and is never
offered as a working phone connection. Every remote exposure confirms again even after an
earlier pairing, and cancelling either confirmation changes nothing.
"""

from __future__ import annotations

import asyncio
from html import unescape

import pytest
from backends import FakeHostPairingService, SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from surfaces import surface_pairs
from textual.widgets import OptionList, Static
from tui_feedback import announcements

from remote_agents.adapters.telegram.presenters import Button
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.confirm import (
    OpenCodePairingActionModal,
    OpenCodePairingConfirmModal,
    OpenCodePairingLinkModal,
)
from remote_agents.adapters.tui.screens.dashboard import SETTINGS_KEY
from remote_agents.adapters.tui.screens.settings import SettingsScreen
from remote_agents.application.host_remote_control import (
    OPENCODE_PAIRING_EXPOSURE_CONFIRM,
    OPENCODE_PAIRING_GRANT_NOTE,
    OPENCODE_PAIRING_LOCAL_ONLY_NOTE,
    OPENCODE_PAIRING_SCOPE,
    OPENCODE_PAIRING_STATE_NOTES,
    OPENCODE_PAIRING_STOP_CONFIRM,
    OPENCODE_PAIRING_TITLE,
    PairingAction,
    opencode_pairing_actions,
    opencode_pairing_confirm_label,
    opencode_pairing_line,
)
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.ports.host_pairing import (
    PairingReading,
    PairingState,
    RemoteRouteState,
    ServiceAvailability,
    ServiceConfiguration,
    ServiceIdentity,
)

OWNER, CHAT = 7, 11


class _Sessions(SessionUseCaseDouble):
    async def refresh_readiness(self):
        return ()

    async def list_sessions(self):
        return ()


def _reading(
    state: PairingState = PairingState.SERVING,
    *,
    configured: ServiceConfiguration = ServiceConfiguration.ENABLED,
    availability: ServiceAvailability = ServiceAvailability.SERVING,
    route: RemoteRouteState = RemoteRouteState.NONE,
) -> PairingReading:
    return PairingReading(
        state,
        route is RemoteRouteState.CONFIGURED,
        configured=configured,
        availability=availability,
        route=route,
        identity=(
            ServiceIdentity(
                verified=True,
                service_id="svc-1",
                version="2.5.1",
                pid=4242,
                url="http://127.0.0.1:49374",
            )
            if availability is ServiceAvailability.SERVING
            else None
        ),
    )


def _plain(markup: str) -> str:
    import re

    return unescape(re.sub(r"<[^>]+>", "", markup))


def _telegram_boundary(pairing: FakeHostPairingService):
    return build_private_bot(OWNER, CHAT, backend=backend_for(host_pairing=pairing))


def _labels(buttons: tuple[Button, ...]) -> list[str]:
    return [button.text for button in buttons if "Back" not in button.text]


def _tui_context(pairing: FakeHostPairingService) -> TuiContext:
    return TuiContext(
        backend=backend_for(
            sessions=_Sessions(),  # type: ignore[arg-type]
            projects=object(),  # type: ignore[arg-type]
            catalogue=(),
            refresh_catalogue=lambda: (),
            host_pairing=pairing,
        ),
        profiles=(ProfileAvailability("opencode", True),),
        attach_argv=lambda session_id: ("tmux",),
    )


def _button_token(message, label: str) -> str:
    for row in message.reply_markup.inline_keyboard:
        for button in row:
            from remote_agents.adapters.telegram.presenters import unpadded

            if label in unpadded(button.text):
                return button.callback_data
    raise AssertionError(f"no {label!r} button")


async def _telegram_facts(
    pairing: FakeHostPairingService,
) -> tuple[str, list[str]]:
    message = await _telegram_boundary(pairing).settings.pairing_reply()
    buttons = tuple(button for row in message.keyboard for button in row)
    return _plain(message.text), _labels(buttons)


async def _tui_facts(pairing: FakeHostPairingService) -> tuple[str, list[str]]:
    app = RemoteAgentsTui(_tui_context(pairing))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press(SETTINGS_KEY)
        await pilot.pause()
        assert isinstance(app.screen, SettingsScreen)
        choices = app.screen.query_one("#choices", OptionList)
        row = next(
            str(choices.get_option_at_index(i).prompt)
            for i in range(choices.option_count)
            if OPENCODE_PAIRING_TITLE in str(choices.get_option_at_index(i).prompt)
        )
        if not opencode_pairing_actions(pairing.current):
            await app.screen.confirm_opencode_pairing()
            await pilot.pause()
            return row + "\n" + "\n".join(announcements(app)), []
        pressing = asyncio.create_task(app.screen.confirm_opencode_pairing())
        for _ in range(100):
            await pilot.pause()
            if isinstance(app.screen, OpenCodePairingActionModal):
                break
        assert isinstance(app.screen, OpenCodePairingActionModal)
        modal = app.screen
        status = str(modal.query_one("#status", Static).content)
        options = modal.query_one("#choices", OptionList)
        labels = [
            str(options.get_option_at_index(i).prompt) for i in range(1, options.option_count)
        ]
        await pilot.press("escape")
        await asyncio.wait_for(pressing, timeout=5)
        return row + "\n" + status, labels


async def _telegram_press(pairing, label: str) -> tuple[FakeChat, int, list[dict]]:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _telegram_boundary(pairing)
    sent: list[dict] = []

    async def send_apart(_bot, arguments):
        sent.append(arguments)
        return 900 + len(sent)

    boundary.view.send_apart = send_apart
    await boundary.pair_command(chat.message_update("/pair"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(chat.press(_button_token(chat.messages[anchor], label)), None)
    return chat, anchor, sent


SURFACES = surface_pairs(telegram=_telegram_facts, tui=_tui_facts)


READINGS = (
    _reading(),
    _reading(route=RemoteRouteState.CONFIGURED),
    _reading(PairingState.STOPPED, availability=ServiceAvailability.STOPPED),
    _reading(
        PairingState.DISABLED,
        configured=ServiceConfiguration.DISABLED,
        availability=ServiceAvailability.STOPPED,
    ),
    _reading(
        PairingState.FOREIGN_LISTENER,
        availability=ServiceAvailability.FOREIGN_LISTENER,
    ),
    _reading(PairingState.BROKEN_ROUTE, route=RemoteRouteState.BROKEN),
)


@pytest.mark.parametrize("surface,facts", SURFACES)
@pytest.mark.parametrize("reading", READINGS, ids=lambda r: r.state.value)
async def test_both_surfaces_show_the_same_status_reachability_scope_and_actions(
    surface: str, facts, reading: PairingReading
) -> None:
    pairing = FakeHostPairingService(reading)
    text, labels = await facts(pairing)

    assert opencode_pairing_line(reading) in text, surface
    assert OPENCODE_PAIRING_STATE_NOTES[reading.state] in text, surface
    assert OPENCODE_PAIRING_SCOPE in text, surface
    expected_actions = [
        opencode_pairing_confirm_label(action) for action in opencode_pairing_actions(reading)
    ]
    assert labels == expected_actions, (surface, labels, expected_actions)


@pytest.mark.parametrize("surface,facts", SURFACES)
async def test_both_surfaces_show_the_grant_and_local_only_notes(surface: str, facts) -> None:
    text, labels = await facts(FakeHostPairingService(_reading()))
    assert labels, "the serving reading offers actions"
    assert OPENCODE_PAIRING_LOCAL_ONLY_NOTE in text, surface
    assert OPENCODE_PAIRING_GRANT_NOTE in text, surface


async def test_telegram_and_tui_require_a_fresh_exposure_confirmation_each_time() -> None:
    pairing = FakeHostPairingService(_reading(route=RemoteRouteState.CONFIGURED))
    chat, anchor, sent = await _telegram_press(pairing, "Expose and pair")
    assert OPENCODE_PAIRING_EXPOSURE_CONFIRM.splitlines()[0] in _plain(chat.messages[anchor].text)
    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)
    boundary = _telegram_boundary(pairing)

    app = RemoteAgentsTui(_tui_context(pairing))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press(SETTINGS_KEY)
        await pilot.pause()
        pressing = asyncio.create_task(app.screen.confirm_opencode_pairing())
        for _ in range(100):
            await pilot.pause()
            if isinstance(app.screen, OpenCodePairingActionModal):
                break
        action_options = app.screen.query_one("#choices", OptionList)
        action_target = next(
            i
            for i in range(action_options.option_count)
            if action_options.get_option_at_index(i).id == PairingAction.PAIR_REMOTE.value
        )
        while (action_options.highlighted or 0) != action_target:
            await pilot.press("down")
            await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        for _ in range(100):
            await pilot.pause()
            if isinstance(app.screen, OpenCodePairingConfirmModal):
                break
        assert isinstance(app.screen, OpenCodePairingConfirmModal)
        assert OPENCODE_PAIRING_EXPOSURE_CONFIRM in app.screen._question
        await pilot.press("escape")
        await asyncio.wait_for(pressing, timeout=5)
        await pilot.pause()
        assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)
    assert not any("auth/connect" in item["text"] for item in sent)

    # Telegram cancel changes nothing.
    cancel = _button_token(chat.messages[anchor], "Cancel")
    await boundary.callback(chat.press(cancel), None)
    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)


async def test_both_surfaces_confirm_stop_and_label_a_local_link_only() -> None:
    pairing = FakeHostPairingService(_reading())
    chat, anchor, sent = await _telegram_press(pairing, "Stop shared service")
    assert OPENCODE_PAIRING_STOP_CONFIRM.splitlines()[0] in _plain(chat.messages[anchor].text)
    await _telegram_boundary(pairing).callback(
        chat.press(_button_token(chat.messages[anchor], "Cancel")), None
    )
    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)
    assert not any("auth/connect" in item["text"] for item in sent)

    local_pairing = FakeHostPairingService(_reading())
    chat, anchor, sent = await _telegram_press(local_pairing, "Mint local-only link")
    links = [item for item in sent if "auth/connect" in item["text"]]
    assert len(links) == 1
    text = _plain(links[0]["text"])
    assert local_pairing.local_link in text
    assert "local-only link" in text
    assert "phone pairing link" not in text
    assert OPENCODE_PAIRING_LOCAL_ONLY_NOTE in text
    assert OPENCODE_PAIRING_GRANT_NOTE in text

    tui_pairing = FakeHostPairingService(_reading())
    app = RemoteAgentsTui(_tui_context(tui_pairing))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press(SETTINGS_KEY)
        await pilot.pause()
        pressing = asyncio.create_task(app.screen.confirm_opencode_pairing())
        for _ in range(100):
            await pilot.pause()
            if isinstance(app.screen, OpenCodePairingActionModal):
                break
        action_options = app.screen.query_one("#choices", OptionList)
        action_target = next(
            i
            for i in range(action_options.option_count)
            if action_options.get_option_at_index(i).id == PairingAction.PAIR_LOCAL.value
        )
        while (action_options.highlighted or 0) != action_target:
            await pilot.press("down")
            await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        for _ in range(100):
            await pilot.pause()
            if isinstance(app.screen, OpenCodePairingLinkModal):
                break
        assert isinstance(app.screen, OpenCodePairingLinkModal)
        rendered = app.screen.rendered_link()
        assert tui_pairing.local_link in rendered
        assert "local-only link" in rendered
        assert "phone pairing link" not in rendered
        assert OPENCODE_PAIRING_LOCAL_ONLY_NOTE in rendered
        assert OPENCODE_PAIRING_GRANT_NOTE in rendered
        await pilot.press("escape")
        await asyncio.wait_for(pressing, timeout=5)
        await pilot.pause()
        assert all(tui_pairing.local_link not in said for said in announcements(app))
