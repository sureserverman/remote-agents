"""OpenCode host pairing agrees across both frontends on facts, actions and guards.

Each surface words its buttons and screens in its own voice, but both read the same shared
status/reachability line, the same state and scope facts, the same action set from one policy,
and the same confirmation requirements. A loopback link is local-only on both and is never
offered as a working phone connection. Every remote exposure confirms again even after an
earlier pairing, and cancelling either confirmation changes nothing.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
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
    OpenCodePairingLinkModal,
)
from remote_agents.adapters.tui.screens.dashboard import SETTINGS_KEY
from remote_agents.adapters.tui.screens.settings import SettingsScreen
from remote_agents.application.host_remote_control import (
    OPENCODE_PAIRING_GRANT_NOTE,
    OPENCODE_PAIRING_LOCAL_ONLY_NOTE,
    OPENCODE_PAIRING_SCOPE,
    OPENCODE_PAIRING_STATE_NOTES,
    OPENCODE_PAIRING_STOP_CONSEQUENCE,
    OPENCODE_PAIRING_TITLE,
    PairingAction,
    PairingImpact,
    opencode_pairing_action_label,
    opencode_pairing_actions,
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


async def _telegram_press(pairing, *labels: str) -> tuple[FakeChat, int, list[dict]]:
    """Press these buttons in turn, each on the screen the one before it drew."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _telegram_boundary(pairing)
    sent: list[dict] = []

    async def send_apart(_bot, arguments):
        sent.append(arguments)
        return 900 + len(sent)

    boundary.view.send_apart = send_apart
    await boundary.pair_command(chat.message_update("/pair"), None)
    anchor = chat.content_messages[0].message_id
    for label in labels:
        await boundary.callback(chat.press(_button_token(chat.messages[anchor], label)), None)
    return chat, anchor, sent


def _links(sent: list[dict]) -> list[str]:
    return [item["text"] for item in sent if "auth/connect" in item["text"]]


def _confirmed(pairing) -> bool:
    return any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)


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
        opencode_pairing_action_label(action) for action in opencode_pairing_actions(reading)
    ]
    assert labels == expected_actions, (surface, labels, expected_actions)


@pytest.mark.parametrize("surface,facts", SURFACES)
async def test_both_surfaces_show_the_grant_and_local_only_notes(surface: str, facts) -> None:
    text, labels = await facts(FakeHostPairingService(_reading()))
    assert labels, "the serving reading offers actions"
    assert OPENCODE_PAIRING_LOCAL_ONLY_NOTE in text, surface
    assert OPENCODE_PAIRING_GRANT_NOTE in text, surface


@pytest.mark.parametrize("surface,facts", SURFACES)
async def test_remote_exposure_is_withheld_while_local_pairing_and_revocation_remain(
    surface: str, facts, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "remote_agents.application.host_remote_control.REMOTE_EXPOSURE_QUALIFIED", False
    )
    pairing = FakeHostPairingService(_reading(route=RemoteRouteState.CONFIGURED))
    text, labels = await facts(pairing)

    assert OPENCODE_PAIRING_GRANT_NOTE in text, surface
    assert opencode_pairing_action_label(PairingAction.PAIR_REMOTE) not in labels, surface
    assert opencode_pairing_action_label(PairingAction.PAIR_LOCAL) in labels, surface
    assert opencode_pairing_action_label(PairingAction.STOP_SERVICE) in labels, surface
    assert opencode_pairing_action_label(PairingAction.REVOKE_CLIENTS) in labels, surface
    assert not any(isinstance(call, tuple) and call[0] == "pair" for call in pairing.calls)


@pytest.mark.parametrize("surface,facts", SURFACES)
async def test_remote_exposure_is_offered_on_both_surfaces_by_default(surface: str, facts) -> None:
    """DEC-164: Expose and pair is offered, beside the local link, on both surfaces."""
    pairing = FakeHostPairingService(_reading(route=RemoteRouteState.CONFIGURED))
    _text, labels = await facts(pairing)

    assert opencode_pairing_action_label(PairingAction.PAIR_REMOTE) in labels, surface
    assert opencode_pairing_action_label(PairingAction.PAIR_LOCAL) in labels, surface
    assert not any(isinstance(call, tuple) and call[0] == "pair" for call in pairing.calls)


async def test_both_surfaces_list_what_stop_does_and_label_a_local_link_only() -> None:
    pairing = FakeHostPairingService(_reading())
    chat, anchor, sent = await _telegram_press(pairing)
    assert OPENCODE_PAIRING_STOP_CONSEQUENCE in _plain(chat.messages[anchor].text)
    assert not _confirmed(pairing) and _links(sent) == []

    local_pairing = FakeHostPairingService(_reading())
    chat, anchor, sent = await _telegram_press(local_pairing, "Mint local-only link")
    links = [item for item in sent if "auth/connect" in item["text"]]
    assert len(links) == 1, "one press, one link"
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
        await _until_screen(app, pilot, OpenCodePairingActionModal)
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
        await _until_screen(app, pilot, OpenCodePairingLinkModal)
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


async def _until_screen(app, pilot, kind) -> None:
    for _ in range(100):
        await pilot.pause()
        if isinstance(app.screen, kind):
            return
    raise AssertionError(f"never reached {kind.__name__}")


async def _listed_on_telegram(pairing: FakeHostPairingService) -> str:
    chat, anchor, sent = await _telegram_press(pairing)
    assert not _confirmed(pairing) and _links(sent) == []
    return _plain(chat.messages[anchor].text)


async def _listed_in_the_tui(pairing: FakeHostPairingService) -> str:
    app = RemoteAgentsTui(_tui_context(pairing))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press(SETTINGS_KEY)
        await pilot.pause()
        pressing = asyncio.create_task(app.screen.confirm_opencode_pairing())
        await _until_screen(app, pilot, OpenCodePairingActionModal)
        listed = str(app.screen.query_one("#status", Static).content)
        assert not _confirmed(pairing)
        await pilot.press("escape")
        await asyncio.wait_for(pressing, timeout=5)
        await pilot.pause()
        assert not isinstance(app.screen, OpenCodePairingLinkModal)
    return listed


LISTED = surface_pairs(telegram=_listed_on_telegram, tui=_listed_in_the_tui)


@pytest.mark.parametrize("surface,listed", LISTED)
async def test_both_surfaces_say_what_a_link_grants_before_one_exists(surface: str, listed) -> None:
    pairing = FakeHostPairingService(_reading())
    pairing.impact = PairingImpact(out_of_reach=("demo - opencode - #1",))

    said = await listed(pairing)

    assert "every OpenCode session on this host" in said, surface
    assert "demo - opencode - #1" in said, surface
    assert not _confirmed(pairing), "leaving the list minted a link"


@pytest.mark.parametrize("surface,listed", LISTED)
async def test_both_surfaces_list_the_interrupted_sessions_and_turns_before_any_press(
    surface: str, listed
) -> None:
    """The counts are on the list, not only in the result (DEC-169: no question follows)."""
    pairing = FakeHostPairingService(_reading(route=RemoteRouteState.CONFIGURED))
    pairing.impact = PairingImpact(
        interrupts_shared_service=True, managed_sessions=2, running_turns=1
    )

    said = " ".join((await listed(pairing)).split())

    assert "2 managed sessions use it, and 1 of them is working" in said, (surface, said)
    assert not _confirmed(pairing)


_FOR_ACTION = {
    PairingAction.START_SERVICE: _reading(
        PairingState.STOPPED, availability=ServiceAvailability.STOPPED
    ),
    PairingAction.STOP_SERVICE: _reading(),
    PairingAction.PAIR_LOCAL: _reading(),
    PairingAction.PAIR_REMOTE: _reading(),
    PairingAction.DISABLE_ROUTE: _reading(route=RemoteRouteState.CONFIGURED),
    PairingAction.REVOKE_CLIENTS: _reading(),
}


async def _telegram_one_press(pairing, action: PairingAction) -> None:
    await _telegram_press(pairing, opencode_pairing_action_label(action))


async def _tui_one_press(pairing, action: PairingAction) -> None:
    app = RemoteAgentsTui(_tui_context(pairing))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press(SETTINGS_KEY)
        await pilot.pause()
        pressing = asyncio.create_task(app.screen.confirm_opencode_pairing())
        await _until_screen(app, pilot, OpenCodePairingActionModal)
        app.screen.dismiss(action)
        for _ in range(100):
            await pilot.pause()
            if _confirmed(pairing):
                break
        if isinstance(app.screen, OpenCodePairingLinkModal):
            await pilot.press("escape")
        await asyncio.wait_for(pressing, timeout=5)


@pytest.mark.parametrize(
    "surface,press", surface_pairs(telegram=_telegram_one_press, tui=_tui_one_press)
)
@pytest.mark.parametrize("action", list(PairingAction), ids=lambda a: a.value)
async def test_each_action_runs_on_one_press_on_both_surfaces(
    surface: str, press, action: PairingAction
) -> None:
    pairing = FakeHostPairingService(_FOR_ACTION[action])
    assert action in opencode_pairing_actions(pairing.current)

    await press(pairing, action)

    confirms = [c for c in pairing.calls if isinstance(c, tuple) and c[0] == "confirm"]
    assert confirms == [("confirm", action, True)], (surface, pairing.calls)


async def test_a_console_choice_drawn_from_an_older_reading_runs_nothing() -> None:
    """The console's press is held against the key its chooser drew (red if dropped)."""
    pairing = FakeHostPairingService(_reading())
    app = RemoteAgentsTui(_tui_context(pairing))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press(SETTINGS_KEY)
        await pilot.pause()
        pressing = asyncio.create_task(app.screen.confirm_opencode_pairing())
        await _until_screen(app, pilot, OpenCodePairingActionModal)
        identity = pairing.current.identity
        assert identity is not None
        pairing.current = replace(pairing.current, identity=replace(identity, pid=identity.pid + 1))
        app.screen.dismiss(PairingAction.REVOKE_CLIENTS)
        await asyncio.wait_for(pressing, timeout=5)
        await pilot.pause()
        said = announcements(app)
    assert not _confirmed(pairing), pairing.calls
    assert any("changed since this screen was drawn" in line for line in said), said
