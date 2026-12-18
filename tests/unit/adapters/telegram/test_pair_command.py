"""The bot's OpenCode pairing screen and Settings row: verified reading, guarded actions,
local-only versus phone wording, and one protected link shown once.

The pairing use case is faked with the same propose/confirm shape as `HostPairingService`, so
these assert this surface's decisions: the shared action set, each guarded transition's
separate confirmation, the exposure wording every time, that Cancel changes nothing, and that
a loopback link is never offered as a working phone connection.
"""

from __future__ import annotations

from dataclasses import replace
from html import unescape

import pytest
from backends import (
    FakeHostPairingService,
    backend_for,
    fake_pairing_reading,
)
from fake_telegram import FakeChat

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application import host_remote_control as host_remote_control_module
from remote_agents.application.host_remote_control import (
    OPENCODE_PAIRING_COPY_HINT,
    OPENCODE_PAIRING_EXPOSURE_CONFIRM,
    OPENCODE_PAIRING_GRANT_NOTE,
    OPENCODE_PAIRING_LOCAL_ONLY_NOTE,
    OPENCODE_PAIRING_SCOPE,
    OPENCODE_PAIRING_TITLE,
    PairingAction,
    opencode_pairing_confirm_label,
    opencode_pairing_line,
)
from remote_agents.ports.host_pairing import (
    PairingFailure,
    PairingState,
    RemoteRouteState,
    ServiceAvailability,
    ServiceConfiguration,
)

OWNER = 7
CHAT = 11


@pytest.fixture
def remote_qualified(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_remote_control_module, "REMOTE_EXPOSURE_QUALIFIED", True)


def _record_apart(boundary) -> list[dict]:
    """Replace the live view's `send_apart` with a recorder; return what it receives."""
    sent: list[dict] = []

    async def send_apart(_bot: object, arguments: dict) -> int:
        sent.append(arguments)
        return 900 + len(sent)

    boundary.view.send_apart = send_apart
    return sent


def _boundary(pairing: object | None):
    return build_private_bot(OWNER, CHAT, backend=backend_for(host_pairing=pairing))


def _labels(message) -> list[str]:
    rows = getattr(getattr(message, "reply_markup", None), "inline_keyboard", ())
    return [unpadded(button.text) for row in rows for button in row]


def _token(message, label: str) -> str:
    for row in message.reply_markup.inline_keyboard:
        for button in row:
            if label in unpadded(button.text):
                return button.callback_data
    raise AssertionError(f"no {label!r} button in {_labels(message)}")


async def _pair_screen(chat: FakeChat, boundary) -> int:
    await boundary.pair_command(chat.message_update("/pair"), None)
    return chat.content_messages[0].message_id


async def test_a_serving_host_shows_status_scope_reachability_and_the_shared_action_set() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading())
    boundary = _boundary(pairing)

    anchor = await _pair_screen(chat, boundary)
    text = unescape(chat.messages[anchor].text)
    labels = _labels(chat.messages[anchor])

    assert OPENCODE_PAIRING_TITLE in text
    assert opencode_pairing_line(pairing.current) in text
    assert OPENCODE_PAIRING_SCOPE in text
    assert OPENCODE_PAIRING_LOCAL_ONLY_NOTE in text
    assert OPENCODE_PAIRING_GRANT_NOTE in text
    assert any("local-only link" in label for label in labels)
    assert any("Expose and pair" in label for label in labels), (
        "DEC-164: the owner turned internet exposure on"
    )
    assert any("Stop shared service" in label for label in labels)
    assert any("Revoke paired clients" in label for label in labels)
    assert not any("Pair a phone" in label for label in labels), (
        "a loopback link is never labelled as a working phone connection"
    )


async def test_a_stopped_host_offers_start_only_after_a_separate_confirmation() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    stopped = fake_pairing_reading(
        PairingState.STOPPED,
        availability=ServiceAvailability.STOPPED,
    )
    pairing = FakeHostPairingService(stopped)
    boundary = _boundary(pairing)
    anchor = await _pair_screen(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert any("Start shared service" in label for label in labels)
    assert not any("local-only" in label for label in labels)
    assert not any("Expose and pair" in label for label in labels)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Start shared service")), None)
    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls), (
        "opening the confirmation must not mutate"
    )
    text = unescape(chat.messages[anchor].text)
    assert "Start the shared OpenCode service?" in text
    assert "never overrides a disabled configuration" in text
    assert "Cancel" in _labels(chat.messages[anchor])

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Cancel")), None)
    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls), (
        "Cancel invokes no mutation"
    )

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Start shared service")), None)
    await boundary.callback(
        chat.press(
            _token(
                chat.messages[anchor],
                opencode_pairing_confirm_label(PairingAction.START_SERVICE),
            )
        ),
        None,
    )
    assert ("confirm", PairingAction.START_SERVICE, True) in pairing.calls
    assert "running" in unescape(chat.messages[anchor].text)


async def test_a_disabled_host_does_not_offer_start_or_any_pairing() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    reading = fake_pairing_reading(
        PairingState.DISABLED,
        configured=ServiceConfiguration.DISABLED,
        availability=ServiceAvailability.STOPPED,
    )
    pairing = FakeHostPairingService(reading)
    boundary = _boundary(pairing)

    anchor = await _pair_screen(chat, boundary)
    labels = _labels(chat.messages[anchor])
    text = unescape(chat.messages[anchor].text)

    assert "disabled in OpenCode settings" in text
    assert "Start will not override that" in text
    assert not any("Start shared service" in label for label in labels)
    assert not any("local-only" in label for label in labels)
    assert not any("Expose and pair" in label for label in labels)


async def test_foreign_listener_and_broken_route_are_distinguished_and_block_pairing() -> None:
    for reading in (
        fake_pairing_reading(
            PairingState.FOREIGN_LISTENER,
            availability=ServiceAvailability.FOREIGN_LISTENER,
        ),
        fake_pairing_reading(
            PairingState.BROKEN_ROUTE,
            route=RemoteRouteState.BROKEN,
        ),
    ):
        chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        boundary = _boundary(FakeHostPairingService(reading))
        anchor = await _pair_screen(chat, boundary)
        labels = _labels(chat.messages[anchor])
        text = unescape(chat.messages[anchor].text)
        assert opencode_pairing_line(reading) in text
        if reading.state is PairingState.FOREIGN_LISTENER:
            assert "port held by another process" in text
            assert all("Back" in label for label in labels), labels
        else:
            assert "remote route broken" in text
            assert any("local-only link" in label for label in labels)
            assert not any("Expose and pair" in label for label in labels)


async def test_a_local_link_is_sent_once_protected_and_labelled_local_only() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading())
    boundary = _boundary(pairing)
    sent_messages = _record_apart(boundary)
    anchor = await _pair_screen(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "local-only link")), None)
    assert not any("auth/connect" in item["text"] for item in sent_messages), "it only asks"
    await boundary.callback(chat.press(_token(chat.messages[anchor], "local-only link")), None)

    links = [item for item in sent_messages if "auth/connect" in item["text"]]
    assert len(links) == 1, "one press, one link"
    sent = links[0]
    assert sent["protect_content"] is True
    assert not getattr(sent.get("reply_markup"), "inline_keyboard", ())
    assert sent["link_preview_options"].is_disabled is True
    assert "<a href" not in sent["text"]
    assert "every device signed into this account" not in sent["text"]
    text = unescape(sent["text"])
    assert pairing.local_link in text
    assert "local-only link" in text
    assert OPENCODE_PAIRING_LOCAL_ONLY_NOTE in text
    assert OPENCODE_PAIRING_GRANT_NOTE in text
    assert "phone pairing link" not in text
    assert "auth/connect" not in unescape(chat.messages[anchor].text)
    assert ("confirm", PairingAction.PAIR_LOCAL, True) in pairing.calls


async def test_a_link_too_long_for_a_copy_button_still_arrives_tappable(
    remote_qualified: None,
) -> None:
    """Telegram refuses `copy_text` over 256 characters, which would lose the minted link."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading())
    pairing.remote_link = "https://relay.invalid/auth/connect/" + "y" * 300
    boundary = _boundary(pairing)
    sent_messages = _record_apart(boundary)
    anchor = await _pair_screen(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Expose and pair")), None)
    await boundary.callback(
        chat.press(
            _token(chat.messages[anchor], opencode_pairing_confirm_label(PairingAction.PAIR_REMOTE))
        ),
        None,
    )
    links = [item for item in sent_messages if "auth/connect" in item["text"]]
    assert len(links) == 1
    assert f'<a href="{pairing.remote_link}">' in links[0]["text"]
    assert not links[0]["reply_markup"].inline_keyboard


async def test_every_remote_exposure_needs_a_fresh_confirmation_even_after_one_pairing(
    remote_qualified: None,
) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading())
    boundary = _boundary(pairing)
    sent_messages = _record_apart(boundary)
    anchor = await _pair_screen(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Expose and pair")), None)
    assert OPENCODE_PAIRING_EXPOSURE_CONFIRM.splitlines()[0] in unescape(chat.messages[anchor].text)
    assert "400 days" in unescape(chat.messages[anchor].text)
    assert "stopping the service does not revoke" in unescape(chat.messages[anchor].text)
    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Cancel")), None)
    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)

    for expected_count in (1, 2):
        await boundary.callback(chat.press(_token(chat.messages[anchor], "Expose and pair")), None)
        await boundary.callback(
            chat.press(
                _token(
                    chat.messages[anchor],
                    opencode_pairing_confirm_label(PairingAction.PAIR_REMOTE),
                )
            ),
            None,
        )
        assert (
            sum(
                1
                for call in pairing.calls
                if isinstance(call, tuple) and call == ("confirm", PairingAction.PAIR_REMOTE, True)
            )
            == expected_count
        )
        links = [item for item in sent_messages if "auth/connect" in item["text"]]
        assert len(links) == expected_count
        text = unescape(links[-1]["text"])
        assert pairing.remote_link in text
        assert "phone pairing link" in text
        # An internet link exists to reach a phone: copyable, tappable, one-tap Copy link,
        # and no preview, which would have Telegram open the one-time link first.
        sent = links[-1]
        assert sent.get("protect_content", False) is False
        assert sent["link_preview_options"].is_disabled is True
        assert f'<a href="{pairing.remote_link}">' in sent["text"]
        buttons = [button for row in sent["reply_markup"].inline_keyboard for button in row]
        assert [(b.text, b.copy_text.text) for b in buttons] == [("Copy link", pairing.remote_link)]
        assert OPENCODE_PAIRING_COPY_HINT in text
        assert "every device signed into this account" in text
        assert "exposes this host to the internet" in text
        assert "400 days" in text


async def test_the_exposure_confirmation_is_never_preconfirmed_by_a_previous_remote_route(
    remote_qualified: None,
) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    reading = fake_pairing_reading(route=RemoteRouteState.CONFIGURED)
    pairing = FakeHostPairingService(reading)
    boundary = _boundary(pairing)

    anchor = await _pair_screen(chat, boundary)
    assert any("Expose and pair" in label for label in _labels(chat.messages[anchor]))

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Expose and pair")), None)
    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls), (
        "an existing route still requires opening the confirmation"
    )


async def test_a_stale_confirmation_never_runs_even_when_the_action_remains_allowed(
    remote_qualified: None,
) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    stopped = fake_pairing_reading(
        PairingState.STOPPED,
        availability=ServiceAvailability.STOPPED,
    )
    pairing = FakeHostPairingService(stopped)
    boundary = _boundary(pairing)
    anchor = await _pair_screen(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Start shared service")), None)
    # The host is still stopped and Start is still allowed, but the reading changed.
    pairing.current = fake_pairing_reading(
        PairingState.STOPPED,
        availability=ServiceAvailability.STOPPED,
        route=RemoteRouteState.CONFIGURED,
    )
    await boundary.callback(
        chat.press(
            _token(
                chat.messages[anchor],
                opencode_pairing_confirm_label(PairingAction.START_SERVICE),
            )
        ),
        None,
    )
    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)
    assert "changed since this screen was drawn" in unescape(chat.messages[anchor].text)

    # Remote exposure: an identity change keeps the action allowed but makes the old
    # confirmation stale, so no link is minted or sent.
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    serving = FakeHostPairingService(fake_pairing_reading())
    boundary = _boundary(serving)
    sent = _record_apart(boundary)
    anchor = await _pair_screen(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Expose and pair")), None)
    current = serving.current
    assert current.identity is not None
    serving.current = replace(
        current, identity=replace(current.identity, pid=current.identity.pid + 1)
    )
    await boundary.callback(
        chat.press(
            _token(
                chat.messages[anchor],
                opencode_pairing_confirm_label(PairingAction.PAIR_REMOTE),
            )
        ),
        None,
    )
    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in serving.calls)
    assert "changed since this screen was drawn" in unescape(chat.messages[anchor].text)
    assert not any("auth/connect" in item["text"] for item in sent)


async def test_a_local_link_whose_confirmation_went_stale_is_not_minted() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading())
    boundary = _boundary(pairing)
    sent = _record_apart(boundary)
    anchor = await _pair_screen(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "local-only link")), None)
    identity = pairing.current.identity
    assert identity is not None
    pairing.current = replace(pairing.current, identity=replace(identity, pid=identity.pid + 1))

    await boundary.callback(chat.press(_token(chat.messages[anchor], "local-only link")), None)

    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)
    assert "changed since this screen was drawn" in unescape(chat.messages[anchor].text)
    assert not any("auth/connect" in item["text"] for item in sent)


async def test_failed_remote_cleanup_is_shown_as_a_warning_never_as_nothing_changed(
    remote_qualified: None,
) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading())
    pairing.confirm_refusals[PairingAction.PAIR_REMOTE] = PairingFailure.CLEANUP_FAILED
    boundary = _boundary(pairing)
    sent = _record_apart(boundary)
    anchor = await _pair_screen(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Expose and pair")), None)
    await boundary.callback(
        chat.press(
            _token(
                chat.messages[anchor],
                opencode_pairing_confirm_label(PairingAction.PAIR_REMOTE),
            )
        ),
        None,
    )

    assert sent and "Cleanup" in unescape(sent[-1]["text"])
    assert "Nothing changed" not in unescape(sent[-1]["text"])
    assert "Disable the remote route and revoke paired clients now" in unescape(
        chat.messages[anchor].text
    )
    assert not any("auth/connect" in item["text"] for item in sent)


async def test_a_refused_transition_is_shown_without_mutation_or_claim(
    remote_qualified: None,
) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading())
    pairing.propose_refusals[PairingAction.PAIR_REMOTE] = PairingFailure.CLEANUP_UNVERIFIED
    boundary = _boundary(pairing)
    anchor = await _pair_screen(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Expose and pair")), None)
    assert "Revocation could not be verified" in unescape(chat.messages[anchor].text)
    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)
    assert pairing.claimed == set()


async def test_the_settings_row_opens_the_same_use_case_screen() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading())
    boundary = _boundary(pairing)

    await boundary.settings_command(chat.message_update("/settings"), None)
    anchor = chat.content_messages[0].message_id
    remote_token = _token(chat.messages[anchor], "Remote Control")
    await boundary.callback(chat.press(remote_token), None)
    remote_screen = chat.messages[anchor]
    row = opencode_pairing_line(pairing.current)
    assert any(row in label for label in _labels(remote_screen)), _labels(remote_screen)

    await boundary.callback(chat.press(_token(remote_screen, row)), None)
    assert OPENCODE_PAIRING_TITLE in unescape(chat.messages[anchor].text)
    assert any("local-only link" in label for label in _labels(chat.messages[anchor]))


async def test_a_host_with_no_pairing_says_so() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(None)

    anchor = await _pair_screen(chat, boundary)

    assert "unavailable" in unescape(chat.messages[anchor].text)
    assert _labels(chat.messages[anchor]) == []
