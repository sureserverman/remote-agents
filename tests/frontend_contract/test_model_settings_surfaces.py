"""One agent's default model and effort: the bot's Model and effort Settings section."""

from __future__ import annotations

from dataclasses import replace

import settings_page
from fake_telegram import FakeChat
from settings_backend import whole_backend
from textual.widgets import Input
from tui_feedback import announcements, status
from tui_positions import position

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.model_name import ModelNameScreen
from remote_agents.adapters.tui.screens.settings import effort_row
from remote_agents.application.model_defaults import ModelDefaultSettings
from remote_agents.domain.model_defaults import MODEL_NAME_RULE, ModelDefaultWay
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import ModelDefaults

OWNER, CHAT = 7, 11


class _RecordingStore:
    """A stored default pair that records every write, for tests of what must not be written."""

    def __init__(self) -> None:
        self.models: dict[str, str] = {}
        self.efforts: dict[str, str] = {}
        self.writes: list[tuple[str, str, str]] = []

    async def read(self, profile_id: ProfileId) -> tuple[str | None, str | None]:
        return self.models.get(str(profile_id)), self.efforts.get(str(profile_id))

    async def write_model(self, profile_id: ProfileId, value: str) -> None:
        self.writes.append(("model", str(profile_id), value))
        self.models[str(profile_id)] = value

    async def write_effort(self, profile_id: ProfileId, value: str) -> None:
        self.writes.append(("effort", str(profile_id), value))
        self.efforts[str(profile_id)] = value


def _recorded_backend() -> tuple[object, _RecordingStore]:
    from remote_agents.adapters.agents.registry import provider_descriptors

    store = _RecordingStore()
    settings = ModelDefaultSettings(
        store,
        declarations={
            d.profile_id: d.model_defaults
            for d in provider_descriptors()
            if d.model_defaults is not None
        },
        names={d.profile_id: d.name for d in provider_descriptors()},
    )
    return replace(whole_backend(), model_defaults=settings), store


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


# --- The console ---------------------------------------------------------------------


def _console(backend) -> RemoteAgentsTui:
    return RemoteAgentsTui(TuiContext(backend=backend, profiles=(), attach_argv=lambda _: ()))


async def test_the_console_lists_a_model_and_an_effort_row_for_each_declaring_agent() -> None:
    backend = whole_backend()
    settings = backend.model_defaults
    app = _console(backend)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app.show_settings()
        await pilot.pause()
        assert [heading for heading, _ in settings_page.sections(app)] == [
            "REMOTE CONTROL",
            "LAUNCH PERMISSIONS",
            "MODEL AND EFFORT",
            "USAGE LIMITS",
            "RECOVERY",
            "THIS TERMINAL",
        ]
        for profile_id in settings.profiles:
            model = settings.model_row(profile_id)
            effort = settings.effort_row(profile_id)
            assert settings_page.reading(app, model) == f"{model} · agent's own"
            assert settings_page.reading(app, effort) == f"{effort} · agent's own"


async def test_enter_on_an_effort_row_steps_through_the_declared_levels() -> None:
    backend = whole_backend()
    settings = backend.model_defaults
    claude = ProfileId("claude")
    levels = backend.model_defaults.profiles[claude].effort_levels
    app = _console(backend)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app.show_settings()
        await pilot.pause()
        for level in levels:
            await settings_page.press(app, pilot, settings.effort_row(claude))
            assert (await settings.read(claude)).effort == level
            assert settings_page.reading(app, settings.effort_row(claude)) == (
                f"{settings.effort_row(claude)} · {level}"
            )
        await settings_page.press(app, pilot, settings.effort_row(claude))
        assert (await settings.read(claude)).effort is None
        assert settings_page.reading(app, settings.effort_row(claude)).endswith("agent's own")


async def test_a_stale_effort_press_on_the_console_changes_nothing() -> None:
    backend = whole_backend()
    settings = backend.model_defaults
    claude = ProfileId("claude")
    app = _console(backend)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app.show_settings()
        await pilot.pause()
        await settings.set_effort(claude, "high", shown=None)
        await app.screen.choose(effort_row(claude))
        await pilot.pause()
        assert (await settings.read(claude)).effort == "high"
        assert settings_page.reading(app, settings.effort_row(claude)).endswith("high")


async def test_enter_on_a_model_row_opens_a_one_field_screen_and_back_leaves_it() -> None:
    backend = whole_backend()
    settings = backend.model_defaults
    claude = ProfileId("claude")
    await settings.set_model(claude, "model-x", shown=None)
    app = _console(backend)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app.show_settings()
        await pilot.pause()
        await settings_page.press(app, pilot, settings.model_row(claude))
        assert position(app) == "MODEL_NAME"
        assert isinstance(app.screen, ModelNameScreen)
        assert len([w for w in app.screen.query(Input) if w.display]) == 1
        await pilot.press("escape")
        await pilot.pause()
        assert position(app) == "SETTINGS"
        assert (await settings.read(claude)).model == "model-x"
        assert settings_page.reading(app, settings.model_row(claude)).endswith("model-x")


async def test_a_refused_name_shows_the_rule_on_the_model_screen_and_keeps_it() -> None:
    backend = whole_backend()
    settings = backend.model_defaults
    claude = ProfileId("claude")
    app = _console(backend)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app.show_settings()
        await pilot.pause()
        await settings_page.press(app, pilot, settings.model_row(claude))
        assert isinstance(app.screen, ModelNameScreen)
        await app.screen.submit("has a space")
        await pilot.pause()
        assert MODEL_NAME_RULE in status(app)
        assert isinstance(app.screen, ModelNameScreen)
        assert (await settings.read(claude)).model is None
        await app.screen.submit("model-y")
        await pilot.pause()
        assert position(app) == "SETTINGS"
        assert (await settings.read(claude)).model == "model-y"
        assert settings_page.reading(app, settings.model_row(claude)).endswith("model-y")


async def test_an_empty_model_entry_clears_to_the_offered_agents_own() -> None:
    backend = whole_backend()
    settings = backend.model_defaults
    claude = ProfileId("claude")
    await settings.set_model(claude, "model-x", shown=None)
    app = _console(backend)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app.show_settings()
        await pilot.pause()
        await settings_page.press(app, pilot, settings.model_row(claude))
        await app.screen.submit("")
        await pilot.pause()
        assert position(app) == "SETTINGS"
        assert (await settings.read(claude)).model is None
        assert settings_page.reading(app, settings.model_row(claude)).endswith("agent's own")


async def test_a_stale_agents_own_clear_returns_to_the_page_with_a_back_button() -> None:
    backend = whole_backend()
    settings = backend.model_defaults
    claude = ProfileId("claude")
    await settings.set_model(claude, "model-x", shown=None)
    bot = build_private_bot(OWNER, CHAT, backend=backend)
    chat = FakeChat()
    anchor = await _open_model_section(bot, chat)

    await bot.callback(chat.press(_button(chat.messages[anchor], "Claude model")), None)
    await settings.set_model(claude, "model-y", shown="model-x")
    await bot.callback(chat.press(_button(chat.messages[anchor], "Use the agent's own")), None)

    assert (await settings.read(claude)).model == "model-y"
    labels = _labels(chat.messages[anchor])
    assert "‹ Back to Settings" in labels
    assert "Claude model: model-y" in labels
    assert "Could not clear the model default" in chat.messages[anchor].text


async def test_a_no_level_effort_press_on_the_bot_writes_nothing() -> None:
    backend, store = _recorded_backend()
    bot = build_private_bot(OWNER, CHAT, backend=backend)
    chat = FakeChat()
    anchor = await _open_model_section(bot, chat)

    await bot.callback(chat.press(_button(chat.messages[anchor], "Codex effort")), None)

    assert store.writes == []
    assert "declares no effort levels to choose here." in chat.messages[anchor].text
    assert "‹ Back to Settings" in _labels(chat.messages[anchor])


async def test_the_console_has_no_model_or_effort_row_for_an_agent_taking_no_default() -> None:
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
    app = _console(backend)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app.show_settings()
        await pilot.pause()
        titles = [row.title for row in settings_page.rows(app)]
        assert "Pi model" not in titles and "Pi effort" not in titles
        assert settings_page.reading(app, "Pi model and effort") == "Pi model and effort · none"
        await settings_page.move_to(app, pilot, "Pi model and effort")
        assert "Pi has no model or effort to choose here." in settings_page.strip(app)


async def test_enter_on_a_no_level_effort_row_on_the_console_writes_nothing() -> None:
    backend, store = _recorded_backend()
    app = _console(backend)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app.show_settings()
        await pilot.pause()
        await settings_page.move_to(app, pilot, "Codex effort")
        assert "declares no effort levels" in settings_page.strip(app)
        await pilot.press("enter")
        await pilot.pause()
        assert store.writes == []
        assert any("declares no effort levels" in line for line in announcements(app))


async def test_a_stale_model_name_submit_returns_to_fresh_settings() -> None:
    backend = whole_backend()
    settings = backend.model_defaults
    claude = ProfileId("claude")
    await settings.set_model(claude, "model-x", shown=None)
    app = _console(backend)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await app.show_settings()
        await pilot.pause()
        await settings_page.press(app, pilot, settings.model_row(claude))
        assert isinstance(app.screen, ModelNameScreen)
        await settings.set_model(claude, "model-y", shown="model-x")
        await app.screen.submit("model-z")
        await pilot.pause()
        assert position(app) == "SETTINGS"
        assert (await settings.read(claude)).model == "model-y"
        assert settings_page.reading(app, settings.model_row(claude)).endswith("model-y")
        assert any("out of date" in line for line in announcements(app))
