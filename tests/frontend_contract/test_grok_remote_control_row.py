"""Grok's per-computer Remote Control on both surfaces, from its own declaration.

The switch lives in Grok's own panel, read only when it is pressed. Both surfaces therefore draw
Grok's row from the descriptor, with the last reading and how old it is; a press acts on the
value the row showed; and a press that had to open a temporary Grok pane says so in the result.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import replace
from html import unescape
from pathlib import Path

import pytest
import settings_page
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from grok_panel_pane import PanelPane, no_wait
from grok_phone_panel import Phone, PhonePane
from surfaces import surface_pairs
from textual.widgets import OptionList
from tui_feedback import announcements
from tui_feedback import status as drawn_status

from remote_agents.adapters.agents.cursor.remote_control import GrokRemoteControl
from remote_agents.adapters.agents.cursor.remote_control import host_remote_control as grok_spec
from remote_agents.adapters.agents.cursor.remote_reading import Reading, RemoteReading
from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import (
    build_private_bot,
    owner_commands,
    unmarked,
)
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.confirm import HostPhonesModal
from remote_agents.adapters.tui.screens.dashboard import host_settings_row
from remote_agents.application.host_remote_control import (
    HOST_REMOTE_CONTROL_LABELS,
    HostRemoteControlCommand,
    HostRemoteControlService,
)
from remote_agents.application.reconcile import SessionLocks
from remote_agents.domain.models import ProfileId
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    RemoteControlState,
)

OWNER, CHAT = 7, 11
GROK = ProfileId("cursor-agent")
SPEC = grok_spec()
ON = HOST_REMOTE_CONTROL_LABELS[RemoteControlState.ACTIVE]
OFF = HOST_REMOTE_CONTROL_LABELS[RemoteControlState.INACTIVE]
NOTE = "A Grok pane was opened and closed for it."


class _Sessions(SessionUseCaseDouble):
    async def refresh_readiness(self):
        return ()

    async def list_sessions(self):
        return ()


class Switch:
    """A scripted switch shaped like HostRemoteControlService, with settable status."""

    def __init__(
        self, status: HostRemoteControlStatus, *, after: HostRemoteControlStatus | None = None
    ):
        self.spec = SPEC
        self.current = status
        self.after = after
        self.calls: list[str] = []

    async def status(self) -> HostRemoteControlStatus:
        self.calls.append("status")
        return self.current

    async def set_state(self, command):
        self.calls.append(f"set_state:{command.desired_state.value}")
        if self.after is not None:
            self.current = self.after
        return self.current


def _status(
    connection: HostConnection,
    *,
    age: float | None = None,
    note: str | None = None,
) -> HostRemoteControlStatus:
    status = HostRemoteControlStatus.observed(connection, server_name=None)
    changes: dict[str, object] = {}
    if age is not None:
        changes["age_seconds"] = age
    if note is not None:
        changes["note"] = note
    return replace(status, **changes)


def _backend(switch: Switch):
    return backend_for(
        sessions=_Sessions(),  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        catalogue=(),
        refresh_catalogue=lambda: (),
        host_remote_controls={GROK: switch},
    )


def _buttons(message) -> dict[str, str]:
    rows = getattr(message, "keyboard", None)
    if rows is None:
        rows = message["reply_markup"].inline_keyboard
    return {unmarked(unpadded(b.text)): b.callback_data for row in rows for b in row}


def _plain(text: str) -> str:
    return unescape(text)


async def _telegram_row(switch: Switch) -> str:
    bot = build_private_bot(OWNER, CHAT, backend=_backend(switch))
    labels = _buttons(await bot.settings.remote())
    return next(label for label in labels if label.startswith(SPEC.title))


async def _tui_row(switch: Switch) -> str:
    app = RemoteAgentsTui(
        TuiContext(backend=_backend(switch), profiles=(), attach_argv=lambda _: ())
    )
    async with app.run_test(size=(120, 60)) as pilot:
        await pilot.pause()
        await app.show_settings(at_row=host_settings_row(GROK))
        await pilot.pause()
        await app.workers.wait_for_complete()
        return settings_page.told(app, SPEC.title)


async def _telegram_detail(switch: Switch) -> str:
    bot = build_private_bot(OWNER, CHAT, backend=_backend(switch))
    return _plain((await bot.settings.host_reply(str(GROK))).text)


async def _telegram_press(switch: Switch) -> str:
    bot = build_private_bot(OWNER, CHAT, backend=_backend(switch))
    screen = await bot.settings.host_reply(str(GROK))
    labels = _buttons(screen)
    label = next(label for label in labels if label in {ON, OFF})
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.reread(labels[label], owner_id=OWNER, chat_id=CHAT)
    assert state is not None
    reply = await bot._reply_for(state.action, state.entity_id, token=labels[label], message_id=1)
    return _plain(reply["text"])


async def _tui_press(switch: Switch) -> tuple[str, str]:
    app = RemoteAgentsTui(
        TuiContext(backend=_backend(switch), profiles=(), attach_argv=lambda _: ())
    )
    async with app.run_test(size=(120, 60)) as pilot:
        await pilot.pause()
        await app.show_settings(at_row=host_settings_row(GROK))
        await pilot.pause()
        await app.workers.wait_for_complete()
        app.screen.query_one("#choices", OptionList).action_select()
        for _ in range(100):
            await pilot.pause(0.01)
            if any(call.startswith("set_state") for call in switch.calls) and not app.busy:
                break
        await pilot.pause()
        return settings_page.told(app, SPEC.title), drawn_status(app)


ROWS = surface_pairs(telegram=_telegram_row, tui=_tui_row)
DETAILS = surface_pairs(telegram=_telegram_detail, tui=_tui_row)
PRESSES = surface_pairs(telegram=_telegram_press, tui=_tui_press)


def test_the_grok_descriptor_declares_the_host_remote_control() -> None:
    descriptor = next(d for d in provider_descriptors() if d.profile_id == GROK)
    assert descriptor.remote_control is not None
    assert descriptor.remote_control.title == SPEC.title
    assert descriptor.remote_control.row == SPEC.row
    assert descriptor.remote_control.pairs is False
    assert descriptor.remote_control.requests is not None


@pytest.mark.parametrize(("surface", "row"), ROWS)
async def test_both_surfaces_draw_the_state_and_when_it_was_last_read(surface, row) -> None:
    switch = Switch(_status(HostConnection.CONNECTED, age=125.5))
    text = await row(switch)
    assert SPEC.title in text, (surface, text)
    assert "on" in text, (surface, text)
    assert "read 2m ago" in text, (surface, text)


@pytest.mark.parametrize(("surface", "detail"), DETAILS)
async def test_both_surfaces_say_that_a_phone_needs_grok_open(surface, detail) -> None:
    text = await detail(Switch(_status(HostConnection.CONNECTED, age=1.0)))
    assert "only while Grok is open here" in text, (surface, text)


@pytest.mark.parametrize(("surface", "detail"), DETAILS)
async def test_both_surfaces_say_it_before_the_switch_is_turned_on(surface, detail) -> None:
    text = await detail(Switch(_status(HostConnection.DISABLED, age=1.0)))
    assert "while Grok is open here" in text, (surface, text)


@pytest.mark.parametrize(("surface", "detail"), DETAILS)
async def test_both_surfaces_show_the_note_the_reading_carries(surface, detail) -> None:
    switch = Switch(
        _status(
            HostConnection.CONNECTED,
            age=3.0,
            note="Grok's Remote Control is on in another Grok window.",
        )
    )
    text = await detail(switch)
    assert "Grok's Remote Control is on in another Grok window." in text, (surface, text)


@pytest.mark.parametrize(("surface", "press"), PRESSES)
async def test_a_press_reports_when_a_temporary_pane_was_opened(surface, press) -> None:
    switch = Switch(
        _status(HostConnection.DISABLED, age=5.0),
        after=_status(HostConnection.CONNECTED, age=0.0, note=NOTE),
    )
    result = await press(switch)
    text = result[0] if isinstance(result, tuple) else result
    assert NOTE in text, (surface, text)
    if isinstance(result, tuple):
        assert NOTE in result[1], (surface, result)


async def test_the_tui_refuses_a_press_when_the_row_is_no_longer_what_it_showed() -> None:
    switch = Switch(_status(HostConnection.CONNECTED, age=1.0))
    app = RemoteAgentsTui(
        TuiContext(backend=_backend(switch), profiles=(), attach_argv=lambda _: ())
    )
    async with app.run_test(size=(120, 60)) as pilot:
        await pilot.pause()
        await app.show_settings(at_row=host_settings_row(GROK))
        await pilot.pause()
        await app.workers.wait_for_complete()
        switch.current = _status(HostConnection.DISABLED, age=0.0)
        app.screen.query_one("#choices", OptionList).action_select()
        await pilot.pause()
        assert not any(call.startswith("set_state") for call in switch.calls), switch.calls
        assert any("not what this row showed" in said for said in announcements(app))


async def test_the_help_action_list_uses_the_declared_words() -> None:
    switch = Switch(_status(HostConnection.DISABLED))
    backend = _backend(switch)
    listed = [c for c in owner_commands(backend) if c.command == "remote"]
    assert listed and listed[0].description == SPEC.title
    bot = build_private_bot(OWNER, CHAT, backend=backend)
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await bot.help_command(chat.message_update("/help"), None)
    assert f"/remote — {SPEC.title}" in _plain(chat.content_messages[0].text)


# --- one reading for both surfaces ----------------------------------------------------------


def _own_process(files: Path, pane: PanelPane) -> HostRemoteControlService:
    """The switch as one process composes it: a control and a pane of its own over shared files."""
    control = GrokRemoteControl(sleep=no_wait)
    control.bind_pane(
        pane, lock=files / "cursor-agent.lock", reading=files / "cursor-agent.reading"
    )
    return HostRemoteControlService(replace(SPEC, control=control), _Keys(), SessionLocks())


class _Keys:
    async def claim_idempotency_key(self, _key: str) -> bool:
        return True


@pytest.mark.parametrize("presser", ["telegram", "tui"])
async def test_a_press_on_one_surface_is_read_on_the_other(presser: str, tmp_path: Path) -> None:
    bot, console = (_own_process(tmp_path / "files", PanelPane()) for _ in range(2))
    assert "unknown" in await _telegram_row(bot)
    assert "unknown" in await _tui_row(console)

    switch = bot if presser == "telegram" else console
    await switch.set_state(HostRemoteControlCommand(RemoteControlState.ACTIVE, "one press"))

    for surface, text in (
        ("telegram", await _telegram_row(bot)),
        ("tui", await _tui_row(console)),
    ):
        assert "unknown" not in text, (surface, text)
        assert re.search(r"(?:·|:) (?:<[^>]*>)?on\b", text), (surface, text)
        assert "ago" in text, (surface, text)


# --- a phone that asks to pair (BL-173) ------------------------------------------------------

ONE, TWO = "ABCD-1234", "WXYZ-9876"
ASKING = SPEC.requests_title


def _phones(pane: PhonePane, **files: Path) -> HostRemoteControlService:
    """Grok's own switch and requests over a panel that lists phones."""
    spec = grok_spec()
    spec.control._sleep = no_wait
    spec.control.bind_pane(pane, **files)
    return HostRemoteControlService(spec, _ClaimsOnce(), SessionLocks())


class _ClaimsOnce:
    def __init__(self) -> None:
        self.claimed: set[str] = set()

    async def claim_idempotency_key(self, key: str) -> bool:
        fresh = key not in self.claimed
        self.claimed.add(key)
        return fresh


async def _telegram_answers(service, label: str | None) -> tuple[str, list[str], str]:
    """What the look showed, the buttons it offered, and what pressing `label` was told."""
    bot = build_private_bot(OWNER, CHAT, backend=_backend(service))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await bot.remote_command(chat.message_update("/remote"), None)
    anchor = chat.content_messages[0].message_id

    def buttons() -> dict[str, str]:
        rows = chat.messages[anchor].reply_markup.inline_keyboard
        return {unmarked(unpadded(b.text)): b.callback_data for row in rows for b in row}

    if ASKING not in buttons():  # a switch that is off offers it on the section's page only
        back = next(token for name, token in buttons().items() if name.endswith("Remote Control"))
        await bot.callback(chat.press(back), None)
    await bot.callback(chat.press(buttons()[ASKING]), None)
    shown = _plain(" ".join(message.text for message in chat.content_messages))
    offered = [name for name in buttons() if name.startswith(("Approve", "Refuse"))]
    if label is not None:
        await bot.callback(chat.press(buttons()[label]), None)
    return shown, offered, _plain(chat.messages[anchor].text)


async def _tui_answers(service, label: str | None) -> tuple[str, list[str], str]:
    app = RemoteAgentsTui(
        TuiContext(backend=_backend(service), profiles=(), attach_argv=lambda _: ())
    )
    async with app.run_test(size=(120, 60)) as pilot:
        await pilot.pause()
        await app.show_settings(at_row=host_settings_row(GROK))
        await pilot.pause()
        await app.workers.wait_for_complete()
        settings = app.screen
        press = asyncio.create_task(settings.press_host_phones(GROK))
        for _ in range(200):
            await pilot.pause(0.01)
            if press.done() or isinstance(app.screen, HostPhonesModal):
                break
        shown, offered = "", []
        if isinstance(app.screen, HostPhonesModal):
            shown = str(app.screen.query_one("#status").render())
            choices = app.screen.query_one("#choices", OptionList)
            names = [str(option.prompt) for option in choices.options]
            assert names[0] == "Cancel" and choices.highlighted == 0
            shown += " ".join(names)
            offered = names[1:]
            choices.highlighted = 0 if label is None else names.index(label)
            choices.action_select()
        await asyncio.wait_for(press, 10)
        await pilot.pause()
        return shown, offered, " ".join([drawn_status(app), *announcements(app)])


ANSWERS = surface_pairs(telegram=_telegram_answers, tui=_tui_answers)


@pytest.mark.parametrize(("surface", "answers"), ANSWERS)
async def test_both_surfaces_list_an_asking_phone_with_its_code_and_both_answers(
    surface, answers
) -> None:
    pane = PhonePane(Phone("One", ONE), Phone("Mine", "", paired=True), Phone("Two", TWO))
    shown, offered, _ = await answers(_phones(pane), None)
    for expected in ("One", ONE, "Two", TWO):
        assert expected in shown, (surface, shown)
    assert "same code" in shown, (surface, shown)
    assert offered == ["Approve 1. One", "Refuse 1. One", "Approve 2. Two", "Refuse 2. Two"]
    assert [phone.paired for phone in pane.phones] == [False, True, False]


@pytest.mark.parametrize("label", ("Approve One", "Refuse One"))
@pytest.mark.parametrize(("surface", "answers"), ANSWERS)
async def test_one_press_answers_the_phone_and_says_so(surface, answers, label) -> None:
    pane = PhonePane(Phone("One", ONE))
    _, _, told = await answers(_phones(pane), label)
    approved = label.startswith("Approve")
    assert ("Approved" if approved else "Refused") in told and "One" in told, (surface, told)
    assert [phone.paired for phone in pane.phones] == ([True] if approved else [])
    assert ONE not in told and pane.astray == [] and not pane.opened


@pytest.mark.parametrize(("surface", "answers"), ANSWERS)
async def test_a_phone_that_changed_since_it_was_shown_gets_no_answer(surface, answers) -> None:
    pane = PhonePane(Phone("One", ONE))

    def swap(pane, key) -> None:
        if key == "Escape":  # the look is over; another phone asks under the same name
            pane.phones = [Phone("One", TWO)]

    pane.before_key = swap
    _, _, told = await answers(_phones(pane), "Approve One")
    assert "Not approved" in told and "Nothing was pressed" in told, (surface, told)
    assert pane.phones == [Phone("One", TWO)] and pane.astray == []


@pytest.mark.parametrize(("surface", "answers"), ANSWERS)
async def test_no_asking_phone_is_said_and_offers_nothing(surface, answers) -> None:
    shown, offered, told = await answers(_phones(PhonePane()), None)
    assert offered == [] and "No phone asks to pair now" in f"{shown} {told}", (surface, told)
    assert "only while Grok is open on this computer" in f"{shown} {told}", (surface, told)


@pytest.mark.parametrize(("surface", "answers"), ANSWERS)
async def test_a_switch_read_as_off_opens_no_panel_for_phones(surface, answers, tmp_path) -> None:
    reading = tmp_path / "grok.reading"
    RemoteReading(reading).write(Reading(_status(HostConnection.DISABLED), time.time()))
    pane = PhonePane(Phone("One", ONE))
    service = _phones(pane, reading=reading)
    shown, offered, told = await answers(service, None)
    assert offered == [] and "is off, so no phone can ask" in f"{shown} {told}", (surface, told)
    assert pane.keys == []
