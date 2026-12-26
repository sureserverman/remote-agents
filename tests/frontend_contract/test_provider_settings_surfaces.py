"""Both Settings screens draw what a vertical declares, for an agent neither of them names.

ARCH-10: a provider's Settings rows are declared on its descriptor and reach both surfaces
through `Backend.limits_sources` and `Backend.remote_control_defaults`. The proof that no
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
from backends import SessionUseCaseDouble, backend_for
from surfaces import surface_pairs
from textual.widgets import OptionList

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.dashboard import SETTINGS_KEY
from remote_agents.adapters.tui.screens.settings import SettingsScreen
from remote_agents.application.provider_settings import (
    LimitsSourceSetting,
    RemoteControlDefaultSetting,
)
from remote_agents.application.remote_control_default import REMOTE_CONTROL_DEFAULT_LABELS
from remote_agents.domain.models import ProfileId
from remote_agents.domain.remote_control import RemoteControlDefault
from remote_agents.ports.provider_descriptor import LimitsSourceSpec, RemoteControlDefaultSpec

OWNER, CHAT = 7, 11

#: A profile id no frontend, vertical or test fixture names anywhere else.
UNKNOWN = ProfileId("example-agent")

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
        limits_sources={UNKNOWN: LimitsSourceSetting(UNKNOWN, SPEC, switch)},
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


async def _tui_limits(switch: _Switch) -> tuple[str, str, str]:
    app = _app(switch, _StoredDefault())
    async with app.run_test() as pilot:
        rows = await _open_settings(app, pilot)
        before = "\n".join(line for _, line in rows)
        key, row = next((key, line) for key, line in rows if line.startswith(SPEC.title))
        await asyncio.wait_for(app.screen.choose(key), timeout=5)
        await pilot.pause()
        assert isinstance(app.screen, SettingsScreen), "the press opened something"
        choices = app.screen.query_one("#choices", OptionList)
        after = [str(choices.get_option_at_index(i).prompt) for i in range(choices.option_count)]
        return row, next(line for line in after if line.startswith(SPEC.title)), before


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


# --- A switch with three values: OpenCode's, since 0.86.0 (DEC-170) ---------------------------


def _opencode_spec() -> LimitsSourceSpec:
    from remote_agents.adapters.agents.opencode.limits_source import LIMITS_SOURCE

    return LIMITS_SOURCE


@pytest.mark.parametrize("start", _opencode_spec().cycle)
@pytest.mark.parametrize(("surface", "drive"), LIMITS, ids=[name for name, _ in LIMITS])
async def test_opencode_s_three_values_each_move_on_one_press_to_the_next(
    surface, drive, start: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red if a surface still walks two values: from `usage-api` it would write `off`."""
    import sys

    from remote_agents.application.provider_settings import next_choice

    spec = _opencode_spec()
    assert len(spec.cycle) == 3, spec.cycle
    monkeypatch.setattr(sys.modules[__name__], "SPEC", spec)
    switch = _Switch(start)

    row, after, before = await drive(switch)

    expected = next_choice(spec.cycle, start)
    assert spec.labels[start] in row, f"{surface}: {row!r}"
    assert switch.writes == [expected], f"{surface} wrote {switch.writes} from {start!r}"
    assert spec.labels[expected] in after, f"{surface}: {after!r}"
    assert spec.labels[expected] in before or expected == "off", f"{surface}: {before!r}"
