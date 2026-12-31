"""A typed step is asked in the live view and sends nothing of its own.

Telegram keeps one reply markup per chat. The input box a typed step used to send was one, so
it took the place of the navigation keyboard, and deleting the box did not bring it back: the
owner had to type `/start` (owner, 2026-12-21).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import ChatMessage, FakeChat
from telegram import InlineKeyboardMarkup, ReplyKeyboardMarkup
from telegram.error import BadRequest

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import (
    _GUIDED_TEXT_ENTRY,
    _entry_identity,
    build_private_bot,
)
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.chat_view import GuidedEntry

OWNER, CHAT = 7, 11
SESSION = SessionId(UUID("11111111-1111-4111-8111-111111111111"))
BOX = 4242


class _Launcher(SessionUseCaseDouble):
    def __init__(self) -> None:
        self.renames: list[str] = []
        self.record = SessionRecord(
            SESSION,
            ProjectId("p" * 24),
            ProfileId("claude"),
            SessionDisplayIdentity("Demo", "Claude", "regular", 1),
            SessionState.RUNNING,
            datetime(2026, 12, 21, tzinfo=UTC),
        )

    async def list_sessions(self):
        return [self.record]

    async def refresh_readiness(self) -> None:
        return None

    async def rename(self, session_id, label):
        self.renames.append(label)
        self.record = replace(self.record, display=replace(self.record.display, custom_label=label))
        return self.record


def _bot(anchors=None):
    launcher = _Launcher()
    stored = {} if anchors is None else {"anchors": anchors}
    bot = build_private_bot(
        OWNER,
        CHAT,
        backend=backend_for(
            sessions=launcher, catalogue=(CatalogProject("p" * 24, "Demo", "tests", "Registered"),)
        ),
        profiles=(ProfileAvailability("claude", True, None),),
        **stored,
    )
    return bot, launcher


def _labels(message) -> dict[str, str]:
    rows = getattr(message.reply_markup, "inline_keyboard", ())
    return {unpadded(button.text): button.callback_data for row in rows for button in row}


async def _open(chat: FakeChat, bot, action: str = "session.rename") -> int:
    """Open a step on the sessions screen, the way a press on its button does."""
    await bot.sessions_command(chat.message_update("/sessions"), None)
    anchor = bot.view.anchor()
    press = chat.press("c1_opened_directly", on=anchor)
    await bot._begin_guided_text_entry(press.callback_query, action, str(SESSION))
    return anchor


def _only_the_keyboard_and_screens(chat: FakeChat) -> bool:
    return all(
        isinstance(message.reply_markup, InlineKeyboardMarkup | ReplyKeyboardMarkup | None)
        for message in chat.bot_messages
    )


@pytest.mark.parametrize("action", [*_GUIDED_TEXT_ENTRY, "a.step.nobody.worded"])
async def test_opening_a_step_draws_it_in_the_live_view_and_sends_nothing(action: str) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot, _ = _bot()

    anchor = await _open(chat, bot, "project.area" if action == "project.name" else action)

    assert [message.message_id for message in chat.content_messages] == [anchor], chat.transcript()
    assert _only_the_keyboard_and_screens(chat)
    keyboards = [m for m in chat.bot_messages if isinstance(m.reply_markup, ReplyKeyboardMarkup)]
    assert len(keyboards) == 1
    text = chat.messages[anchor].text
    title, _, sentence = text.partition("\n")
    assert "<b>" in title and sentence.startswith("Send "), text
    # The words still work; the prompt no longer spends a line on them.
    assert "Cancel" not in text and "=Limits" not in text, text
    assert "✕ Cancel" in _labels(chat.messages[anchor])


@pytest.mark.parametrize("quote", ["nothing", "the live view"])
async def test_the_answer_is_read_quoted_or_not(quote: str) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot, launcher = _bot()
    anchor = await _open(chat, bot)
    answer = chat.message_update("release review")
    if quote == "the live view":
        answer.effective_message.reply_to_message = ChatMessage(chat, chat.messages[anchor])

    await bot.text(answer, None)

    assert launcher.renames == ["release review"]
    assert chat.owner_messages == []
    assert "release review" in chat.messages[anchor].text


async def test_a_reply_to_some_other_message_is_not_the_answer() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot, launcher = _bot()
    await _open(chat, bot)
    notice = await chat.bot.send_message(chat_id=CHAT, text="Existing notice")
    answer = chat.message_update("not for the step")
    answer.effective_message.reply_to_message = ChatMessage(chat, notice)

    await bot.text(answer, None)

    assert launcher.renames == []


async def test_a_wrong_answer_redraws_the_step_with_the_reason() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot, launcher = _bot()
    anchor = await _open(chat, bot)

    for _ in range(3):
        await bot.text(chat.message_update("x" * 41), None)

        text = chat.messages[anchor].text
        assert text.startswith("⚠️ <b>Use a visible name of up to 40 characters.</b>"), text
        assert "\n\n✏️ <b>Rename</b>" in text
        assert "✕ Cancel" in _labels(chat.messages[anchor])
        assert [m.message_id for m in chat.content_messages] == [anchor], chat.transcript()
        assert chat.owner_messages == []
    await bot.text(chat.message_update("short"), None)

    assert launcher.renames == ["short"]


async def test_a_reason_is_text_not_markup() -> None:
    """The live view is parsed as HTML; the box it replaces was not."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot, _ = _bot()
    anchor = await _open(chat, bot)
    entry = bot._awaiting_text[(OWNER, CHAT)]

    await bot._ask_again(chat.bot, entry, chat.owner_sends("a<b"), "Not <b> here & now")

    assert chat.messages[anchor].text.startswith("⚠️ <b>Not &lt;b&gt; here &amp; now</b>")


async def test_a_redraw_telegram_refuses_leaves_the_answer_and_the_step() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot, launcher = _bot()
    await _open(chat, bot)
    chat.bot.edit_error = BadRequest("Too Many Requests")

    with pytest.raises(BadRequest):
        await bot.text(chat.message_update("x" * 41), None)

    assert [m.text for m in chat.owner_messages] == ["x" * 41]
    chat.bot.edit_error = None
    await bot.text(chat.message_update("short"), None)
    assert launcher.renames == ["short"]


async def test_the_cancel_button_closes_the_step_and_draws_the_screen_it_came_from() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot, launcher = _bot()
    anchor = await _open(chat, bot)

    await bot.callback(chat.press(_labels(chat.messages[anchor])["✕ Cancel"]), None)

    assert any(label.endswith("More") for label in _labels(chat.messages[anchor]))
    await bot.text(chat.message_update("too late"), None)
    assert launcher.renames == [], "no step is open"


async def test_a_cancel_telegram_refuses_to_draw_can_be_pressed_again() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot, _ = _bot()
    anchor = await _open(chat, bot)
    query = chat.press("c1_pressed_directly", on=anchor).callback_query
    identity = _entry_identity(bot._awaiting_text[(OWNER, CHAT)])
    chat.bot.edit_error = BadRequest("Too Many Requests")

    with pytest.raises(BadRequest):
        await bot._recover_entry(query, "entry.cancel", identity)

    assert bot.anchors.entry(OWNER, CHAT) is not None, "the question is still on screen"
    chat.bot.edit_error = None
    await bot._recover_entry(query, "entry.cancel", identity)
    assert bot.anchors.entry(OWNER, CHAT) is None


@pytest.mark.parametrize("action", ["entry.resume", "entry.cancel"])
async def test_a_button_drawn_for_another_step_does_nothing(action: str) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot, _ = _bot()
    anchor = await _open(chat, bot)
    await bot.text(chat.message_update("Limits"), None)
    before, entry = chat.messages[anchor].text, bot.anchors.entry(OWNER, CHAT)
    query = chat.press("c1_pressed_directly", on=anchor).callback_query

    await bot._recover_entry(query, action, "launch.search|search")

    assert bot.anchors.entry(OWNER, CHAT) == entry
    assert chat.messages[anchor].text == before


async def test_returning_to_a_suspended_step_draws_its_instruction_again() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot, launcher = _bot()
    anchor = await _open(chat, bot)
    await bot.text(chat.message_update("Limits"), None)
    await bot.text(chat.message_update("not an answer"), None)
    assert launcher.renames == []
    rows = bot._message("A screen", back="token", back_label="‹ Sessions").keyboard
    assert [unpadded(key.text) for key in rows[-2]] == ["↩️ Return to input", "✕ Cancel input"]
    assert [unpadded(key.text) for key in rows[-1]] == ["‹ Sessions"], "Back is alone and last"

    await bot.callback(chat.press(_labels(chat.messages[anchor])["↩️ Return to input"]), None)

    drawn = _labels(chat.messages[anchor])
    assert "✕ Cancel" in drawn and "↩️ Return to input" not in drawn
    assert chat.messages[anchor].text.startswith("✏️ <b>Rename</b>")
    assert _only_the_keyboard_and_screens(chat)
    await bot.text(chat.message_update("=Limits"), None)
    assert launcher.renames == ["Limits"]


async def test_a_return_telegram_refuses_can_be_pressed_again() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot, _ = _bot()
    anchor = await _open(chat, bot)
    await bot.text(chat.message_update("Limits"), None)
    entry = bot._awaiting_text[(OWNER, CHAT)]
    query = chat.press("c1_pressed_directly", on=anchor).callback_query
    chat.bot.edit_error = BadRequest("Too Many Requests")

    with pytest.raises(BadRequest):
        await bot._recover_entry(query, "entry.resume", _entry_identity(entry))

    assert bot.anchors.entry(OWNER, CHAT).suspended
    chat.bot.edit_error = None
    await bot._recover_entry(query, "entry.resume", _entry_identity(entry))
    assert chat.messages[anchor].text.startswith("✏️ <b>Rename</b>")
    assert "↩️ Return to input" not in _labels(chat.messages[anchor])


class TestAStepSavedBy0880:
    """An upgrade can land while a step is open, with its box still in the chat."""

    def _restarted(self, chat: FakeChat, *, suspended: bool = False):
        bot, _ = _bot()
        bot.anchors.save_entry(
            OWNER, CHAT, GuidedEntry("session.rename", str(SESSION), BOX, suspended)
        )
        if not suspended:
            chat.messages[BOX] = SimpleNamespace(
                message_id=BOX, author="bot", text="Reply with a name", reply_markup=None
            )
        return _bot(bot.anchors)

    async def test_leaving_it_by_a_button_deletes_its_box(self) -> None:
        chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        bot, _ = self._restarted(chat)

        await bot._abandon_entry(chat.bot)

        assert BOX not in chat.messages
        assert bot.anchors.entry(OWNER, CHAT) is None

    async def test_its_answer_is_read_and_its_box_deleted(self) -> None:
        chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        bot, launcher = self._restarted(chat)
        answer = chat.message_update("release review")
        answer.effective_message.reply_to_message = ChatMessage(chat, chat.messages[BOX])

        await bot.text(answer, None)

        assert launcher.renames == ["release review"]
        assert BOX not in chat.messages

    async def test_a_wrong_answer_replaces_its_box_with_the_live_view(self) -> None:
        chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        bot, _ = self._restarted(chat)

        await bot.text(chat.message_update("x" * 41), None)

        assert BOX not in chat.messages
        assert bot.anchors.entry(OWNER, CHAT).input_message_id == 0
        await bot.callback(chat.press(_labels(chat.messages[bot.view.anchor()])["✕ Cancel"]), None)
        assert bot.anchors.entry(OWNER, CHAT) is None

    async def test_a_suspended_one_is_still_returned_to(self) -> None:
        chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        bot, launcher = self._restarted(chat, suspended=True)
        await bot.sessions_command(chat.message_update("/sessions"), None)
        anchor = bot.view.anchor()

        await bot.callback(chat.press(_labels(chat.messages[anchor])["↩️ Return to input"]), None)
        await bot.text(chat.message_update("release review"), None)

        assert launcher.renames == ["release review"]
