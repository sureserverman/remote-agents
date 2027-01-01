"""Grok's Remote Control driven through its panel, measured on Grok Build 2.0.25.

The control never opens the panel to answer `status()`. A change opens it on an idle, empty,
verified Grok pane, presses only what the panel's footer names, reads the new state and closes
the panel. A fake pane advances only on an accepted guarded key, so a blind key fails as it
would against the real program.
"""

from __future__ import annotations

import asyncio
import fcntl
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import grok_panel_pane
import pytest

from remote_agents.adapters.agents.cursor import remote_control as remote_control_module
from remote_agents.adapters.agents.cursor.remote_control import (
    GrokRemoteControl,
    _parse_seen_screen,
    host_remote_control,
)
from remote_agents.adapters.agents.cursor.remote_reading import Reading, RemoteReading
from remote_agents.application.host_remote_control import host_remote_control_directions
from remote_agents.domain.models import SessionId
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    RemoteControlState,
)
from remote_agents.ports.provider_errors import ProviderUnavailable

_FIXTURES = Path(__file__).resolve().parents[4] / "fixtures" / "grok_migration"
SESSION = SessionId.new()


def _capture(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


IDLE = _capture("signed_in_idle_100.txt")
MENU = _capture("remote_menu_120.txt")
OFF = _capture("remote_off_120.txt")
LOADING = OFF.replace("Remote Control    Off", "Loading…")
CONNECTING = OFF.replace("Remote Control    Off", "Remote Control    Connecting…")
CONNECTED = _capture("remote_connected_120.txt")
PAUSED = _capture("remote_paused_120.txt")
OTHER_WINDOW = _capture("remote_other_window_120.txt")
REMOVE_CONFIRM = _capture("remote_remove_confirm_120.txt")
TRUST = _capture("remote_trust_120.txt")
SIGNED_OUT = _capture("throwaway_home/signed_out_idle.txt")


async def _no_wait(_seconds: float) -> None:
    return None


class FakePane:
    """A pane whose screen changes only when an allowed key is pressed."""

    def __init__(
        self,
        screen: str = IDLE,
        *,
        after_open: str = OFF,
        idle: bool = True,
        session: SessionId | None = SESSION,
        temporary: SessionId | None = None,
        transitions: dict[str, str] | None = None,
        slow: bool = False,
        fail_between: bool = False,
        temp_folder: str | None = None,
    ) -> None:
        self.screen_text = screen
        self.after_open = after_open
        self.idle = idle
        self.session = session
        self.temporary = temporary
        self.transitions = dict(transitions or {})
        self.slow = slow
        self.fail_between = fail_between
        self.temp_folder = temp_folder
        self.keys: list[str] = []
        self.refused: list[str] = []
        self.reads = 0
        self._active = 0
        self.max_active = 0
        self.temporary_opened = 0
        self.temporary_closed = 0

    def _session(self, session_id: SessionId) -> None:
        assert session_id in {self.session, self.temporary}

    async def idle_session(self) -> SessionId | None:
        return self.session

    @asynccontextmanager
    async def temporary_session(self):
        self.temporary_opened += 1
        try:
            yield self.temporary
        finally:
            self.temporary_closed += 1

    async def screen(self, session_id: SessionId) -> str | None:
        self._session(session_id)
        self.reads += 1
        return self.screen_text

    def temporary_folder(self) -> str | None:
        return self.temp_folder

    async def pane_idle(self, session_id: SessionId) -> bool:
        self._session(session_id)
        return self.idle

    async def _enter(self) -> None:
        self._active += 1
        self.max_active = max(self.max_active, self._active)
        try:
            if self.slow:
                await asyncio.sleep(0.01)
        finally:
            self._active -= 1

    async def open_command_menu(self, session_id: SessionId, command, allowed, between) -> bool:
        self._session(session_id)
        await self._enter()
        if not allowed(self.screen_text):
            self.refused.append("open")
            return False
        self.keys.append(command)
        self.screen_text = MENU
        if self.fail_between or not between(self.screen_text):
            self.refused.append("between")
            return False
        self.keys.append("Enter")
        self.screen_text = self.after_open
        return True

    async def press_when(self, session_id: SessionId, key: str, allowed) -> bool:
        self._session(session_id)
        await self._enter()
        if not allowed(self.screen_text):
            self.refused.append(key)
            return False
        self.keys.append(key)
        if key == "Escape":
            if self.screen_text == REMOVE_CONFIRM:
                self.screen_text = CONNECTED
            elif self.screen_text == MENU:
                self.screen_text = IDLE
            elif self.screen_text != IDLE:
                self.screen_text = IDLE
        elif key in self.transitions:
            self.screen_text = self.transitions[key]
        return True


def _control(pane: FakePane, **kwargs) -> GrokRemoteControl:
    kwargs.setdefault("sleep", _no_wait)
    return GrokRemoteControl(pane, **kwargs)


class _LoadingPane(FakePane):
    """A pane whose panel shows Loading or Connecting for a few captures after `/remote`."""

    def __init__(
        self,
        *args,
        loading_screens: tuple[str, ...] = (LOADING, CONNECTING, LOADING),
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._loading_left = 0
        self._loading_then: str | None = None
        self._loading_screens = loading_screens

    async def open_command_menu(self, session_id, command, allowed, between) -> bool:
        opened = await super().open_command_menu(session_id, command, allowed, between)
        if opened:
            self._loading_then = self.screen_text
            self.screen_text = self._loading_screens[0]
            self._loading_left = len(self._loading_screens)
        return opened

    async def screen(self, session_id):
        self._session(session_id)
        self.reads += 1
        if self._loading_left:
            index = len(self._loading_screens) - self._loading_left
            self._loading_left -= 1
            if self._loading_left == 0:
                self.screen_text = self._loading_then or self.screen_text
            return self._loading_screens[index]
        return self.screen_text


# --- status ---------------------------------------------------------------------------------


async def test_status_before_any_reading_sends_no_key_and_says_not_read_yet() -> None:
    pane = FakePane()
    control = _control(pane)

    status = await control.status()

    assert pane.keys == [] and pane.reads == 0
    assert status.connection is HostConnection.UNREACHABLE
    assert "not read yet" in (status.reason or "").lower()


async def test_status_returns_the_last_reading_with_its_age_and_sends_no_key() -> None:
    clock = [100.0]
    pane = FakePane(transitions={"Enter": CONNECTED})
    control = _control(pane, clock=lambda: clock[0])

    await control.set_state(RemoteControlState.ACTIVE)
    keys_after_change = list(pane.keys)
    reads_after_change = pane.reads
    clock[0] = 112.5

    status = await control.status()

    assert status.connection is HostConnection.CONNECTED
    assert status.state is RemoteControlState.ACTIVE
    assert status.age_seconds == pytest.approx(12.5)
    assert pane.keys == keys_after_change and pane.reads == reads_after_change


# --- switching on ---------------------------------------------------------------------------


async def test_on_opens_the_panel_presses_enter_only_on_the_switch_and_closes_it() -> None:
    pane = FakePane(after_open=OFF, transitions={"Enter": CONNECTED})
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.CONNECTED
    assert pane.keys == ["/remote", "Enter", "Enter", "Escape"]
    assert pane.refused == []
    assert "F2" not in pane.keys


async def test_a_panel_still_loading_is_waited_for_then_switched() -> None:
    pane = _LoadingPane(after_open=OFF, transitions={"Enter": CONNECTED})
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.CONNECTED
    assert pane.keys == ["/remote", "Enter", "Enter", "Escape"]
    assert pane.refused == []


class _AfterEnterPane(FakePane):
    """A pane whose panel screens after the switch's Enter follow a scripted sequence."""

    def __init__(self, *args, after_enter: tuple[str, ...], **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._after_enter = after_enter
        self._post_enter: tuple[str, ...] | None = None
        self._post_index = 0

    async def press_when(self, session_id, key, allowed) -> bool:
        pressed = await super().press_when(session_id, key, allowed)
        if pressed and key == "Enter":
            self._post_enter = self._after_enter
            self._post_index = 0
        return pressed

    async def screen(self, session_id):
        if self._post_enter is not None:
            self.screen_text = self._post_enter[min(self._post_index, len(self._post_enter) - 1)]
            self._post_index += 1
            if self._post_index >= len(self._post_enter):
                self._post_enter = None
        return await super().screen(session_id)


async def test_a_working_panel_after_enter_is_waited_for_then_read() -> None:
    working = OFF.replace("Remote Control    Off", "Remote Control    Working…")
    pane = _AfterEnterPane(after_open=OFF, after_enter=(working, CONNECTED))
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.CONNECTED
    assert pane.keys == ["/remote", "Enter", "Enter", "Escape"]


class _ClosesAfterEnterPane(FakePane):
    """A pane that closes its panel to the composer after Enter, then reopens connected."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.opens = 0

    async def open_command_menu(self, session_id, command, allowed, between) -> bool:
        self.opens += 1
        if self.opens > 1:
            self.after_open = CONNECTED
        return await super().open_command_menu(session_id, command, allowed, between)

    async def press_when(self, session_id, key, allowed) -> bool:
        pressed = await super().press_when(session_id, key, allowed)
        if pressed and key == "Enter":
            self.screen_text = IDLE
        return pressed


async def test_a_panel_closed_to_a_toast_after_enter_is_reopened_and_read() -> None:
    pane = _ClosesAfterEnterPane(after_open=OFF)
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.CONNECTED
    assert pane.opens == 2, "the panel was reopened to read the state after the toast"
    assert pane.keys == ["/remote", "Enter", "Enter", "/remote", "Enter", "Escape"]
    assert pane.refused == []


class _FailsReopenPane(FakePane):
    """A pane whose panel closes after Enter and whose next `/remote` never opens a menu."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.opens = 0

    async def open_command_menu(self, session_id, command, allowed, between) -> bool:
        self.opens += 1
        if self.opens > 1:
            self.keys.append(command)
            self.screen_text = MENU
            return False
        return await super().open_command_menu(session_id, command, allowed, between)

    async def press_when(self, session_id, key, allowed) -> bool:
        pressed = await super().press_when(session_id, key, allowed)
        if pressed and key == "Enter":
            self.screen_text = IDLE
        return pressed


async def test_a_failed_reopen_clears_the_command_draft_it_typed() -> None:
    pane = _FailsReopenPane(after_open=OFF)
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert "could not be read after the press" in (status.reason or "")
    assert "may have changed" in (status.reason or "")
    assert "nothing was pressed" not in (status.reason or "")
    assert pane.keys == ["/remote", "Enter", "Enter", "/remote", "Escape"]
    assert pane.screen_text == IDLE


async def test_a_panel_that_never_settles_after_enter_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(remote_control_module, "PANEL_LOAD_SECONDS", 0.05)
    pane = _AfterEnterPane(after_open=OFF, after_enter=(LOADING,))
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert "could not be read after the press" in (status.reason or "")
    assert "nothing was pressed" not in (status.reason or "")
    assert "Escape" in pane.keys


class _DelayedFramePane(FakePane):
    """A pane whose panel frame appears one capture after the menu Enter."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._after_frame: str | None = None
        self._blank = 0

    async def open_command_menu(self, session_id, command, allowed, between) -> bool:
        opened = await super().open_command_menu(session_id, command, allowed, between)
        if opened:
            self._after_frame = self.screen_text
            self.screen_text = IDLE
            self._blank = 1
        return opened

    async def screen(self, session_id):
        if self._blank:
            self._blank = 0
            self.screen_text = self._after_frame or self.screen_text
            self._after_frame = None
            self.reads += 1
            return IDLE
        return await super().screen(session_id)


async def test_a_delayed_first_panel_frame_is_waited_for() -> None:
    pane = _DelayedFramePane(after_open=OFF, transitions={"Enter": CONNECTED})
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.CONNECTED
    assert pane.keys == ["/remote", "Enter", "Enter", "Escape"]


async def test_on_from_connected_changes_nothing_and_still_closes_the_panel() -> None:
    pane = FakePane(after_open=CONNECTED)
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.CONNECTED
    assert pane.keys == ["/remote", "Enter", "Escape"]


async def test_on_resumes_a_paused_panel() -> None:
    pane = FakePane(after_open=PAUSED, transitions={"Enter": CONNECTED})
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.CONNECTED
    assert pane.keys == ["/remote", "Enter", "Enter", "Escape"]


async def test_on_in_another_window_presses_no_action_key_and_closes_the_panel() -> None:
    pane = FakePane(after_open=OTHER_WINDOW)
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.CONNECTED
    assert status.state is RemoteControlState.ACTIVE
    assert "another Grok window" in (status.note or "")
    assert pane.keys == ["/remote", "Enter", "Escape"]


# --- switching off --------------------------------------------------------------------------


async def test_off_removes_the_computer_with_x_then_enter_and_closes_the_panel() -> None:
    pane = FakePane(
        after_open=CONNECTED,
        transitions={"x": REMOVE_CONFIRM, "Enter": OFF},
    )
    control = _control(pane)

    status = await control.set_state(RemoteControlState.INACTIVE)

    assert status.connection is HostConnection.DISABLED
    assert status.state is RemoteControlState.INACTIVE
    assert pane.keys == ["/remote", "Enter", "x", "Enter", "Escape"]


async def test_off_when_already_off_presses_no_action_key_and_closes_the_panel() -> None:
    pane = FakePane(after_open=OFF)
    control = _control(pane)

    status = await control.set_state(RemoteControlState.INACTIVE)

    assert status.connection is HostConnection.DISABLED
    assert pane.keys == ["/remote", "Enter", "Escape"]


# --- screens other than the expected panel -------------------------------------------------


@pytest.mark.parametrize(
    ("after_open", "words"),
    [
        (TRUST, ("trust", "folder")),
        (SIGNED_OUT, ("signed out", "sign in")),
    ],
)
async def test_a_trust_or_sign_in_screen_is_reported_and_answered_by_nothing(after_open, words):
    pane = FakePane(after_open=after_open)
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert all(word in (status.reason or "").lower() for word in words)
    assert pane.keys == ["/remote", "Enter"], "only opening was typed; nothing on the dialog"


async def test_a_changed_panel_is_reported_no_action_is_pressed_and_the_panel_closes() -> None:
    changed = OFF.replace("Remote Control    Off", "Remote Control    Maybe")
    pane = FakePane(after_open=changed)
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert "panel" in (status.reason or "").lower()
    assert pane.keys == ["/remote", "Enter", "Escape"]


async def test_a_panel_that_does_not_read_the_wanted_action_closes_without_pressing_enter() -> None:
    # The screen still reads Off with Enter turn on, but the footer disagrees with the switch:
    # the reader refuses it, so no action is pressed and the panel is closed with Escape.
    changed = OFF.replace("Enter turn on", "Enter pause")
    pane = FakePane(after_open=changed)
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert pane.keys == ["/remote", "Enter", "Escape"]


async def test_a_failed_command_menu_clears_its_own_draft_with_escape() -> None:
    pane = FakePane(fail_between=True)
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert pane.keys == ["/remote", "Escape"]
    assert pane.screen_text == IDLE


async def test_a_failed_turn_off_after_x_closes_confirmation_and_panel_with_escapes() -> None:
    pane = FakePane(after_open=CONNECTED, transitions={"x": REMOVE_CONFIRM})
    control = _control(pane)

    status = await control.set_state(RemoteControlState.INACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert pane.keys == ["/remote", "Enter", "x", "Enter", "Escape", "Escape"]
    assert pane.screen_text == IDLE


async def test_a_trust_screen_in_a_temporary_pane_names_the_folder_it_closed() -> None:
    temp = SessionId.new()
    pane = FakePane(
        screen=TRUST,
        session=None,
        temporary=temp,
        idle=False,
        temp_folder="/state/remote-control/cursor-agent",
    )
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert "/state/remote-control/cursor-agent" in (status.reason or "")
    assert "closed" in (status.reason or "").lower()
    assert pane.keys == []
    assert pane.temporary_opened == 1 and pane.temporary_closed == 1


async def test_an_unexpected_state_after_enter_is_reported_and_the_panel_is_closed() -> None:
    pane = FakePane(after_open=OFF, transitions={"Enter": PAUSED})
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert "paused" in (status.reason or "").lower()
    assert pane.keys == ["/remote", "Enter", "Enter", "Escape"]


# --- the pane it may use --------------------------------------------------------------------


async def test_no_idle_session_opens_nothing_when_no_temporary_pane_can_start() -> None:
    pane = FakePane(session=None)
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert "idle" in (status.reason or "").lower()
    assert pane.keys == []
    assert pane.temporary_opened == 1 and pane.temporary_closed == 1


async def test_no_idle_session_uses_a_temporary_pane_and_closes_it() -> None:
    temp = SessionId.new()
    pane = FakePane(
        session=None,
        temporary=temp,
        after_open=OFF,
        transitions={"Enter": CONNECTED},
    )
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.CONNECTED
    assert status.age_seconds == 0.0
    assert "pane was opened and closed" in (status.note or "")
    assert pane.temporary_opened == 1 and pane.temporary_closed == 1
    assert pane.keys == ["/remote", "Enter", "Enter", "Escape"]


async def test_a_temporary_pane_is_used_without_touching_an_idle_one_and_is_closed_on_refusal() -> (
    None
):
    idle = FakePane(session=SESSION, after_open=OFF, transitions={"Enter": CONNECTED})
    control = _control(idle)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.CONNECTED
    assert idle.temporary_opened == 0 and idle.temporary_closed == 0

    temp = SessionId.new()
    refusing = FakePane(
        session=None,
        temporary=temp,
        after_open=OFF.replace("Off", "Maybe"),
    )
    status = await _control(refusing).set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert refusing.temporary_opened == 1 and refusing.temporary_closed == 1
    assert refusing.keys == ["/remote", "Enter", "Escape"]


async def test_an_unwired_control_says_so_without_a_key() -> None:
    control = GrokRemoteControl()

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert "wired" in (status.reason or "").lower()


def test_an_unknown_screen_never_echoes_what_the_provider_printed() -> None:
    poison = "/home/operator/.grok/auth.json token=sk-abcdef0123456789"
    said = _parse_seen_screen(poison)

    assert poison not in said
    assert "auth.json" not in said and "sk-abcdef" not in said


async def test_a_non_idle_pane_gets_no_key() -> None:
    pane = FakePane(idle=False)
    control = _control(pane)

    status = await control.set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert "idle" in (status.reason or "").lower()
    assert pane.keys == []


async def test_an_unknown_direction_is_refused_before_any_key() -> None:
    pane = FakePane()
    control = _control(pane)

    with pytest.raises(ValueError):
        await control.set_state(RemoteControlState.UNKNOWN)

    assert pane.keys == []


# --- locking and pairing --------------------------------------------------------------------


async def test_two_callers_in_one_process_are_serialised(tmp_path: Path) -> None:
    pane = FakePane(after_open=OFF, transitions={"Enter": CONNECTED}, slow=True)
    control = _control(pane, lock=tmp_path / "grok-remote.lock")

    first, second = await asyncio.gather(
        control.set_state(RemoteControlState.ACTIVE),
        control.set_state(RemoteControlState.ACTIVE),
    )

    assert first.connection is HostConnection.CONNECTED
    assert second.connection is HostConnection.CONNECTED
    assert pane.max_active == 1


async def test_a_peer_process_holding_the_lock_serialises_the_change(tmp_path: Path) -> None:
    lock = tmp_path / "grok-remote.lock"
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import fcntl, sys, time\n"
                "f = open(sys.argv[1], 'w')\n"
                "fcntl.flock(f, fcntl.LOCK_EX)\n"
                "print('locked', flush=True)\n"
                "time.sleep(0.35)\n"
            ),
            str(lock),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "locked"
        pane = FakePane(after_open=OFF, transitions={"Enter": CONNECTED})
        control = _control(pane, lock=lock)
        started = time.monotonic()

        status = await control.set_state(RemoteControlState.ACTIVE)

        assert status.connection is HostConnection.CONNECTED
        assert time.monotonic() - started >= 0.25
    finally:
        holder.wait(timeout=5)


async def test_a_lock_held_past_the_wait_refuses_before_any_key(tmp_path: Path) -> None:
    lock = tmp_path / "grok-remote.lock"
    handle = lock.open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        pane = FakePane(after_open=OFF, transitions={"Enter": CONNECTED})
        control = _control(pane, lock=lock, lock_wait=0.05)

        status = await control.set_state(RemoteControlState.ACTIVE)

        assert status.connection is HostConnection.UNREACHABLE
        assert "another change" in (status.reason or "").lower()
        assert pane.keys == []
    finally:
        handle.close()


class _LeftoverPane(FakePane):
    """A pane with a session that a killed service left behind."""

    def __init__(self, left: bool = True) -> None:
        super().__init__()
        self.left, self.ended = left, 0

    def has_leftover(self) -> bool:
        return self.left

    async def end_leftover(self) -> bool:
        self.ended += 1
        self.left = False
        return True


async def test_a_leftover_is_ended_only_once_a_press_elsewhere_is_over(tmp_path: Path) -> None:
    """The console's press holds the lock, and its pane looks just like a leftover."""
    lock = tmp_path / "grok-remote.lock"
    with lock.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        pane = _LeftoverPane()
        control = _control(pane, lock=lock, lock_wait=0.05)
        assert await control.end_leftover() is False
        assert pane.ended == 0, "the console's press was cut off"

        patient = _control(pane, lock=lock, lock_wait=5.0)
        waiting = asyncio.create_task(patient.end_leftover())
        await asyncio.sleep(0.05)
        assert pane.ended == 0
        pane.left = False  # the press ends, and closes its own pane
    assert await asyncio.wait_for(waiting, 5) is False
    assert pane.ended == 0


async def test_with_nothing_left_a_start_takes_no_lock_and_ends_nothing(tmp_path: Path) -> None:
    pane, lock = _LeftoverPane(left=False), tmp_path / "state" / "grok-remote.lock"
    assert await _control(pane, lock=lock).end_leftover() is False
    assert pane.ended == 0 and not lock.parent.exists()
    assert await GrokRemoteControl().end_leftover() is False


async def test_grok_has_no_pairing_code_to_mint() -> None:
    control = _control(FakePane())
    with pytest.raises(ProviderUnavailable):
        await control.pair()


def test_the_unmeasured_pairing_screen_declares_no_requests_or_approval() -> None:
    record = Path(__file__).resolve().parents[5] / "docs" / "acceptance-grok-remote-control.md"
    assert "Verdict (pairing): not measured: no device asked" in record.read_text(encoding="utf-8")
    spec = host_remote_control()
    assert spec.title == "Grok Remote Control"
    assert spec.row == "Grok · this computer"
    assert spec.pairs is False
    assert spec.requests is None
    assert not hasattr(spec.control, "approve")
    assert not hasattr(spec.control, "refuse")


# --- unknown from the first key -------------------------------------------------------------

_BOTH = (RemoteControlState.ACTIVE, RemoteControlState.INACTIVE)
_LONG_AGO = 1_000.0


def _reading(tmp_path: Path, connection: HostConnection) -> Path:
    """The shared reading as an earlier press left it."""
    path = tmp_path / "remote-control" / "cursor-agent.reading"
    status = HostRemoteControlStatus.observed(connection, server_name=None)
    assert RemoteReading(path).write(Reading(status, _LONG_AGO))
    return path


def _sharing(pane, reading: Path, **kwargs) -> GrokRemoteControl:
    control = _control(pane, clock=lambda: _LONG_AGO + 60, **kwargs)
    control.bind_pane(pane, lock=reading.with_suffix(".lock"), reading=reading)
    return control


async def _row(reading: Path) -> HostRemoteControlStatus:
    """What another process shows."""
    return await _sharing(FakePane(), reading).status()


class _StopsAfterKey(FakePane):
    """A pane whose first read after one key raises: a tmux error, or the press cancelled."""

    def __init__(self, *args, key: str, stop: type[BaseException], **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._key = key
        self._stop = stop
        self._stopped = False

    async def press_when(self, session_id, key, allowed) -> bool:
        pressed = await super().press_when(session_id, key, allowed)
        self._stopped = self._stopped or (pressed and key == self._key)
        return pressed

    async def screen(self, session_id):
        if self._stopped:
            raise self._stop("stopped")
        return await super().screen(session_id)


@pytest.mark.parametrize("stop", [RuntimeError, asyncio.CancelledError])
@pytest.mark.parametrize(
    ("desired", "key"),
    [
        (RemoteControlState.ACTIVE, "Enter"),
        (RemoteControlState.INACTIVE, "x"),
        (RemoteControlState.INACTIVE, "Enter"),
    ],
)
async def test_a_press_stopped_after_its_key_leaves_the_row_unknown(
    tmp_path: Path, desired, key, stop
) -> None:
    turn_on = desired is RemoteControlState.ACTIVE
    reading = _reading(tmp_path, HostConnection.DISABLED if turn_on else HostConnection.CONNECTED)
    pane = _StopsAfterKey(
        after_open=OFF if turn_on else CONNECTED,
        transitions={"x": REMOVE_CONFIRM, "Enter": CONNECTED if turn_on else OFF},
        key=key,
        stop=stop,
    )

    if stop is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            await _sharing(pane, reading).set_state(desired)
    else:
        answered = await _sharing(pane, reading).set_state(desired)
        assert answered.state is RemoteControlState.UNKNOWN
        assert "may have changed" in (answered.reason or "")

    row = await _row(reading)
    assert row.state is RemoteControlState.UNKNOWN
    assert host_remote_control_directions(row) == _BOTH


@pytest.mark.parametrize("direction", ["on", "off"])
def test_a_process_killed_after_enter_leaves_the_row_unknown(tmp_path: Path, direction) -> None:
    before = HostConnection.DISABLED if direction == "on" else HostConnection.CONNECTED
    reading = _reading(tmp_path, before)

    done = subprocess.run(
        [
            sys.executable,
            grok_panel_pane.__file__,
            str(reading.with_suffix(".lock")),
            str(reading),
            direction,
            "killed",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert done.returncode == -9, done.stderr
    row = asyncio.run(_row(reading))
    assert row.state is RemoteControlState.UNKNOWN
    assert host_remote_control_directions(row) == _BOTH


async def test_a_key_that_may_not_have_been_sent_leaves_the_row_unknown(tmp_path: Path) -> None:
    class SendFails(FakePane):
        async def press_when(self, session_id, key, allowed) -> bool:
            if key == "Enter" and allowed(self.screen_text):
                return False
            return await super().press_when(session_id, key, allowed)

    reading = _reading(tmp_path, HostConnection.DISABLED)

    answered = await _sharing(SendFails(after_open=OFF), reading).set_state(
        RemoteControlState.ACTIVE
    )

    assert "may have changed" in (answered.reason or "")
    assert (await _row(reading)).state is RemoteControlState.UNKNOWN


async def test_a_state_other_than_the_one_asked_for_leaves_the_row_unknown(tmp_path: Path) -> None:
    reading = _reading(tmp_path, HostConnection.DISABLED)
    pane = FakePane(after_open=OFF, transitions={"Enter": OFF})

    await _sharing(pane, reading).set_state(RemoteControlState.ACTIVE)

    assert (await _row(reading)).state is RemoteControlState.UNKNOWN, (
        "a panel not redrawn yet still says Off"
    )


class _ChangesBeforeTheKey(FakePane):
    """The panel is another by the time the key is judged, so no key is sent."""

    async def press_when(self, session_id, key, allowed) -> bool:
        if key == "Enter":
            self.screen_text = REMOVE_CONFIRM
        return await super().press_when(session_id, key, allowed)


class _ListingFails(FakePane):
    async def pane_idle(self, session_id):
        raise RuntimeError("tmux did not answer")


@pytest.mark.parametrize(
    "pane",
    [
        pytest.param(lambda: FakePane(idle=False), id="busy pane"),
        pytest.param(lambda: FakePane(session=None), id="no pane"),
        pytest.param(lambda: FakePane(fail_between=True), id="no menu"),
        pytest.param(lambda: FakePane(after_open=SIGNED_OUT), id="signed out"),
        pytest.param(lambda: FakePane(after_open=OFF.replace("Off", "Maybe")), id="new panel"),
        pytest.param(lambda: _ChangesBeforeTheKey(after_open=OFF), id="changed before the key"),
        pytest.param(lambda: _ListingFails(), id="tmux error before a key"),
    ],
)
async def test_a_refusal_before_any_key_is_not_made_unknown(tmp_path: Path, pane) -> None:
    reading = _reading(tmp_path, HostConnection.DISABLED)

    answered = await _sharing(pane(), reading).set_state(RemoteControlState.ACTIVE)

    assert answered.state is RemoteControlState.UNKNOWN and answered.reason
    assert "may have changed" not in answered.reason
    row = await _row(reading)
    assert row.connection is HostConnection.DISABLED
    assert row.age_seconds is not None


async def test_a_change_that_waited_in_vain_does_not_make_the_reading_unknown(
    tmp_path: Path,
) -> None:
    reading = _reading(tmp_path, HostConnection.CONNECTED)
    with reading.with_suffix(".lock").open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        control = _sharing(FakePane(), reading, lock_wait=0.05)
        await control.set_state(RemoteControlState.INACTIVE)

    assert (await _row(reading)).connection is HostConnection.CONNECTED


async def test_a_panel_read_before_a_refusal_replaces_an_unknown_or_older_reading(
    tmp_path: Path,
) -> None:
    # The row says Off; the panel says On and offers no way to turn it off.
    reading = _reading(tmp_path, HostConnection.DISABLED)
    pane = _ChangesBeforeTheKey(after_open=PAUSED)

    await _sharing(pane, reading).set_state(RemoteControlState.ACTIVE)

    row = await _row(reading)
    assert row.connection is HostConnection.CONNECTED
    assert row.age_seconds == 0.0


async def test_no_key_is_pressed_when_unknown_cannot_be_written_first(
    tmp_path: Path, monkeypatch
) -> None:
    reading = _reading(tmp_path, HostConnection.DISABLED)
    monkeypatch.setattr(RemoteReading, "write", lambda _self, _reading: False)
    pane = FakePane(after_open=OFF, transitions={"Enter": CONNECTED})

    answered = await _sharing(pane, reading).set_state(RemoteControlState.ACTIVE)

    assert pane.keys == ["/remote", "Enter", "Escape"], "the panel was opened and closed only"
    assert answered.reason == "The reading could not be written down first. Nothing was changed."


async def test_a_reading_that_cannot_be_replaced_is_dropped_to_unknown(
    tmp_path: Path, monkeypatch
) -> None:
    reading = _reading(tmp_path, HostConnection.DISABLED)

    def full(*_arguments):
        raise OSError("no space left on device")

    monkeypatch.setattr("os.write", full)
    await _sharing(FakePane(after_open=CONNECTED), reading).set_state(RemoteControlState.ACTIVE)
    monkeypatch.undo()

    assert (await _row(reading)).state is RemoteControlState.UNKNOWN


# --- the reopen: bounded, patient, and closed whatever happens -------------------------------


class _FlickeringPane(FakePane):
    """After the switch's Enter the panel shows Loading and closes again, or is never seen."""

    def __init__(self, *args, seen: bool, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.opens = 0
        self._seen = seen

    async def open_command_menu(self, session_id, command, allowed, between) -> bool:
        self.opens += 1
        if self.opens > 500:
            raise AssertionError("reopened without end")
        return await super().open_command_menu(session_id, command, allowed, between)

    async def press_when(self, session_id, key, allowed) -> bool:
        pressed = await super().press_when(session_id, key, allowed)
        if pressed and key == "Enter":
            self.screen_text = IDLE
            self.after_open = LOADING if self._seen else IDLE
        return pressed

    async def screen(self, session_id):
        shown = await super().screen(session_id)
        if shown == LOADING:
            self.screen_text = IDLE
        await asyncio.sleep(0.001)
        return shown


@pytest.mark.parametrize("seen", [True, False])
async def test_a_reopen_that_never_settles_ends_at_the_deadline(monkeypatch, seen) -> None:
    monkeypatch.setattr(remote_control_module, "PANEL_LOAD_SECONDS", 0.05)
    pane = _FlickeringPane(after_open=OFF, seen=seen)

    status = await _control(pane).set_state(RemoteControlState.ACTIVE)

    assert 1 < pane.opens < 500
    assert status.state is RemoteControlState.UNKNOWN
    assert "may have changed" in (status.reason or "")
    assert pane.screen_text == IDLE


class _SlowPanelPane(FakePane):
    """A panel drawn many captures after its `/remote`; anything typed before lands in it."""

    def __init__(self, *args, draws_after: int = 12, slow_from: int = 1, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.opens = 0
        self.typed_into_the_panel = 0
        self._draws_after = draws_after
        self._slow_from = slow_from
        self._left = 0
        self._then = ""

    async def open_command_menu(self, session_id, command, allowed, between) -> bool:
        if self._left:
            self.typed_into_the_panel += 1
            return True
        self.opens += 1
        opened = await super().open_command_menu(session_id, command, allowed, between)
        if opened and self.opens >= self._slow_from:
            self._then, self.screen_text = self.screen_text, IDLE
            self._left = self._draws_after
        return opened

    async def press_when(self, session_id, key, allowed) -> bool:
        pressed = await super().press_when(session_id, key, allowed)
        if pressed and key == "Enter":
            self.screen_text = IDLE
            self.after_open = CONNECTED
        return pressed

    async def screen(self, session_id):
        if self._left:
            self._left -= 1
            if not self._left:
                self.screen_text = self._then
        return await super().screen(session_id)


@pytest.mark.parametrize("slow_from", [1, 2], ids=["the first panel", "the reopened one"])
async def test_a_slowly_drawn_reopen_gets_no_second_command(monkeypatch, slow_from) -> None:
    monkeypatch.setattr(remote_control_module, "PANEL_FRAME_GRACE_SECONDS", 0.0)
    pane = _SlowPanelPane(after_open=OFF, slow_from=slow_from)

    status = await _control(pane).set_state(RemoteControlState.ACTIVE)

    assert pane.typed_into_the_panel == 0
    assert pane.opens == 2, "opened once, and once more after the toast"
    assert status.connection is HostConnection.CONNECTED
    assert pane.screen_text == IDLE


async def test_a_panel_that_never_opens_or_reopens_ends_the_press_and_says_why(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(remote_control_module, "PANEL_LOAD_SECONDS", 0.05)
    reading = _reading(tmp_path, HostConnection.DISABLED)
    pane = _SlowPanelPane(after_open=OFF, draws_after=10**9)

    status = await _sharing(pane, reading).set_state(RemoteControlState.ACTIVE)

    assert status.reason == "Grok's Remote Control panel did not open; nothing was changed."
    assert pane.keys == ["/remote", "Enter"]
    assert (await _row(reading)).connection is HostConnection.DISABLED


class _OneTmuxError(_ClosesAfterEnterPane):
    """Every step of a change that reopens its panel, with tmux failing at one of them.

    `late` fails once the key or the command has reached the pane, as a timeout does.
    """

    def __init__(self, *, fails_at: int, how: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self._left = fails_at
        self._how = how
        self.failed = False

    def _fails(self) -> bool:
        self._left -= 1
        self.failed = self.failed or self._left == 0
        return self._left == 0

    async def open_command_menu(self, session_id, command, allowed, between) -> bool:
        fails = self._fails()
        if fails and self._how == "draft":
            self.keys.append(command)
            self.screen_text = MENU
        elif not fails or self._how == "late":
            opened = await super().open_command_menu(session_id, command, allowed, between)
            if not fails:
                return opened
        raise RuntimeError("tmux did not answer")

    async def press_when(self, session_id, key, allowed) -> bool:
        fails = self._fails()
        if not fails or self._how == "late":
            pressed = await super().press_when(session_id, key, allowed)
            if not fails:
                return pressed
        raise RuntimeError("tmux did not answer")

    async def screen(self, session_id):
        if self._fails():
            if self._how == "unreadable":
                return None
            raise RuntimeError("tmux did not answer")
        return await super().screen(session_id)


@pytest.mark.parametrize("how", ["early", "late", "draft", "unreadable"])
async def test_every_tmux_error_around_a_reopen_closes_what_the_press_opened(
    tmp_path: Path, how
) -> None:
    for fails_at in range(1, 40):
        reading = _reading(tmp_path, HostConnection.DISABLED)
        pane = _OneTmuxError(fails_at=fails_at, how=how, after_open=OFF)

        await _sharing(pane, reading).set_state(RemoteControlState.ACTIVE)

        step = f"{how}, call {fails_at}: {pane.keys}"
        assert pane.screen_text == IDLE, step
        if pane.keys.count("Enter") >= 2:
            assert (await _row(reading)).connection is not HostConnection.DISABLED, step
        if not pane.failed:
            break
    else:
        pytest.fail("the change never ran to its end")
    assert fails_at > 8, "each step of the change was failed once"


async def test_a_cancelled_reopen_closes_its_panel(tmp_path: Path) -> None:
    class Cancelled(_ClosesAfterEnterPane):
        async def screen(self, session_id):
            if self.opens == 2 and self.screen_text != IDLE and "/cancelled" not in self.keys:
                self.keys.append("/cancelled")
                raise asyncio.CancelledError
            return await super().screen(session_id)

    pane = Cancelled(after_open=OFF)

    with pytest.raises(asyncio.CancelledError):
        await _control(pane).set_state(RemoteControlState.ACTIVE)

    assert "/cancelled" in pane.keys
    assert pane.screen_text == IDLE


async def test_a_reopen_on_a_tmux_that_stays_down_still_ends(tmp_path: Path) -> None:
    class Down(FakePane):
        async def screen(self, session_id):
            if "Enter" in self.keys:
                raise RuntimeError("no server running")
            return await super().screen(session_id)

    status = await asyncio.wait_for(
        _control(Down(after_open=OFF)).set_state(RemoteControlState.ACTIVE), 5
    )

    assert status.state is RemoteControlState.UNKNOWN


# --- only its own unsent command is cleared --------------------------------------------------


def _holding(draft: str) -> str:
    (box,) = [row for row in IDLE.splitlines() if row.startswith("  │ ❯")]
    return IDLE.replace(box, f"  │ ❯ {draft}".ljust(len(box) - 1) + "│")


class _MenuNeverOpens(FakePane):
    """The guarded open sends no Enter, and the pane shows `left` from then on."""

    def __init__(self, left: str) -> None:
        super().__init__()
        self.left = left

    async def open_command_menu(self, _session, _command, _allowed, _between) -> bool:
        self.screen_text = self.left
        return False

    async def press_when(self, session_id, key, allowed) -> bool:
        if not allowed(self.screen_text):
            self.refused.append(key)
            return False
        self.keys.append(key)
        return True


@pytest.mark.parametrize(
    "left",
    [
        "  ❯ look at ~/dev/infra/remote-agents\n" + IDLE,
        "  ❯ /remote\n" + IDLE,
        _holding("fix ~/dev/infra/remote-agents"),
        _holding("/remote-agents"),
        "  ❯ /remote\n" + _capture("permission_card_unfocused_100.txt"),
    ],
    ids=["a path said earlier", "the command said earlier", "a draft", "a longer word", "a card"],
)
async def test_nothing_is_pressed_over_words_that_only_mention_the_command(left: str) -> None:
    pane = _MenuNeverOpens(left)

    status = await _control(pane).set_state(RemoteControlState.ACTIVE)

    assert status.connection is HostConnection.UNREACHABLE
    assert pane.keys == []


async def test_an_escape_that_was_not_sent_does_not_count() -> None:
    class _Flaky(_MenuNeverOpens):
        failures = 3

        async def press_when(self, session_id, key, allowed) -> bool:
            if self.failures:
                self.failures -= 1
                return False
            self.screen_text = IDLE
            return await super().press_when(session_id, key, lambda _screen: True)

    pane = _Flaky(_holding("/remote"))

    await _control(pane).set_state(RemoteControlState.ACTIVE)

    assert pane.keys == ["Escape"] and pane.screen_text == IDLE


async def test_a_command_that_will_not_clear_gets_a_few_escapes_at_most() -> None:
    pane = _MenuNeverOpens(_holding("/remote"))

    await _control(pane).set_state(RemoteControlState.ACTIVE)

    assert pane.keys == ["Escape"] * len(pane.keys)
    assert 1 <= len(pane.keys) <= 3
