"""Both Settings screens draw what a vertical declares, for an agent neither of them names.

ARCH-10: a provider's Settings rows are declared on its descriptor and reach both surfaces
through `Backend.limits_sources` and `Backend.remote_control_defaults`. The proof that no
screen still lists its rows by name is a profile id no frontend has ever seen, with its own
title, labels and question: each surface must offer its row, show its words, ask its
question before the value that asks, and write the pressed value to its port.

Driven through the registry-derived surface list (`surfaces.surface_pairs`), so a third
frontend breaks this file until it draws declared rows too.
"""

from __future__ import annotations

import asyncio
import re
from html import unescape

import pytest
from backends import SessionUseCaseDouble, backend_for
from surfaces import surface_pairs
from textual.widgets import OptionList, Static

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.confirm import LimitsConfirmModal
from remote_agents.adapters.tui.screens.dashboard import SETTINGS_KEY
from remote_agents.adapters.tui.screens.settings import SettingsScreen
from remote_agents.application.provider_settings import (
    LimitsSourceSetting,
    RemoteControlDefaultSetting,
)
from remote_agents.application.remote_control_default import REMOTE_CONTROL_DEFAULT_LABELS
from remote_agents.domain.models import ProfileId
from remote_agents.domain.remote_control import RemoteControlDefault
from remote_agents.ports.provider_descriptor import LimitsSourceSpec

OWNER, CHAT = 7, 11

#: A profile id no frontend, vertical or test fixture names anywhere else.
UNKNOWN = ProfileId("example-agent")

SPEC = LimitsSourceSpec(
    title="Example agent limits",
    labels={"off": "off (reads nothing)", "on": "on (reads the Example account)"},
    cycle=("off", "on"),
    config_key="example_agent_limits_source",
    default="off",
    confirm_value="on",
    confirm_question="Read the Example account?\nThis calls the Example server with its token.",
    confirm_label="Yes, read the Example account",
)

REMOTE_TITLE = "Example agent Remote Control"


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
        limits_sources={UNKNOWN: LimitsSourceSetting(UNKNOWN, SPEC, switch)},
        remote_control_defaults={
            UNKNOWN: RemoteControlDefaultSetting(UNKNOWN, REMOTE_TITLE, stored)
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


async def _telegram_limits(switch: _Switch) -> tuple[str, str]:
    bot = build_private_bot(OWNER, CHAT, backend=_backend(switch, _StoredDefault()))
    screen = await bot.settings.limits()
    labels = [unmarked(unpadded(b.text)) for row in screen.keyboard for b in row]
    row = next(label for label in labels if label.startswith(SPEC.title))
    asked = await _telegram_press(bot, _token(screen.keyboard, SPEC.title), 1)
    question = _plain(str(asked["text"]))
    keyboard = asked["reply_markup"].inline_keyboard
    await _telegram_press(bot, _token(keyboard, SPEC.confirm_label), 2)
    return row, question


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


async def _open_settings(app: RemoteAgentsTui, pilot) -> list[tuple[str, str]]:
    await pilot.pause()
    await pilot.press(SETTINGS_KEY)
    await pilot.pause()
    assert isinstance(app.screen, SettingsScreen)
    choices = app.screen.query_one("#choices", OptionList)
    return [
        (str(option.id), str(option.prompt))
        for option in (choices.get_option_at_index(i) for i in range(choices.option_count))
    ]


async def _tui_limits(switch: _Switch) -> tuple[str, str]:
    app = _app(switch, _StoredDefault())
    async with app.run_test() as pilot:
        rows = await _open_settings(app, pilot)
        key, row = next((key, line) for key, line in rows if line.startswith(SPEC.title))
        pressing = asyncio.create_task(app.screen.choose(key))
        for _ in range(200):
            await pilot.pause()
            if isinstance(app.screen, LimitsConfirmModal):
                break
        assert isinstance(app.screen, LimitsConfirmModal), "the row did not ask first"
        question = str(app.screen.query_one("#status", Static).content)
        await pilot.press("down")
        await pilot.press("enter")
        await asyncio.wait_for(pressing, timeout=5)
        await pilot.pause()
        return row, question


async def _tui_remote(stored: _StoredDefault) -> str:
    app = _app(_Switch("off"), stored)
    async with app.run_test() as pilot:
        rows = await _open_settings(app, pilot)
        key, row = next((key, line) for key, line in rows if line.startswith(REMOTE_TITLE))
        await app.screen.choose(key)
        await pilot.pause()
        return row


LIMITS = surface_pairs(telegram=_telegram_limits, tui=_tui_limits)
REMOTE = surface_pairs(telegram=_telegram_remote, tui=_tui_remote)


@pytest.mark.parametrize(("surface", "drive"), LIMITS, ids=[name for name, _ in LIMITS])
async def test_a_switch_no_frontend_names_gets_its_row_its_words_and_its_question(
    surface, drive
) -> None:
    switch = _Switch("off")

    row, question = await drive(switch)

    assert SPEC.title in row and SPEC.labels["off"] in row, f"{surface}: {row!r}"
    title, _, body = SPEC.confirm_question.partition("\n")
    assert title in question and body in question, f"{surface}: {question!r}"
    assert switch.writes == ["on"], f"{surface} wrote {switch.writes}"


@pytest.mark.parametrize(("surface", "drive"), REMOTE, ids=[name for name, _ in REMOTE])
async def test_a_stored_default_no_frontend_names_gets_its_row_and_its_press(
    surface, drive
) -> None:
    stored = _StoredDefault()

    row = await drive(stored)

    assert REMOTE_TITLE in row, f"{surface}: {row!r}"
    assert REMOTE_CONTROL_DEFAULT_LABELS[RemoteControlDefault.OFF] in row, f"{surface}: {row!r}"
    assert stored.writes == [RemoteControlDefault.PROVIDER_DEFAULT], f"{surface}: {stored.writes}"
