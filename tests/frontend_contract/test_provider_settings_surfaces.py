"""Both Settings screens draw what a vertical declares, for an agent neither of them names.

ARCH-10: a provider's Settings rows are declared on its descriptor and reach both surfaces
through `Backend.limit_accounts` and `Backend.remote_control_defaults`. The proof that no
screen still lists its rows by name is a profile id no frontend has ever seen, with its own
title and labels: each surface must offer its row, show its words, and write the next value
to its port on one press, asking nothing first (DEC-169), then show the new value's words.

Driven through the registry-derived surface list (`surfaces.surface_pairs`), so a third
frontend breaks this file until it draws declared rows too.
"""

from __future__ import annotations

import asyncio
import re
from html import unescape

import pytest
import settings_page
from backends import SessionUseCaseDouble, backend_for
from keyed_accounts import FakeKeys, FakeSwitch, KeyedAccount
from surfaces import surface_pairs

from remote_agents.adapters.accounts.registry import account_descriptors
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.dashboard import SETTINGS_KEY
from remote_agents.adapters.tui.screens.settings import SettingsScreen
from remote_agents.application.limit_accounts import LimitAccountSetting
from remote_agents.application.provider_settings import (
    RemoteControlDefaultSetting,
)
from remote_agents.application.remote_control_default import REMOTE_CONTROL_DEFAULT_LABELS
from remote_agents.domain.models import ProfileId
from remote_agents.domain.remote_control import RemoteControlDefault
from remote_agents.ports.limit_account import AccountId, RowLayout
from remote_agents.ports.provider_descriptor import LimitsSourceSpec, RemoteControlDefaultSpec

OWNER, CHAT = 7, 11

#: A profile id no frontend, vertical or test fixture names anywhere else.
UNKNOWN = ProfileId("example-agent")
ACCOUNT = AccountId("example-agent")

SPEC = LimitsSourceSpec(
    title="Example agent limits",
    row="Example agent",
    labels={"off": "off", "on": "on (reads the Example account, calls Example)"},
    short={"off": "off", "on": "example account"},
    cycle=("off", "on"),
    config_key="example_agent_limits_source",
    default="off",
)

REMOTE_TITLE = "Example agent Remote Control"
REMOTE_ROW = "Example agent · new sessions"
REMOTE_SPEC = RemoteControlDefaultSpec(
    REMOTE_TITLE, REMOTE_ROW, port=lambda _path: _StoredDefault()
)


class _Switch:
    def __init__(self, value: str) -> None:
        self.value = value
        self.writes: list[str] = []

    async def read(self) -> str:
        return self.value

    async def write(self, value: str) -> None:
        self.writes.append(value)
        self.value = value


class _StoredDefault:
    def __init__(self) -> None:
        self.value = RemoteControlDefault.OFF
        self.writes: list[RemoteControlDefault] = []

    async def read(self) -> RemoteControlDefault:
        return self.value

    async def write(self, value: RemoteControlDefault) -> None:
        self.writes.append(value)
        self.value = value


class _Sessions(SessionUseCaseDouble):
    async def refresh_readiness(self):
        return ()

    async def list_sessions(self):
        return ()


def _backend(switch: _Switch, stored: _StoredDefault):
    from dataclasses import replace

    backend = backend_for(
        sessions=_Sessions(),  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        catalogue=(),
        refresh_catalogue=lambda: (),
    )
    return replace(
        backend,
        limit_accounts={
            ACCOUNT: LimitAccountSetting(ACCOUNT, "Example", RowLayout.WINDOWS, SPEC, switch)
        },
        remote_control_defaults={
            UNKNOWN: RemoteControlDefaultSetting(UNKNOWN, REMOTE_SPEC, stored)
        },
    )


def _plain(markup: str) -> str:
    return unescape(re.sub(r"<[^>]+>", "", markup))


# --- The bot ---------------------------------------------------------------------------------


def _token(keyboard, starts: str) -> str:
    for row in keyboard:
        for button in row:
            if unmarked(unpadded(button.text)).startswith(starts):
                return button.callback_data
    raise AssertionError(f"no button starting {starts!r}")


async def _telegram_press(bot, token: str, message_id: int) -> dict[str, object]:
    """Press a drawn button by its token, as the callback handler resolves it."""
    bot.callbacks.bind_pending(CHAT, message_id)
    state = bot.callbacks.reread(token, owner_id=OWNER, chat_id=CHAT)
    assert state is not None, "the button carried no token"
    return await bot._reply_for(state.action, state.entity_id, token=token, message_id=message_id)


async def _telegram_limits(switch: _Switch) -> tuple[str, str, str]:
    bot = build_private_bot(OWNER, CHAT, backend=_backend(switch, _StoredDefault()))
    screen = await bot.settings.limits()
    labels = [unmarked(unpadded(b.text)) for row in screen.keyboard for b in row]
    before = _plain(screen.text) + "\n" + "\n".join(labels)
    row = next(label for label in labels if label.startswith(SPEC.title))
    pressed = await _telegram_press(bot, _token(screen.keyboard, SPEC.title), 1)
    after = [unmarked(unpadded(b.text)) for r in pressed["reply_markup"].inline_keyboard for b in r]
    return row, next(label for label in after if label.startswith(SPEC.title)), before


async def _telegram_remote(stored: _StoredDefault) -> str:
    bot = build_private_bot(OWNER, CHAT, backend=_backend(_Switch("off"), stored))
    screen = await bot.settings.remote()
    labels = [unmarked(unpadded(b.text)) for row in screen.keyboard for b in row]
    row = next(label for label in labels if label.startswith(REMOTE_TITLE))
    await _telegram_press(bot, _token(screen.keyboard, REMOTE_TITLE), 1)
    return row


# --- The console -----------------------------------------------------------------------------


def _app(switch: _Switch, stored: _StoredDefault) -> RemoteAgentsTui:
    return RemoteAgentsTui(
        TuiContext(
            backend=_backend(switch, stored),
            profiles=(),
            attach_argv=lambda session_id: ("tmux",),
        )
    )


async def _open_settings(app: RemoteAgentsTui, pilot) -> None:
    await pilot.pause()
    await pilot.press(SETTINGS_KEY)
    await pilot.pause()
    assert isinstance(app.screen, SettingsScreen)


async def _tui_limits(switch: _Switch) -> tuple[str, str, str]:
    app = _app(switch, _StoredDefault())
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        before = await settings_page.read(app, pilot, SPEC.title)
        key = settings_page.row_id(app, SPEC.title)
        await asyncio.wait_for(app.screen.choose(key), timeout=5)
        await pilot.pause()
        assert isinstance(app.screen, SettingsScreen), "the press opened something"
        after = settings_page.told(app, SPEC.title)
        # What the row holds is what is said before what Enter sets.
        return before.split("Enter sets")[0], after.split("Enter sets")[0], before


async def _tui_remote(stored: _StoredDefault) -> str:
    app = _app(_Switch("off"), stored)
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        row = await settings_page.read(app, pilot, REMOTE_TITLE)
        await app.screen.choose(settings_page.row_id(app, REMOTE_TITLE))
        await pilot.pause()
        return row


LIMITS = surface_pairs(telegram=_telegram_limits, tui=_tui_limits)
REMOTE = surface_pairs(telegram=_telegram_remote, tui=_tui_remote)


@pytest.mark.parametrize(("surface", "drive"), LIMITS, ids=[name for name, _ in LIMITS])
async def test_a_switch_no_frontend_names_gets_its_row_its_words_and_its_one_press(
    surface, drive
) -> None:
    switch = _Switch("off")

    row, after, _before = await drive(switch)

    assert SPEC.title in row and SPEC.labels["off"] in row, f"{surface}: {row!r}"
    assert switch.writes == ["on"], f"{surface} wrote {switch.writes}"
    assert SPEC.labels["on"] in after, f"{surface}: {after!r}"


@pytest.mark.parametrize(("surface", "drive"), LIMITS, ids=[name for name, _ in LIMITS])
async def test_what_turning_a_switch_on_reads_and_calls_is_on_screen_before_the_press(
    surface, drive
) -> None:
    """From "off", the read and the call are named by the value the press writes. No question
    stands between the press and them any more (DEC-169), so the screen says it first."""
    _row, _after, before = await drive(_Switch("off"))

    assert SPEC.labels["on"] in before, f"{surface}: {before!r}"


@pytest.mark.parametrize(("surface", "drive"), REMOTE, ids=[name for name, _ in REMOTE])
async def test_a_stored_default_no_frontend_names_gets_its_row_and_its_press(
    surface, drive
) -> None:
    stored = _StoredDefault()

    row = await drive(stored)

    assert REMOTE_TITLE in row, f"{surface}: {row!r}"
    assert REMOTE_CONTROL_DEFAULT_LABELS[RemoteControlDefault.OFF] in row, f"{surface}: {row!r}"
    assert stored.writes == [RemoteControlDefault.PROVIDER_DEFAULT], f"{surface}: {stored.writes}"


# --- A real switch from end to end of its cycle: OpenCode's -----------------------------------


def _opencode_spec() -> LimitsSourceSpec:
    from remote_agents.adapters.agents.opencode.limits_source import LIMITS_SOURCE

    return LIMITS_SOURCE


@pytest.mark.parametrize("start", _opencode_spec().cycle)
@pytest.mark.parametrize(("surface", "drive"), LIMITS, ids=[name for name, _ in LIMITS])
async def test_opencode_s_values_each_move_on_one_press_to_the_next(
    surface, drive, start: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red if a surface walks a value the switch no longer has: Ollama Cloud was its third until
    0.98.0 (DEC-200)."""
    import sys

    from remote_agents.application.provider_settings import next_choice

    spec = _opencode_spec()
    assert spec.cycle == ("off", "usage-api")
    monkeypatch.setattr(sys.modules[__name__], "SPEC", spec)
    switch = _Switch(start)

    row, after, before = await drive(switch)

    expected = next_choice(spec.cycle, start)
    assert spec.labels[start] in row, f"{surface}: {row!r}"
    assert switch.writes == [expected], f"{surface} wrote {switch.writes} from {start!r}"
    assert spec.labels[expected] in after, f"{surface}: {after!r}"
    assert spec.labels[expected] in before or expected == "off", f"{surface}: {before!r}"


# --- An account that takes a key: the same short value, and where a key is entered -------------


async def _telegram_word(account: KeyedAccount) -> str:
    bot = build_private_bot(
        OWNER, CHAT, backend=account.on(_backend(_Switch("off"), _StoredDefault()))
    )
    screen = await bot.settings.limits()
    title = account.setting.spec.title
    labels = [unmarked(unpadded(b.text)) for row in screen.keyboard for b in row]
    said = _plain(screen.text)
    assert f"entered in the console: Settings, Usage limits, {account.setting.name}." in said
    return next(label for label in labels if label.startswith(title)).removeprefix(f"{title}: ")


async def _tui_word(account: KeyedAccount) -> str:
    app = RemoteAgentsTui(
        TuiContext(
            backend=account.on(_backend(_Switch("off"), _StoredDefault())),
            profiles=(),
            attach_argv=lambda session_id: ("tmux",),
        )
    )
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        return settings_page.row(app, account.setting.spec.title).word


KEYED = surface_pairs(telegram=_telegram_word, tui=_tui_word)


@pytest.mark.parametrize(("surface", "drive"), KEYED, ids=[name for name, _ in KEYED])
@pytest.mark.parametrize("id", [str(account.id) for account in account_descriptors()])
@pytest.mark.parametrize(
    ("switch", "agents", "own", "word"),
    [
        ("off", ("Pi's key",), False, "off"),
        ("on", ("Pi's key",), True, "on · Pi's key"),
        ("on", (), True, "on · own key"),
        ("on", (), False, "on · no key"),
    ],
)
async def test_both_surfaces_say_whose_key_an_account_uses(
    surface, drive, id: str, switch: str, agents: tuple[str, ...], own: bool, word: str
) -> None:
    keys = FakeKeys({id: "k"} if own else {})
    account = KeyedAccount(id, FakeSwitch(switch), keys, agents)
    assert await drive(account) == word, surface
