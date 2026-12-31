"""Both surfaces draw *Antigravity sessions start connected* from what its vertical declares.

"On" opens every later session to whoever holds the owner's Google account, so what a press writes
is drawn before it (DEC-169), a press never does the opposite of what was drawn, and the answer says
which sessions it holds for. The port is the real one, over a `config.toml` in `tmp_path`.
"""

from __future__ import annotations

import re
from dataclasses import replace
from html import unescape
from pathlib import Path

import pytest
import settings_page
from backends import SessionUseCaseDouble, backend_for, declared_remote_defaults
from surfaces import surface_pairs
from tui_feedback import status as drawn_status

from remote_agents.adapters.agents.agy.remote_control_default import REMOTE_CONTROL_DEFAULT
from remote_agents.adapters.agents.claude.remote_control_default import (
    REMOTE_CONTROL_DEFAULT as CLAUDES,
)
from remote_agents.adapters.agents.claude.remote_control_default import (
    ClaudeRemoteControlDefault,
)
from remote_agents.adapters.telegram.grammar import STALE
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens import settings as console
from remote_agents.adapters.tui.screens.dashboard import SETTINGS_KEY
from remote_agents.composition.limits_source import ConfigRemoteControlDefault
from remote_agents.config import read_start_connected
from remote_agents.domain.remote_control import RemoteControlDefault

OWNER, CHAT = 7, 11
ON, OFF = RemoteControlDefault.ON, RemoteControlDefault.OFF
KEY = "agy_start_connected"
TITLE = REMOTE_CONTROL_DEFAULT.title
TITLES = {"agy": TITLE, "claude": CLAUDES.title}
CAUTIONS = REMOTE_CONTROL_DEFAULT.cautions
HOLDS_FOR = REMOTE_CONTROL_DEFAULT.holds_for


class _Sessions(SessionUseCaseDouble):
    async def refresh_readiness(self):
        return ()

    async def list_sessions(self):
        return ()


def _file(tmp_path: Path, stored: RemoteControlDefault) -> Path:
    path = tmp_path / "config.toml"
    word = "true" if stored is ON else "false"
    path.write_text(f"[limits]\n\n[remote_control]\n{KEY} = {word}\n")
    return path


def _stored(path: Path) -> RemoteControlDefault:
    return ON if read_start_connected(path, KEY) else OFF


def _backend(path: Path, agent: str = "agy"):
    backend = backend_for(
        sessions=_Sessions(),  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        catalogue=(),
        refresh_catalogue=lambda: (),
    )
    port = (
        ConfigRemoteControlDefault(path, KEY)
        if agent == "agy"
        else ClaudeRemoteControlDefault(path)
    )
    return replace(backend, remote_control_defaults=declared_remote_defaults(**{agent: port}))


class Bot:
    """The bot's Remote Control page; `press` taps the button as it was last drawn."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    def __init__(self, path: Path, agent: str = "agy") -> None:
        self.title = TITLES[agent]
        self.bot = build_private_bot(OWNER, CHAT, backend=_backend(path, agent))
        self.message = 0
        self.token = ""

    async def open(self) -> str:
        screen = await self.bot.settings.remote()
        return self._drawn(screen.text, screen.keyboard)

    def _drawn(self, text: str, keyboard) -> str:
        buttons = [button for row in keyboard for button in row]
        labels = [unmarked(unpadded(button.text)) for button in buttons]
        for label, button in zip(labels, buttons, strict=True):
            if label.startswith(self.title):
                self.message += 1
                self.token = button.callback_data
                self.bot.callbacks.bind_pending(CHAT, self.message)
        return unescape(re.sub(r"<[^>]+>", "", text)) + "\n" + "\n".join(labels)

    async def press(self) -> str:
        return await self.tap(self.token, self.message)

    async def tap(self, token: str, message: int) -> str:
        state = self.bot.callbacks.reread(token, owner_id=OWNER, chat_id=CHAT)
        assert state is not None
        said = await self.bot._reply_for(
            state.action, state.entity_id, token=token, message_id=message
        )
        return self._drawn(said["text"], said["reply_markup"].inline_keyboard)

    async def press_twice(self) -> None:
        """Two taps on one drawn button: the second lands before the page is drawn again."""
        token, message = self.token, self.message
        await self.tap(token, message)
        assert (await self.tap(token, message)).startswith(unescape(re.sub(r"<[^>]+>", "", STALE)))


class Console:
    """The console's Settings page; `press` is Enter's handler on the row."""

    def __init__(self, path: Path, agent: str = "agy") -> None:
        self.title = TITLES[agent]
        self.app = RemoteAgentsTui(
            TuiContext(
                backend=_backend(path, agent), profiles=(), attach_argv=lambda session_id: ("tmux",)
            )
        )
        self.said: list[str] = []

    async def __aenter__(self):
        self._running = self.app.run_test()
        self.pilot = await self._running.__aenter__()
        return self

    async def __aexit__(self, *error):
        await self._running.__aexit__(*error)

    def _row(self) -> tuple[str, str]:
        """The row, which the cursor opens on, and all that is told of it."""
        return settings_page.row(self.app, self.title).id, settings_page.told(self.app, self.title)

    async def open(self) -> str:
        await self.pilot.pause()
        await self.pilot.press(SETTINGS_KEY)
        await self.pilot.pause()
        screen = self.app.screen
        assert isinstance(screen, console.SettingsScreen)
        announce, status = screen.announce, screen.set_status

        def announced(text, **options):
            self.said.append(text)
            announce(text, **options)

        def stated(text, *args, **options):
            self.said.append(text)
            status(text, *args, **options)

        screen.announce, screen.set_status = announced, stated
        return self._row()[1]

    async def press(self) -> str:
        self.said.clear()
        await self.app.screen.choose(self._row()[0])
        await self.pilot.pause()
        return self._row()[1] + "\n" + "\n".join(self.said)

    def standing(self) -> str:
        """The line over the rows, which stays until something else is written there."""
        return self.app.screen._status_text()

    async def press_twice(self) -> None:
        await self.press()
        await self.press()


SURFACES = surface_pairs(telegram=Bot, tui=Console)
both = pytest.mark.parametrize(
    "surface", [open_ for _, open_ in SURFACES], ids=[n for n, _ in SURFACES]
)


@both
@pytest.mark.parametrize(("stored", "written"), [(ON, OFF), (OFF, ON)], ids=["on", "off"])
async def test_the_row_says_what_a_press_writes_and_the_answer_says_what_it_holds_for(
    surface, stored, written, tmp_path
) -> None:
    path = _file(tmp_path, stored)
    async with surface(path) as shown:
        before = await shown.open()
        assert f"{TITLE}: {stored.value}" in before or f"{TITLE} · {stored.value}" in before
        sets = "Enter sets" if surface is Console else "A press sets"
        assert f"{sets}: {written.value}. {CAUTIONS[written]}" in before
        assert CAUTIONS[stored] not in before
        after = await shown.press()
    assert _stored(path) is written
    # The bot marks the result and puts what it holds for on the line under it.
    said = (
        f"{TITLE} is now {written.value}. {HOLDS_FOR}"
        if surface is Console
        else f"✅ {TITLE} is now {written.value}\n{HOLDS_FOR}"
    )
    assert said in after
    assert f"{sets}: {stored.value}. {CAUTIONS[stored]}" in after


@both
async def test_presses_go_on_and_off_and_never_to_a_third_state(
    surface, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(console, "HOST_SETTLE_SECONDS", 0.0)
    path = _file(tmp_path, OFF)
    async with surface(path) as shown:
        seen = [await shown.open()]
        stored = []
        for _ in range(4):
            seen.append(await shown.press())
            stored.append(_stored(path))
    assert stored == [ON, OFF, ON, OFF]
    assert not any("default" in page.lower() for page in seen), "nobody else decides this"


@both
@pytest.mark.parametrize("stored", [ON, OFF], ids=str)
async def test_a_write_that_did_not_land_is_told_as_what_the_file_holds(
    surface, stored, tmp_path
) -> None:
    path = _file(tmp_path, stored)
    path.chmod(0o400)
    async with surface(path) as shown:
        await shown.open()
        after = await shown.press()
    assert _stored(path) is stored
    assert f"{TITLE} could not be changed; it is still {stored.value}." in after
    assert "remote_control.agy_start_connected" in after, "the way that is left"
    assert "is now" not in after and HOLDS_FOR not in after


@pytest.mark.parametrize("stored", [ON, OFF])
async def test_a_press_as_a_refresh_turns_the_row_over_changes_nothing(stored, tmp_path) -> None:
    """The bot changed it and the console was refreshed: a press meant for the old row is as good
    as a press the other way."""
    path = _file(tmp_path, stored)
    async with Console(path) as shown:
        await shown.open()
        other = OFF if stored is ON else ON
        _file(tmp_path, other)
        await shown.app.screen.refresh_contents()
        after = await shown.press()
        assert _stored(path) is other
        assert f"{TITLE} · {other.value}" in after


@both
async def test_an_off_that_a_broken_file_refused_is_not_told_as_done(
    surface, tmp_path, monkeypatch
) -> None:
    """The file still holds `true`, so every session connects again once it is repaired."""
    monkeypatch.setattr(console, "HOST_SETTLE_SECONDS", 0.0)
    path = _file(tmp_path, ON)
    async with surface(path) as shown:
        await shown.open()
        path.write_text(path.read_text() + "broken = = 1\n")
        after = await shown.press()
        again = await shown.press() if isinstance(shown, Console) else after
    assert "agy_start_connected = true" in path.read_text()
    for said in (after, again):
        assert f"{TITLE} is now" not in said
        assert "still off" not in said
    if surface is Console:
        for said in (after, again):
            assert f"{TITLE} could not be confirmed" in said
            assert f"{TITLE} · Last known: on" in said
    else:
        assert f"{TITLE} could not be changed or verified" in after


@pytest.mark.parametrize("surface", [Bot, Console])
async def test_a_press_over_a_broken_file_never_says_what_it_holds(surface, tmp_path) -> None:
    """No row says off: the file holds a `true` that counts again once it is repaired."""
    path = _file(tmp_path, ON)
    path.write_text(path.read_text() + "broken line here\n")
    async with surface(path) as shown:
        opened = await shown.open()
        assert f"{TITLE} · off" not in opened and f"{TITLE}: off" not in opened
        if surface is Bot:
            # A row nobody could read has no button to press.
            assert f"{TITLE} could not be read" in opened and not shown.token
            return
        after = await shown.press()
    assert "agy_start_connected = true" in path.read_text()
    assert "still off" not in after and f"{TITLE} is now" not in after
    assert "could not be confirmed" in after


async def test_the_console_bar_does_not_keep_an_on_that_a_broken_file_ended(tmp_path) -> None:
    """No session starts connected while the file is broken, so the bar may not go on saying it."""
    path = _file(tmp_path, ON)
    async with Console(path) as shown:
        for _ in range(200):
            await shown.pilot.pause(0.05)
            if "agy on" in drawn_status(shown.app):
                break
        assert "agy on" in drawn_status(shown.app)
        path.write_text(path.read_text() + "broken = = 1\n")
        await shown.app.screen._reload_remote_control_defaults()
        shown.app.screen._draw_limits()
        await shown.pilot.pause()
        assert "agy on" not in drawn_status(shown.app)
        assert "agy unavailable" in drawn_status(shown.app)


@pytest.mark.parametrize("then", ["a press", "a refresh"])
async def test_an_earlier_answer_never_stands_over_a_row_that_says_otherwise(
    then, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(console, "HOST_SETTLE_SECONDS", 0.0)
    path = _file(tmp_path, ON)
    async with Console(path) as shown:
        await shown.open()
        await shown.press()
        assert f"{TITLE} is now off" in shown.standing()
        _file(tmp_path, ON)
        if then == "a press":
            await shown.press()
        else:
            await shown.app.screen.refresh_contents()
        assert f"{TITLE} · on" in shown._row()[1]
        assert "is now" not in shown.standing()


async def test_a_second_quick_press_leaves_the_answer_to_the_first(tmp_path) -> None:
    path = _file(tmp_path, OFF)
    async with Console(path) as shown:
        await shown.open()
        await shown.press_twice()
        assert f"{TITLE} is now on. {HOLDS_FOR}" in shown.standing()


async def test_a_press_before_the_redraw_acts_on_the_drawn_row(tmp_path) -> None:
    """A refresh reads the defaults first and draws last; Enter can land between the two."""
    path = _file(tmp_path, ON)
    async with Console(path) as shown:
        await shown.open()
        _file(tmp_path, OFF)
        screen = shown.app.screen
        draw, screen._draw_settings_rows = screen._draw_settings_rows, lambda: None
        await screen._read_every_row()
        screen._draw_settings_rows = draw
        assert f"{TITLE} · on" in shown._row()[1]
        after = await shown.press()
    assert _stored(path) is OFF, "a press drawn as off opened every session to come"
    assert "Nothing was changed" in after


@both
@pytest.mark.parametrize(("stored", "written"), [(ON, OFF), (OFF, ON)], ids=["on", "off"])
async def test_a_second_quick_press_does_not_undo_the_first(
    surface, stored, written, tmp_path
) -> None:
    path = _file(tmp_path, stored)
    async with surface(path) as shown:
        await shown.open()
        await shown.press_twice()
    assert _stored(path) is written


@both
@pytest.mark.parametrize("drawn", [ON, OFF], ids=str)
async def test_a_press_never_does_the_opposite_of_what_was_drawn(surface, drawn, tmp_path) -> None:
    """The other surface pressed first. A press drawn as "off" is not to open anything."""
    path = _file(tmp_path, drawn)
    other = OFF if drawn is ON else ON
    async with surface(path) as shown:
        await shown.open()
        _file(tmp_path, other)
        await shown.press()
    assert _stored(path) is other


@both
async def test_a_press_meant_as_claude_s_off_does_not_hand_the_choice_back(
    surface, tmp_path
) -> None:
    """Claude's row steps on, off, Claude's default, and the last connects on the owner's account.
    Drawn as on and moved to off since, a press used to write that third step."""
    path = tmp_path / "settings.json"
    path.write_text('{\n  "remoteControlAtStartup": true\n}\n')
    async with surface(path, "claude") as shown:
        await shown.open()
        path.write_text('{\n  "remoteControlAtStartup": false\n}\n')
        await shown.press()
    assert await ClaudeRemoteControlDefault(path).read() is OFF


def test_the_words_before_on_name_who_gets_in_and_for_how_long() -> None:
    assert "Google account" in CAUTIONS[ON] and "until it ends" in CAUTIONS[ON]
    assert "stay reachable" in CAUTIONS[OFF]
    assert "now on" in HOLDS_FOR and "running" in HOLDS_FOR
