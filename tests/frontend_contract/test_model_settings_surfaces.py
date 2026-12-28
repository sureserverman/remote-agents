"""One agent's default model and effort: the bot's Model and effort Settings section."""

from __future__ import annotations

from dataclasses import replace

from fake_telegram import FakeChat
from settings_backend import whole_backend

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.application.model_defaults import ModelDefaultSettings
from remote_agents.domain.model_defaults import MODEL_NAME_RULE, ModelDefaultWay
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import ModelDefaults

OWNER, CHAT = 7, 11


def _labels(message) -> list[str]:
    rows = getattr(message.reply_markup, "inline_keyboard", ())
    return [unpadded(unmarked(row.text)) for line in rows for row in line]


def _button(message, prefix: str) -> str:
    for line in getattr(message.reply_markup, "inline_keyboard", ()):
        for button in line:
            if unmarked(button.text).startswith(prefix):
                return button.callback_data
    raise AssertionError(f"no {prefix!r} button among {_labels(message)}")


async def _open_model_section(bot, chat: FakeChat) -> int:
    await bot.settings_command(chat.message_update("/settings"), None)
    root = chat.content_messages[0]
    await bot.callback(chat.press(_button(root, "Model and effort")), None)
    (page,) = chat.content_messages
    return page.message_id


async def test_the_section_lists_a_model_and_an_effort_row_for_each_declaring_agent() -> None:
    backend = whole_backend()
    bot = build_private_bot(OWNER, CHAT, backend=backend)
    chat = FakeChat()
    anchor = await _open_model_section(bot, chat)

    labels = _labels(chat.messages[anchor])
    settings = backend.model_defaults
    for profile_id in settings.profiles:
        assert f"{settings.model_row(profile_id)}: agent's own" in labels, labels
        assert f"{settings.effort_row(profile_id)}: agent's own" in labels, labels
    assert len(chat.content_messages) == 1, chat.transcript()


async def test_an_effort_press_stores_the_next_level_and_redraws_the_row() -> None:
    backend = whole_backend()
    bot = build_private_bot(OWNER, CHAT, backend=backend)
    chat = FakeChat()
    anchor = await _open_model_section(bot, chat)
    claude = ProfileId("claude")

    await bot.callback(chat.press(_button(chat.messages[anchor], "Claude effort")), None)
    assert (await backend.model_defaults.read(claude)).effort == "low"
    assert "Claude effort: low" in _labels(chat.messages[anchor])

    await bot.callback(chat.press(_button(chat.messages[anchor], "Claude effort")), None)
    assert (await backend.model_defaults.read(claude)).effort == "medium"
    assert "Claude effort: medium" in _labels(chat.messages[anchor])
    assert len(chat.content_messages) == 1, chat.transcript()


async def test_a_stale_effort_press_stores_nothing_and_redraws_the_row() -> None:
    backend = whole_backend()
    bot = build_private_bot(OWNER, CHAT, backend=backend)
    chat = FakeChat()
    anchor = await _open_model_section(bot, chat)
    claude = ProfileId("claude")
    stale = _button(chat.messages[anchor], "Claude effort")

    await backend.model_defaults.set_effort(claude, "high", shown=None)
    await bot.callback(chat.press(stale), None)

    assert (await backend.model_defaults.read(claude)).effort == "high"
    assert "Claude effort: high" in _labels(chat.messages[anchor])
    assert "Nothing was changed" in chat.messages[anchor].text


async def test_the_model_row_opens_a_typed_step_and_its_answer_is_stored() -> None:
    backend = whole_backend()
    bot = build_private_bot(OWNER, CHAT, backend=backend)
    chat = FakeChat()
    anchor = await _open_model_section(bot, chat)
    claude = ProfileId("claude")

    await bot.callback(chat.press(_button(chat.messages[anchor], "Claude model")), None)
    assert [message.message_id for message in chat.content_messages] == [anchor]
    assert chat.messages[anchor].text.startswith("Reply with the model name")
    assert "Cancel" in _labels(chat.messages[anchor])
    assert "Use the agent's own" in _labels(chat.messages[anchor])

    await bot.text(chat.message_update("model-x"), None)

    assert (await backend.model_defaults.read(claude)).model == "model-x"
    assert "Claude model: model-x" in _labels(chat.messages[anchor])
    assert chat.owner_messages == []
    assert len(chat.content_messages) == 1, chat.transcript()


async def test_a_refused_name_answers_with_the_rule_and_keeps_the_step_open() -> None:
    backend = whole_backend()
    bot = build_private_bot(OWNER, CHAT, backend=backend)
    chat = FakeChat()
    anchor = await _open_model_section(bot, chat)
    claude = ProfileId("claude")

    await bot.callback(chat.press(_button(chat.messages[anchor], "Claude model")), None)
    await bot.text(chat.message_update("has a space"), None)

    assert (await backend.model_defaults.read(claude)).model is None
    assert MODEL_NAME_RULE in chat.messages[anchor].text
    assert "Reply with the model name" in chat.messages[anchor].text
    await bot.text(chat.message_update("model-y"), None)
    assert (await backend.model_defaults.read(claude)).model == "model-y"
    assert "Claude model: model-y" in _labels(chat.messages[anchor])


async def test_the_offered_agents_own_clears_the_model_in_one_press() -> None:
    backend = whole_backend()
    claude = ProfileId("claude")
    await backend.model_defaults.set_model(claude, "model-x", shown=None)
    bot = build_private_bot(OWNER, CHAT, backend=backend)
    chat = FakeChat()
    anchor = await _open_model_section(bot, chat)

    await bot.callback(chat.press(_button(chat.messages[anchor], "Claude model")), None)
    await bot.callback(chat.press(_button(chat.messages[anchor], "Use the agent's own")), None)

    assert (await backend.model_defaults.read(claude)).model is None
    assert "Claude model: agent's own" in _labels(chat.messages[anchor])


async def test_an_agent_with_no_default_has_no_rows_and_is_named() -> None:
    class _Store:
        async def read(self, profile_id: ProfileId) -> tuple[str | None, str | None]:
            return None, None

        async def write_model(self, profile_id: ProfileId, value: str) -> None:
            raise AssertionError("not written")

        async def write_effort(self, profile_id: ProfileId, value: str) -> None:
            raise AssertionError("not written")

    settings = ModelDefaultSettings(
        _Store(),
        declarations={
            ProfileId("claude"): ModelDefaults(
                ProfileId("claude"), ModelDefaultWay.LAUNCH, ("low", "high")
            )
        },
        names={ProfileId("claude"): "Claude", ProfileId("pi"): "Pi"},
    )
    backend = replace(whole_backend(), model_defaults=settings)
    bot = build_private_bot(OWNER, CHAT, backend=backend)
    chat = FakeChat()
    anchor = await _open_model_section(bot, chat)

    labels = _labels(chat.messages[anchor])
    assert "Claude model: agent's own" in labels
    assert "Claude effort: agent's own" in labels
    assert not any(label.startswith("Pi ") for label in labels)
    assert "Pi has no model or effort to choose here." in chat.messages[anchor].text
