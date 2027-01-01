"""Owner journeys preserve one shared default, and the bot's optional session override."""

import re
from dataclasses import replace
from datetime import UTC, datetime
from html import unescape
from types import SimpleNamespace

import pytest
import settings_page
from backends import SessionUseCaseDouble, backend_for
from bot_screens import card_rows
from fake_telegram import FakeChat
from textual.widgets import OptionList
from tui_feedback import announcements

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.telegram.grammar import STALE
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.model import LaunchSelection
from remote_agents.adapters.tui.screens.launch import ProfilesScreen
from remote_agents.adapters.tui.screens.project_sessions import ProjectSessionsScreen
from remote_agents.application.permission_apply import permission_state_line
from remote_agents.application.permission_presets import (
    PERMISSION_CHOICES,
    PERMISSION_TITLE,
    PermissionSettings,
    permission_word,
)
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.services import LaunchOutcome, ResumeOutcome
from remote_agents.composition.limits_source import ConfigPermissionSetting
from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProviderConversationId,
    ResolvedConversation,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.live_permissions import LivePermissionOutcome
from remote_agents.ports.permission_bindings import PermissionState

PROJECT = CatalogProject("a" * 24, "fixture", "infra", "Registered")
CODEX = ProfileId("codex")
SUMMARY = ConversationSummary(
    ConversationReference("c-" + "a" * 20),
    CODEX,
    ProjectId(PROJECT.opaque_id),
    ConversationState.RESUMABLE,
    datetime.now(UTC),
    description="saved work",
)
RESOLVED = ResolvedConversation(SUMMARY, ProviderConversationId("private-source"))


class Sessions(SessionUseCaseDouble):
    def __init__(self):
        self.commands = []
        self.record = SessionRecord(
            SessionId.new(),
            ProjectId(PROJECT.opaque_id),
            CODEX,
            SessionDisplayIdentity("fixture", "codex", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )

    async def list_sessions(self):
        return ()

    async def refresh_readiness(self):
        return ()

    async def launch(self, command):
        self.commands.append(command)
        return LaunchOutcome(self.record, remote_control=False)

    async def resume(self, command):
        self.commands.append(command)
        return ResumeOutcome(self.record, created=True)

    async def permission_preset(self, session_id):
        return PermissionPreset.ASK

    state = None
    """The session's permission state row; None is a session launched with flags."""

    async def permission_state(self, session_id):
        return self.state


class Conversations:
    async def catalogue(self, query):
        return ConversationCataloguePage((SUMMARY,), 1, 1)

    async def resolve_for_resume(self, reference):
        return RESOLVED if reference == SUMMARY.reference else None


class _Live:
    choices = (
        PermissionPreset.APPROVE_FOR_ME,
        PermissionPreset.ASK,
        PermissionPreset.FULL_ACCESS,
    )
    note = None

    async def apply(self, session_id, preset) -> LivePermissionOutcome:
        return LivePermissionOutcome.done()


@pytest.fixture
def settings(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[codex]\ndefault_permissions = "approve_for_me"\n')
    return PermissionSettings(
        ConfigPermissionSetting(path),
        profiles={CODEX: tuple(PermissionPreset)},
        names={CODEX: "Codex"},
        live_permissions={CODEX: _Live()},
        thread_addressed={CODEX},
    )


#: What each surface calls Codex's row, at the agent choice and in Settings.
CODEX_ROW = "Codex launch permissions"


def backend(settings, sessions):
    return replace(
        backend_for(
            sessions=sessions,
            projects=object(),
            conversations=Conversations(),
            catalogue=(PROJECT,),
            refresh_catalogue=lambda: (PROJECT,),
        ),
        permission_presets=settings,
    )


def bot_for(settings, sessions=None):
    return build_private_bot(
        7,
        11,
        backend=backend(settings, sessions or Sessions()),
        profiles=(ProfileAvailability("codex", True),),
        names={"codex": "Codex"},
    )


def app_for(settings, sessions=None):
    async def opened(session):
        return None

    return RemoteAgentsTui(
        TuiContext(
            backend=backend(settings, sessions or Sessions()),
            profiles=(ProfileAvailability("codex", True),),
            attach_argv=lambda _: ("attach",),
            open_in_console=opened,
        )
    )


def button(message, prefix):
    for row in message.reply_markup.inline_keyboard:
        for item in row:
            label = unmarked(unpadded(item.text))
            if label.startswith(prefix):
                return item.callback_data
    raise AssertionError(f"no {prefix!r} button on {message.text!r}")


async def press(bot, chat, prefix):
    message = chat.content_messages[-1]
    if prefix.endswith(" launch permissions") and "<b>New session</b>" in message.text:
        # New session has one button for the list of agents, where each has its row.
        await press(bot, chat, "Permissions")
        await press(bot, chat, prefix.removesuffix(" launch permissions") + ": ")
        return
    await bot.callback(chat.press(button(message, prefix), on=message.message_id), None)


async def press_history(bot, chat, description):
    """A history row is `age · description`, its agent the button's icon."""
    message = chat.content_messages[-1]
    (token,) = (
        item.callback_data
        for row in message.reply_markup.inline_keyboard
        for item in row
        if unpadded(item.text).endswith(f" · {description}")
    )
    await bot.callback(chat.press(token, on=message.message_id), None)


async def select(app, pilot, key):
    options = app.screen.query_one("#choices", OptionList)
    keys = [options.get_option_at_index(i).id for i in range(options.option_count)]
    assert key in keys, f"missing {key!r} among {keys}"
    options.highlighted = keys.index(key)
    options.focus()
    await pilot.press("enter")
    await pilot.pause()


@pytest.mark.parametrize("choice", PERMISSION_CHOICES, ids=lambda item: item.value)
async def test_settings_on_both_surfaces_persist_the_same_explicit_choices(
    settings, choice, tmp_path
):
    bot, chat = bot_for(settings), FakeChat()
    await bot.settings_command(chat.message_update("/settings"), None)
    await press(bot, chat, PERMISSION_TITLE)
    await press(bot, chat, CODEX_ROW)
    picker = chat.content_messages[-1]
    assert choice.description in unescape(picker.text)
    await press(bot, chat, choice.label)
    assert await settings.read(CODEX) == choice.value

    # A separately composed surface sees the saved value on entry.
    app = app_for(
        PermissionSettings(
            ConfigPermissionSetting(tmp_path / "config.toml"),
            profiles=settings.profiles,
            names={CODEX: "Codex"},
        )
    )
    async with app.run_test() as pilot:
        await app.show_settings()
        await pilot.pause()
        row = settings_page.row(app, CODEX_ROW)
        assert row.word == permission_word(choice.value)
        assert choice.label in await settings_page.read(app, pilot, CODEX_ROW)
        await select(app, pilot, "settings:codex-permissions")
        # The current value is selected; Back/Escape never saves a different choice.
        options = app.screen.query_one("#choices", OptionList)
        assert options.get_option_at_index(options.highlighted).id == choice.value
        await pilot.press("escape")
        assert await settings.read(CODEX) == choice.value
        await select(app, pilot, "settings:codex-permissions")
        other = next(item for item in PERMISSION_CHOICES if item.value != choice.value)
        await select(app, pilot, other.value)
        assert await settings.read(CODEX) == other.value
        await select(app, pilot, "settings:codex-permissions")
        await select(app, pilot, choice.value)
        assert await settings.read(CODEX) == choice.value
    reopened = await bot.settings._permission_question("settings", "codex")
    assert any(
        unmarked(item.text) == f"{choice.label} ✓" for row in reopened.keyboard for item in row
    )


@pytest.mark.parametrize("resume", [False, True], ids=["fresh", "resume"])
@pytest.mark.parametrize("choice", PERMISSION_CHOICES, ids=lambda item: item.value)
async def test_only_the_bots_launch_carries_a_deliberate_override(settings, choice, resume):
    sessions = Sessions()
    bot, chat = bot_for(settings, sessions), FakeChat()
    if resume:
        # A history row carries no choice (OD-47). A button stored before 0.90.0 still does.
        rendered = await bot.launch_resume._project_sessions_reply(PROJECT.opaque_id)
        labels = [item.text for row in rendered.keyboard for item in row]
        assert not any(PERMISSION_TITLE.lower() in label.lower() for label in labels)
    else:
        rendered = await bot.launch_resume._profiles_reply(PROJECT.opaque_id)
    # Use a real message and bound callback state for the optional picker.
    from remote_agents.adapters.telegram.service import _reply_arguments

    await chat.bot.send_message(chat_id=11, **_reply_arguments(rendered))
    bot.callbacks.bind_pending(11, chat.content_messages[-1].message_id)
    if resume:
        anchor = chat.content_messages[-1].message_id
        await press_history(bot, chat, "saved work")
        entity = f"pp1:{choice.value}:{SUMMARY.reference}"
        stored = bot.callbacks.create("resume.confirm", entity, 7, 11, anchor, mutation=True)
        await bot.callback(chat.press(stored, on=anchor), None)
        assert sessions.commands.pop().permissions == choice.value
    else:
        await press(bot, chat, CODEX_ROW)
        await press(bot, chat, choice.label)
        await press(bot, chat, "Codex")
    assert len(sessions.commands) == 1
    assert sessions.commands[0].permissions == (None if resume else choice.value)
    assert await settings.read(CODEX) == PermissionPreset.APPROVE_FOR_ME

    sessions = Sessions()
    app = app_for(settings, sessions)
    async with app.run_test() as pilot:
        if resume:
            # A project's history mixes the agents, so it carries no Permissions row and a
            # resume from it takes the default (the owner, 2026-12-22).
            await app.push_screen(ProjectSessionsScreen(PROJECT))
            await app.workers.wait_for_complete()
            await pilot.pause()
            rows = app.screen.query_one("#choices", OptionList).options
            assert not any(str(row.id).startswith("permissions") for row in rows)
        else:
            # The console's agent list offers no pick (the owner, 2026-12-29).
            app.selection = LaunchSelection(project=PROJECT)
            await app.push_screen(ProfilesScreen())
            await pilot.pause()
            assert _app_rows(app) == {}
        await select(app, pilot, str(SUMMARY.reference) if resume else "codex")
        assert len(sessions.commands) == 1
        assert sessions.commands[0].permissions == (
            None if resume else PermissionPreset.APPROVE_FOR_ME
        )
        assert await settings.read(CODEX) == PermissionPreset.APPROVE_FOR_ME


async def test_stale_setting_callback_is_once_only_and_invalid_choice_does_not_save(settings):
    bot, chat = bot_for(settings), FakeChat()
    await bot.settings_command(chat.message_update("/settings"), None)
    await press(bot, chat, PERMISSION_TITLE)
    await press(bot, chat, CODEX_ROW)
    message = chat.content_messages[-1]
    token = button(message, "Ask me")
    await bot.callback(chat.press(token, on=message.message_id), None)
    await settings.set(CODEX, PermissionPreset.PROVIDER_DEFAULT)
    await bot.callback(chat.press(token, on=message.message_id), None)
    assert await settings.read(CODEX) == PermissionPreset.PROVIDER_DEFAULT
    result = await bot._reply_for("settings.permissions.set", "invented", token="bad", message_id=1)
    assert "permission" in result["text"].lower()
    assert await settings.read(CODEX) == PermissionPreset.PROVIDER_DEFAULT


async def test_failed_save_is_visible_on_both_surfaces(settings):
    class Refusing:
        async def read(self, profile_id):
            return PermissionPreset.APPROVE_FOR_ME

        async def write(self, profile_id, value):
            raise OSError("fixture write refused")

    refusing = PermissionSettings(Refusing(), profiles=settings.profiles, names={CODEX: "Codex"})
    bot, chat = bot_for(refusing), FakeChat()
    await bot.settings_command(chat.message_update("/settings"), None)
    await press(bot, chat, PERMISSION_TITLE)
    await press(bot, chat, CODEX_ROW)
    await press(bot, chat, "Ask me")
    assert "fixture write refused" in chat.content_messages[-1].text
    app = app_for(refusing)
    async with app.run_test() as pilot:
        await app.show_settings()
        await pilot.pause()
        await select(app, pilot, "settings:codex-permissions")
        await select(app, pilot, "ask")
        assert any("fixture write refused" in item for item in announcements(app))


async def test_a_cancelled_pick_on_the_bot_starts_the_default_the_console_starts(settings):
    bot_sessions = Sessions()
    bot, chat = bot_for(settings, bot_sessions), FakeChat()
    await bot.launch_command(chat.message_update("/launch"), None)
    await press(bot, chat, "fixture")
    await press(bot, chat, "New session")
    await press(bot, chat, CODEX_ROW)
    await press(bot, chat, "Cancel")
    await press(bot, chat, "Codex")
    default = await settings.read(ProfileId("codex"))
    assert bot_sessions.commands[0].permissions is default
    sessions = Sessions()
    app = app_for(settings, sessions)
    async with app.run_test() as pilot:
        app.selection = LaunchSelection(project=PROJECT)
        await app.push_screen(ProfilesScreen())
        await pilot.pause()
        await select(app, pilot, "codex")
        assert sessions.commands[0].permissions is default


async def test_session_inspection_names_the_snapshot_instead_of_the_new_default(settings):
    class Existing(Sessions):
        async def list_sessions(self):
            return (self.record,)

    sessions = Existing()
    screen = await bot_for(settings, sessions).sessions._detail_reply(
        str(sessions.record.session_id)
    )
    assert "Launch permissions" in screen.text and "Ask me" in screen.text
    app = app_for(settings, sessions)
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        from tui_feedback import status

        assert "Launch permissions" in status(app) and "Ask me" in status(app)


@pytest.mark.parametrize(
    ("state", "said"),
    [
        (PermissionState(PermissionPreset.ASK, PermissionPreset.ASK, "d", None), "applied"),
        (
            PermissionState(PermissionPreset.ASK, None, None, "no Codex daemon"),
            "codex permissions change failed: no Codex daemon",
        ),
        (
            PermissionState(PermissionPreset.ASK, None, None, None),
            "codex permissions change is held",
        ),
        (None, "not known until changed"),
    ],
)
async def test_session_inspection_says_whether_the_permissions_were_applied_on_both_surfaces(
    settings, state, said
):
    """One sentence, from `application/`, after the launch snapshot (DEC-091)."""

    class Existing(Sessions):
        async def list_sessions(self):
            return (self.record,)

    sessions = Existing()
    sessions.state = state
    assert permission_state_line(PermissionPreset.ASK, state, agent_label="codex") == said
    expected = f"Launch permissions: Ask me (requested at launch); {said}"

    screen = await bot_for(settings, sessions).sessions._detail_reply(
        str(sessions.record.session_id)
    )
    assert expected in screen.text
    app = app_for(settings, sessions)
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        from tui_feedback import status

        assert expected in status(app)


async def test_a_session_with_no_stored_choice_says_not_known_until_changed(settings):
    class Existing(Sessions):
        async def list_sessions(self):
            return (self.record,)

        async def permission_preset(self, session_id):
            return None

    sessions = Existing()
    screen = await bot_for(settings, sessions).sessions._detail_reply(
        str(sessions.record.session_id)
    )
    text = unescape(screen.text)
    assert "Launch permissions: not known until changed" in text
    app = app_for(settings, sessions)
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        from tui_feedback import status

        assert "Launch permissions: not known until changed" in status(app)


async def test_stale_override_for_an_unsupported_agent_is_refused_before_launch(settings):
    sessions = Sessions()
    bot = bot_for(settings, sessions)
    bot.profiles = (ProfileAvailability("claude", True),)
    token = bot._callback(
        "launch.profile", f"pp1:full_access:{PROJECT.opaque_id}|claude", mutation=True
    )
    bot.callbacks.bind_pending(11, 1)
    result = await bot._reply_for(
        "launch.profile", f"pp1:full_access:{PROJECT.opaque_id}|claude", token=token, message_id=1
    )
    assert "permission" in result["text"].lower() and "unavailable" in result["text"].lower()
    assert sessions.commands == []


async def test_open_surfaces_refresh_after_another_process_saves(settings, tmp_path):
    import asyncio
    import sys

    bot = bot_for(settings)
    await bot.settings._permission_question("settings", "codex")
    app = app_for(settings)
    async with app.run_test() as pilot:
        await app.show_settings()
        await pilot.pause()
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "from pathlib import Path; from remote_agents.config import write_config_key; "
            "import sys; write_config_key(Path(sys.argv[1]), "
            "'codex', 'default_permissions', 'ask')",
            str(tmp_path / "config.toml"),
        )
        assert await child.wait() == 0
        await app.screen.refresh_contents()
        options = app.screen.query_one("#choices", OptionList)
        assert any(
            "Ask me" in str(options.get_option_at_index(i).prompt)
            for i in range(options.option_count)
        )
        screen = await bot.settings._permission_question("settings", "codex")
        assert any(unmarked(item.text) == "Ask me ✓" for row in screen.keyboard for item in row)


@pytest.mark.parametrize(
    "action,entity",
    [
        ("launch.agents", PROJECT.opaque_id),
        ("launch.profile", f"{PROJECT.opaque_id}|codex"),
        ("resume.confirm", str(SUMMARY.reference)),
    ],
)
async def test_stale_explicit_choice_is_refused_when_capability_disappears(
    settings, action, entity
):
    sessions = Sessions()
    bot = bot_for(settings, sessions)
    bot.backend = replace(bot.backend, permission_presets=None)
    encoded = f"pp1:ask:{entity}"
    result = await bot._reply_for(action, encoded, token="stale", message_id=1)
    assert "permissions are unavailable" in result["text"]
    assert sessions.commands == []


CLAUDE, GROK = ProfileId("claude"), ProfileId("cursor-agent")
AGENTS = {CLAUDE: "Claude", CODEX: "Codex", GROK: "Grok"}


@pytest.fixture
def every(tmp_path):
    """Three agents, each with its own default, one without `Approve for me`."""
    path = tmp_path / "every.toml"
    path.write_text('[codex]\ndefault_permissions = "ask"\n[permissions]\nclaude = "full_access"\n')
    no_review = tuple(p for p in PermissionPreset if p is not PermissionPreset.APPROVE_FOR_ME)
    return PermissionSettings(
        ConfigPermissionSetting(path),
        profiles={
            CLAUDE: tuple(PermissionPreset),
            CODEX: tuple(PermissionPreset),
            GROK: no_review,
        },
        names=AGENTS,
        launch_only={CLAUDE, GROK},
    )


ROWS = {
    "Claude launch permissions": "Full access",
    "Codex launch permissions": "Ask me",
    "Grok launch permissions": "Agent's own configuration (no Approve for me)",
}


def _every_bot(settings, sessions):
    return build_private_bot(
        7,
        11,
        backend=backend(settings, sessions),
        profiles=tuple(ProfileAvailability(str(agent), True) for agent in AGENTS),
        names={str(agent): name for agent, name in AGENTS.items()},
    )


def _every_app(settings, sessions):
    app = app_for(settings, sessions)
    return RemoteAgentsTui(
        replace(
            app._services,
            profiles=tuple(ProfileAvailability(str(agent), True) for agent in AGENTS),
        )
    )


def _bot_rows(message, split):
    items = [item for row in message.reply_markup.inline_keyboard for item in row]
    labels = [unmarked(unpadded(item.text)) for item in items]
    return dict(label.split(split, 1) for label in labels if "launch permissions" in label)


def _new_session_rows(message):
    """The permissions New session says each agent would start with, off its table."""
    rows = re.findall(r"<code>(\S+) +(.*?)</code>", message.text)
    return {f"{agent} launch permissions": unescape(word) for agent, word in rows}


def _app_rows(app):
    labels = [str(row.prompt) for row in app.screen.query_one("#choices", OptionList).options]
    return dict(label.split(" · ", 1) for label in labels if "launch permissions" in label)


async def test_both_surfaces_say_that_an_agent_with_no_choice_runs_as_it_is(tmp_path):
    """An agent that takes no preset is said to run as it is, and gets no choice to press."""
    from tui_feedback import announcements

    pi = ProfileId("pi")
    path = tmp_path / "config.toml"
    path.write_text("")
    settings = PermissionSettings(
        ConfigPermissionSetting(path),
        profiles={CODEX: tuple(PermissionPreset)},
        names={CODEX: "Codex", pi: "Pi"},
    )
    said = "Pi has no permissions to choose here. It runs with the access Pi gives."
    assert settings.unoffered == {pi: said}

    bot, chat = bot_for(settings), FakeChat()
    await bot.settings_command(chat.message_update("/settings"), None)
    await press(bot, chat, PERMISSION_TITLE)
    screen = chat.content_messages[-1]
    assert said in unescape(screen.text)
    assert set(_bot_rows(screen, ": ")) == {"Codex launch permissions"}

    app = app_for(settings)
    async with app.run_test() as pilot:
        await app.show_settings()
        await pilot.pause()
        assert settings_page.row(app, "Pi launch permissions").word == "none"
        assert said in await settings_page.read(app, pilot, "Pi launch permissions")
        await select(app, pilot, "settings:pi-permissions")
        assert app.screen.position == "SETTINGS"
        assert announcements(app)[-1] == said
    assert path.read_text() == ""


async def test_both_surfaces_draw_each_agent_with_its_own_default_and_what_it_lacks(every):
    bot, chat = _every_bot(every, Sessions()), FakeChat()
    await bot.settings_command(chat.message_update("/settings"), None)
    await press(bot, chat, PERMISSION_TITLE)
    assert _bot_rows(chat.content_messages[-1], ": ") == ROWS
    await press(bot, chat, "Grok launch permissions")
    picker = chat.content_messages[-1]
    assert "Grok has no Approve for me." in unescape(picker.text)
    with pytest.raises(AssertionError):
        button(picker, "Approve for me")

    app = _every_app(every, Sessions())
    async with app.run_test() as pilot:
        await app.show_settings()
        await pilot.pause()
        assert {title: settings_page.row(app, title).word for title in ROWS} == {
            "Claude launch permissions": "Full access",
            "Codex launch permissions": "Ask me",
            "Grok launch permissions": "agent's own",
        }
        await select(app, pilot, "settings:cursor-agent-permissions")
        from tui_feedback import status

        assert "Grok has no Approve for me." in status(app)
        rows = app.screen.query_one("#choices", OptionList).options
        assert "approve_for_me" not in {row.id for row in rows}


async def test_both_surfaces_draw_for_antigravity_what_its_descriptor_declares(tmp_path):
    """In Settings, and at the bot's launch. The choice it lacks is named and never drawn."""
    from tui_feedback import status

    (agy,) = [one for one in provider_descriptors() if str(one.profile_id) == "agy"]
    path = tmp_path / "config.toml"
    path.write_text("")
    settings = PermissionSettings(
        ConfigPermissionSetting(path),
        profiles={agy.profile_id: agy.permission_presets},
        names={agy.profile_id: agy.name},
        launch_only={agy.profile_id},
    )
    offered = {"Ask me", "Full access", "Agent's own configuration"}
    row, lacks = "Antigravity launch permissions", "Antigravity has no Approve for me."
    known = {choice.label for choice in PERMISSION_CHOICES}
    profiles = (ProfileAvailability("agy", True),)

    def drawn(message):
        items = [item for line in message.reply_markup.inline_keyboard for item in line]
        return {unmarked(unpadded(i.text)).removesuffix(" ✓").strip() for i in items} & known

    for steps in (("/settings", PERMISSION_TITLE), ("/launch", "fixture", "New session")):
        bot, chat = (
            build_private_bot(
                7,
                11,
                backend=backend(settings, Sessions()),
                profiles=profiles,
                names={"agy": "Antigravity"},
            ),
            FakeChat(),
        )
        opened = bot.settings_command if steps[0] == "/settings" else bot.launch_command
        await opened(chat.message_update(steps[0]), None)
        for step in (*steps[1:], row):
            await press(bot, chat, step)
        assert drawn(chat.content_messages[-1]) == offered
        assert lacks in unescape(chat.content_messages[-1].text)

    app = app_for(settings)
    app = RemoteAgentsTui(replace(app._services, profiles=profiles))
    async with app.run_test() as pilot:
        await app.show_settings()
        await pilot.pause()
        await select(app, pilot, "settings:agy-permissions")
        rows = {row.id for row in app.screen.query_one("#choices", OptionList).options}
        assert rows & set(PermissionPreset) == set(agy.permission_presets)
        assert lacks in status(app)


@pytest.mark.parametrize("picked", list(AGENTS), ids=str)
@pytest.mark.parametrize("started", list(AGENTS), ids=str)
async def test_a_choice_for_one_agent_never_reaches_another(every, picked, started):
    """A `Full access` picked for one agent must not start a different one without questions."""
    default = await every.read(started)
    expected = PermissionPreset.FULL_ACCESS if picked == started else default
    row = f"{AGENTS[picked]} launch permissions"

    sessions = Sessions()
    bot, chat = _every_bot(every, sessions), FakeChat()
    await bot.launch_command(chat.message_update("/launch"), None)
    for label in ("fixture", "New session", row, "Full access"):
        await press(bot, chat, label)
    assert _new_session_rows(chat.content_messages[-1])[row].startswith("Full access")
    await press(bot, chat, AGENTS[started])
    assert [(c.profile_id, c.permissions) for c in sessions.commands] == [(started, expected)]


@pytest.mark.parametrize("agent", list(AGENTS), ids=str)
async def test_a_list_that_names_a_default_starts_it_though_it_changed_since(every, agent):
    """The bot's list says the default, so a message drawn days ago starts what it says. The
    console's says none, so a launch from it takes the default as it is now."""
    said = await every.read(agent)
    row = f"{AGENTS[agent]} launch permissions"
    other = next(preset for preset in every.profiles[agent] if preset is not said)

    sessions = Sessions()
    bot, chat = _every_bot(every, sessions), FakeChat()
    await bot.launch_command(chat.message_update("/launch"), None)
    for label in ("fixture", "New session"):
        await press(bot, chat, label)
    assert _new_session_rows(chat.content_messages[-1])[row]
    app = _every_app(every, sessions)
    async with app.run_test() as pilot:
        app.selection = LaunchSelection(project=PROJECT)
        await app.push_screen(ProfilesScreen())
        await pilot.pause()
        await every.set(agent, other)
        await press(bot, chat, AGENTS[agent])
        await select(app, pilot, str(agent))
    assert [(c.profile_id, c.permissions) for c in sessions.commands] == [
        (agent, said),
        (agent, other),
    ]


async def test_a_second_pick_keeps_the_first(every):
    """Claude's default here is Full access: losing its `Ask me` would start it unasked."""
    sessions = Sessions()
    bot, chat = _every_bot(every, sessions), FakeChat()
    await bot.launch_command(chat.message_update("/launch"), None)
    picks = ("Claude launch permissions", "Ask me", "Codex launch permissions", "Full access")
    for label in ("fixture", "New session", *picks):
        await press(bot, chat, label)
    rows = _new_session_rows(chat.content_messages[-1])
    assert (rows["Claude launch permissions"], rows["Codex launch permissions"]) == (
        "Ask me",
        "Full access",
    )
    # Opening a picker and going back changes neither; the shared default takes one pick away.
    for label in ("Claude launch permissions", "Cancel", "Codex launch permissions"):
        await press(bot, chat, label)
    await press(bot, chat, "Current default")
    assert _new_session_rows(chat.content_messages[-1]) == {
        "Claude launch permissions": "Ask me",
        "Codex launch permissions": "Ask me",
        "Grok launch permissions": "agent's own",
    }
    await press(bot, chat, "Claude")
    assert [(c.profile_id, c.permissions) for c in sessions.commands] == [
        (CLAUDE, PermissionPreset.ASK)
    ]


async def test_what_an_agent_says_about_its_choices_is_on_both_pickers(every):
    """OpenCode's rules outrank the owner's denials and end with the conversation."""
    limited = PermissionSettings(
        every._setting, profiles=every.profiles, names=AGENTS, limits={CODEX: "Mind this."}
    )
    bot, chat = _every_bot(limited, Sessions()), FakeChat()
    await bot.settings_command(chat.message_update("/settings"), None)
    await press(bot, chat, PERMISSION_TITLE)
    await press(bot, chat, "Codex launch permissions")
    assert "Mind this." in chat.content_messages[-1].text
    app = _every_app(limited, Sessions())
    async with app.run_test() as pilot:
        await app.show_settings()
        await pilot.pause()
        await select(app, pilot, "settings:codex-permissions")
        from tui_feedback import status

        assert "Mind this." in status(app)


@pytest.mark.parametrize("columns", [50, 90, 150])
async def test_the_console_draws_all_of_what_an_agent_says_about_its_choices(every, columns):
    """`#status` is one line elsewhere, which cut OpenCode's warning off before "Full access"."""
    from tui_feedback import drawn

    from remote_agents.adapters.agents.opencode.permissions import LIMITS

    said = PermissionSettings(
        every._setting, profiles=every.profiles, names=AGENTS, limits={CODEX: LIMITS}
    )
    app = _every_app(said, Sessions())
    async with app.run_test(size=(columns, 40)) as pilot:
        await app.show_settings()
        await pilot.pause()
        await select(app, pilot, "settings:codex-permissions")
        await pilot.pause()
        assert LIMITS in drawn(app)


async def test_a_choice_drawn_before_it_named_its_agent_is_dropped(every):
    """`pp1:<preset>:<project>` from 0.91.0: it was Codex's, and the rows drawn say the default."""
    bot = _every_bot(every, Sessions())
    drawn = await bot.launch_resume._profiles_reply(f"pp1:full_access:{PROJECT.opaque_id}")
    assert _new_session_rows(drawn)["Codex launch permissions"] == "Ask me"


@pytest.mark.parametrize("entity", ["pp1:approve_for_me:cursor-agent", "pp1:ask:opencode", "ask"])
async def test_a_default_the_agent_does_not_take_is_never_saved(every, entity):
    bot = _every_bot(every, Sessions())
    before = [await every.read(agent) for agent in AGENTS]
    result = await bot._reply_for("settings.permissions.set", entity, token="old", message_id=1)
    assert result["text"].startswith(STALE)
    assert [await every.read(agent) for agent in AGENTS] == before


async def test_both_surfaces_offer_opencodes_two_choices_on_a_pre_release_session(tmp_path):
    """No state row yet: the detail draws Permissions and the picker lists exactly Ask and Full."""
    from tui_feedback import status

    (opencode,) = [one for one in provider_descriptors() if str(one.profile_id) == "opencode"]
    path = tmp_path / "config.toml"
    path.write_text("")
    live = opencode.live_permissions(
        SimpleNamespace(
            activity_directory=tmp_path,
            pane=None,
            present_conversation=None,
            servers={},
        )
    )
    settings = PermissionSettings(
        ConfigPermissionSetting(path),
        profiles={opencode.profile_id: opencode.permission_presets},
        names={opencode.profile_id: opencode.name},
        live_permissions={opencode.profile_id: live},
    )

    class Existing(Sessions):
        def __init__(self):
            super().__init__()
            self.record = replace(
                self.record,
                profile_id=opencode.profile_id,
                display=SessionDisplayIdentity("fixture", "OpenCode", "regular", 1),
            )

        async def list_sessions(self):
            return (self.record,)

    sessions = Existing()
    profiles = (ProfileAvailability("opencode", True),)
    bot = build_private_bot(
        7,
        11,
        backend=backend(settings, sessions),
        profiles=profiles,
        names={"opencode": "OpenCode"},
    )
    value = str(sessions.record.session_id)
    detail = await bot.sessions._detail_reply(value)
    detail_labels = [unpadded(item.text) for row in await card_rows(bot, value) for item in row]
    assert any(label.endswith("Permissions") for label in detail_labels)
    assert "not known until changed" in unescape(detail.text)

    question = await bot.sessions._live_permissions_question(str(sessions.record.session_id))
    offered = [
        unmarked(unpadded(button.text)).removesuffix(" ✓")
        for row in question.keyboard
        for button in row
    ]
    assert "Ask me" in offered and "Full access" in offered
    assert "Approve for me" not in offered

    app = RemoteAgentsTui(replace(app_for(settings, sessions)._services, profiles=profiles))
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        rows = [
            str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options
        ]
        assert "Permissions" in rows
        assert "not known until changed" in status(app)
        await app.screen.choose("permissions")
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        keys = [choices.get_option_at_index(i).id for i in range(choices.option_count)]
        assert "ask" in keys and "full_access" in keys
        assert "approve_for_me" not in keys


async def test_both_surfaces_show_a_declaration_note_on_each_live_choice(settings):
    note = "Keeps this as its default"

    class Noted:
        choices = (PermissionPreset.APPROVE_FOR_ME, PermissionPreset.ASK)

        def __init__(self, said: str) -> None:
            self.note = said

        async def apply(self, session_id, preset) -> LivePermissionOutcome:
            return LivePermissionOutcome.done()

    noted = PermissionSettings(
        settings._setting,
        profiles={CODEX: tuple(PermissionPreset)},
        names={CODEX: "Codex"},
        live_permissions={CODEX: Noted(note)},
    )

    class Existing(Sessions):
        async def list_sessions(self):
            return (self.record,)

    sessions = Existing()
    bot = bot_for(noted, sessions)
    message = await bot.sessions._live_permissions_question(str(sessions.record.session_id))
    labels = [unpadded(item.text) for row in message.keyboard for item in row]
    picks = [label for label in labels if unmarked(label).startswith(("Approve for me", "Ask me"))]
    assert len(picks) == 2 and all(note in label for label in picks), labels

    app = app_for(noted, sessions)
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        await app.screen.choose("permissions")
        await pilot.pause()
        prompts = [
            str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options
        ]
        picks = [prompt for prompt in prompts if prompt.startswith(("Approve for me", "Ask me"))]
        assert len(picks) == 2 and all(note in prompt for prompt in picks), prompts


async def test_a_session_told_at_launch_shows_its_preset_and_no_live_change(every):
    """Nothing confirms it later, so neither surface says `applied` or `launched with flags`."""

    class Existing(Sessions):
        async def list_sessions(self):
            return (self.record,)

    sessions = Existing()
    sessions.record = replace(sessions.record, profile_id=CLAUDE)
    detail = await _every_bot(every, sessions).sessions._detail_reply(
        str(sessions.record.session_id)
    )
    app = _every_app(every, sessions)
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        from tui_feedback import status

        rows = [str(r.prompt) for r in app.screen.query_one("#choices", OptionList).options]
        for text in (unescape(detail.text), status(app)):
            assert "Launch permissions: Ask me (requested at launch)" in text
            assert "change it in the pane" in text
            assert "applied" not in text and "launched with flags" not in text
        for labels in (rows, [item.text for row in detail.keyboard for item in row]):
            assert not any("permissions" in label.lower() for label in labels)


@pytest.mark.parametrize("draft", ["", "half a thought"], ids=["idle", "held"])
async def test_both_surfaces_answer_a_pick_from_the_pane_and_in_the_same_words(tmp_path, draft):
    """The record says Ask and the pane was set to bypass by hand: neither surface may say
    "already", and what they say of the real mode is one sentence (WF-CONT-006)."""
    from unittest.mock import patch

    from mode_pane import CLAUDE_FULL_CYCLE, ModeChangeRig

    said = {}
    for surface in ("bot", "console"):
        folder = tmp_path / surface
        folder.mkdir()
        rig = ModeChangeRig(folder, "claude", CLAUDE_FULL_CYCLE, "manual_mode")
        try:
            await rig.launch(PermissionPreset.ASK)
            rig.pane.mode, rig.pane.draft = "bypass_permissions", draft
            permissions = rig.permissions()

            class Existing(Sessions):
                async def list_sessions(self, record=rig.record):
                    return (record,)

                async def permission_state(self, session_id, permissions=permissions):
                    return await permissions.state(session_id)

                async def permission_change_refusal(self, session_id, permissions=permissions):
                    return await permissions.refusal(session_id)

                async def change_session_permissions(
                    self, session_id, preset, permissions=permissions
                ):
                    return await permissions.change(session_id, preset)

            sessions = Existing()
            sessions.record = rig.record
            value = str(rig.session)
            if surface == "bot":
                bot = bot_for(permissions.settings, sessions)
                question = await bot.sessions._live_permissions_question(value)
                (button,) = [
                    item
                    for row in question.keyboard
                    for item in row
                    if unmarked(unpadded(item.text)).startswith("Ask me")
                ]
                with patch.object(bot.sessions.callbacks, "claim_mutation", return_value=True):
                    reply = await bot.sessions._live_permissions_reply(
                        f"ask:{value}", button.callback_data, 1
                    )
                said[surface] = unescape(reply["text"])
            else:
                app = app_for(permissions.settings, sessions)
                async with app.run_test() as pilot:
                    await app.show_detail(value)
                    await pilot.pause()
                    await app.screen.choose("permissions")
                    await pilot.pause()
                    await app.screen.choose("ask")
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    said[surface] = announcements(app)[-1]
            assert rig.pane.mode == ("bypass_permissions" if draft else "manual_mode")
        finally:
            rig.connection.close()
    assert "already" not in said["bot"]
    expected = "the pane is in bypass permissions" if draft else "now Ask me"
    bot = said["bot"].lower()
    assert expected.lower() in bot and said["console"].lower() in bot, said


async def test_both_surfaces_say_that_the_mode_on_record_was_applied_again(settings):
    """BL-211, for an agent whose pane is not read: the same words on both surfaces."""
    from unittest.mock import patch

    from remote_agents.application.permission_presets import PermissionChange

    class Existing(Sessions):
        state = PermissionState(PermissionPreset.ASK, PermissionPreset.ASK, "daemon-1", None)

        async def list_sessions(self):
            return (self.record,)

        async def permission_change_refusal(self, session_id):
            return None

        async def change_session_permissions(self, session_id, preset):
            return PermissionChange(True, preset, again=True)

    sessions = Existing()
    value = str(sessions.record.session_id)
    bot = bot_for(settings, sessions)
    question = await bot.sessions._live_permissions_question(value)
    (picked,) = [
        item
        for row in question.keyboard
        for item in row
        if unmarked(unpadded(item.text)).startswith("Ask me")
    ]
    with patch.object(bot.sessions.callbacks, "claim_mutation", return_value=True):
        reply = await bot.sessions._live_permissions_reply(f"ask:{value}", picked.callback_data, 1)
    app = app_for(settings, sessions)
    async with app.run_test() as pilot:
        await app.show_detail(value)
        await pilot.pause()
        await app.screen.choose("permissions")
        await pilot.pause()
        await app.screen.choose("ask")
        await app.workers.wait_for_complete()
        await pilot.pause()
        said = announcements(app)[-1]
    assert "Ask me applied again" in unescape(reply["text"])
    assert said == "Ask me applied again"
