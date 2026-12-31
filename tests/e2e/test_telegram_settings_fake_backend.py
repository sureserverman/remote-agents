"""The owner opens Settings on their phone and moves both providers, end to end.

Driven through the chat rather than through the reply builders: `/settings` is typed, each row
is pressed on the message actually carrying it, and the Codex row's confirmation is pressed on
the screen the row drew. What that adds over the contract tests beside it is the wiring -- the
command handler, the callback dispatch, the token binding, and the live view's one-message
rule -- none of which a direct call to `_settings_screen` can fail on.

The shape is borrowed from `test_telegram_host_remote_control_fake_backend.py` deliberately:
the Codex row's whole job is to hand the owner over to that screen, so the journey this file
drives is the one that file drives with one extra press in front of it.
"""

from __future__ import annotations

from dataclasses import replace

from backends import (
    CODEX_HOST,
    FakeHostRemoteControl,
    SessionUseCaseDouble,
    backend_for,
    codex_host,
    declared_limits,
    declared_remote_defaults,
)
from fake_telegram import FakeChat
from keyed_accounts import KeyedAccount
from telegram.error import BadRequest

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import (
    PrivateBotBoundary,
    build_private_bot,
    unmarked,
)
from remote_agents.application.host_remote_control import (
    HOST_REMOTE_CONTROL_LABELS,
)
from remote_agents.application.remote_control_default import (
    REMOTE_CONTROL_DEFAULT_LABELS,
    REMOTE_CONTROL_DEFAULT_TITLE,
)
from remote_agents.domain.remote_control import (
    HostConnection,
    RemoteControlDefault,
    RemoteControlState,
)

ON = HOST_REMOTE_CONTROL_LABELS[RemoteControlState.ACTIVE]
OFF = HOST_REMOTE_CONTROL_LABELS[RemoteControlState.INACTIVE]


class _NoSessions(SessionUseCaseDouble):
    """Nothing is running: this screen's subject is the machine, not a session."""

    async def list_sessions(self) -> list[object]:
        return []

    async def refresh_readiness(self) -> None:
        return None


class FakeClaudeDefault:
    """A scripted `ports.remote_control_default.RemoteControlDefaultPort` that remembers.

    A copy of the contract suite's fake rather than a shared import, because test support has
    no parameter for this capability yet and this task may not add one. It keeps the port's
    observable contract -- a write lands where the next read sees it, and neither verb raises
    -- which is all a screen may assume.
    """

    def __init__(self, value: RemoteControlDefault = RemoteControlDefault.PROVIDER_DEFAULT) -> None:
        self.value = value
        self.writes: list[RemoteControlDefault] = []

    async def read(self) -> RemoteControlDefault:
        return self.value

    async def write(self, value: RemoteControlDefault) -> None:
        self.writes.append(value)
        self.value = value


def _boundary(claude: object | None, codex: object | None) -> PrivateBotBoundary:
    boundary = build_private_bot(
        7, 11, backend=backend_for(sessions=_NoSessions(), host_remote_controls=codex_host(codex))
    )
    boundary.backend = replace(
        boundary.backend, remote_control_defaults=declared_remote_defaults(claude=claude)
    )
    return boundary


def _rows(message) -> list[list[str]]:
    return [
        [unmarked(unpadded(button.text)) for button in row]
        for row in message.reply_markup.inline_keyboard
    ]


def _labels(message) -> list[str]:
    return [label for row in _rows(message) for label in row]


def _button(message, label: str) -> str:
    for row in message.reply_markup.inline_keyboard:
        for button in row:
            if unmarked(unpadded(button.text)) == label:
                return button.callback_data
    raise AssertionError(f"no {label!r} button among {_labels(message)}")


def _row(message, title: str) -> str:
    """The token on the row whose label starts with this provider's title."""
    for label in _labels(message):
        if label.startswith(title):
            return _button(message, label)
    raise AssertionError(f"no {title!r} row among {_labels(message)}")


def _claude_label(message) -> str:
    for label in _labels(message):
        if label.startswith(REMOTE_CONTROL_DEFAULT_TITLE):
            return label
    raise AssertionError(f"no Claude row among {_labels(message)}")


async def test_settings_opens_with_both_providers_reading_their_own_value() -> None:
    claude = FakeClaudeDefault(RemoteControlDefault.OFF)
    boundary = _boundary(claude, FakeHostRemoteControl(HostConnection.CONNECTED))
    chat = FakeChat()

    await boundary.settings_command(chat.message_update("/settings"), None)
    await boundary.callback(chat.press(_button(chat.content_messages[0], "Remote Control")), None)

    screen = chat.content_messages[0]
    assert _claude_label(screen) == (
        f"{REMOTE_CONTROL_DEFAULT_TITLE}: {REMOTE_CONTROL_DEFAULT_LABELS[RemoteControlDefault.OFF]}"
    )
    assert f"{CODEX_HOST.title}: on" in _labels(screen), _labels(screen)
    assert claude.writes == [], "opening the screen must not change anything"
    assert len(chat.content_messages) == 1, chat.transcript()


async def test_three_presses_of_the_claude_row_walk_the_cycle_and_come_home() -> None:
    """One screen, three presses, and every state seen once.

    Pressed on the anchor each time, which is the property the contract test cannot reach:
    each press re-renders the same message with a *fresh* token (DEC-011), so a row that
    cached its token across renders would answer the second press with "That screen has moved
    on" and the cycle would stop after one step.
    """
    claude = FakeClaudeDefault(RemoteControlDefault.ON)
    boundary = _boundary(claude, None)
    chat = FakeChat()

    await boundary.settings_command(chat.message_update("/settings"), None)
    await boundary.callback(chat.press(_button(chat.content_messages[0], "Remote Control")), None)
    anchor = chat.content_messages[0].message_id
    seen = [_claude_label(chat.messages[anchor])]
    for _ in range(3):
        await boundary.callback(
            chat.press(_row(chat.messages[anchor], REMOTE_CONTROL_DEFAULT_TITLE)), None
        )
        seen.append(_claude_label(chat.messages[anchor]))

    assert claude.value is RemoteControlDefault.ON, claude.writes
    assert seen[0] == seen[-1], seen
    assert len(set(seen[:-1])) == 3, f"a press that did not move the row: {seen}"
    assert len(chat.content_messages) == 1, chat.transcript()


async def test_the_codex_row_hands_the_owner_to_the_host_screen_it_already_had() -> None:
    """One press after the row: the host screen's direction acts on its press (DEC-169), and
    its caution is on the screen before it.

    The row is a door, and what is behind it is the shipped `/remote` screen with its own
    directions and its own caution (DEC-071 keeps the two vocabularies apart). What this pins
    is that the door opens onto that screen rather than onto a second toggle minted for
    Settings.
    """
    claude = FakeClaudeDefault(RemoteControlDefault.ON)
    codex = FakeHostRemoteControl(HostConnection.DISABLED)
    boundary = _boundary(claude, codex)
    chat = FakeChat()

    await boundary.settings_command(chat.message_update("/settings"), None)
    await boundary.callback(chat.press(_button(chat.content_messages[0], "Remote Control")), None)
    anchor = chat.content_messages[0].message_id
    codex_row = _row(chat.messages[anchor], CODEX_HOST.title)
    await boundary.callback(chat.press(codex_row), None)
    assert ON in _labels(chat.messages[anchor]), _labels(chat.messages[anchor])
    assert "daemon restarts" in chat.messages[anchor].text, "the caution precedes the press"
    assert codex.calls.count("set_state:active") == 0, "opening the screen acts on nothing"
    await boundary.callback(chat.press(_button(chat.messages[anchor], ON)), None)

    assert codex.connection is HostConnection.CONNECTED
    assert OFF in _labels(chat.messages[anchor]), "the host screen came back with its reading"
    assert claude.writes == [], "the Codex journey never wrote Claude's setting"
    assert len(chat.content_messages) == 1, chat.transcript()


async def test_a_host_that_wired_neither_row_is_told_rather_than_left_pressing() -> None:
    boundary = _boundary(None, None)
    chat = FakeChat()

    await boundary.settings_command(chat.message_update("/settings"), None)

    screen = chat.content_messages[0]
    assert "<b>Remote Control</b>\nunavailable on this machine" in screen.text
    assert not any(
        label.startswith((REMOTE_CONTROL_DEFAULT_TITLE, CODEX_HOST.title))
        for label in _labels(screen)
    ), _labels(screen)


async def test_the_settings_screen_closes_with_the_navigation_bar() -> None:
    """DEC-032: the bar is appended at one choke point, so every screen ends with it."""
    boundary = _boundary(FakeClaudeDefault(), FakeHostRemoteControl(HostConnection.DISABLED))
    chat = FakeChat()

    await boundary.settings_command(chat.message_update("/settings"), None)

    rows = _rows(chat.content_messages[0])
    assert not any("Sessions" in row for row in rows)
    assert not any("‹" in label for row in rows for label in row), "a top screen has no Back"


async def test_sessions_tab_from_settings_lands_on_the_sessions_list() -> None:
    boundary = _boundary(FakeClaudeDefault(), None)
    chat = FakeChat()

    await boundary.settings_command(chat.message_update("/settings"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.text(chat.message_update("Sessions"), None)

    assert "Sessions" in chat.messages[anchor].text, chat.messages[anchor].text
    assert len(chat.content_messages) == 1, chat.transcript()


async def test_settings_tab_and_command_open_the_same_screen_and_keep_one_anchor() -> None:
    boundary = _boundary(FakeClaudeDefault(), None)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0]
    await boundary.text(chat.message_update("Settings"), None)
    root = anchor.text
    assert "Settings" in anchor.text
    await boundary.settings_command(chat.message_update("/settings"), None)
    assert chat.content_messages == [anchor] and anchor.text == root
    await boundary.text(chat.message_update("Projects"), None)
    assert "Projects" in anchor.text


async def test_the_owner_switches_resume_after_limit_off_and_back_on_through_the_chat(
    tmp_path,
) -> None:
    """Through the real config writer: the press lands in `config.toml`, not in a fake."""
    from remote_agents.application.resume_setting import RESUME_LABELS, RESUME_TITLE
    from remote_agents.composition.limits_source import ConfigResumeSetting
    from remote_agents.config import read_resume_after_limit

    config = tmp_path / "config.toml"
    config.write_text('[paths]\ndev_root = "/tmp"\n\n[limits]\nmax_label_length = 40\n')
    boundary = _boundary(None, None)
    boundary.backend = replace(boundary.backend, resume_after_limit=ConfigResumeSetting(config))
    chat = FakeChat()

    await boundary.settings_command(chat.message_update("/settings"), None)
    await boundary.callback(chat.press(_button(chat.content_messages[0], "Recovery")), None)
    anchor = chat.content_messages[0].message_id
    assert f"{RESUME_TITLE}: {RESUME_LABELS[True]}" in _labels(chat.messages[anchor])

    await boundary.callback(chat.press(_row(chat.messages[anchor], RESUME_TITLE)), None)
    assert read_resume_after_limit(config) is False
    assert f"{RESUME_TITLE}: {RESUME_LABELS[False]}" in _labels(chat.messages[anchor])

    await boundary.callback(chat.press(_row(chat.messages[anchor], RESUME_TITLE)), None)
    assert read_resume_after_limit(config) is True
    assert len(chat.content_messages) == 1, chat.transcript()


async def test_the_owner_switches_auto_rollover_on_and_back_off_through_the_chat(
    tmp_path,
) -> None:
    """Through the real config writer: the press lands in `config.toml`, not in a fake."""
    from remote_agents.application.rollover_setting import ROLLOVER_LABELS, ROLLOVER_ROW
    from remote_agents.composition.limits_source import ConfigRolloverSetting
    from remote_agents.config import read_auto_rollover

    config = tmp_path / "config.toml"
    config.write_text('[paths]\ndev_root = "/tmp"\n\n[limits]\nmax_label_length = 40\n')
    boundary = _boundary(None, None)
    boundary.backend = replace(boundary.backend, auto_rollover=ConfigRolloverSetting(config))
    chat = FakeChat()

    await boundary.settings_command(chat.message_update("/settings"), None)
    await boundary.callback(chat.press(_button(chat.content_messages[0], "Recovery")), None)
    anchor = chat.content_messages[0].message_id
    assert f"{ROLLOVER_ROW}: {ROLLOVER_LABELS[False]}" in _labels(chat.messages[anchor])

    await boundary.callback(chat.press(_row(chat.messages[anchor], ROLLOVER_ROW)), None)
    assert read_auto_rollover(config) is True
    assert "[rollover]" in config.read_text(encoding="utf-8")
    assert f"{ROLLOVER_ROW}: {ROLLOVER_LABELS[True]}" in _labels(chat.messages[anchor])

    await boundary.callback(chat.press(_row(chat.messages[anchor], ROLLOVER_ROW)), None)
    assert read_auto_rollover(config) is False
    assert len(chat.content_messages) == 1, chat.transcript()


async def test_the_owner_switches_resume_interrupted_off_and_back_on_through_the_chat(
    tmp_path,
) -> None:
    """Through the real config writer: a fresh config draws on, and a press stores `false`."""
    from remote_agents.application.restart_resume_setting import (
        RESTART_RESUME_LABELS,
        RESTART_RESUME_TITLE,
    )
    from remote_agents.composition.limits_source import ConfigRestartResumeSetting
    from remote_agents.config import read_resume_interrupted

    config = tmp_path / "config.toml"
    config.write_text('[paths]\ndev_root = "/tmp"\n\n[limits]\nmax_label_length = 40\n')
    boundary = _boundary(None, None)
    boundary.backend = replace(
        boundary.backend, resume_interrupted=ConfigRestartResumeSetting(config)
    )
    chat = FakeChat()

    await boundary.settings_command(chat.message_update("/settings"), None)
    await boundary.callback(chat.press(_button(chat.content_messages[0], "Recovery")), None)
    anchor = chat.content_messages[0].message_id
    title = RESTART_RESUME_TITLE
    assert f"{title}: {RESTART_RESUME_LABELS[True]}" in _labels(chat.messages[anchor])

    await boundary.callback(chat.press(_row(chat.messages[anchor], title)), None)
    assert read_resume_interrupted(config) is False
    assert "[restart]\nresume_interrupted = false" in config.read_text(encoding="utf-8")
    assert f"{title}: {RESTART_RESUME_LABELS[False]}" in _labels(chat.messages[anchor])

    await boundary.callback(chat.press(_row(chat.messages[anchor], title)), None)
    assert read_resume_interrupted(config) is True
    assert len(chat.content_messages) == 1, chat.transcript()


async def test_settings_tab_rebinds_buttons_after_an_uneditable_anchor() -> None:
    boundary = _boundary(None, None)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    old = chat.content_messages[0]
    chat.bot.edit_error = BadRequest("Message can't be edited")
    await boundary.text(chat.message_update("Settings"), None)
    (current,) = chat.content_messages
    assert current.message_id != old.message_id
    assert "Settings" in current.text
    chat.bot.edit_error = None
    await boundary.text(chat.message_update("Projects"), None)
    assert "Projects" in current.text


async def test_two_settings_survive_recomposition_and_a_bound_button_still_works(tmp_path):
    from remote_agents.adapters.sqlite.callback_state_store import SQLiteCallbackStateStore
    from remote_agents.adapters.sqlite.chat_view_store import SQLiteChatViewStore
    from remote_agents.adapters.sqlite.database import open_ui_database
    from remote_agents.application.early_reset_setting import EARLY_RESET_TITLE
    from remote_agents.application.resume_setting import RESUME_TITLE
    from remote_agents.composition.limits_source import ConfigEarlyResetSetting, ConfigResumeSetting

    config = tmp_path / "config.toml"
    config.write_text('[paths]\ndev_root = "/tmp"\n\n[limits]\nmax_label_length = 40\n')
    chat = FakeChat()

    def compose(connection):
        return build_private_bot(
            7,
            11,
            backend=replace(
                backend_for(sessions=_NoSessions()),
                resume_after_limit=ConfigResumeSetting(config),
                early_reset_notice=ConfigEarlyResetSetting(config),
            ),
            callbacks=SQLiteCallbackStateStore(connection),
            anchors=SQLiteChatViewStore(connection),
        )

    database = tmp_path / "ui.sqlite3"
    with open_ui_database(database) as first:
        bot = compose(first)
        await bot.sessions_command(chat.message_update("/sessions"), None)
        anchor = chat.content_messages[0]
        await bot.text(chat.message_update("Settings"), None)
        await bot.callback(chat.press(_button(anchor, "Usage limits")), None)
        await bot.callback(chat.press(_row(anchor, EARLY_RESET_TITLE)), None)
        await bot.callback(chat.press(_button(anchor, "Settings")), None)
        await bot.callback(chat.press(_button(anchor, "Recovery")), None)
        token = _row(anchor, RESUME_TITLE)
    first.close()

    with open_ui_database(database) as second:
        restored = compose(second)
        await restored.callback(chat.press(token), None)
        assert "<b>Recovery</b>" in anchor.text
        assert await restored.backend.resume_after_limit.read() is False
        assert await restored.backend.early_reset_notice.read() == "6h"
        assert len(chat.content_messages) == 1
    second.close()


# --- The rows are the declared settings; the strings they mint are v0.84.2's -----------------


class _Switch:
    """A scripted limits switch: a write lands where the next read sees it."""

    def __init__(self, value: str) -> None:
        self.value = value
        self.writes: list[str] = []

    async def read(self) -> str:
        return self.value

    async def write(self, value: str) -> None:
        self.writes.append(value)
        self.value = value


def _declared_bot(
    claude: str = "status-line", cursor: str = "off", opencode: str = "off", agy: str = "off"
) -> tuple[PrivateBotBoundary, dict[str, _Switch], FakeClaudeDefault]:
    switches = {
        "claude": _Switch(claude),
        "cursor": _Switch(cursor),
        "opencode": _Switch(opencode),
        "agy": _Switch(agy),
    }
    default = FakeClaudeDefault(RemoteControlDefault.OFF)
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=_NoSessions()))
    boundary.backend = replace(
        boundary.backend,
        limit_accounts=declared_limits(
            claude=switches["claude"],
            opencode=switches["opencode"],
            cursor_agent=switches["cursor"],
            agy=switches["agy"],
        ),
        remote_control_defaults=declared_remote_defaults(claude=default),
    )
    return boundary, switches, default


def _drawn_labels(screen) -> list[str]:
    return [unmarked(unpadded(button.text)) for row in screen.keyboard for button in row]


def _drawn_row(screen, title: str) -> str:
    """The token on the drawn row whose label starts with `title`."""
    for row in screen.keyboard:
        for button in row:
            if unmarked(unpadded(button.text)).startswith(title):
                return button.callback_data
    raise AssertionError(f"no {title!r} row among {_drawn_labels(screen)}")


def _minted(boundary: PrivateBotBoundary, screen) -> list[tuple[str, str]]:
    """The (action, entity) each button of a drawn screen carries, in order."""
    return [
        (state.action, state.entity_id)
        for row in screen.keyboard
        for button in row
        if (state := boundary.callbacks.reread(button.callback_data, owner_id=7, chat_id=11))
    ]


async def test_each_declared_limits_switch_is_one_row_with_its_vertical_s_words() -> None:
    from remote_agents.adapters.agents.registry import provider_descriptors

    boundary, _switches, _ = _declared_bot()
    screen = await boundary.settings.limits()

    specs = [d.limits_source for d in provider_descriptors() if d.limits_source is not None]
    rows = [
        label for label in _drawn_labels(screen) if any(label.startswith(s.title) for s in specs)
    ]
    assert rows == [f"{s.title}: {s.labels[s.default]}" for s in specs]


async def test_every_limits_row_mints_one_action_with_its_account_and_the_value_shown() -> None:
    """Red if a frontend has to name an account to give it a button. What older versions minted
    is still answered (the next test, and `test_stored_actions_still_answer`)."""
    from remote_agents.adapters.agents.registry import provider_descriptors

    boundary, _switches, _ = _declared_bot(cursor="usage-api", opencode="usage-api")
    limits = _minted(boundary, await boundary.settings.limits())
    remote = _minted(boundary, await boundary.settings.remote())

    shown = {"cursor-agent": "usage-api", "opencode": "usage-api"}
    assert [entry for entry in limits if entry[0].startswith("settings.limits")] == [
        (
            "settings.limits.step",
            f"{d.profile_id}|{shown.get(str(d.profile_id), d.limits_source.default)}",
        )
        for d in provider_descriptors()
        if d.limits_source is not None
    ]
    # The same action since 0.96.0, now with the value it writes. The agent's name that v0.84.2
    # put there is still answered (the next test).
    assert ("settings.claude", "provider_default") in remote


async def test_a_token_minted_by_the_old_code_still_does_what_it_did() -> None:
    """Every (action, entity) v0.84.2 minted for these rows, pressed against the new screens,
    does what it did then: red if a stored token no longer resolves to its row."""
    boundary, switches, default = _declared_bot()

    async def press(action: str, entity: str) -> dict[str, object]:
        token = boundary.callbacks.create(
            action, entity, 7, 11, 1, mutation=not action.endswith(".ask")
        )
        return await boundary._reply_for(action, entity, token=token, message_id=1)

    await press("settings.claude", "claude")
    assert default.writes == [RemoteControlDefault.PROVIDER_DEFAULT]

    await press("settings.limits_source", "claude")
    assert switches["claude"].writes == ["usage-api"]

    for name, title in (("cursor", "Grok limits"), ("opencode", "OpenCode limits")):
        asked = await press(f"settings.{name}_limits.ask", name)
        # The question is gone (DEC-169): the old button shows the group and writes nothing.
        shown = [b.text for row in asked["reply_markup"].inline_keyboard for b in row]
        assert any(title in label for label in shown), shown
        assert switches[name].writes == [], name
        await press(f"settings.{name}_limits.set", "usage-api")
        assert switches[name].writes == ["usage-api"], name
        landed = await press(f"settings.{name}_limits.set", "off")
        assert switches[name].writes == ["usage-api", "off"], name
        assert "no longer available" not in landed["text"]


async def test_one_handler_serves_every_limits_row_told_apart_by_its_account() -> None:
    """A press on one row writes that switch and no other."""
    boundary, switches, _ = _declared_bot(cursor="usage-api")
    screen = await boundary.settings.limits()
    token = _drawn_row(screen, "Grok limits")
    boundary.callbacks.bind_pending(11, 1)

    state = boundary.callbacks.reread(token, owner_id=7, chat_id=11)
    await boundary._reply_for(state.action, state.entity_id, token=token, message_id=1)

    assert switches["cursor"].writes == ["off"]
    assert switches["claude"].writes == [] and switches["opencode"].writes == []


async def test_cursor_and_opencode_turn_on_with_one_press() -> None:
    """No switch asks first (DEC-169): the drawn row's press writes usage-api, once."""
    from remote_agents.adapters.agents.registry import provider_descriptors

    boundary, switches, _ = _declared_bot()
    specs = {str(d.profile_id): d.limits_source for d in provider_descriptors()}
    for number, (name, profile) in enumerate(
        (("cursor", "cursor-agent"), ("opencode", "opencode")), start=1
    ):
        spec = specs[profile]
        screen = await boundary.settings.limits()
        token = _drawn_row(screen, spec.title)
        boundary.callbacks.bind_pending(11, number)
        state = boundary.callbacks.reread(token, owner_id=7, chat_id=11)
        await boundary._reply_for(state.action, state.entity_id, token=token, message_id=number)
        assert switches[name].writes == ["usage-api"], name


async def test_a_message_sent_over_the_accounts_page_is_handled_as_any_other() -> None:
    """The bot takes no key (DEC-200): one typed at it is stored nowhere and answered nothing."""
    typed = "key-not-real-bot-000"
    account = KeyedAccount()
    chat = FakeChat()
    bot = build_private_bot(7, 11, backend=account.on(backend_for(sessions=_NoSessions())))
    await bot.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0]
    await bot.text(chat.message_update("Settings"), None)

    async def left_after(text: str) -> tuple[str, int]:
        await bot.text(chat.message_update(text), None)
        return anchor.text, len(chat.bot_messages)

    elsewhere = await left_after(typed)
    await bot.callback(chat.press(_button(anchor, "Usage limits")), None)
    page = anchor.text
    assert "Ollama Cloud" in page

    assert await left_after(typed) == (page, elsewhere[1])
    assert account.keys.sets == 0
    assert all(typed not in message.text for message in chat.bot_messages)


async def test_the_owner_sets_a_model_and_effort_through_the_chat(tmp_path) -> None:
    """Through the real config writer: the typed name and effort land in `config.toml`."""
    from settings_backend import whole_backend

    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.application.model_defaults import ModelDefaultSettings
    from remote_agents.config import read_model_default, write_config_key

    class _ConfigDefaults:
        def __init__(self, path) -> None:
            self.path = path

        async def read(self, profile_id) -> tuple[str | None, str | None]:
            return read_model_default(self.path, str(profile_id))

        async def write_model(self, profile_id, value: str) -> None:
            write_config_key(self.path, "models", str(profile_id), value)

        async def write_effort(self, profile_id, value: str) -> None:
            write_config_key(self.path, "efforts", str(profile_id), value)

    config = tmp_path / "config.toml"
    config.write_text('[paths]\ndev_root = "/tmp"\n\n[limits]\nmax_label_length = 40\n')
    settings = ModelDefaultSettings(
        _ConfigDefaults(config),
        declarations={
            d.profile_id: d.model_defaults
            for d in provider_descriptors()
            if d.model_defaults is not None
        },
        names={d.profile_id: d.name for d in provider_descriptors()},
    )
    boundary = build_private_bot(7, 11, backend=replace(whole_backend(), model_defaults=settings))
    chat = FakeChat()

    await boundary.settings_command(chat.message_update("/settings"), None)
    await boundary.callback(chat.press(_button(chat.content_messages[0], "Model and effort")), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(chat.press(_row(chat.messages[anchor], "Claude effort")), None)
    assert read_model_default(config, "claude")[1] == "low"

    await boundary.callback(chat.press(_row(chat.messages[anchor], "Claude model")), None)
    await boundary.text(chat.message_update("model-z"), None)
    assert read_model_default(config, "claude") == ("model-z", "low")
    assert "Claude model: model-z" in _labels(chat.messages[anchor])
    assert len(chat.content_messages) == 1, chat.transcript()
