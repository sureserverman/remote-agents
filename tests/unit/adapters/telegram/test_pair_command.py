"""The bot's /pair screen: the reading, the two switches, and one link that is shown once.

The pairing port is faked, so these assert this surface's decisions: which action each reading
offers, that the exposure sentence stands between the owner and `--remote`, that a link is shown
once and never repeated, and that a host with no pairing says so rather than offering a button.
"""

from __future__ import annotations

from dataclasses import replace
from html import unescape

from backends import backend_for
from fake_telegram import FakeChat

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.ports.host_pairing import PairingLink, PairingReading, PairingState

OWNER = 7
CHAT = 11


class _Pairing:
    def __init__(self, state: PairingState) -> None:
        self.state = state
        self.enabled = 0
        self.disabled = 0
        self.paired: list[bool] = []

    async def reading(self) -> PairingReading:
        return PairingReading(self.state, remote_route=False)

    async def enable(self) -> bool:
        self.enabled += 1
        self.state = PairingState.SERVING
        return True

    async def disable(self) -> bool:
        self.disabled += 1
        self.state = PairingState.STOPPED
        return True

    async def pair(self, *, remote: bool) -> PairingLink | None:
        self.paired.append(remote)
        return PairingLink("http://127.0.0.1:49374/auth/connect/redacted")


def _record_apart(boundary) -> list[dict]:
    """Replace the live view's `send_apart` with a recorder; return what it receives."""
    sent: list[dict] = []

    async def send_apart(_bot: object, arguments: dict) -> int:
        sent.append(arguments)
        return 900 + len(sent)

    boundary.view.send_apart = send_apart
    return sent


def _boundary(pairing: object | None):
    return build_private_bot(OWNER, CHAT, backend=replace(backend_for(), host_pairing=pairing))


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


async def test_a_serving_host_offers_pairing_and_a_stop() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Pairing(PairingState.SERVING))

    anchor = await _pair_screen(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert any("Pair a phone" in label for label in labels)
    assert any("Stop the service" in label for label in labels)
    assert "running" in unescape(chat.messages[anchor].text)


async def test_a_stopped_host_offers_only_a_start() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Pairing(PairingState.STOPPED))

    anchor = await _pair_screen(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert any("Start the service" in label for label in labels)
    assert not any("Pair a phone" in label for label in labels)


async def test_starting_the_service_answers_with_the_reading_that_followed() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = _Pairing(PairingState.STOPPED)
    boundary = _boundary(pairing)
    anchor = await _pair_screen(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Start the service")), None)

    assert pairing.enabled == 1
    assert any("Pair a phone" in label for label in _labels(chat.messages[anchor]))


async def test_a_link_is_sent_once_in_a_protected_message_and_never_draws() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = _Pairing(PairingState.SERVING)
    boundary = _boundary(pairing)
    sent_messages = _record_apart(boundary)
    anchor = await _pair_screen(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Pair a phone")), None)

    links = [item for item in sent_messages if "auth/connect" in item["text"]]
    assert len(links) == 1, "one press, one link"
    sent = links[0]
    assert sent["protect_content"] is True
    assert "http://127.0.0.1:49374/auth/connect/redacted" in sent["text"]
    assert not getattr(sent.get("reply_markup"), "inline_keyboard", ()), (
        "nothing under the link can re-send it"
    )
    assert "expires in five minutes" in sent["text"]
    assert "auth/connect" not in unescape(chat.messages[anchor].text), "the screen never holds it"
    assert pairing.paired == [False], "a local link is minted without the exposure"


async def test_the_exposure_is_asked_before_it_is_used() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    pairing = _Pairing(PairingState.SERVING)
    boundary = _boundary(pairing)
    sent_messages = _record_apart(boundary)
    anchor = await _pair_screen(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "internet access")), None)

    text = unescape(chat.messages[anchor].text)
    assert "Expose this machine to the internet?" in text
    assert pairing.paired == [], "nothing is exposed by opening the question"

    assert pairing.paired == []

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Expose and pair")), None)

    assert pairing.paired[-1] is True
    links = [item for item in sent_messages if "auth/connect" in item["text"]]
    assert len(links) == 1
    assert "exposes this machine to the internet" in links[0]["text"]


async def test_a_host_with_no_pairing_says_so() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(None)

    anchor = await _pair_screen(chat, boundary)

    assert "unavailable" in unescape(chat.messages[anchor].text)
    assert _labels(chat.messages[anchor]) == []
