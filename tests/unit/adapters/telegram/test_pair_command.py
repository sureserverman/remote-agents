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
    OPENCODE_PAIRING_EXPOSURE_CONSEQUENCE,
    OPENCODE_PAIRING_GRANT_NOTE,
    OPENCODE_PAIRING_LOCAL_CONSEQUENCE,
    OPENCODE_PAIRING_LOCAL_ONLY_NOTE,
    OPENCODE_PAIRING_SCOPE,
    OPENCODE_PAIRING_START_CONSEQUENCE,
    OPENCODE_PAIRING_TITLE,
    PairingAction,
    PairingImpact,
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


def _confirms(pairing) -> list[tuple]:
    return [call for call in pairing.calls if isinstance(call, tuple) and call[0] == "confirm"]


async def test_a_stopped_host_starts_on_one_press_the_list_already_explained() -> None:
    """DEC-169: no confirmation follows the press, so the list says what Start does first."""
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
    text = unescape(chat.messages[anchor].text)
    assert OPENCODE_PAIRING_START_CONSEQUENCE in text, "the consequence is drawn before the press"
    assert not _confirms(pairing), "drawing the list must not mutate"

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Start shared service")), None)

    assert _confirms(pairing) == [("confirm", PairingAction.START_SERVICE, True)]
    assert "running" in unescape(chat.messages[anchor].text)
    assert "Cancel" not in _labels(chat.messages[anchor]), "no question was asked"


async def test_a_second_tap_on_the_same_button_acts_nothing_more() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(
        fake_pairing_reading(PairingState.STOPPED, availability=ServiceAvailability.STOPPED)
    )
    boundary = _boundary(pairing)
    anchor = await _pair_screen(chat, boundary)
    token = _token(chat.messages[anchor], "Start shared service")

    await boundary.callback(chat.press(token), None)
    await boundary.callback(chat.press(token, on=anchor), None)

    assert len(_confirms(pairing)) == 1, pairing.calls


async def test_a_question_button_from_an_older_bot_redraws_the_list_and_acts_on_nothing() -> None:
    """`pair.<action>.ask` opened a question before DEC-169; it now shows the list instead."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(
        fake_pairing_reading(PairingState.STOPPED, availability=ServiceAvailability.STOPPED)
    )
    boundary = _boundary(pairing)
    anchor = await _pair_screen(chat, boundary)
    old = boundary.settings._callback("pair.start.ask", "pair")
    boundary.callbacks.bind_pending(CHAT, anchor)

    await boundary.callback(chat.press(old, on=anchor), None)

    assert not _confirms(pairing)
    assert any("Start shared service" in label for label in _labels(chat.messages[anchor]))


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
    assert OPENCODE_PAIRING_LOCAL_CONSEQUENCE in unescape(chat.messages[anchor].text)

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

    links = [item for item in sent_messages if "auth/connect" in item["text"]]
    assert len(links) == 1
    assert f'<a href="{pairing.remote_link}">' in links[0]["text"]
    assert not links[0]["reply_markup"].inline_keyboard


async def test_every_remote_exposure_needs_its_own_press_even_after_one_pairing(
    remote_qualified: None,
) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading())
    boundary = _boundary(pairing)
    sent_messages = _record_apart(boundary)
    anchor = await _pair_screen(chat, boundary)

    listed = unescape(chat.messages[anchor].text)
    assert OPENCODE_PAIRING_EXPOSURE_CONSEQUENCE in listed, "the exposure is explained first"
    assert "400 days" in listed and "stopping the service does not revoke" in listed
    assert not _confirms(pairing)

    for expected_count in (1, 2):
        await boundary.callback(chat.press(_token(chat.messages[anchor], "Expose and pair")), None)
        assert (
            sum(
                1
                for call in _confirms(pairing)
                if call == ("confirm", PairingAction.PAIR_REMOTE, True)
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


async def test_an_existing_remote_route_does_not_expose_without_a_press(
    remote_qualified: None,
) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    reading = fake_pairing_reading(route=RemoteRouteState.CONFIGURED)
    pairing = FakeHostPairingService(reading)
    boundary = _boundary(pairing)

    anchor = await _pair_screen(chat, boundary)

    assert any("Expose and pair" in label for label in _labels(chat.messages[anchor]))
    assert not _confirms(pairing), "an existing route is not a press"


async def test_a_stale_press_never_runs_even_when_the_action_remains_allowed(
    remote_qualified: None,
) -> None:
    """The press carries the key of the list it was drawn on (red if the key were dropped)."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    stopped = fake_pairing_reading(
        PairingState.STOPPED,
        availability=ServiceAvailability.STOPPED,
    )
    pairing = FakeHostPairingService(stopped)
    boundary = _boundary(pairing)
    anchor = await _pair_screen(chat, boundary)
    token = _token(chat.messages[anchor], "Start shared service")
    # The host is still stopped and Start is still allowed, but the reading changed.
    pairing.current = fake_pairing_reading(
        PairingState.STOPPED,
        availability=ServiceAvailability.STOPPED,
        route=RemoteRouteState.CONFIGURED,
    )
    await boundary.callback(chat.press(token), None)
    assert not _confirms(pairing)
    assert "changed since this screen was drawn" in unescape(chat.messages[anchor].text)

    # Remote exposure: an identity change keeps the action allowed but makes the old press
    # stale, so no link is minted or sent.
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    serving = FakeHostPairingService(fake_pairing_reading())
    boundary = _boundary(serving)
    sent = _record_apart(boundary)
    anchor = await _pair_screen(chat, boundary)
    token = _token(chat.messages[anchor], "Expose and pair")
    current = serving.current
    assert current.identity is not None
    serving.current = replace(
        current, identity=replace(current.identity, pid=current.identity.pid + 1)
    )
    await boundary.callback(chat.press(token), None)
    assert not _confirms(serving)
    assert "changed since this screen was drawn" in unescape(chat.messages[anchor].text)
    assert not any("auth/connect" in item["text"] for item in sent)


async def test_a_local_link_whose_list_went_stale_is_not_minted() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading())
    boundary = _boundary(pairing)
    sent = _record_apart(boundary)
    anchor = await _pair_screen(chat, boundary)
    token = _token(chat.messages[anchor], "local-only link")
    identity = pairing.current.identity
    assert identity is not None
    pairing.current = replace(pairing.current, identity=replace(identity, pid=identity.pid + 1))

    await boundary.callback(chat.press(token), None)

    assert not _confirms(pairing)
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

    assert sent and "Cleanup" in unescape(sent[-1]["text"])
    assert "Nothing changed" not in unescape(sent[-1]["text"])
    assert "Disable the remote route and revoke paired clients now" in unescape(
        chat.messages[anchor].text
    )
    assert not any("auth/connect" in item["text"] for item in sent)


async def test_a_refused_transition_is_listed_with_why_and_a_press_acts_on_nothing(
    remote_qualified: None,
) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading())
    pairing.propose_refusals[PairingAction.PAIR_REMOTE] = PairingFailure.CLEANUP_UNVERIFIED
    boundary = _boundary(pairing)
    anchor = await _pair_screen(chat, boundary)
    assert "Revocation could not be verified" in unescape(chat.messages[anchor].text), (
        "the list says why before the press"
    )

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Expose and pair")), None)

    assert "Revocation could not be verified" in unescape(chat.messages[anchor].text)
    assert not _confirms(pairing)
    assert pairing.claimed == set()


async def test_an_entry_listed_as_unavailable_does_not_act_once_it_becomes_allowed(
    remote_qualified: None,
) -> None:
    """Drawn "not available now", the entry never said what its press does. The cleanup check
    can turn true with the reading unchanged, so the key covers the refusal too: the press is
    stale and redraws the list, which now says what exposing the host means."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading())
    pairing.propose_refusals[PairingAction.PAIR_REMOTE] = PairingFailure.CLEANUP_UNVERIFIED
    boundary = _boundary(pairing)
    sent = _record_apart(boundary)
    anchor = await _pair_screen(chat, boundary)
    token = _token(chat.messages[anchor], "Expose and pair")
    assert OPENCODE_PAIRING_EXPOSURE_CONSEQUENCE not in unescape(chat.messages[anchor].text)
    del pairing.propose_refusals[PairingAction.PAIR_REMOTE]

    await boundary.callback(chat.press(token), None)

    assert not _confirms(pairing)
    assert not any("auth/connect" in item["text"] for item in sent)
    text = unescape(chat.messages[anchor].text)
    assert "changed since this screen was drawn" in text
    assert OPENCODE_PAIRING_EXPOSURE_CONSEQUENCE in text


async def test_the_list_stays_one_sendable_message_however_many_sessions_it_names() -> None:
    """Telegram refuses a message over 4,096 characters, and the pairing screen with it."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = FakeHostPairingService(fake_pairing_reading(route=RemoteRouteState.CONFIGURED))
    names = tuple(f"project-{n:02d} - opencode - #{n}" for n in range(30))
    pairing.impact = PairingImpact(
        interrupts_shared_service=True,
        managed_sessions=30,
        running_turns=4,
        unanswered=names,
        out_of_reach=names,
    )
    boundary = _boundary(pairing)

    anchor = await _pair_screen(chat, boundary)

    text = chat.messages[anchor].text
    assert len(text) <= 4096, len(text)
    assert "and 25 more" in unescape(text)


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
