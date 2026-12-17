"""Stage 4 joined journey: status, confirm, redeem and revoke through both frontends.

One disposable pairing boundary drives a real `HostPairingService` behind both the Telegram
bot and the terminal Settings screen. The steps cover a shared status reading, a confirmed
start, remote and local link redemption, stale confirmations after a concurrent status
change, client revocation invalidating redeemed links, and route disablement.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from html import unescape

from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from textual.widgets import OptionList
from tui_feedback import announcements

from remote_agents.adapters.telegram.presenters import unpadded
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
    OPENCODE_PAIRING_REVOKE_CONFIRM,
    OPENCODE_PAIRING_TITLE,
    HostPairingService,
    PairingAction,
    ServiceUse,
    opencode_pairing_confirm_label,
    opencode_pairing_line,
)
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.reconcile import SessionLocks
from remote_agents.ports.host_pairing import (
    PairingLink,
    PairingReading,
    PairingState,
    RemoteRouteState,
    ServiceAvailability,
    ServiceConfiguration,
    ServiceIdentity,
)

OWNER, CHAT = 7, 11
LOCAL = "http://127.0.0.1:49374/auth/connect/disposable-local"
REMOTE = "https://relay.invalid/auth/connect/disposable-remote"


class _Sessions(SessionUseCaseDouble):
    async def refresh_readiness(self):
        return ()

    async def list_sessions(self):
        return ()


class _Store:
    def __init__(self) -> None:
        self.claims: set[str] = set()

    async def claim_idempotency_key(self, key: str) -> bool:
        if key in self.claims:
            return False
        self.claims.add(key)
        return True


class _NoSessions:
    async def read(self) -> ServiceUse:
        return ServiceUse()

    async def out_of_reach(self) -> ServiceUse:
        return ServiceUse()


def _identity() -> ServiceIdentity:
    return ServiceIdentity(
        verified=True,
        service_id="disposable-service",
        version="2.5.1",
        pid=4242,
        url="http://127.0.0.1:49374",
    )


def _reading(
    state: PairingState = PairingState.SERVING,
    *,
    route: RemoteRouteState = RemoteRouteState.NONE,
    configured: ServiceConfiguration = ServiceConfiguration.ENABLED,
    availability: ServiceAvailability = ServiceAvailability.SERVING,
) -> PairingReading:
    return PairingReading(
        state,
        route is RemoteRouteState.CONFIGURED,
        configured=configured,
        availability=availability,
        route=route,
        identity=_identity() if availability is ServiceAvailability.SERVING else None,
    )


class DisposablePairing:
    """A disposable provider boundary with redeemable links and revocation state."""

    def __init__(self) -> None:
        self.current = _reading(
            PairingState.STOPPED,
            availability=ServiceAvailability.STOPPED,
        )
        self.calls: list[object] = []
        self.live_links: set[str] = set()
        self.redeemed: list[str] = []

    async def reading(self) -> PairingReading:
        self.calls.append("reading")
        return self.current

    async def cleanup_ready(self) -> bool:
        return True

    async def enable(self) -> bool:
        self.calls.append("enable")
        self.current = _reading()
        return True

    async def disable(self) -> bool:
        self.calls.append("disable")
        self.current = _reading(PairingState.STOPPED, availability=ServiceAvailability.STOPPED)
        return True

    async def pair(self, *, remote: bool, confirmed: bool = False) -> PairingLink | None:
        self.calls.append(("pair", remote, confirmed))
        if remote and not confirmed:
            return None
        if remote:
            self.current = _reading(route=RemoteRouteState.CONFIGURED)
            link = REMOTE
        else:
            link = LOCAL
        self.live_links.add(link)
        return PairingLink(link)

    async def disable_route(self) -> bool:
        self.calls.append("disable_route")
        self.current = _reading()
        return True

    async def revoke_clients(self) -> bool:
        self.calls.append("revoke_clients")
        self.live_links.clear()
        return True

    def redeem(self, url: str) -> bool:
        if url not in self.live_links:
            return False
        self.redeemed.append(url)
        return True

    def mutate(self, reading: PairingReading) -> None:
        self.current = reading


def _plain(markup: str) -> str:
    import re

    return unescape(re.sub(r"<[^>]+>", "", markup))


def _labels(message) -> list[str]:
    rows = getattr(getattr(message, "reply_markup", None), "inline_keyboard", ())
    return [unpadded(button.text) for row in rows for button in row]


def _token(message, label: str) -> str:
    for row in message.reply_markup.inline_keyboard:
        for button in row:
            if label in unpadded(button.text):
                return button.callback_data
    raise AssertionError(f"no {label!r} in {_labels(message)}")


def _backend(service: HostPairingService):
    return backend_for(
        sessions=_Sessions(),  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        catalogue=(),
        refresh_catalogue=lambda: (),
        host_pairing=service,
    )


def _tui_context(backend) -> TuiContext:
    return TuiContext(
        backend=backend,
        profiles=(ProfileAvailability("opencode", True),),
        attach_argv=lambda session_id: ("tmux",),
    )


async def _settings_row(app: RemoteAgentsTui, pilot) -> str:
    if not isinstance(app.screen, SettingsScreen):
        await pilot.press(SETTINGS_KEY)
        await pilot.pause()
    assert isinstance(app.screen, SettingsScreen)
    choices = app.screen.query_one("#choices", OptionList)
    return next(
        str(choices.get_option_at_index(i).prompt)
        for i in range(choices.option_count)
        if OPENCODE_PAIRING_TITLE in str(choices.get_option_at_index(i).prompt)
    )


async def _open_action(app: RemoteAgentsTui, pilot, action: PairingAction) -> asyncio.Task[None]:
    pressing = asyncio.create_task(app.screen.confirm_opencode_pairing())
    for _ in range(100):
        await pilot.pause()
        if isinstance(app.screen, OpenCodePairingActionModal):
            break
    assert isinstance(app.screen, OpenCodePairingActionModal)
    choices = app.screen.query_one("#choices", OptionList)
    target = next(
        i for i in range(choices.option_count) if choices.get_option_at_index(i).id == action.value
    )
    while (choices.highlighted or 0) != target:
        await pilot.press("down")
        await pilot.pause()
    await pilot.press("enter")
    await pilot.pause()
    return pressing


async def _action_ids(app: RemoteAgentsTui, pilot) -> list[str]:
    opening = asyncio.create_task(app.screen.confirm_opencode_pairing())
    for _ in range(100):
        await pilot.pause()
        if isinstance(app.screen, OpenCodePairingActionModal):
            break
    assert isinstance(app.screen, OpenCodePairingActionModal)
    choices = app.screen.query_one("#choices", OptionList)
    ids = [
        str(choices.get_option_at_index(index).id)
        for index in range(choices.option_count)
        if choices.get_option_at_index(index).id != "cancel"
    ]
    await pilot.press("escape")
    await asyncio.wait_for(opening, timeout=5)
    await pilot.pause()
    return ids


async def _wait_modal(app: RemoteAgentsTui, pilot, modal_type):
    for _ in range(100):
        await pilot.pause()
        if isinstance(app.screen, modal_type):
            return app.screen
    raise AssertionError(f"never reached {modal_type.__name__}")


async def test_one_status_confirm_redeem_and_revoke_journey_through_both_surfaces() -> None:
    adapter = DisposablePairing()
    service = HostPairingService(adapter, _Store(), SessionLocks(), use=_NoSessions())  # type: ignore[arg-type]
    backend = _backend(service)
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot = build_private_bot(OWNER, CHAT, backend=backend)
    sent: list[dict] = []

    async def send_apart(_bot, arguments):
        sent.append(arguments)
        return 990

    bot.view.send_apart = send_apart

    app = RemoteAgentsTui(_tui_context(backend))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press(SETTINGS_KEY)
        await pilot.pause()

        # Status: both surfaces read the same stopped state.
        stopped_line = opencode_pairing_line(adapter.current)
        assert stopped_line in await _settings_row(app, pilot)
        await bot.pair_command(chat.message_update("/pair"), None)
        anchor = chat.content_messages[0].message_id
        assert stopped_line in _plain(chat.messages[anchor].text)

        # Confirm: Telegram confirms start; TUI sees the verified serving reading.
        await bot.callback(chat.press(_token(chat.messages[anchor], "Start shared service")), None)
        await bot.callback(
            chat.press(
                _token(
                    chat.messages[anchor],
                    opencode_pairing_confirm_label(PairingAction.START_SERVICE),
                )
            ),
            None,
        )
        assert "enable" in adapter.calls
        assert adapter.current.availability is ServiceAvailability.SERVING
        await app.screen.refresh_contents()
        await pilot.pause()
        assert opencode_pairing_line(adapter.current) in await _settings_row(app, pilot)

        # Held: internet exposure is not offered on either surface while OD-11 is open.
        await bot.pair_command(chat.message_update("/pair"), None)
        anchor = chat.content_messages[0].message_id
        labels = _labels(chat.messages[anchor])
        assert not any("Expose and pair" in label for label in labels)
        assert any("Mint local-only link" in label for label in labels)
        assert PairingAction.PAIR_REMOTE.value not in await _action_ids(app, pilot)

        # Confirm: TUI mints and shows a local-only link once; Telegram redeems its own.
        opening = await _open_action(app, pilot, PairingAction.PAIR_LOCAL)
        await _wait_modal(app, pilot, OpenCodePairingConfirmModal)
        assert "pair:local" not in adapter.calls
        await pilot.press("down")
        await pilot.press("enter")
        link_modal = await _wait_modal(app, pilot, OpenCodePairingLinkModal)
        rendered = link_modal.rendered_link()
        assert LOCAL in rendered and "local-only link" in rendered
        assert adapter.redeem(LOCAL) is True
        await pilot.press("escape")
        await asyncio.wait_for(opening, timeout=5)
        await pilot.pause()

        for _press in ("ask", "confirm"):
            assert not any("auth/connect" in item["text"] for item in sent)
            await bot.callback(
                chat.press(_token(chat.messages[anchor], "Mint local-only link")), None
            )
        links = [item for item in sent if "auth/connect" in item["text"]]
        assert len(links) == 1
        assert LOCAL in links[0]["text"]
        assert "local-only link" in _plain(links[0]["text"])
        assert "phone pairing link" not in _plain(links[0]["text"])
        assert adapter.redeem(LOCAL) is True

        # Concurrent status change: TUI confirmation becomes stale and changes nothing.
        opening = await _open_action(app, pilot, PairingAction.STOP_SERVICE)
        modal = await _wait_modal(app, pilot, OpenCodePairingConfirmModal)
        adapter.mutate(_reading(PairingState.STOPPED, availability=ServiceAvailability.STOPPED))
        await pilot.press("down")
        await pilot.press("enter")
        await asyncio.wait_for(opening, timeout=5)
        await pilot.pause()
        assert "disable" not in adapter.calls
        assert any("changed since this screen was drawn" in m for m in announcements(app))
        adapter.mutate(_reading(route=RemoteRouteState.CONFIGURED))
        await app.screen.refresh_contents()
        await pilot.pause()

        # Concurrent identity change in Telegram: the action is still allowed for the new
        # reading, but the confirmation was drawn against the old one and must be stale.
        await bot.pair_command(chat.message_update("/pair"), None)
        anchor = chat.content_messages[0].message_id
        await bot.callback(chat.press(_token(chat.messages[anchor], "Stop shared service")), None)
        current = adapter.current
        assert current.identity is not None
        adapter.mutate(
            replace(current, identity=replace(current.identity, pid=current.identity.pid + 1))
        )
        await bot.callback(
            chat.press(
                _token(
                    chat.messages[anchor],
                    opencode_pairing_confirm_label(PairingAction.STOP_SERVICE),
                )
            ),
            None,
        )
        assert "disable" not in adapter.calls
        assert "changed since this screen was drawn" in _plain(chat.messages[anchor].text)
        adapter.mutate(_reading(route=RemoteRouteState.CONFIGURED))
        await app.screen.refresh_contents()
        await pilot.pause()

        # Revoke through the TUI: both redeemed links stop working, and the route is then
        # disabled through Telegram so neither surface's state is left stale.
        opening = await _open_action(app, pilot, PairingAction.REVOKE_CLIENTS)
        modal = await _wait_modal(app, pilot, OpenCodePairingConfirmModal)
        assert modal._question.startswith(OPENCODE_PAIRING_REVOKE_CONFIRM)
        assert "No managed session uses it now." in modal._question
        await pilot.press("down")
        await pilot.press("enter")
        await asyncio.wait_for(opening, timeout=5)
        await pilot.pause()
        assert "revoke_clients" in adapter.calls
        assert adapter.redeem(LOCAL) is False
        assert REMOTE not in adapter.redeemed
        assert adapter.redeem(REMOTE) is False

        await bot.pair_command(chat.message_update("/pair"), None)
        anchor = chat.content_messages[0].message_id
        await bot.callback(chat.press(_token(chat.messages[anchor], "Disable remote route")), None)
        await bot.callback(
            chat.press(
                _token(
                    chat.messages[anchor],
                    opencode_pairing_confirm_label(PairingAction.DISABLE_ROUTE),
                )
            ),
            None,
        )
        assert "disable_route" in adapter.calls
        assert adapter.current.route is RemoteRouteState.NONE
        await app.screen.refresh_contents()
        await pilot.pause()
        assert opencode_pairing_line(adapter.current) in await _settings_row(app, pilot)
