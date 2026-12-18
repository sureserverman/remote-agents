"""Telegram machine settings, capability visibility, confirmation and saved-value contracts."""

import re
from dataclasses import replace
from html import escape as escape_html

import pytest
from backends import (
    FakeHostRemoteControl,
    SessionUseCaseDouble,
    backend_for,
    declared_limits,
    declared_remote_defaults,
)
from fake_telegram import FakeChat

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import (
    PrivateBotBoundary,
    build_private_bot,
    owner_commands,
    unmarked,
)
from remote_agents.application.host_remote_control import (
    HOST_REMOTE_CONTROL_LABELS,
    HOST_REMOTE_CONTROL_TITLE,
)
from remote_agents.application.remote_control_default import (
    REMOTE_CONTROL_DEFAULT_LABELS,
    REMOTE_CONTROL_DEFAULT_TITLE,
    next_remote_control_default,
)
from remote_agents.domain.remote_control import (
    HostConnection,
    RemoteControlDefault,
    RemoteControlState,
)

OWNER = 7
CHAT = 11


class FakeClaudeDefault:
    """A scripted `ports.remote_control_default.RemoteControlDefaultPort`.

    Shaped like the port rather than like the Claude adapter beneath it, because that is what
    `Backend.claude_remote_control_default` carries and all a surface may assume. It keeps the
    port's two observable contracts -- a read answers a state and never raises, a write lands
    where the next read will see it -- so a screen exercising this fake exercises the real
    shape, and it records its calls in order so a test can tell a read from a write.
    """

    def __init__(
        self,
        value: RemoteControlDefault = RemoteControlDefault.PROVIDER_DEFAULT,
        *,
        refuse: bool = False,
    ) -> None:
        self.value = value
        self.calls: list[str] = []
        #: Accept a write and store nothing -- what the real port does when `_detected_style`
        #: refuses a settings file it cannot reproduce byte-for-byte. The contract forbids
        #: raising, so a refusal is invisible except by reading back.
        self.refuse = refuse

    async def read(self) -> RemoteControlDefault:
        self.calls.append("read")
        return self.value

    async def write(self, value: RemoteControlDefault) -> None:
        self.calls.append(f"write:{value.value}")
        if self.refuse:
            return
        self.value = value


class _NoSessions(SessionUseCaseDouble):
    """A host with nothing running: this screen is about the machine, not about a session."""

    async def list_sessions(self) -> list[object]:
        return []

    async def refresh_readiness(self) -> None:
        return None


def _bot(claude: object | None, codex: object | None) -> PrivateBotBoundary:
    """A boundary wired with exactly the two capabilities this screen renders.

    `claude_remote_control_default` arrives through `replace` rather than through
    `backend_for`. That was once because the helper had no parameter for it and editing shared
    support belonged to another task; since 2026-09-15 it has one, and this call is simply not
    worth rewriting -- a field set on the frozen dataclass afterwards is the same composition
    either way. New call sites should prefer the parameter.
    """
    bot = build_private_bot(
        OWNER, CHAT, backend=backend_for(sessions=_NoSessions(), host_remote_control=codex)
    )
    bot.backend = replace(
        bot.backend, remote_control_defaults=declared_remote_defaults(claude=claude)
    )
    return bot


def _labels(screen) -> list[str]:
    return [unmarked(unpadded(button.text)) for row in screen.keyboard for button in row]


def _rows(screen) -> list[list[str]]:
    return [[unmarked(unpadded(button.text)) for button in row] for row in screen.keyboard]


def _row_label(screen, title: str) -> str:
    for label in _labels(screen):
        if label.startswith(title):
            return label
    raise AssertionError(f"no {title!r} row among {_labels(screen)}")


def _token(screen, label: str) -> str:
    for row in screen.keyboard:
        for button in row:
            if unmarked(unpadded(button.text)) == label:
                return button.callback_data
    raise AssertionError(f"no {label!r} button among {_labels(screen)}")


async def _press_claude(bot: PrivateBotBoundary, screen) -> dict[str, object]:
    """One whole owner press of the Claude row, token and all.

    Driven through the registry rather than by calling the reply builder with an invented
    token, because the token *is* the idempotency key here: a press that acted on a key the
    screen never minted would pass a test and still let a redelivered callback advance the
    cycle twice.
    """
    token = _token(screen, _row_label(screen, REMOTE_CONTROL_DEFAULT_TITLE))
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None and state.action == "settings.claude"
    return await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)


def test_the_menu_lists_settings_on_every_host() -> None:
    """Unconditional, unlike `/remote`, and the asymmetry is the point.

    `/remote` is listed only where a provider declared the host capability, because an entry
    whose only possible answer is "no" is worse than no entry. This screen always has an
    answer: it carries a row per provider and one for the limits source, and states the
    absence of any of them in words, so
    the menu entry is never a dead end even on a host that wired neither.
    """
    listed = [command.command for command in owner_commands(backend_for())]

    assert "settings" in listed, listed
    assert "remote" not in listed, "the host toggle stays conditional"


async def test_help_names_the_settings_screen_where_a_row_is_wired() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    wired = _bot(FakeClaudeDefault(), None)
    bare = _bot(None, None)

    await wired.help_command(chat.message_update("/help"), None)
    await bare.help_command(chat.message_update("/help"), None)
    spoken, quiet = (message.text for message in chat.content_messages[:2])

    assert "Settings" in spoken, spoken
    assert "/settings" in quiet and "No editable settings" in quiet


async def test_both_rows_read_the_value_they_currently_have() -> None:
    claude = FakeClaudeDefault(RemoteControlDefault.OFF)
    codex = FakeHostRemoteControl(HostConnection.CONNECTED)

    screen = await _bot(claude, codex).settings.remote()

    assert _row_label(screen, REMOTE_CONTROL_DEFAULT_TITLE) == (
        f"{REMOTE_CONTROL_DEFAULT_TITLE}: {REMOTE_CONTROL_DEFAULT_LABELS[RemoteControlDefault.OFF]}"
    )
    assert _row_label(screen, HOST_REMOTE_CONTROL_TITLE) == f"{HOST_REMOTE_CONTROL_TITLE}: on"
    assert claude.calls == ["read"], "drawing the screen reads; it must not write"
    assert codex.calls == ["status"], "and it asks the daemon nothing else"


@pytest.mark.parametrize(
    "current",
    list(RemoteControlDefault),
    ids=lambda state: state.value,
)
async def test_the_claude_row_renders_every_state_in_the_shared_words(current) -> None:
    """Three states, three labels, and all three taken from `application` (DEC-007).

    Parametrised over the enum rather than over a list written here, so a fourth state cannot
    be added to the domain and silently render as nothing on this screen.
    """
    screen = await _bot(FakeClaudeDefault(current), None).settings.remote()

    assert _row_label(screen, REMOTE_CONTROL_DEFAULT_TITLE).endswith(
        REMOTE_CONTROL_DEFAULT_LABELS[current]
    )


async def test_pressing_the_claude_row_writes_the_next_state_and_reads_it_back() -> None:
    """The press advances by one, and the screen that comes back has *read* the result.

    Both halves matter. A press that wrote the next state and then rendered the value it had
    just computed would look identical on screen and be a claim rather than a reading -- and
    this setting has a second writer by design (the TUI's Settings screen), so the only
    honest row is one that asked the file again.
    """
    claude = FakeClaudeDefault(RemoteControlDefault.ON)
    bot = _bot(claude, None)
    screen = await bot.settings.remote()

    result = await _press_claude(bot, screen)

    advanced = next_remote_control_default(RemoteControlDefault.ON)
    assert claude.value is advanced
    assert claude.calls == ["read", "read", f"write:{advanced.value}", "read"], claude.calls
    labels = [
        unmarked(unpadded(button.text))
        for row in result["reply_markup"].inline_keyboard
        for button in row
    ]
    assert f"{REMOTE_CONTROL_DEFAULT_TITLE}: {REMOTE_CONTROL_DEFAULT_LABELS[advanced]}" in labels


async def test_three_presses_return_the_setting_to_where_it_started() -> None:
    """The property that makes one row enough for three states (DEC-032 keeps it one wide)."""
    claude = FakeClaudeDefault(RemoteControlDefault.ON)
    bot = _bot(claude, None)
    seen = [claude.value]

    for _ in range(3):
        await _press_claude(bot, await bot.settings.remote())
        seen.append(claude.value)

    assert seen[-1] is RemoteControlDefault.ON, seen
    assert set(seen) == set(RemoteControlDefault), f"a press that skipped a state: {seen}"


async def test_every_claude_press_mints_its_own_idempotency_key() -> None:
    """A redelivered callback must not advance the cycle twice.

    The registry is what refuses the second delivery, so this asserts the press actually
    claims its token -- a press that never claimed would be indistinguishable here until a
    duplicate update arrived in production and moved the setting the owner was looking at.
    """
    claude = FakeClaudeDefault(RemoteControlDefault.ON)
    bot = _bot(claude, None)
    screen = await bot.settings.remote()
    label = _row_label(screen, REMOTE_CONTROL_DEFAULT_TITLE)
    token = _token(screen, label)
    bot.callbacks.bind_pending(CHAT, 1)
    await bot._reply_for("settings.claude", "claude", token=token, message_id=1)
    after_first = claude.value

    replay = await bot._reply_for("settings.claude", "claude", token=token, message_id=1)

    assert "already run" in replay["text"], replay["text"]
    assert claude.value is after_first, "the redelivery moved the setting a second time"


async def test_the_codex_row_reaches_the_daemon_and_leaves_claude_alone() -> None:
    """The Codex row delegates to the screen that already owns this subject.

    Its press opens `_host_remote_screen`, whose directions and confirmation are the shipped
    ones -- minting a second set here is exactly what DEC-071 forbids, because the two
    subjects are siblings and a shared vocabulary would let one screen's word mean the
    other's fact. So the journey under test is the whole one: the row, the direction, the
    confirmation, and what the daemon was finally asked.
    """
    claude = FakeClaudeDefault(RemoteControlDefault.ON)
    codex = FakeHostRemoteControl(HostConnection.DISABLED)
    bot = _bot(claude, codex)
    settings = await bot.settings.remote()
    claude_calls_before = list(claude.calls)

    bot.callbacks.bind_pending(CHAT, 1)
    row = bot.callbacks.resolve(
        _token(settings, _row_label(settings, HOST_REMOTE_CONTROL_TITLE)),
        owner_id=OWNER,
        chat_id=CHAT,
        message_id=1,
    )
    assert row is not None
    host = await bot._reply_for(row.action, row.entity_id, token="", message_id=1)
    directions = [
        (unmarked(unpadded(button.text)), button.callback_data)
        for host_row in host["reply_markup"].inline_keyboard
        for button in host_row
    ]
    on = HOST_REMOTE_CONTROL_LABELS[RemoteControlState.ACTIVE]
    direction_token = next(data for label, data in directions if label == on)
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(direction_token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None and state.action == "host.remote"
    confirmation = await bot.settings._host_remote_control_confirm_reply(state.entity_id)
    bot.callbacks.bind_pending(CHAT, 1)
    await bot.settings._host_remote_control_act_reply(state.entity_id, _token(confirmation, on), 1)

    assert HOST_REMOTE_CONTROL_TITLE in host["text"], "the row led to the host's own screen"
    assert codex.calls == ["status", "status", "set_state:active", "status"], codex.calls
    assert codex.connection is HostConnection.CONNECTED
    assert claude.calls == claude_calls_before, "the Codex journey touched Claude's setting"
    assert claude.value is RemoteControlDefault.ON


async def test_a_host_that_declared_no_stored_default_draws_no_row_for_one() -> None:
    """ARCH-10: the rows are what the verticals declare and composition wires, and composition
    wires every declaration. So an empty `remote_control_defaults` is a host where no provider
    has a stored default -- as Codex has never had one -- and the screen draws no row and no
    "unavailable" line for it. The host row, a capability of its own, is unaffected.
    """
    screen = await _bot(None, FakeHostRemoteControl(HostConnection.DISABLED)).settings.remote()

    assert REMOTE_CONTROL_DEFAULT_TITLE not in screen.text, screen.text
    assert not any(label.startswith(REMOTE_CONTROL_DEFAULT_TITLE) for label in _labels(screen)), (
        _labels(screen)
    )
    assert any(label.startswith(HOST_REMOTE_CONTROL_TITLE) for label in _labels(screen)), (
        "the other row is unaffected by its sibling's absence"
    )


async def test_a_composition_with_no_codex_control_says_so_rather_than_hiding_the_row() -> None:
    screen = await _bot(FakeClaudeDefault(), None).settings.remote()

    assert f"{HOST_REMOTE_CONTROL_TITLE} is unavailable." in screen.text, screen.text
    assert not any(label.startswith(HOST_REMOTE_CONTROL_TITLE) for label in _labels(screen))
    assert any(label.startswith(REMOTE_CONTROL_DEFAULT_TITLE) for label in _labels(screen))


async def test_a_host_that_wired_neither_row_still_draws_a_screen() -> None:
    screen = await _bot(None, None).settings.remote()

    assert REMOTE_CONTROL_DEFAULT_TITLE not in screen.text
    assert f"{HOST_REMOTE_CONTROL_TITLE} is unavailable." in screen.text


@pytest.mark.parametrize("current", list(RemoteControlDefault), ids=lambda state: state.value)
@pytest.mark.parametrize("connection", list(HostConnection), ids=lambda c: c.value)
async def test_no_row_label_spells_two_states_at_once(current, connection) -> None:
    """`on|off` tells the owner the pair, not which one they are in.

    Checked as whole words over every combination the two providers can be in, which is where
    this would actually go wrong: a row that rendered its options instead of its value reads
    as a control whose position is unknown, and `PROVIDER_DEFAULT` worded as an off would
    state the opposite of what a launched pane does (acceptance section 8).
    """
    screen = await _bot(
        FakeClaudeDefault(current), FakeHostRemoteControl(connection)
    ).settings.remote()

    for label in _labels(screen):
        words = set(re.findall(r"\b(?:on|off)\b", label))
        assert len(words) <= 1, f"{label!r} states {sorted(words)} at once"
    if current is RemoteControlDefault.PROVIDER_DEFAULT:
        assert "off" not in _row_label(screen, REMOTE_CONTROL_DEFAULT_TITLE), (
            "an unset setting resolves to the account default, which measured *on* -- so this "
            "row must say whose decision it is and never any form of off"
        )


async def test_the_remote_control_page_closes_with_back_and_the_navigation_bar() -> None:
    """DEC-032: one bar, one choke point, appended by `_message` and never by a screen."""
    screen = await _bot(
        FakeClaudeDefault(), FakeHostRemoteControl(HostConnection.DISABLED)
    ).settings.remote()

    rows = _rows(screen)
    assert rows[-1] == ["‹ Back to Settings"]
    assert all(len(row) == 1 for row in rows), f"every row is one answer wide: {rows}"


async def test_a_refused_write_says_so_rather_than_redrawing_an_unchanged_row() -> None:
    """A port that accepts a write and stores nothing -- the real refusal, exactly.

    **The bot reported nothing at all before this.** `write` cannot raise by contract, so a
    `~/.claude/settings.json` whose formatting `_detected_style` cannot reproduce byte-for-byte is
    refused with one `logging.warning` in the service journal. The press then redrew a row showing
    the unchanged value, which to the owner is a button that does not work -- and the terminal's
    half of the same row had the same hole. Found by the Stage 3 gate's adversarial review.

    The keyboard must survive the refusal: a message that replaced the screen with a bare sentence
    would leave the owner with no way back and no way to try again.
    """
    claude = FakeClaudeDefault(RemoteControlDefault.ON, refuse=True)
    bot = _bot(claude, None)
    screen = await bot.settings.remote()

    result = await _press_claude(bot, screen)

    refused = next_remote_control_default(RemoteControlDefault.ON)
    assert claude.calls == ["read", "read", f"write:{refused.value}", "read"], claude.calls
    assert claude.value is RemoteControlDefault.ON, "the fake refused, so the state is unchanged"
    text = str(result["text"])
    assert "could not be changed" in text, text
    assert REMOTE_CONTROL_DEFAULT_LABELS[RemoteControlDefault.ON] in text, (
        "the owner is told what it still is, not only that the press failed"
    )
    labels = [
        unmarked(unpadded(button.text))
        for row in result["reply_markup"].inline_keyboard
        for button in row
    ]
    unchanged = REMOTE_CONTROL_DEFAULT_LABELS[RemoteControlDefault.ON]
    assert f"{REMOTE_CONTROL_DEFAULT_TITLE}: {unchanged}" in labels


# --- The third row: where Claude's limits are read from ---------------------------------------


class FakeLimitsSource:
    """A scripted `ports.limits_source.LimitsSourcePort`, shaped like the port and not the
    config writer beneath it. `refuse` is the shape that matters: `write_limits_key` declines
    several files an owner can hand-edit and its contract forbids raising to say so."""

    def __init__(self, value: str = "status-line", *, refuse: bool = False) -> None:
        self.value = value
        self.calls: list[str] = []
        self.refuse = refuse

    async def read(self) -> str:
        self.calls.append("read")
        return self.value

    async def write(self, value: str) -> None:
        self.calls.append(f"write:{value}")
        if self.refuse:
            return
        self.value = value


def _bot_with_limits_source(
    claude: object | None, codex: object | None, source: object | None
) -> PrivateBotBoundary:
    bot = _bot(claude, codex)
    bot.backend = replace(bot.backend, limits_sources=declared_limits(claude=source))
    return bot


async def _press_limits_source(bot: PrivateBotBoundary, screen) -> dict[str, object]:
    """One whole owner press of the limits-source row, token and all -- driven through the
    registry, because the token *is* the idempotency key."""
    from remote_agents.application.limits_source import LIMITS_SOURCE_TITLE

    token = _token(screen, _row_label(screen, LIMITS_SOURCE_TITLE))
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None and state.action == "settings.limits_source"
    return await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)


async def test_the_root_lists_only_available_groups_without_reading_their_ports() -> None:
    source = FakeLimitsSource()
    claude = FakeClaudeDefault()
    host = FakeHostRemoteControl(HostConnection.CONNECTED)
    bot = _bot_with_limits_source(claude, host, source)
    screen = bot.settings.root()
    assert [row[0] for row in _rows(screen)] == ["Remote Control", "Usage limits"]
    assert "Recovery is unavailable." in screen.text
    assert source.calls == claude.calls == host.calls == []
    await bot.settings.limits()
    assert source.calls == ["read"]
    assert claude.calls == host.calls == []


async def test_the_limits_source_row_reads_the_value_it_currently_has() -> None:
    from remote_agents.application.limits_source import LIMITS_SOURCE_LABELS, LIMITS_SOURCE_TITLE

    source = FakeLimitsSource("usage-api")

    screen = await _bot_with_limits_source(None, None, source).settings.limits()

    assert _row_label(screen, LIMITS_SOURCE_TITLE) == (
        f"{LIMITS_SOURCE_TITLE}: {LIMITS_SOURCE_LABELS['usage-api']}"
    )
    assert source.calls == ["read"], "drawing the screen reads; it must not write"


async def test_pressing_the_limits_source_row_advances_by_one_and_reads_it_back() -> None:
    from remote_agents.application.limits_source import LIMITS_SOURCE_LABELS, LIMITS_SOURCE_TITLE

    source = FakeLimitsSource("status-line")
    bot = _bot_with_limits_source(None, None, source)
    screen = await bot.settings.limits()

    result = await _press_limits_source(bot, screen)

    assert source.value == "usage-api"
    assert source.calls == ["read", "read", "write:usage-api", "read"], source.calls
    labels = [
        unmarked(unpadded(button.text))
        for row in result["reply_markup"].inline_keyboard
        for button in row
    ]
    assert f"{LIMITS_SOURCE_TITLE}: {LIMITS_SOURCE_LABELS['usage-api']}" in labels


async def test_two_presses_return_the_limits_source_to_where_it_started() -> None:
    source = FakeLimitsSource("status-line")
    bot = _bot_with_limits_source(None, None, source)

    for _ in range(2):
        screen = await bot.settings.limits()
        await _press_limits_source(bot, screen)

    assert source.value == "status-line"


async def test_a_redelivered_limits_source_callback_does_not_advance_twice() -> None:
    """`mutation=True`: the press writes, so a Telegram retry of the same callback must be
    answered with "already run" rather than with a second step round the cycle."""
    from remote_agents.application.limits_source import LIMITS_SOURCE_TITLE

    source = FakeLimitsSource("status-line")
    bot = _bot_with_limits_source(None, None, source)
    screen = await bot.settings.limits()
    token = _token(screen, _row_label(screen, LIMITS_SOURCE_TITLE))
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None

    await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)
    again = await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)

    assert source.value == "usage-api", "the first press landed"
    assert "already run" in str(again["text"]), again["text"]


async def test_a_refused_limits_source_write_says_so_rather_than_redrawing_an_unchanged_row() -> (
    None
):
    from remote_agents.application.limits_source import LIMITS_SOURCE_LABELS, LIMITS_SOURCE_TITLE

    source = FakeLimitsSource("status-line", refuse=True)
    bot = _bot_with_limits_source(None, None, source)
    screen = await bot.settings.limits()

    result = await _press_limits_source(bot, screen)

    assert source.value == "status-line"
    said = str(result["text"])
    assert LIMITS_SOURCE_TITLE in said, said
    assert "still" in said, said
    assert LIMITS_SOURCE_LABELS["status-line"] in said, said


async def test_a_host_that_declared_no_limits_switch_draws_no_row_for_one() -> None:
    """ARCH-10: an empty `limits_sources` is a host where no provider declares a switch, as
    Codex never has; the group draws no row and no "unavailable" line for it."""
    from remote_agents.application.limits_source import LIMITS_SOURCE_TITLE

    screen = await _bot_with_limits_source(FakeClaudeDefault(), None, None).settings.limits()

    assert LIMITS_SOURCE_TITLE not in screen.text
    assert not any(label.startswith(LIMITS_SOURCE_TITLE) for label in _labels(screen))


async def test_the_bot_settings_screen_carries_no_terminal_preference() -> None:
    """Theme and project order are the terminal's alone -- the bot has one order by decision,
    and a phone has no theme this project chooses.

    Asserted as the absence of the rows and of the words on the screen, rather than by grepping
    `service.py` for "theme": the plan's gate check does grep, and a source sweep for a common
    English word goes red the day somebody writes a comment about it. What is actually meant is
    that the screen does not offer them, so that is what is checked."""
    from remote_agents.adapters.tui import preferences

    screen = await _bot_with_limits_source(
        FakeClaudeDefault(), FakeHostRemoteControl(HostConnection.CONNECTED), FakeLimitsSource()
    ).settings.limits()

    for word in (preferences.THEME_TITLE, preferences.PROJECT_ORDER_TITLE):
        assert all(word not in label for label in _labels(screen)), _labels(screen)
        assert word not in screen.text


def test_every_button_mark_this_surface_defines_is_one_unmarked_can_take_off() -> None:
    """The set `unmarked` knows was maintained by hand, and this task's new mark was missed.

    Found the ordinary way -- the limits-source row rendered correctly and every test that
    reads a label failed, because `_row_label` compares against a label whose mark is still
    attached. The fix is not "add 📊 to the set": it is to stop the set being a list somebody
    has to remember. Anything decoding a button goes through `unmarked`, so a mark it does not
    know is a label no caller can match, and that is a property over *every* mark rather than a
    fact about this one.

    Swept from the module's own `_*_EMOJI` constants, so a seventh mark added without being
    registered fails here rather than in whichever screen's test happens to read a label first.
    """
    from remote_agents.adapters.telegram import labels

    marks = {
        value
        for name, value in vars(labels).items()
        if name.endswith("_EMOJI") and isinstance(value, str)
    }
    marks |= set(labels._ACTION_EMOJI.values())

    unregistered = sorted(mark for mark in marks if unmarked(f"{mark} Label") != "Label")

    assert not unregistered, (
        "these marks are put on buttons but `unmarked` cannot take them off, so any caller "
        f"decoding such a button matches nothing: {unregistered}"
    )


async def test_help_names_the_settings_screen_for_a_host_that_wired_only_the_limits_source() -> (
    None
):
    """`/help` is where the composition describes what it can actually do, so its gate must
    name every row the screen can draw -- and Task 1.4 added a third row without widening it.

    Found by sweeping this stage's prose for stale row counts rather than by a failing test:
    the gate read "Claude's default or the Codex daemon", so a host wiring only the limits
    source drew the row on `/settings` and advertised nothing in `/help`. That is the exact
    dead-end asymmetry the menu's own docstring argues against, arrived at from the other side.
    """
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    only_limits = _bot_with_limits_source(None, None, FakeLimitsSource())

    await only_limits.help_command(chat.message_update("/help"), None)

    said = chat.content_messages[0].text
    assert "Settings" in said, said


async def test_help_says_the_screen_holds_more_than_remote_control() -> None:
    """The sentence names what the screen is for, and since Task 1.4 that is two subjects."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    bot = _bot_with_limits_source(FakeClaudeDefault(), None, FakeLimitsSource())

    await bot.help_command(chat.message_update("/help"), None)

    said = chat.content_messages[0].text
    assert "limits" in said.lower(), said


# --- The resume-after-limit row ---------------------------------------------------------------


class FakeResumeSetting:
    """A scripted `ports.resume_setting.ResumeSettingPort`; `refuse` drops the write silently."""

    def __init__(self, value: bool = True, *, refuse: bool = False) -> None:
        self.value = value
        self.calls: list[str] = []
        self.refuse = refuse

    async def read(self) -> bool:
        self.calls.append("read")
        return self.value

    async def write(self, value: bool) -> None:
        self.calls.append(f"write:{value}")
        if not self.refuse:
            self.value = value


def _bot_with_resume(setting: object | None) -> PrivateBotBoundary:
    bot = _bot(None, None)
    bot.backend = replace(bot.backend, resume_after_limit=setting)
    return bot


async def _press_resume(bot: PrivateBotBoundary, screen) -> dict[str, object]:
    from remote_agents.application.resume_setting import RESUME_TITLE

    token = _token(screen, _row_label(screen, RESUME_TITLE))
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None and state.action == "settings.resume_after_limit"
    return await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)


async def test_the_resume_row_reads_on_by_default() -> None:
    from remote_agents.application.resume_setting import RESUME_LABELS, RESUME_TITLE

    setting = FakeResumeSetting()

    screen = await _bot_with_resume(setting).settings.recovery()

    assert _row_label(screen, RESUME_TITLE) == f"{RESUME_TITLE}: {RESUME_LABELS[True]}"
    assert setting.calls == ["read"], "drawing the screen reads; it must not write"


async def test_pressing_the_resume_row_flips_it_and_reads_it_back() -> None:
    from remote_agents.application.resume_setting import RESUME_LABELS, RESUME_TITLE

    setting = FakeResumeSetting(True)
    bot = _bot_with_resume(setting)
    screen = await bot.settings.recovery()

    result = await _press_resume(bot, screen)

    assert setting.value is False
    assert setting.calls == ["read", "read", "write:False", "read"], setting.calls
    labels = [
        unmarked(unpadded(button.text))
        for row in result["reply_markup"].inline_keyboard
        for button in row
    ]
    assert f"{RESUME_TITLE}: {RESUME_LABELS[False]}" in labels


async def test_a_redelivered_resume_callback_does_not_flip_twice() -> None:
    from remote_agents.application.resume_setting import RESUME_TITLE

    setting = FakeResumeSetting(True)
    bot = _bot_with_resume(setting)
    screen = await bot.settings.recovery()
    token = _token(screen, _row_label(screen, RESUME_TITLE))
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None

    await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)
    again = await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)

    assert setting.value is False, "the first press landed and the retry did not undo it"
    assert "already run" in str(again["text"]), again["text"]


async def test_a_refused_resume_write_says_so() -> None:
    from remote_agents.application.resume_setting import RESUME_LABELS, RESUME_TITLE

    setting = FakeResumeSetting(True, refuse=True)
    bot = _bot_with_resume(setting)
    screen = await bot.settings.recovery()

    result = await _press_resume(bot, screen)

    said = str(result["text"])
    assert RESUME_TITLE in said and "still" in said, said
    assert RESUME_LABELS[True] in said, said


async def test_a_composition_with_no_resume_setting_says_so_rather_than_hiding_the_row() -> None:
    from remote_agents.application.resume_setting import RESUME_TITLE

    screen = await _bot_with_resume(None).settings.recovery()

    assert f"{RESUME_TITLE} is unavailable." in screen.text, screen.text
    assert not any(label.startswith(RESUME_TITLE) for label in _labels(screen))


# --- The Cursor limits row --------------------------------------------------------------------


def _bot_with_cursor_limits(source: object | None) -> PrivateBotBoundary:
    bot = _bot(None, None)
    bot.backend = replace(bot.backend, limits_sources=declared_limits(cursor_agent=source))
    return bot


class _Screen:
    """A reply's keyboard, in the shape `_labels` and `_token` read a rendered screen in."""

    def __init__(self, reply: dict[str, object]) -> None:
        self.text = str(reply["text"])
        self.keyboard = reply["reply_markup"].inline_keyboard  # type: ignore[attr-defined]


async def _press(bot: PrivateBotBoundary, screen, label: str, action: str) -> dict[str, object]:
    """One whole owner press of the button carrying `label`, through the token registry."""
    token = _token(screen, label)
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None and state.action == action, state
    return await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)


async def test_the_cursor_limits_row_reads_off_by_default() -> None:
    from remote_agents.application.limits_source import (
        CURSOR_LIMITS_SOURCE_LABELS,
        CURSOR_LIMITS_SOURCE_TITLE,
    )

    source = FakeLimitsSource("off")

    screen = await _bot_with_cursor_limits(source).settings.limits()

    assert _row_label(screen, CURSOR_LIMITS_SOURCE_TITLE) == (
        f"{CURSOR_LIMITS_SOURCE_TITLE}: {CURSOR_LIMITS_SOURCE_LABELS['off']}"
    )
    assert source.calls == ["read"], "drawing the screen reads; it must not write"


async def test_pressing_the_cursor_limits_row_while_off_asks_and_writes_nothing() -> None:
    """The question names the outbound call and the local login token, before anything lands."""
    from remote_agents.application.limits_source import (
        CURSOR_LIMITS_CONFIRM_LABEL,
        CURSOR_LIMITS_SOURCE_TITLE,
    )

    source = FakeLimitsSource("off")
    bot = _bot_with_cursor_limits(source)
    screen = await bot.settings.limits()

    asked = await _press(
        bot, screen, _row_label(screen, CURSOR_LIMITS_SOURCE_TITLE), "settings.cursor_limits.ask"
    )

    said = str(asked["text"])
    assert "login token" in said and "Cursor CLI" in said, said
    assert "Cursor&#x27;s server" in said or "Cursor's server" in said, said
    # The confirm row, then Cancel, above the fixed navigation bar.
    assert _labels(_Screen(asked))[:2] == [CURSOR_LIMITS_CONFIRM_LABEL, "Cancel"]
    assert not [call for call in source.calls if call.startswith("write")], source.calls
    assert source.value == "off"


async def test_confirming_cursor_limits_writes_usage_api_and_reads_it_back() -> None:
    from remote_agents.application.limits_source import (
        CURSOR_LIMITS_CONFIRM_LABEL,
        CURSOR_LIMITS_SOURCE_LABELS,
        CURSOR_LIMITS_SOURCE_TITLE,
    )

    source = FakeLimitsSource("off")
    bot = _bot_with_cursor_limits(source)
    screen = await bot.settings.limits()
    asked = await _press(
        bot, screen, _row_label(screen, CURSOR_LIMITS_SOURCE_TITLE), "settings.cursor_limits.ask"
    )
    source.calls.clear()

    result = await _press(
        bot, _Screen(asked), CURSOR_LIMITS_CONFIRM_LABEL, "settings.cursor_limits.set"
    )

    assert source.value == "usage-api"
    assert source.calls[:2] == ["write:usage-api", "read"], source.calls
    assert f"{CURSOR_LIMITS_SOURCE_TITLE}: {CURSOR_LIMITS_SOURCE_LABELS['usage-api']}" in _labels(
        _Screen(result)
    )


async def test_a_redelivered_cursor_limits_confirmation_does_not_run_twice() -> None:
    from remote_agents.application.limits_source import (
        CURSOR_LIMITS_CONFIRM_LABEL,
        CURSOR_LIMITS_SOURCE_TITLE,
    )

    source = FakeLimitsSource("off")
    bot = _bot_with_cursor_limits(source)
    screen = await bot.settings.limits()
    asked = _Screen(
        await _press(
            bot,
            screen,
            _row_label(screen, CURSOR_LIMITS_SOURCE_TITLE),
            "settings.cursor_limits.ask",
        )
    )
    token = _token(asked, CURSOR_LIMITS_CONFIRM_LABEL)
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None

    await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)
    again = await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)

    assert source.calls.count("write:usage-api") == 1
    assert "already run" in str(again["text"]), again["text"]


async def test_cancelling_the_cursor_limits_question_returns_to_usage_limits_unchanged() -> None:
    from remote_agents.application.limits_source import (
        CURSOR_LIMITS_SOURCE_LABELS,
        CURSOR_LIMITS_SOURCE_TITLE,
    )

    source = FakeLimitsSource("off")
    bot = _bot_with_cursor_limits(source)
    screen = await bot.settings.limits()
    asked = await _press(
        bot, screen, _row_label(screen, CURSOR_LIMITS_SOURCE_TITLE), "settings.cursor_limits.ask"
    )

    back = await _press(bot, _Screen(asked), "Cancel", "settings.section")

    assert source.value == "off"
    assert not [call for call in source.calls if call.startswith("write")]
    assert f"{CURSOR_LIMITS_SOURCE_TITLE}: {CURSOR_LIMITS_SOURCE_LABELS['off']}" in _labels(
        _Screen(back)
    )


async def test_turning_cursor_limits_off_is_one_press_and_asks_nothing() -> None:
    from remote_agents.application.limits_source import (
        CURSOR_LIMITS_SOURCE_LABELS,
        CURSOR_LIMITS_SOURCE_TITLE,
    )

    source = FakeLimitsSource("usage-api")
    bot = _bot_with_cursor_limits(source)
    screen = await bot.settings.limits()

    result = await _press(
        bot, screen, _row_label(screen, CURSOR_LIMITS_SOURCE_TITLE), "settings.cursor_limits.set"
    )

    assert source.value == "off"
    assert f"{CURSOR_LIMITS_SOURCE_TITLE}: {CURSOR_LIMITS_SOURCE_LABELS['off']}" in _labels(
        _Screen(result)
    )


async def test_a_cursor_limits_press_carries_its_direction_and_never_toggles() -> None:
    """A token outlives its screen (DEC-011). A stale "turn off" pressed after the terminal
    already turned it off writes off again; it never turns the credential read on."""
    from remote_agents.application.limits_source import CURSOR_LIMITS_SOURCE_TITLE

    source = FakeLimitsSource("usage-api")
    bot = _bot_with_cursor_limits(source)
    screen = await bot.settings.limits()
    source.value = "off"  # the terminal's Settings screen got there first

    await _press(
        bot, screen, _row_label(screen, CURSOR_LIMITS_SOURCE_TITLE), "settings.cursor_limits.set"
    )

    assert source.value == "off"
    assert "write:usage-api" not in source.calls


async def test_a_cursor_limits_direction_outside_the_set_writes_nothing() -> None:
    source = FakeLimitsSource("off")
    bot = _bot_with_cursor_limits(source)
    token = bot._callback("settings.cursor_limits.set", "carrier-pigeon", mutation=True)
    bot.callbacks.bind_pending(CHAT, 1)

    reply = await bot._reply_for(
        "settings.cursor_limits.set", "carrier-pigeon", token=token, message_id=1
    )

    assert not [call for call in source.calls if call.startswith("write")]
    assert "incomplete" in str(reply["text"])


async def test_a_refused_cursor_limits_write_says_so() -> None:
    from remote_agents.application.limits_source import (
        CURSOR_LIMITS_SOURCE_LABELS,
        CURSOR_LIMITS_SOURCE_TITLE,
    )

    source = FakeLimitsSource("usage-api", refuse=True)
    bot = _bot_with_cursor_limits(source)
    screen = await bot.settings.limits()

    result = await _press(
        bot, screen, _row_label(screen, CURSOR_LIMITS_SOURCE_TITLE), "settings.cursor_limits.set"
    )

    said = str(result["text"])
    assert CURSOR_LIMITS_SOURCE_TITLE in said and "still" in said, said
    assert escape_html(CURSOR_LIMITS_SOURCE_LABELS["usage-api"]) in said, said


async def test_a_host_with_no_cursor_switch_draws_no_row_for_it() -> None:
    from remote_agents.application.limits_source import CURSOR_LIMITS_SOURCE_TITLE

    screen = await _bot_with_cursor_limits(None).settings.limits()

    assert all(not label.startswith(CURSOR_LIMITS_SOURCE_TITLE) for label in _labels(screen))
    assert CURSOR_LIMITS_SOURCE_TITLE not in screen.text


async def test_help_names_the_settings_screen_for_a_host_that_wired_only_cursor_limits() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    only_cursor = _bot_with_cursor_limits(FakeLimitsSource("off"))

    await only_cursor.help_command(chat.message_update("/help"), None)

    assert "Settings" in chat.content_messages[0].text


# --- The OpenCode limits row ------------------------------------------------------------------


def _bot_with_opencode_limits(source: object | None) -> PrivateBotBoundary:
    bot = _bot(None, None)
    bot.backend = replace(bot.backend, limits_sources=declared_limits(opencode=source))
    return bot


async def test_opencode_limits_asks_before_turning_on_and_reads_usage_api_back() -> None:
    from remote_agents.application.limits_source import (
        OPENCODE_LIMITS_CONFIRM_LABEL,
        OPENCODE_LIMITS_SOURCE_LABELS,
        OPENCODE_LIMITS_SOURCE_TITLE,
    )

    source = FakeLimitsSource("off")
    bot = _bot_with_opencode_limits(source)
    screen = await bot.settings.limits()
    assert _row_label(screen, OPENCODE_LIMITS_SOURCE_TITLE) == (
        f"{OPENCODE_LIMITS_SOURCE_TITLE}: {OPENCODE_LIMITS_SOURCE_LABELS['off']}"
    )

    asked = await _press(
        bot,
        screen,
        _row_label(screen, OPENCODE_LIMITS_SOURCE_TITLE),
        "settings.opencode_limits.ask",
    )
    said = str(asked["text"])
    assert "running OpenCode shared service" in said and "Console workspace login" in said
    assert _labels(_Screen(asked))[:2] == [OPENCODE_LIMITS_CONFIRM_LABEL, "Cancel"]
    assert source.value == "off"
    source.calls.clear()

    result = await _press(
        bot, _Screen(asked), OPENCODE_LIMITS_CONFIRM_LABEL, "settings.opencode_limits.set"
    )
    assert source.value == "usage-api"
    assert source.calls[:2] == ["write:usage-api", "read"]
    assert f"{OPENCODE_LIMITS_SOURCE_TITLE}: {OPENCODE_LIMITS_SOURCE_LABELS['usage-api']}" in (
        _labels(_Screen(result))
    )


async def test_a_host_with_no_opencode_switch_draws_no_row_for_it() -> None:
    from remote_agents.application.limits_source import OPENCODE_LIMITS_SOURCE_TITLE

    screen = await _bot_with_opencode_limits(None).settings.limits()

    assert all(not label.startswith(OPENCODE_LIMITS_SOURCE_TITLE) for label in _labels(screen))
    assert OPENCODE_LIMITS_SOURCE_TITLE not in screen.text


# --- The auto-rollover row --------------------------------------------------------------------


def _bot_with_rollover(setting: object | None) -> PrivateBotBoundary:
    bot = _bot(None, None)
    bot.backend = replace(bot.backend, auto_rollover=setting)
    return bot


async def _press_rollover(bot: PrivateBotBoundary, screen) -> dict[str, object]:
    from remote_agents.application.rollover_setting import ROLLOVER_TITLE

    token = _token(screen, _row_label(screen, ROLLOVER_TITLE))
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None and state.action == "settings.auto_rollover"
    return await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)


async def test_the_rollover_row_reads_off_by_default() -> None:
    from remote_agents.application.rollover_setting import ROLLOVER_LABELS, ROLLOVER_TITLE

    setting = FakeResumeSetting(False)

    screen = await _bot_with_rollover(setting).settings.recovery()

    assert _row_label(screen, ROLLOVER_TITLE) == f"{ROLLOVER_TITLE}: {ROLLOVER_LABELS[False]}"
    assert setting.calls == ["read"], "drawing the screen reads; it must not write"


async def test_pressing_the_rollover_row_flips_it_and_reads_it_back() -> None:
    from remote_agents.application.rollover_setting import ROLLOVER_LABELS, ROLLOVER_TITLE

    setting = FakeResumeSetting(False)
    bot = _bot_with_rollover(setting)
    screen = await bot.settings.recovery()

    result = await _press_rollover(bot, screen)

    assert setting.value is True
    assert setting.calls == ["read", "read", "write:True", "read"], setting.calls
    labels = [
        unmarked(unpadded(button.text))
        for row in result["reply_markup"].inline_keyboard
        for button in row
    ]
    assert f"{ROLLOVER_TITLE}: {ROLLOVER_LABELS[True]}" in labels


async def test_a_redelivered_rollover_callback_does_not_flip_twice() -> None:
    from remote_agents.application.rollover_setting import ROLLOVER_TITLE

    setting = FakeResumeSetting(False)
    bot = _bot_with_rollover(setting)
    screen = await bot.settings.recovery()
    token = _token(screen, _row_label(screen, ROLLOVER_TITLE))
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None

    await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)
    again = await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)

    assert setting.value is True, "the first press landed and the retry did not undo it"
    assert "already run" in str(again["text"]), again["text"]


async def test_a_refused_rollover_write_says_so() -> None:
    from remote_agents.application.rollover_setting import ROLLOVER_LABELS, ROLLOVER_TITLE

    setting = FakeResumeSetting(False, refuse=True)
    bot = _bot_with_rollover(setting)
    screen = await bot.settings.recovery()

    result = await _press_rollover(bot, screen)

    said = str(result["text"])
    assert ROLLOVER_TITLE in said and "still" in said, said
    assert ROLLOVER_LABELS[False] in said, said


async def test_a_composition_with_no_rollover_setting_says_so_rather_than_hiding_the_row() -> None:
    from remote_agents.application.rollover_setting import ROLLOVER_TITLE

    screen = await _bot_with_rollover(None).settings.recovery()

    assert f"{ROLLOVER_TITLE} is unavailable." in screen.text, screen.text
    assert not any(label.startswith(ROLLOVER_TITLE) for label in _labels(screen))


async def test_help_names_the_settings_screen_for_a_host_that_wired_only_auto_rollover() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    only_rollover = _bot_with_rollover(FakeResumeSetting(False))

    await only_rollover.help_command(chat.message_update("/help"), None)

    assert "Settings" in chat.content_messages[0].text


# --- The restart-resume row --------------------------------------------------------------------


def _bot_with_restart_resume(setting: object | None) -> PrivateBotBoundary:
    bot = _bot(None, None)
    bot.backend = replace(bot.backend, resume_interrupted=setting)
    return bot


async def _press_restart_resume(bot: PrivateBotBoundary, screen) -> dict[str, object]:
    from remote_agents.application.restart_resume_setting import RESTART_RESUME_TITLE

    token = _token(screen, _row_label(screen, RESTART_RESUME_TITLE))
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None and state.action == "settings.resume_interrupted"
    return await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)


async def test_the_restart_resume_row_reads_on_by_default() -> None:
    from remote_agents.application.restart_resume_setting import (
        RESTART_RESUME_LABELS,
        RESTART_RESUME_TITLE,
    )

    setting = FakeResumeSetting(True)

    screen = await _bot_with_restart_resume(setting).settings.recovery()

    assert (
        _row_label(screen, RESTART_RESUME_TITLE)
        == f"{RESTART_RESUME_TITLE}: {RESTART_RESUME_LABELS[True]}"
    )
    assert setting.calls == ["read"], "drawing the screen reads; it must not write"


async def test_pressing_the_restart_resume_row_flips_it_and_reads_it_back() -> None:
    from remote_agents.application.restart_resume_setting import (
        RESTART_RESUME_LABELS,
        RESTART_RESUME_TITLE,
    )

    setting = FakeResumeSetting(True)
    bot = _bot_with_restart_resume(setting)
    screen = await bot.settings.recovery()

    result = await _press_restart_resume(bot, screen)

    assert setting.value is False
    assert setting.calls == ["read", "read", "write:False", "read"], setting.calls
    labels = [
        unmarked(unpadded(button.text))
        for row in result["reply_markup"].inline_keyboard
        for button in row
    ]
    assert f"{RESTART_RESUME_TITLE}: {RESTART_RESUME_LABELS[False]}" in labels


async def test_a_redelivered_restart_resume_callback_does_not_flip_twice() -> None:
    from remote_agents.application.restart_resume_setting import RESTART_RESUME_TITLE

    setting = FakeResumeSetting(True)
    bot = _bot_with_restart_resume(setting)
    screen = await bot.settings.recovery()
    token = _token(screen, _row_label(screen, RESTART_RESUME_TITLE))
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None

    await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)
    again = await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)

    assert setting.value is False, "the first press landed and the retry did not undo it"
    assert "already run" in str(again["text"]), again["text"]


async def test_a_refused_restart_resume_write_says_so() -> None:
    from remote_agents.application.restart_resume_setting import (
        RESTART_RESUME_LABELS,
        RESTART_RESUME_TITLE,
    )

    setting = FakeResumeSetting(True, refuse=True)
    bot = _bot_with_restart_resume(setting)
    screen = await bot.settings.recovery()

    result = await _press_restart_resume(bot, screen)

    said = str(result["text"])
    assert RESTART_RESUME_TITLE in said and "still" in said, said
    assert RESTART_RESUME_LABELS[True] in said, said


async def test_an_unwired_restart_resume_setting_says_so_rather_than_hiding_the_row() -> None:
    from remote_agents.application.restart_resume_setting import RESTART_RESUME_TITLE

    screen = await _bot_with_restart_resume(None).settings.recovery()

    assert f"{RESTART_RESUME_TITLE} is unavailable." in screen.text, screen.text
    assert not any(label.startswith(RESTART_RESUME_TITLE) for label in _labels(screen))


async def test_help_names_the_settings_screen_for_a_host_that_wired_only_restart_resume() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    only_restart = _bot_with_restart_resume(FakeResumeSetting(True))

    await only_restart.help_command(chat.message_update("/help"), None)

    assert "Settings" in chat.content_messages[0].text


# --- The early-reset notice row ----------------------------------------------------------------


def _bot_with_early_reset(setting: object | None) -> PrivateBotBoundary:
    bot = _bot(None, None)
    bot.backend = replace(bot.backend, early_reset_notice=setting)
    return bot


async def _press_early_reset(bot: PrivateBotBoundary, screen) -> dict[str, object]:
    from remote_agents.application.early_reset_setting import EARLY_RESET_TITLE

    token = _token(screen, _row_label(screen, EARLY_RESET_TITLE))
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None and state.action == "settings.early_reset"
    return await bot._reply_for(state.action, state.entity_id, token=token, message_id=1)


async def test_the_early_reset_row_reads_the_stored_choice() -> None:
    from remote_agents.application.early_reset_setting import (
        EARLY_RESET_LABELS,
        EARLY_RESET_TITLE,
    )

    setting = FakeLimitsSource("1h")

    screen = await _bot_with_early_reset(setting).settings.limits()

    assert (
        _row_label(screen, EARLY_RESET_TITLE) == f"{EARLY_RESET_TITLE}: {EARLY_RESET_LABELS['1h']}"
    )
    assert setting.calls == ["read"], "drawing the screen reads; it must not write"


@pytest.mark.parametrize(("before", "after"), [("off", "1h"), ("1h", "6h"), ("6h", "off")])
async def test_pressing_the_early_reset_row_advances_it_and_reads_it_back(
    before: str, after: str
) -> None:
    from remote_agents.application.early_reset_setting import (
        EARLY_RESET_LABELS,
        EARLY_RESET_TITLE,
    )

    setting = FakeLimitsSource(before)
    bot = _bot_with_early_reset(setting)
    screen = await bot.settings.limits()

    result = await _press_early_reset(bot, screen)

    assert setting.value == after
    labels = [
        unmarked(unpadded(button.text))
        for row in result["reply_markup"].inline_keyboard
        for button in row
    ]
    assert f"{EARLY_RESET_TITLE}: {EARLY_RESET_LABELS[after]}" in labels


async def test_a_refused_early_reset_write_says_so() -> None:
    from remote_agents.application.early_reset_setting import (
        EARLY_RESET_LABELS,
        EARLY_RESET_TITLE,
    )

    setting = FakeLimitsSource("1h", refuse=True)
    bot = _bot_with_early_reset(setting)
    screen = await bot.settings.limits()

    result = await _press_early_reset(bot, screen)

    said = str(result["text"])
    assert EARLY_RESET_TITLE in said and "still" in said, said
    assert EARLY_RESET_LABELS["1h"] in said, said


async def test_an_unwired_early_reset_setting_says_so_rather_than_hiding_the_row() -> None:
    from remote_agents.application.early_reset_setting import EARLY_RESET_TITLE

    screen = await _bot_with_early_reset(None).settings.limits()

    assert f"{EARLY_RESET_TITLE} is unavailable." in screen.text, screen.text


#: The capabilities a vertical declares, by the name these tests give them, and the keyword
#: `declared_limits` takes for each.
_DECLARED_LIMITS = {
    "claude_limits_source": "claude",
    "cursor_limits_source": "cursor_agent",
    "opencode_limits_source": "opencode",
}


def _wiring(ports: dict[str, object]) -> dict[str, object]:
    """`Backend` keywords that wire these capabilities: a declared setting goes into its
    mapping (ARCH-10), anything else is the field of that name."""
    fields = {
        name: port
        for name, port in ports.items()
        if name not in _DECLARED_LIMITS and name != "claude_remote_control_default"
    }
    limits = {
        _DECLARED_LIMITS[name]: port for name, port in ports.items() if name in _DECLARED_LIMITS
    }
    if limits:
        fields["limits_sources"] = declared_limits(**limits)
    if "claude_remote_control_default" in ports:
        fields["remote_control_defaults"] = declared_remote_defaults(
            claude=ports["claude_remote_control_default"]
        )
    return fields


@pytest.mark.parametrize(
    ("capability", "entry"),
    [
        ("claude_remote_control_default", "Remote Control"),
        ("host_remote_control", "Remote Control"),
        ("claude_limits_source", "Usage limits"),
        ("cursor_limits_source", "Usage limits"),
        ("opencode_limits_source", "Usage limits"),
        ("early_reset_notice", "Usage limits"),
        ("resume_after_limit", "Recovery"),
        ("resume_interrupted", "Recovery"),
        ("auto_rollover", "Recovery"),
        ("permission_presets", "Codex launch permissions"),
    ],
)
def test_each_capability_has_one_root_destination_without_reading_it(capability, entry):
    bot = _bot(None, None)
    bot.backend = replace(bot.backend, **_wiring({capability: object()}))
    assert _rows(bot.settings.root()) == [[entry]]


async def test_an_unreadable_recovery_value_leaves_the_other_controls_usable():
    from remote_agents.application.restart_resume_setting import RESTART_RESUME_TITLE
    from remote_agents.application.resume_setting import RESUME_TITLE

    class Unreadable(FakeResumeSetting):
        async def read(self) -> bool:
            raise OSError("private diagnostic from file reader")

    bot = _bot_with_resume(FakeResumeSetting())
    bot.backend = replace(bot.backend, resume_interrupted=Unreadable())
    screen = await bot.settings.recovery()

    assert f"{RESTART_RESUME_TITLE} could not be read." in screen.text
    assert "private diagnostic" not in screen.text
    assert _row_label(screen, RESUME_TITLE)
    assert not any(label.startswith(RESTART_RESUME_TITLE) for label in _labels(screen))
    assert "‹ Back to Settings" in _labels(screen)


async def test_each_settings_page_reads_only_its_own_controls_through_the_chat():
    from unittest.mock import AsyncMock

    from remote_agents.application.permission_presets import PERMISSION_TITLE
    from remote_agents.domain.profiles import PermissionPreset

    groups = {
        "Remote Control": ("claude_remote_control_default", "host_remote_control"),
        "Usage limits": (
            "claude_limits_source",
            "cursor_limits_source",
            "opencode_limits_source",
            "early_reset_notice",
        ),
        "Recovery": ("resume_after_limit", "resume_interrupted", "auto_rollover"),
        PERMISSION_TITLE: ("permission_presets",),
    }
    values = {
        "claude_remote_control_default": RemoteControlDefault.OFF,
        "claude_limits_source": "off",
        "cursor_limits_source": "off",
        "opencode_limits_source": "off",
        "early_reset_notice": "1h",
        "resume_after_limit": True,
        "resume_interrupted": False,
        "auto_rollover": False,
        "permission_presets": PermissionPreset.ASK,
    }
    ports = {name: AsyncMock() for name in values}
    for name, value in values.items():
        ports[name].read.return_value = value
    host = FakeHostRemoteControl(HostConnection.DISABLED)
    host.status = AsyncMock(wraps=host.status)
    readers = {name: port.read for name, port in ports.items()}
    readers["host_remote_control"] = host.status
    bot = build_private_bot(
        OWNER, CHAT, backend=replace(backend_for(host_remote_control=host), **_wiring(ports))
    )
    chat = FakeChat()

    for title, owned in groups.items():
        await bot.settings_command(chat.message_update("/settings"), None)
        (anchor,) = chat.content_messages
        rows = anchor.reply_markup.inline_keyboard
        assert [unpadded(row[0].text) for row in rows] == list(groups)
        assert all(reader.await_count == 0 for reader in readers.values())
        button = next(row[0] for row in rows if unpadded(row[0].text) == title)
        await bot.callback(chat.press(button.callback_data), None)
        assert f"<b>{title}</b>" in anchor.text
        assert {name: reader.await_count for name, reader in readers.items()} == {
            name: int(name in owned) for name in readers
        }
        for reader in readers.values():
            reader.reset_mock()
