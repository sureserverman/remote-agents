"""Antigravity's per-computer Remote Control on both surfaces, in the words its vertical declares.

Turning it on opens this computer to the owner's Google account, so the owner must read what that
does before the press and what it came to after it (OD-44, DEC-169). Each case drives the declared
row through a surface's own path, over a program that answers as the real one was measured to.
"""

from __future__ import annotations

import asyncio
import itertools
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from html import unescape
from types import SimpleNamespace

import pytest
import settings_page
from backends import CODEX_HOST, SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from surfaces import surface_pairs
from textual import events
from textual.widgets import OptionList
from tui_feedback import status as drawn_status

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens import settings as settings_screen
from remote_agents.adapters.tui.screens.confirm import HostRemoteControlDirectionModal
from remote_agents.adapters.tui.screens.dashboard import host_settings_row
from remote_agents.application.host_remote_control import HostRemoteControlService
from remote_agents.application.reconcile import SessionLocks
from remote_agents.domain.models import ProfileId
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    RemoteControlState,
)

OWNER, CHAT = 7, 11
AGY = ProfileId("agy")
ON, OFF = "Remote Control on", "Remote Control off"
REASON = "The program gave the reason of this test."

SPEC = next(d.remote_control for d in provider_descriptors() if d.profile_id == AGY)


def _reading(name: str) -> HostRemoteControlStatus:
    connection = {
        "on": HostConnection.CONNECTED,
        "off": HostConnection.DISABLED,
        "unknown": HostConnection.UNREACHABLE,
    }[name]
    return HostRemoteControlStatus.observed(
        connection, server_name=None, reason=REASON if name == "unknown" else None
    )


class Daemon:
    """Reads `before` until it is asked to change, and `after` from then on. A change takes a
    moment, as the real one does."""

    def __init__(self, before: str, after: str) -> None:
        self.now, self.after = before, after
        self.asked: list[RemoteControlState] = []

    #: How long a reading takes.
    slow = 0.0
    #: Holds every reading until the test sets it, however long the machine takes to draw.
    lands: asyncio.Event | None = None

    async def status(self) -> HostRemoteControlStatus:
        if self.lands is not None:
            await self.lands.wait()
        await asyncio.sleep(self.slow)
        return _reading(self.now)

    async def set_state(self, desired: RemoteControlState) -> HostRemoteControlStatus:
        self.asked.append(desired)
        await asyncio.sleep(0.1)
        self.now = self.after
        return _reading(self.now)


class _Store:
    def __init__(self) -> None:
        self.claimed: set[str] = set()

    async def claim_idempotency_key(self, key: str) -> bool:
        fresh = key not in self.claimed
        self.claimed.add(key)
        return fresh


class _Sessions(SessionUseCaseDouble):
    async def refresh_readiness(self):
        return ()

    async def list_sessions(self):
        return ()


def _backend(daemon: Daemon):
    service = HostRemoteControlService(replace(SPEC, control=daemon), _Store(), SessionLocks())
    return backend_for(
        sessions=_Sessions(),  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        catalogue=(),
        refresh_catalogue=lambda: (),
        host_remote_controls={AGY: service},
    )


@dataclass(frozen=True)
class Seen:
    """What the owner read before the press and after it."""

    before: str
    after: str


def _plain(text: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", "", text)).split())


async def _bot(daemon: Daemon, presses: int, pick: RemoteControlState | None = None) -> Seen:
    boundary = build_private_bot(OWNER, CHAT, backend=_backend(daemon))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await boundary.remote_command(chat.message_update("/remote"), None)
    anchor = chat.content_messages[0].message_id

    def page() -> str:
        rows = chat.messages[anchor].reply_markup.inline_keyboard
        labels = " ".join(f"[{unmarked(unpadded(b.text))}]" for row in rows for b in row)
        return f"{_plain(chat.messages[anchor].text)} {labels}"

    before = page()
    rows = chat.messages[anchor].reply_markup.inline_keyboard
    named = {ON: RemoteControlState.ACTIVE, OFF: RemoteControlState.INACTIVE}
    buttons = {
        named[unmarked(unpadded(b.text))]: b.callback_data
        for r in rows
        for b in r
        if unmarked(unpadded(b.text)) in named
    }
    token = buttons.get(pick) or next(iter(buttons.values()), None)
    after = before
    if presses:
        await asyncio.gather(
            *(boundary.callback(chat.press(token, on=anchor), None) for _ in range(presses))
        )
        after = page()
    return Seen(before, after)


def _app(daemon: Daemon) -> RemoteAgentsTui:
    return RemoteAgentsTui(
        TuiContext(backend=_backend(daemon), profiles=(), attach_argv=lambda _: ())
    )


async def _open(app: RemoteAgentsTui, pilot) -> None:  # noqa: ANN001
    await pilot.pause()
    await app.show_settings(at_row=host_settings_row(AGY))
    await pilot.pause()
    await app.workers.wait_for_complete()


def _row(app: RemoteAgentsTui) -> str:
    return _plain(settings_page.told(app, SPEC.title))


async def _enter(app: RemoteAgentsTui) -> None:
    """The key as the terminal's driver hands it over, which waits for nothing."""
    app.post_message(events.Key("enter", "\r"))


async def _console(
    daemon: Daemon,
    presses: int,
    pick: RemoteControlState | None = None,
    before_press: Callable[[], None] = lambda: None,
) -> Seen:
    app = _app(daemon)
    async with app.run_test(size=(120, 60)) as pilot:
        await _open(app, pilot)
        before = _row(app)
        before_press()
        # What Enter on the highlighted row does, as often as the owner pressed it.
        for _ in range(presses):
            app.screen.query_one("#choices", OptionList).action_select()
        for _ in range(100):
            await pilot.pause(0.01)
            if isinstance(app.screen, HostRemoteControlDirectionModal):
                app.screen.dismiss(pick)
            elif len(daemon.asked) >= min(presses, 1) and not app.busy:
                break
        await pilot.pause(0.15 if presses > 1 else 0)
        return Seen(before, _row(app))


SURFACES = surface_pairs(telegram=_bot, tui=_console)


#: How each surface names the direction of a press before it says what that costs. The console says
#: what Enter sets where only one direction is open.
MARKS = {ON: (f"{ON}:", "Enter sets: on."), OFF: (f"{OFF}:", "Enter sets: off.")}


def _offers(text: str) -> set[str]:
    return {label for label, marks in MARKS.items() if any(mark in text for mark in marks)}


def _warned(text: str, label: str) -> str:
    """What is said from the offer of this direction on."""
    return next(text.split(mark, 1)[1] for mark in MARKS[label] if mark in text)


def _told(text: str) -> str:
    """What is said of the reading itself, without what a press costs."""
    for said in (*SPEC.cautions.values(), *(mark for marks in MARKS.values() for mark in marks)):
        text = text.replace(said, "")
    return text


def _says(text: str, *phrases: str) -> None:
    for phrase in phrases:
        assert phrase in text, f"{phrase!r} is not in {text!r}"


@pytest.mark.parametrize(("surface", "use"), SURFACES)
async def test_before_the_press_on_says_a_connected_session_may_stay(surface, use) -> None:
    seen = await use(Daemon("on", "off"), 0)
    assert _offers(seen.before) == {OFF}, surface
    _says(_warned(seen.before, OFF), "started connected may stay reachable")


@pytest.mark.parametrize(("surface", "use"), SURFACES)
@pytest.mark.parametrize("reading", ["off", "unknown"])
async def test_before_the_press_turning_on_says_what_it_does(surface, use, reading) -> None:
    seen = await use(Daemon(reading, "on"), 0)
    assert _offers(seen.before) == ({ON} if reading == "off" else {ON, OFF}), surface
    warned = _warned(seen.before, ON)
    _says(warned, "Google account", "resume conversations that were cut off", "run commands")
    _says(warned, "use quota", "stays on after a restart")
    if reading == "unknown":
        _says(seen.before, REASON, "started connected may stay reachable")


@pytest.mark.parametrize(("surface", "use"), SURFACES)
async def test_after_the_press_on_says_what_can_reach_this_computer(surface, use) -> None:
    daemon = Daemon("off", "on")
    seen = await use(daemon, 1)
    assert daemon.asked == [RemoteControlState.ACTIVE], surface
    told = _told(seen.after)
    _says(told, SPEC.title, " on ", "Google account", "until you turn this off")
    _says(told, "a restart does not end it", "cut off may go on", "use quota")
    _says(told, "not shown or managed here")


@pytest.mark.parametrize(("surface", "use"), SURFACES)
async def test_after_the_press_off_says_that_sessions_go_on(surface, use) -> None:
    daemon = Daemon("on", "off")
    seen = await use(daemon, 1)
    assert daemon.asked == [RemoteControlState.INACTIVE], surface
    told = _told(seen.after)
    _says(told, SPEC.title, " off ", "sessions running here go on")
    assert "no phone can reach" not in told and "cannot be reached" not in told


@pytest.mark.parametrize(("surface", "use"), SURFACES)
@pytest.mark.parametrize("before", ["off", "on"])
async def test_after_the_press_unknown_gives_the_reason_and_no_direction(
    surface, use, before
) -> None:
    seen = await use(Daemon(before, "unknown"), 1)
    told = _told(seen.after)
    _says(told, REASON, "unknown")
    assert not re.search(r"\b(is|now) (on|off)\b|· (on|off)\b|unreachable", told), (surface, told)
    assert "nothing could be read" not in told, "the reason may say what was read"
    assert _offers(seen.after) == {ON, OFF}


@pytest.mark.parametrize(("surface", "use"), SURFACES)
@pytest.mark.parametrize("wanted", [RemoteControlState.ACTIVE, RemoteControlState.INACTIVE])
async def test_from_an_unknown_reading_the_owner_picks_the_direction(surface, use, wanted) -> None:
    """Off above all: an unreadable switch that may be on must still have a way to be stopped."""
    daemon = Daemon("unknown", "off" if wanted is RemoteControlState.INACTIVE else "on")
    seen = await use(daemon, 1, pick=wanted)
    assert daemon.asked == [wanted], surface
    assert _offers(seen.after) == ({ON} if wanted is RemoteControlState.INACTIVE else {OFF})


@pytest.mark.parametrize(("surface", "use"), SURFACES)
@pytest.mark.parametrize("before", ["on", "off", "unknown"])
async def test_a_repeat_of_the_press_is_dropped(surface, use, before) -> None:
    daemon = Daemon(before, "off" if before == "on" else "on")
    await use(daemon, 2, pick=RemoteControlState.ACTIVE)
    assert len(daemon.asked) == 1, (surface, daemon.asked)


@pytest.mark.parametrize("before", ["on", "off"])
@pytest.mark.parametrize("gap", [0.0, 0.05, 0.15, 0.3])
async def test_a_second_enter_on_the_console_never_undoes_the_first(before, gap) -> None:
    """Two real keys. The second waits behind the change and lands on the row drawn after it,
    which offers the way back."""
    daemon = Daemon(before, "off" if before == "on" else "on")
    app = _app(daemon)
    async with app.run_test(size=(120, 60)) as pilot:
        await _open(app, pilot)
        for wait in (gap, 0.5):
            await _enter(app)
            await asyncio.sleep(wait)
        await pilot.pause()
    assert len(daemon.asked) == 1, daemon.asked


def _hold_the_clock(monkeypatch) -> None:
    """A clock that moves a little each time the screen reads it, so that a busy computer cannot
    stretch the gap between two presses. The presses together last longer than the window."""
    ticks = itertools.count(step=0.04)
    monkeypatch.setattr(settings_screen, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(settings_screen, "HOST_SETTLE_SECONDS", 0.5)


async def test_an_enter_held_down_on_an_unknown_row_asks_nothing_and_harms_nothing(
    monkeypatch,
) -> None:
    """It opens the list, which rests on Cancel, and closes it. Then it is dropped."""
    _hold_the_clock(monkeypatch)
    daemon = Daemon("unknown", "unknown")
    app = _app(daemon)
    opened: list[object] = []
    ask = app.ask_for_host_direction

    async def counted(*asked):  # noqa: ANN002, ANN202
        opened.append(asked)
        return await ask(*asked)

    monkeypatch.setattr(app, "ask_for_host_direction", counted)
    async with app.run_test(size=(120, 60)) as pilot:
        await _open(app, pilot)
        settings = app.screen
        for _ in range(40):
            await _enter(app)
            await _enter(app)
            await asyncio.sleep(0.04)
        await pilot.pause()
        assert app.screen is settings
    assert daemon.asked == []
    assert len(opened) == 1


async def test_an_enter_that_is_held_down_acts_once(monkeypatch) -> None:
    _hold_the_clock(monkeypatch)
    daemon = Daemon("on", "off")
    app = _app(daemon)
    async with app.run_test(size=(120, 60)) as pilot:
        await _open(app, pilot)
        for _ in range(30):
            await _enter(app)
            await asyncio.sleep(0.05)
        await pilot.pause()
    assert daemon.asked == [RemoteControlState.INACTIVE]


async def test_the_console_takes_the_way_back_once_the_result_has_stood(monkeypatch) -> None:
    monkeypatch.setattr(settings_screen, "HOST_SETTLE_SECONDS", 0.1)
    daemon = Daemon("off", "on")
    app = _app(daemon)
    async with app.run_test(size=(120, 60)) as pilot:
        await _open(app, pilot)
        for _ in range(2):
            await _enter(app)
            await asyncio.sleep(0.6)
        await pilot.pause()
    assert daemon.asked == [RemoteControlState.ACTIVE, RemoteControlState.INACTIVE]


async def test_a_slow_reading_does_not_hold_the_console(monkeypatch) -> None:
    """Until it lands, the bar and the row say that there is none yet, and claim nothing."""
    daemon = Daemon("on", "off")
    daemon.slow = 6.0
    app = _app(daemon)
    started = time.monotonic()
    async with app.run_test(size=(120, 60)) as pilot:
        await _open(app, pilot)
        row = _row(app)
        assert time.monotonic() - started < daemon.slow
        assert "unavailable" in row and _offers(row) == {ON, OFF}
        while "unavailable" in _row(app) and time.monotonic() - started < 5 * daemon.slow:
            await pilot.pause(0.1)
        assert " on " in _row(app) and _offers(_row(app)) == {OFF}


@pytest.mark.parametrize(
    ("drawn", "now"), [("on", "off"), ("off", "on"), ("unknown", "on"), ("unknown", "off")]
)
async def test_the_console_acts_only_in_a_direction_its_row_had_drawn(drawn, now) -> None:
    """The bot turned it between the drawing and the press. A press meant as "off" would turn it
    on, with no warning drawn before it. The bot's own button names its direction."""
    daemon = Daemon(drawn, "on")

    def turned() -> None:
        daemon.now = now

    seen = await _console(daemon, 1, before_press=turned)
    assert daemon.asked == []
    assert _offers(seen.after) == {OFF if now == "on" else ON}


@pytest.mark.parametrize("now", ["on", "off"])
async def test_a_press_before_the_first_reading_acts_in_no_direction(now) -> None:
    """The row has claimed nothing yet, so the press cannot have meant what is read after it."""
    daemon = Daemon(now, "on")
    daemon.lands = asyncio.Event()
    app = _app(daemon)
    async with app.run_test(size=(120, 60)) as pilot:
        await _open(app, pilot)
        assert "unavailable" in _row(app)
        await _enter(app)
        daemon.lands.set()
        started = time.monotonic()
        while "unavailable" in _row(app) and time.monotonic() - started < 20:
            await pilot.pause(0.05)
        await pilot.pause(0.3)
        assert daemon.asked == []
        assert _offers(_row(app)) == {OFF if now == "on" else ON}


@pytest.mark.parametrize("now", ["on", "off"])
async def test_a_press_as_the_first_reading_lands_acts_in_no_direction(now) -> None:
    """The owner saw no reading when they pressed; the row was drawn before the key was handled."""
    daemon = Daemon(now, "on")
    daemon.lands = asyncio.Event()
    app = _app(daemon)
    async with app.run_test(size=(120, 60)) as pilot:
        await _open(app, pilot)
        daemon.lands.set()
        started = time.monotonic()
        while "unavailable" in _row(app) and time.monotonic() - started < 20:
            await asyncio.sleep(0.01)
        await _enter(app)
        await pilot.pause(0.3)
        assert daemon.asked == []
        assert _offers(_row(app)) == {OFF if now == "on" else ON}


async def test_the_bar_draws_a_slow_reading_when_it_lands() -> None:
    daemon = Daemon("on", "off")
    daemon.lands = asyncio.Event()
    app = _app(daemon)
    async with app.run_test(size=(120, 60)) as pilot:
        await pilot.pause()

        def words() -> str:
            return drawn_status(app)

        assert "unavailable" in words()
        daemon.lands.set()
        started = time.monotonic()
        while "unavailable" in words() and time.monotonic() - started < 20:
            await pilot.pause(0.05)
        assert "agy on" in words()


async def test_the_sessions_list_reads_the_switches_at_once() -> None:
    """Each reading runs its agent's program; one after another, the list would wait for the sum."""
    both = asyncio.Barrier(2)

    class Meeting(Daemon):
        async def status(self) -> HostRemoteControlStatus:
            async with asyncio.timeout(5):
                await both.wait()
            return await super().status()

    def service(spec, state: str) -> HostRemoteControlService:  # noqa: ANN001
        daemon = Meeting(state, state)
        return HostRemoteControlService(replace(spec, control=daemon), _Store(), SessionLocks())

    backend = replace(
        _backend(Daemon("on", "on")),
        host_remote_controls={
            ProfileId("codex"): service(CODEX_HOST, "off"),
            AGY: service(SPEC, "on"),
        },
    )
    said = _plain(await build_private_bot(OWNER, CHAT, backend=backend)._host_remote_block())
    assert f"{CODEX_HOST.title} · off" in said and f"{SPEC.title} · on" in said
