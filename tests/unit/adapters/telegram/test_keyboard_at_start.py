"""The navigation keyboard is sent when the service starts, not on the first press after it.

Waiting for a press left the owner a chat with no keyboard after every upgrade or restart, and
`/start` as the only way to get one (owner, 2026-12-21).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from backends import backend_for
from fake_telegram import FakeChat, Sent
from telegram import ReplyKeyboardMarkup
from telegram.error import NetworkError, RetryAfter
from test_run_private_bot import CHAT, OWNER, SECRETS, _FakeBot, _harness

from remote_agents.adapters.telegram.callbacks import CallbackStateStore
from remote_agents.adapters.telegram.live_view import ChatViewStore
from remote_agents.adapters.telegram.service import build_private_bot, run_private_bot
from remote_agents.ports.chat_view import GuidedEntry


class _ChatBot(_FakeBot):
    """The start sequence's bot, whose messages land in one chat the test can read."""

    def __init__(self, log: list[str], chat: FakeChat) -> None:
        super().__init__(log)
        self.chat = chat
        self.silent: list[bool] = []
        self.on_send: Any = None

    async def send_message(self, **kwargs: Any) -> Any:
        self.log.append("bot.send_message")
        self.silent.append(kwargs.pop("disable_notification", False))
        if self.on_send is not None:
            self.on_send()
        return await self.chat.bot.send_message(**kwargs)

    async def delete_message(self, **kwargs: Any) -> Any:
        self.log.append(f"bot.delete_message {kwargs['message_id']}")
        return await self.chat.bot.delete_message(**kwargs)


async def _started(monkeypatch: pytest.MonkeyPatch, *, anchors=None, on_send=None, **stores):
    harness = _harness(monkeypatch)
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot = _ChatBot(harness.log, chat)
    bot.on_send = on_send
    harness.application.bot = bot
    boundary = build_private_bot(
        OWNER, CHAT, backend=backend_for(), anchors=anchors or ChatViewStore(), **stores
    )
    await run_private_bot(SECRETS, boundary)
    return boundary, chat, bot


def _keyboards(chat: FakeChat) -> list[int]:
    return [
        message.message_id
        for message in chat.bot_messages
        if isinstance(message.reply_markup, ReplyKeyboardMarkup)
    ]


async def test_a_started_bot_sends_the_keyboard_once_silently_before_any_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boundary, chat, bot = await _started(monkeypatch)

    assert len(_keyboards(chat)) == 1, chat.transcript()
    assert bot.silent == [True]
    assert bot.log.index("bot.send_message") < bot.log.index("start")
    assert bot.log.index("bot.send_message") < bot.log.index("updater.start_polling")

    await boundary.sessions_command(chat.message_update("/sessions"), None)
    assert len(_keyboards(chat)) == 1, "the first press sends no second one"


async def test_an_upgraded_bot_replaces_the_old_keyboard_once_at_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    anchors = ChatViewStore()
    anchors.record_carrier(CHAT, 55)

    boundary, chat, bot = await _started(monkeypatch, anchors=anchors)

    (sent,) = _keyboards(chat)
    keyboard = chat.messages[sent].reply_markup.keyboard
    assert [[button.text for button in row] for row in keyboard] == [
        ["🗂️ Sessions", "📊 Limits"],
        ["📁 Projects", "⚙️ Settings"],
    ]
    assert "bot.delete_message 55" in bot.log

    await boundary.text(chat.message_update("Projects"), None)
    assert _keyboards(chat) == [sent]


async def test_a_bot_that_refuses_to_poll_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = _harness(monkeypatch, webhook_url="https://example.invalid/hook")
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    harness.application.bot = _ChatBot(harness.log, chat)
    harness.application.bot.webhook_url = "https://example.invalid/hook"

    with pytest.raises(RuntimeError, match="refusing concurrent polling"):
        await run_private_bot(SECRETS, build_private_bot(OWNER, CHAT, backend=backend_for()))

    assert chat.bot_messages == []


async def test_the_earlier_keyboard_goes_only_after_the_new_one_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    anchors = ChatViewStore()
    anchors.record_carrier(CHAT, 55)
    seen: list[tuple[object, object]] = []

    _, chat, bot = await _started(
        monkeypatch,
        anchors=anchors,
        on_send=lambda: seen.append((anchors.carrier(CHAT), anchors.due_cleanup(CHAT, 1e12))),
    )

    assert seen == [(55, ())], "while the new one is on its way the earlier one still stands"
    assert [anchors.carrier(CHAT)] == _keyboards(chat)
    assert bot.log.index("bot.send_message") < bot.log.index("bot.delete_message 55")


@pytest.mark.parametrize("refusal", [NetworkError("connection reset"), RetryAfter(30)])
async def test_a_refused_send_does_not_stop_the_start_and_the_next_press_sends_it(
    monkeypatch: pytest.MonkeyPatch, refusal: Exception
) -> None:
    def refuse() -> None:
        raise refusal

    boundary, chat, bot = await _started(monkeypatch, on_send=refuse)
    assert "updater.start_polling" in bot.log
    assert _keyboards(chat) == []

    boundary.flood._until = 0.0
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    assert len(_keyboards(chat)) == 1


async def test_start_still_sends_it_again(monkeypatch: pytest.MonkeyPatch) -> None:
    boundary, chat, _ = await _started(monkeypatch)
    (first,) = _keyboards(chat)

    await boundary.start(chat.message_update("/start"), None)

    (second,) = _keyboards(chat)
    assert second != first


async def test_a_box_0880_left_in_the_chat_goes_at_start_and_its_step_stays_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """While that box is there the client shows it in the keyboard's place."""
    anchors = ChatViewStore()
    anchors.save_entry(OWNER, CHAT, GuidedEntry("launch.search", "search", 4242))

    boundary, _, bot = await _started(monkeypatch, anchors=anchors)

    assert "bot.delete_message 4242" in bot.log
    entry = anchors.entry(OWNER, CHAT)
    assert entry is not None and not entry.suspended
    assert boundary._awaiting_text[(OWNER, CHAT)] == entry


async def test_an_answer_quoting_a_box_that_is_still_there_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The box makes the client quote it. A held keyboard send leaves the box standing, so the
    step must still know it."""
    anchors = ChatViewStore()
    anchors.save_entry(OWNER, CHAT, GuidedEntry("launch.search", "search", 4242))

    def refuse() -> None:
        raise RetryAfter(30)

    boundary, chat, bot = await _started(monkeypatch, anchors=anchors, on_send=refuse)
    assert "bot.delete_message 4242" not in bot.log
    bot.on_send, boundary.flood._until = None, 0.0
    answer = chat.message_update("nothing-like-this")
    answer.effective_message.reply_to_message = SimpleNamespace(message_id=4242)

    await boundary.text(answer, None)

    drawn = chat.messages[boundary.view.anchor()].text
    assert drawn.startswith("⚠️ <b>No projects found.</b>"), drawn


@pytest.mark.parametrize("button", ["entry.resume", "entry.cancel"])
async def test_a_button_0880_drew_for_a_suspended_step_works_after_the_start(
    monkeypatch: pytest.MonkeyPatch, button: str
) -> None:
    """Such a button names the step by its box's id, which the start must leave alone."""
    anchors, callbacks = ChatViewStore(), CallbackStateStore()
    anchors.save_entry(OWNER, CHAT, GuidedEntry("launch.search", "search", 4242, suspended=True))
    anchors.record_anchor(CHAT, 50)
    drawn = callbacks.create(button, "4242", OWNER, CHAT, message_id=50)

    boundary, chat, bot = await _started(monkeypatch, anchors=anchors, callbacks=callbacks)
    chat.messages[50] = Sent(50, "bot", "Sessions")
    await boundary.callback(chat.press(drawn, on=50), None)

    assert "bot.delete_message 4242" not in bot.log, "0.88.0 deleted that box when it suspended it"
    entry = anchors.entry(OWNER, CHAT)
    if button == "entry.resume":
        assert entry is not None and not entry.suspended
        assert chat.messages[50].text.startswith("🔎 <b>Search projects</b>")
    else:
        assert entry is None
        assert chat.messages[50].text.startswith("📁 <b>Projects")
