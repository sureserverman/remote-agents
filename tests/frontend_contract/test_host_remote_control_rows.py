"""Both surfaces draw one per-computer Remote Control for each agent that declares one.

Two declarers under profile ids no frontend names: one that pairs a phone and one that does not.
Each surface must draw a row for each in registry order, act on the pressed row's switch alone,
and offer pairing for the one that pairs. Nobody declaring one leaves no row and no word.
"""

from __future__ import annotations

import re
from dataclasses import replace
from html import unescape

import pytest
import settings_page
from backends import FakeHostRemoteControl, SessionUseCaseDouble, backend_for
from surfaces import surface_pairs

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot, owner_commands, unmarked
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.dashboard import (
    HOST_PAIR_KEY,
    HOST_REMOTE_CONTROL_KEY,
    SETTINGS_KEY,
    host_settings_row,
    remote_control_marks,
)
from remote_agents.adapters.tui.screens.settings import SettingsScreen
from remote_agents.domain.models import ProfileId
from remote_agents.domain.remote_control import (
    HostConnection,
    RemoteControlDefault,
    RemoteControlState,
)
from remote_agents.ports.console import RemoteControlTone
from remote_agents.ports.host_remote_control import HostRemoteControlSpec

OWNER, CHAT = 7, 11
PAIRING, PLAIN = ProfileId("example-pairing"), ProfileId("example-plain")


def _spec(title: str, *, pairs: bool) -> HostRemoteControlSpec:
    return HostRemoteControlSpec(
        control=object(),  # type: ignore[arg-type]
        title=title,
        row=title.replace(" Remote Control", " · this computer"),
        summary=f"{title} is a switch for this computer.",
        cautions={
            RemoteControlState.ACTIVE: f"{title} on costs this.",
            RemoteControlState.INACTIVE: f"{title} off costs that.",
        },
        pairs=pairs,
    )


PAIRING_SPEC = _spec("Example Pairing Remote Control", pairs=True)
PLAIN_SPEC = _spec("Example Plain Remote Control", pairs=False)

DECLARED = {
    "none": (),
    "a pairing one": (PAIRING,),
    "a plain one": (PLAIN,),
    "both": (PAIRING, PLAIN),
}


def _switches(declared: str, connection: HostConnection = HostConnection.DISABLED):
    specs = {PAIRING: PAIRING_SPEC, PLAIN: PLAIN_SPEC}
    return {
        profile: FakeHostRemoteControl(connection, spec=specs[profile])
        for profile in DECLARED[declared]
    }


class _AgedAndNoted(FakeHostRemoteControl):
    """A switch whose cached reading has an age and a note, like a panel-read one."""

    def __init__(self, spec: HostRemoteControlSpec) -> None:
        super().__init__(HostConnection.CONNECTED, spec=spec)
        self.age_seconds = 125.0
        self.note = "A temporary pane was opened and closed for it."

    async def status(self):
        status = await super().status()
        return replace(status, age_seconds=self.age_seconds, note=self.note)


class _Sessions(SessionUseCaseDouble):
    async def refresh_readiness(self):
        return ()

    async def list_sessions(self):
        return ()


def _backend(switches):
    return backend_for(
        sessions=_Sessions(),  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        catalogue=(),
        refresh_catalogue=lambda: (),
        host_remote_controls=switches,
    )


def _titles(switches) -> list[str]:
    return [switch.spec.title for switch in switches.values()]


def _changes(switch) -> list[str]:
    return [call for call in switch.calls if call.startswith("set_state")]


# --- The bot ---------------------------------------------------------------------------------


def _buttons(message) -> dict[str, str]:
    rows = getattr(message, "keyboard", None)
    if rows is None:
        rows = message["reply_markup"].inline_keyboard
    return {unmarked(unpadded(b.text)): b.callback_data for row in rows for b in row}


async def _press(bot, token: str, message_id: int):
    bot.callbacks.bind_pending(CHAT, message_id)
    state = bot.callbacks.reread(token, owner_id=OWNER, chat_id=CHAT)
    assert state is not None, "the button carried no token"
    return await bot._reply_for(state.action, state.entity_id, token=token, message_id=message_id)


async def _telegram_rows(switches) -> list[str]:
    bot = build_private_bot(OWNER, CHAT, backend=_backend(switches))
    labels = list(_buttons(await bot.settings.remote()))
    return [label.split(":")[0] for label in labels if "Example" in label]


async def _telegram_press(switches, title: str) -> None:
    bot = build_private_bot(OWNER, CHAT, backend=_backend(switches))
    rows = _buttons(await bot.settings.remote())
    page = await _press(bot, next(t for label, t in rows.items() if label.startswith(title)), 1)
    assert title in unescape(page["text"])
    await _press(bot, _buttons(page)["Remote Control on"], 2)


async def _telegram_pairs(switches, title: str) -> bool:
    bot = build_private_bot(OWNER, CHAT, backend=_backend(switches))
    rows = _buttons(await bot.settings.remote())
    page = await _press(bot, next(t for label, t in rows.items() if label.startswith(title)), 1)
    return any("Pair" in label for label in _buttons(page))


# --- The console -----------------------------------------------------------------------------


def _app(switches) -> RemoteAgentsTui:
    return RemoteAgentsTui(
        TuiContext(
            backend=_backend(switches), profiles=(), attach_argv=lambda session_id: ("tmux",)
        )
    )


async def _open_settings(app, pilot) -> None:
    await pilot.pause()
    await pilot.press(SETTINGS_KEY)
    await pilot.pause()
    assert isinstance(app.screen, SettingsScreen)


async def _tui_rows(switches) -> list[str]:
    app = _app(switches)
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        rows = [row for row in settings_page.rows(app) if "Example" in row.title]
        titles = [settings_page.full_title(app, row.id) for row in rows]
        assert [row.title for row in rows] == [
            title.replace(" Remote Control", " · this computer") for title in titles
        ]
        return titles


async def _tui_press(switches, title: str) -> None:
    app = _app(switches)
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        await app.screen.choose(settings_page.row(app, title).id)
        await pilot.pause()


async def _tui_pairs(switches, title: str) -> bool:
    """The console pairs with one key, so it pairs `title` when the key mints from its switch."""
    app = _app(switches)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press(HOST_PAIR_KEY)
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    return any("pair" in s.calls for s in switches.values() if s.spec.title == title)


ROWS = surface_pairs(telegram=_telegram_rows, tui=_tui_rows)
PRESS = surface_pairs(telegram=_telegram_press, tui=_tui_press)
PAIRS = surface_pairs(telegram=_telegram_pairs, tui=_tui_pairs)


@pytest.mark.parametrize("declared", DECLARED)
@pytest.mark.parametrize(("surface", "rows"), ROWS)
async def test_each_declarer_has_a_row_in_registry_order(surface, rows, declared) -> None:
    switches = _switches(declared)
    assert await rows(switches) == _titles(switches), surface


@pytest.mark.parametrize("title", [PAIRING_SPEC.title, PLAIN_SPEC.title])
@pytest.mark.parametrize(("surface", "press"), PRESS)
async def test_a_press_acts_on_its_own_row_s_switch_only(surface, press, title) -> None:
    switches = _switches("both")
    await press(switches, title)
    acted = {s.spec.title: _changes(s) for s in switches.values()}
    assert acted.pop(title) == ["set_state:active"], surface
    assert list(acted.values()) == [[]], surface


@pytest.mark.parametrize("declared", ["a pairing one", "a plain one", "both"])
@pytest.mark.parametrize(("surface", "pairs"), PAIRS)
async def test_only_the_one_that_pairs_offers_pairing(surface, pairs, declared) -> None:
    for title in _titles(_switches(declared)):
        switches = _switches(declared, HostConnection.CONNECTED)
        assert await pairs(switches, title) is (title == PAIRING_SPEC.title), (surface, title)


@pytest.mark.parametrize(
    ("declared", "described"),
    [
        ("none", None),
        ("a pairing one", PAIRING_SPEC.title),
        ("a plain one", PLAIN_SPEC.title),
        ("both", PAIRING_SPEC.title),
    ],
)
async def test_the_remote_command_opens_the_one_that_pairs(declared, described) -> None:
    switches = _switches(declared)
    backend = _backend(switches)
    listed = [c.description for c in owner_commands(backend) if c.command == "remote"]
    assert listed == ([described] if described else [])
    if described:
        page = await build_private_bot(OWNER, CHAT, backend=backend).settings.host_reply()
        assert described in unescape(re.sub(r"<[^>]+>", "", page.text))


@pytest.mark.parametrize("entity", ["active", "host|active", "example-gone|active"])
async def test_a_button_that_names_no_switch_acts_on_no_plain_one(entity) -> None:
    """An older bot's buttons carried no agent: they were the pairing one's, and stay so."""
    switches = _switches("a plain one")
    bot = build_private_bot(OWNER, CHAT, backend=_backend(switches))
    token = bot._callback("host.remote.set", entity, mutation=True)
    await _press(bot, token, 1)
    assert [_changes(s) for s in switches.values()] == [[]]


@pytest.mark.parametrize("declared", DECLARED)
async def test_the_console_key_opens_the_first_row_and_is_dead_with_none(declared) -> None:
    app = _app(_switches(declared))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press(HOST_REMOTE_CONTROL_KEY)
        await pilot.pause()
        opened = isinstance(app.screen, SettingsScreen)
        assert opened is (declared != "none")
        if opened:
            first = _titles(_switches(declared))[0]
            assert settings_page.highlighted(app) == settings_page.row_id(app, first)


@pytest.mark.parametrize("declared", DECLARED)
async def test_the_bar_has_one_mark_for_each_declarer(declared) -> None:
    switches = _switches(declared)
    readings = {profile: await switch.status() for profile, switch in switches.items()}
    marks = remote_control_marks(readings, {})
    assert [(m.provider, m.word) for m in marks] == [(str(p), "off") for p in switches]
    unread = remote_control_marks(dict.fromkeys(switches), {})
    assert [m.word for m in unread] == ["unavailable"] * len(switches)


@pytest.mark.parametrize("stored", RemoteControlDefault, ids=str)
@pytest.mark.parametrize("connection", [None, *HostConnection], ids=str)
async def test_the_bar_says_on_when_the_switch_or_the_default_opens_something(
    connection, stored
) -> None:
    """An agent with both: sessions that start connected are reachable with its switch off."""
    agent = ProfileId("agy")
    status = None if connection is None else await FakeHostRemoteControl(connection).status()
    (alone,) = remote_control_marks({agent: status}, {})
    (mark,) = remote_control_marks({agent: status}, {agent: stored})
    if stored is RemoteControlDefault.ON:
        assert (mark.word, mark.tone) == ("on", RemoteControlTone.ON)
    else:
        assert mark == alone


def test_a_declared_title_is_never_repeated() -> None:
    """Two rows with one title could not be told apart."""
    from remote_agents.adapters.agents.registry import provider_descriptors

    declared = [d.remote_control for d in provider_descriptors() if d.remote_control is not None]
    titles = [spec.title for spec in declared]
    assert titles and len(set(titles)) == len(titles)
    assert sum(spec.pairs for spec in declared) <= 1


@pytest.mark.parametrize("surface", [name for name, _ in ROWS])
async def test_a_cached_reading_shows_its_age_and_note(surface) -> None:
    switch = _AgedAndNoted(PLAIN_SPEC)
    switches = {PLAIN: switch}
    if surface == "telegram":
        bot = build_private_bot(OWNER, CHAT, backend=_backend(switches))
        listing = _buttons(await bot.settings.remote())
        assert "read 2m ago" in next(k for k in listing if k.startswith(PLAIN_SPEC.title))
        detail = unescape((await bot.settings.host_reply(str(PLAIN))).text)
        assert switch.note in detail
        assert "read 2m ago" in detail
    else:
        app = _app(switches)
        async with app.run_test(size=(120, 60)) as pilot:
            await pilot.pause()
            await app.show_settings(at_row=host_settings_row(PLAIN))
            await pilot.pause()
            await app.workers.wait_for_complete()
            told = settings_page.told(app, PLAIN_SPEC.title)
            assert "read 2m ago" in told, (surface, told)
            assert switch.note in told, (surface, told)
