"""Every action acts on one press, on both surfaces; only a force stop asks first (DEC-169).

One row per action that has ever asked. Each row is driven on each surface against a fake
backend, and two numbers are read: how many times the act's backend call ran after the first
press, and after the second press when a question was shown. A row whose console question is
in `_STILL_ASKED` must ask (0 then 1); every other row must act at once (1, and no question).
The force stop always asks.

`_STILL_ASKED` is the same list as `tests/architecture/test_only_a_stop_is_confirmed.py`'s. It
was emptied task by task and has been empty since the plan's Task 3.2: the force stop is the
one row that asks, which `test_only_the_force_stop_asks` states outright. Because a row in the
list must ask and a row out of it must act at once, the list is exact: it cannot drift into an
upper bound. A row's `modal` names the question it asked at v0.85.1 in words, not by the class
name, since those classes are gone.

The table is held against the session actions `test_session_actions_parity.py` compares
(`ACTION_LABELS`, `RECONNECT`, `INTERRUPT`, `COMPACT`, `ROLLOVER_ACTION_LABELS`, and the Fresh and
Remote Control rows), so a new session action has to be placed here or in `_NEVER_ASKED`.

What "the act" is, per row: the backend call the press exists to make — `fresh_successor`'s
entry on the console is `replace_with_fresh`, which then runs the pair checks of DEC-150, so
the console row counts that entry.
"""

from __future__ import annotations

import asyncio
import html
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
import settings_page
from backends import (
    FakeHostPairingService,
    FakeHostRemoteControl,
    SessionUseCaseDouble,
    backend_for,
    codex_host,
    tui_context_for,
)
from bot_screens import card_buttons
from fake_telegram import FakeChat
from schedule_fakes import MemoryScheduleStore
from stop_results import a_clean_stop
from surfaces import surface_pairs

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.adapters.telegram.stops import CONFIRMED_FORCE
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.panes import ProjectsPane
from remote_agents.adapters.tui.screens.confirm import ConfirmScreen, OpenCodePairingActionModal
from remote_agents.adapters.tui.screens.dashboard import SETTINGS_KEY
from remote_agents.adapters.tui.screens.settings import SettingsScreen
from remote_agents.application.host_remote_control import PairingAction
from remote_agents.application.limit_accounts import LimitAccountSetting
from remote_agents.application.pane_reconnect import ReconnectOutcome
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.schedule_book import ScheduleBook
from remote_agents.application.schedule_times import next_fire
from remote_agents.application.session_actions import (
    ACTION_LABELS,
    CLEANUP,
    COMPACT,
    FORCE,
    GRACEFUL,
    INTERRUPT,
    INTERRUPT_ALL,
    INTERRUPT_ALL_LABEL,
    RECONNECT,
    RECONNECT_LABEL,
    ROLLOVER_ACTION_LABELS,
)
from remote_agents.application.session_folders import FreshTarget, fresh_sentence
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import HostConnection, RemoteControlState
from remote_agents.ports.limit_account import AccountId, RowLayout
from remote_agents.ports.provider_descriptor import ComposerScreen, LimitsSourceSpec
from remote_agents.ports.schedules import Repeat, Schedule
from remote_agents.ports.terminal import TerminalObservation

OWNER, CHAT = 7, 11

#: The same list as the architecture pin's. Empty since Task 3.2: only the force stop asks.
_STILL_ASKED: frozenset[str] = frozenset()

#: Session actions that never asked: a graceful stop (DEC-018), its cleanup, an interrupt, a compact
#: (DEC-219; `test_compact_surfaces.py` presses it) and the rollover rows.
_NEVER_ASKED = frozenset({GRACEFUL, CLEANUP, INTERRUPT, COMPACT, *ROLLOVER_ACTION_LABELS})


@dataclass(frozen=True)
class Row:
    name: str
    #: The console question this row asked at v0.85.1: the force stop's class, which still
    #: asks, or the removed question in words.
    modal: str
    #: The bot's stored action strings that perform the act after a question.
    bot_acts: frozenset[str]
    #: The session action this row is, where it is one.
    session_action: str | None = None


ROWS = (
    Row("force stop", "ForceConfirmModal", frozenset({CONFIRMED_FORCE}), FORCE),
    Row(
        "fresh session",
        "the Fresh session question",
        frozenset({"session.fresh.confirm"}),
        "fresh",
    ),
    Row(
        "reconnect",
        "the Reconnect question",
        frozenset({"session.reconnect.confirm"}),
        RECONNECT,
    ),
    Row(
        "pane remote control",
        "the pane Remote Control question",
        frozenset({"remote.confirm"}),
        "remote-control",
    ),
    Row(
        "interrupt all",
        "the Interrupt all question",
        frozenset({"session.interrupt_all"}),
        INTERRUPT_ALL,
    ),
    Row(
        "limits switch",
        "the limits switch question",
        frozenset({"settings.limits.step"}),
    ),
    Row(
        "host remote control",
        "the host Remote Control question",
        frozenset({"host.remote.set"}),
    ),
    Row(
        "opencode pairing",
        "the OpenCode pairing question",
        frozenset({"pair.stop.run"}),
    ),
    Row("schedule delete", "the schedule delete question", frozenset({"schedules.deleted"})),
)
BY_NAME = {row.name: row for row in ROWS}


@dataclass
class Pressed:
    """What the owner's presses did: the act's count after each, and the console question."""

    first: int
    second: int | None = None
    asked: str | None = None


def _expected(row: Row) -> tuple[bool, str | None]:
    asks = row.modal == "ForceConfirmModal" or row.modal in _STILL_ASKED
    return asks, (row.modal if asks else None)


# --- Shared drivers --------------------------------------------------------------------------


def _plain(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", text)).split())


def _tokens(keyboard) -> list[tuple[str, str]]:  # noqa: ANN001
    return [
        (unmarked(unpadded(button.text)), button.callback_data)
        for row in keyboard
        for button in row
        if button.callback_data
    ]


def _token(keyboard, starts: str) -> str:  # noqa: ANN001
    for label, token in _tokens(keyboard):
        if label.startswith(unmarked(starts)):
            return token
    raise AssertionError(f"no button starting {starts!r} among {_tokens(keyboard)}")


async def _bot(
    boundary,  # noqa: ANN001
    keyboard: Callable[[], object],
    press: Callable[[str], Awaitable[None]],
    opener: str,
    acts: frozenset[str],
    calls: Callable[[], int],
) -> Pressed:
    """Press the opener; if it acted nothing and a button carrying the act is then shown,
    press that too. A press that already acted asked nothing, whatever its redraw offers next
    (a limits row redraws with the write to its next value)."""
    await press(_token(keyboard(), opener))
    seen = Pressed(calls())
    if seen.first:
        return seen
    for _label, token in _tokens(keyboard()):
        state = boundary.callbacks.reread(token, owner_id=OWNER, chat_id=CHAT)
        if state is not None and state.action in acts:
            seen.asked = state.action
            await press(token)
            seen.second = calls()
            break
    return seen


async def _console(
    app,  # noqa: ANN001
    pilot,  # noqa: ANN001
    start: Callable[[], Awaitable[None]],
    calls: Callable[[], int],
    *,
    pick: Callable[[object], bool] | None = None,
) -> Pressed:
    """Run the press; if a `ConfirmScreen` comes up, answer it with its confirm row.

    `pick` answers a chooser that comes before the act (the pairing action list), as the
    owner's press on it does: it returns True once it has answered one.
    """
    pressing = asyncio.create_task(start())
    picked = pick is None
    for _ in range(200):
        await pilot.pause()
        if not picked and pick(app.screen):
            picked = True
            continue
        if isinstance(app.screen, ConfirmScreen) or (picked and pressing.done()):
            break
    seen = Pressed(calls())
    if isinstance(app.screen, ConfirmScreen):
        seen.asked = type(app.screen).__name__
        await pilot.press("down")
        await pilot.press("enter")
        await asyncio.wait_for(pressing, timeout=5)
        await pilot.pause()
        seen.second = calls()
    else:
        await asyncio.wait_for(pressing, timeout=5)
        await pilot.pause()
        seen.first = calls()
    return seen


# --- Session rows ----------------------------------------------------------------------------


def _record(profile: str = "claude") -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-demo"),
        ProfileId(profile),
        SessionDisplayIdentity("Demo", profile.capitalize(), "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


@dataclass
class _Reconnect:
    """A pane read as stuck only for the reconnect row: a stuck pane offers no Fresh."""

    stuck: bool = False
    pressed: list[SessionId] = field(default_factory=list)

    async def stale(self, _session_id):
        return self.stuck

    async def reconnect(self, session_id):
        self.pressed.append(session_id)
        return ReconnectOutcome.RECONNECTED


class _Sessions(SessionUseCaseDouble):
    """One running session, every act it can be asked for counted by name."""

    def __init__(self, record: SessionRecord) -> None:
        self.record = record
        self.acts: list[str] = []
        self.fresh_calls: list[tuple[SessionId, Path, object]] = []

    async def list_sessions(self):
        return (self.record,)

    async def get(self, _session_id):
        return self.record

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None

    async def inspect(self, _query):
        """An owned, live pane: what the bot needs before it offers Fresh."""
        return TerminalObservation(
            self.record.session_id,
            True,
            False,
            project_id=self.record.project_id,
            profile_id=self.record.profile_id,
        )

    #: Set per test: where Fresh opens, and the saved folder that is gone.
    target = FreshTarget(Path("/projects/demo"))
    preset: PermissionPreset | None = None

    async def fresh_target(self, _record):
        return self.target

    async def continuation_permissions(self, _record):
        return self.preset

    async def fresh_folder(self, _record):
        """Disagrees with `fresh_target` on purpose: a surface that still reads the folder
        and the gone folder apart names a folder it never opened in."""
        return Path("/projects/demo-worktree")

    async def gone_folder(self, _record):
        return Path("/projects/demo-worktree")

    async def fresh_ready(self, _session_id):
        return False

    async def fresh_successor(self, predecessor, folder, *, confirmed=None):
        self.acts.append("fresh")
        self.fresh_calls.append((predecessor, folder, confirmed))
        raise RuntimeError("stopped here: the count is what this test reads")

    async def at_work(self, _session_id):
        return True

    async def family_at_work(self, _session_id):
        return ("ses_family",)

    async def interrupt_all(self, _session_id, *, expected=None):
        self.acts.append("family")
        return 3

    async def remote_control_state(self, _session_id):
        return RemoteControlState.INACTIVE

    async def set_remote_control(self, command):
        self.acts.append("remote")
        return command.desired_state

    async def force_stop(self, _command):
        self.acts.append("force")
        return a_clean_stop()

    def count(self, act: str) -> int:
        return self.acts.count(act)


_SESSION_ACT = {
    "force stop": ("force", ACTION_LABELS[FORCE]),
    "fresh session": ("fresh", "Fresh session"),
    "reconnect": ("reconnect", RECONNECT_LABEL),
    "pane remote control": ("remote", "Remote Control"),
    "interrupt all": ("family", INTERRUPT_ALL_LABEL),
}


async def _session_bot(row: Row) -> Pressed:
    sessions, reconnect = _Sessions(_record()), _Reconnect(stuck=row.name == "reconnect")
    boundary = build_private_bot(
        OWNER, CHAT, backend=backend_for(sessions=sessions, pane_reconnect=reconnect)
    )
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    first = chat.messages[anchor].reply_markup.inline_keyboard[0][0].callback_data
    await boundary.callback(chat.press(first), None)
    act, opener = _SESSION_ACT[row.name]
    await card_buttons(chat, boundary, anchor, opener)

    async def press(token: str) -> None:
        await boundary.callback(chat.press(token, on=anchor), None)

    def calls() -> int:
        return len(reconnect.pressed) if act == "reconnect" else sessions.count(act)

    return await _bot(
        boundary,
        lambda: chat.messages[anchor].reply_markup.inline_keyboard,
        press,
        opener,
        row.bot_acts,
        calls,
    )


async def _session_tui(row: Row) -> Pressed:
    record = _record()
    sessions, reconnect = _Sessions(record), _Reconnect(stuck=row.name == "reconnect")
    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=sessions,  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
                pane_reconnect=reconnect,
            ),
            profiles=(ProfileAvailability("claude", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    act, _opener = _SESSION_ACT[row.name]
    replaced = AsyncMock()
    app.replace_with_fresh = replaced  # type: ignore[method-assign]
    key = {
        "force": FORCE,
        "fresh": "fresh",
        "reconnect": RECONNECT,
        "remote": "remote-control",
        "family": INTERRUPT_ALL,
    }[act]

    def calls() -> int:
        if act == "fresh":
            return replaced.await_count
        if act == "reconnect":
            return len(reconnect.pressed)
        return sessions.count(act)

    async with app.run_test(size=(120, 50)) as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        detail = app.screen
        detail.announce = lambda *_a, **_k: None
        return await _console(app, pilot, lambda: detail.choose(key), calls)


# --- Settings rows ---------------------------------------------------------------------------

_EXAMPLE = AccountId("example-agent")
_SPEC = LimitsSourceSpec(
    title="Example agent limits",
    row="Example agent",
    labels={"off": "off", "on": "on (reads the Example account, calls Example)"},
    short={"off": "off", "on": "example account"},
    cycle=("off", "on"),
    config_key="example_agent_limits_source",
    default="off",
)


class _Switch:
    def __init__(self) -> None:
        self.value = "off"
        self.writes: list[str] = []

    async def read(self) -> str:
        return self.value

    async def write(self, value: str) -> None:
        self.writes.append(value)
        self.value = value


class _NoSessions(SessionUseCaseDouble):
    async def refresh_readiness(self):
        return ()

    async def list_sessions(self):
        return ()


def _settings_backend(*, switch=None, control=None, pairing=None):  # noqa: ANN001
    backend = backend_for(
        sessions=_NoSessions(),  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        catalogue=(),
        refresh_catalogue=lambda: (),
        host_remote_controls=codex_host(control),
        host_pairing=pairing,
    )
    if switch is not None:
        backend = replace(
            backend,
            limit_accounts={
                _EXAMPLE: LimitAccountSetting(_EXAMPLE, "Example", RowLayout.WINDOWS, _SPEC, switch)
            },
        )
    return backend


def _confirms(pairing: FakeHostPairingService) -> int:
    return sum(1 for call in pairing.calls if isinstance(call, tuple) and call[0] == "confirm")


async def _limits_bot(row: Row) -> Pressed:
    switch = _Switch()
    bot = build_private_bot(OWNER, CHAT, backend=_settings_backend(switch=switch))
    shown = {"keyboard": (await bot.settings.limits()).keyboard}
    message = iter(range(1, 100))

    async def press(token: str) -> None:
        number = next(message)
        bot.callbacks.bind_pending(CHAT, number)
        state = bot.callbacks.reread(token, owner_id=OWNER, chat_id=CHAT)
        assert state is not None, "the button carried no token"
        reply = await bot._reply_for(state.action, state.entity_id, token=token, message_id=number)
        shown["keyboard"] = reply["reply_markup"].inline_keyboard

    return await _bot(
        bot, lambda: shown["keyboard"], press, _SPEC.title, row.bot_acts, lambda: len(switch.writes)
    )


async def _open_settings(app, pilot) -> None:  # noqa: ANN001
    await pilot.pause()
    await pilot.press(SETTINGS_KEY)
    await pilot.pause()
    assert isinstance(app.screen, SettingsScreen)


async def _limits_tui(_row: Row) -> Pressed:
    switch = _Switch()
    app = RemoteAgentsTui(
        TuiContext(backend=_settings_backend(switch=switch), profiles=(), attach_argv=lambda _: ())
    )
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        screen = app.screen
        key = settings_page.row(app, _SPEC.title).id
        return await _console(app, pilot, lambda: screen.choose(key), lambda: len(switch.writes))


def _set_states(control: FakeHostRemoteControl) -> int:
    return sum(1 for call in control.calls if call.startswith("set_state:"))


async def _host_bot(row: Row) -> Pressed:
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    boundary = build_private_bot(OWNER, CHAT, backend=_settings_backend(control=control))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await boundary.remote_command(chat.message_update("/remote"), None)
    anchor = chat.content_messages[0].message_id

    async def press(token: str) -> None:
        await boundary.callback(chat.press(token, on=anchor), None)

    return await _bot(
        boundary,
        lambda: chat.messages[anchor].reply_markup.inline_keyboard,
        press,
        "Remote Control on",
        row.bot_acts,
        lambda: _set_states(control),
    )


async def _host_tui(_row: Row) -> Pressed:
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    app = RemoteAgentsTui(
        TuiContext(
            backend=_settings_backend(control=control),
            profiles=(ProfileAvailability("codex", True),),
            attach_argv=lambda _: (),
        )
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        # The terminal's press is the Settings Codex row; the dashboard's `h` key opens it.
        await app.show_settings()
        await pilot.pause()
        await app.workers.wait_for_complete()
        screen = app.screen
        assert isinstance(screen, SettingsScreen)
        return await _console(
            app,
            pilot,
            partial(screen.press_host_remote_control, ProfileId("codex")),
            lambda: _set_states(control),
        )


async def _pairing_bot(row: Row) -> Pressed:
    pairing = FakeHostPairingService()
    boundary = build_private_bot(OWNER, CHAT, backend=_settings_backend(pairing=pairing))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await boundary.pair_command(chat.message_update("/pair"), None)
    anchor = chat.content_messages[0].message_id

    async def press(token: str) -> None:
        await boundary.callback(chat.press(token, on=anchor), None)

    return await _bot(
        boundary,
        lambda: chat.messages[anchor].reply_markup.inline_keyboard,
        press,
        "Stop shared service",
        row.bot_acts,
        lambda: _confirms(pairing),
    )


async def _pairing_tui(_row: Row) -> Pressed:
    pairing = FakeHostPairingService()
    app = RemoteAgentsTui(
        TuiContext(
            backend=_settings_backend(pairing=pairing),
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda _: (),
        )
    )

    def pick(screen) -> bool:  # noqa: ANN001
        if isinstance(screen, OpenCodePairingActionModal):
            screen.dismiss(PairingAction.STOP_SERVICE)
            return True
        return False

    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        screen = app.screen
        return await _console(
            app, pilot, screen.confirm_opencode_pairing, lambda: _confirms(pairing), pick=pick
        )


# --- The schedule row ------------------------------------------------------------------------

_BERLIN = ZoneInfo("Europe/Berlin")
_NOW = datetime(2026, 10, 2, 10, 0, tzinfo=UTC)
_PROJECT = CatalogProject("opaque-infra", "remote-agents", "infra", "Registered")


class _CountingBook(ScheduleBook):
    deleted = 0

    async def delete(self, schedule_id):  # noqa: ANN001
        type(self).deleted += 1
        return await super().delete(schedule_id)


def _book() -> _CountingBook:
    when = Repeat.daily(time(3, 0))
    store = MemoryScheduleStore(
        Schedule(
            id="s1",
            project_id=ProjectId(_PROJECT.opaque_id),
            profile_id=ProfileId("claude"),
            prompt="reply with OK",
            when=when,
            paused=False,
            next_fire_at=next_fire(when, _NOW, _BERLIN),
            created_at=_NOW,
        )
    )
    _CountingBook.deleted = 0
    return _CountingBook(
        store,
        composers={"claude": ComposerScreen(composer=r"(?P<draft>.*)\Z")},
        projects=lambda: (ProjectId(_PROJECT.opaque_id),),
        zone=lambda: _BERLIN,
        now=lambda: _NOW,
    )


class _Launcher(SessionUseCaseDouble):
    async def list_sessions(self):
        return []

    async def refresh_readiness(self) -> None:
        return None


async def _schedule_bot(row: Row) -> Pressed:
    book = _book()
    boundary = build_private_bot(
        OWNER,
        CHAT,
        backend=backend_for(catalogue=(_PROJECT,), sessions=_Launcher(), schedules=book),
    )
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id

    async def press(token: str) -> None:
        await boundary.callback(chat.press(token, on=anchor), None)

    await press(_token(chat.messages[anchor].reply_markup.inline_keyboard, "⏰ Schedules"))
    return await _bot(
        boundary,
        lambda: chat.messages[anchor].reply_markup.inline_keyboard,
        press,
        "Delete 1",
        row.bot_acts,
        lambda: _CountingBook.deleted,
    )


class _Creator:
    def available_areas(self) -> tuple[str, ...]:
        return ("infra",)


async def _schedule_tui(_row: Row) -> Pressed:
    book = _book()
    app = ProjectsPane(
        tui_context_for(
            sessions=_Launcher(),
            projects=_Creator(),
            profiles=(ProfileAvailability("claude", True),),
            refresh_catalogue=lambda: (_PROJECT,),
            catalogue=(_PROJECT,),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
            schedules=book,
        )
    )
    async with app.run_test(size=(160, 40)) as pilot:
        await pilot.pause()
        await app.screen.choose(_PROJECT.opaque_id)
        await pilot.pause()
        await app.screen.choose("schedules")
        await pilot.pause()
        await app.screen.choose("s1")
        await pilot.pause()
        screen = app.screen
        return await _console(
            app, pilot, lambda: screen.choose("delete"), lambda: _CountingBook.deleted
        )


# --- The table -------------------------------------------------------------------------------

_DRIVERS: dict[str, dict[str, Callable[[Row], Awaitable[Pressed]]]] = {
    "force stop": {"telegram": _session_bot, "tui": _session_tui},
    "fresh session": {"telegram": _session_bot, "tui": _session_tui},
    "reconnect": {"telegram": _session_bot, "tui": _session_tui},
    "pane remote control": {"telegram": _session_bot, "tui": _session_tui},
    "interrupt all": {"telegram": _session_bot, "tui": _session_tui},
    "limits switch": {"telegram": _limits_bot, "tui": _limits_tui},
    "host remote control": {"telegram": _host_bot, "tui": _host_tui},
    "opencode pairing": {"telegram": _pairing_bot, "tui": _pairing_tui},
    "schedule delete": {"telegram": _schedule_bot, "tui": _schedule_tui},
}

_CASES = [
    pytest.param(row.name, surface, drive, id=f"{row.name}-{surface}")
    for row in ROWS
    for surface, drive in surface_pairs(**_DRIVERS[row.name])
]


@pytest.mark.parametrize(("name", "surface", "drive"), _CASES)
async def test_each_action_acts_on_one_press_or_is_still_asked(name, surface, drive) -> None:
    row = BY_NAME[name]
    asks, modal = _expected(row)

    seen = await drive(row)

    if asks:
        assert (seen.first, seen.second) == (0, 1), f"{name} on {surface}: {seen}"
        if surface == "tui":
            assert seen.asked == modal, f"{name} on {surface}: asked {seen.asked}"
    else:
        assert (seen.first, seen.second, seen.asked) == (1, None, None), (
            f"{name} on {surface}: {seen}"
        )


def test_the_table_places_every_session_action() -> None:
    compared = {
        *ACTION_LABELS,
        INTERRUPT,
        INTERRUPT_ALL,
        COMPACT,
        RECONNECT,
        *ROLLOVER_ACTION_LABELS,
        "fresh",
    }
    compared.add("remote-control")
    placed = {row.session_action for row in ROWS if row.session_action}
    assert placed | _NEVER_ASKED == compared
    assert not placed & _NEVER_ASKED


def test_the_list_matches_the_architecture_pin() -> None:
    from test_only_a_stop_is_confirmed import _STILL_ASKED as PINNED

    assert _STILL_ASKED == PINNED
    assert {row.modal for row in ROWS} >= _STILL_ASKED | {"ForceConfirmModal"}


def test_only_the_force_stop_asks() -> None:
    """DEC-169's end state, stated rather than left to an empty list: one row asks."""
    assert _STILL_ASKED == frozenset()
    assert {row.session_action for row in ROWS if _expected(row)[0]} == {FORCE}


# --- What Fresh says at the press ------------------------------------------------------------


async def _fresh_said_on_telegram(sessions: _Sessions) -> str:
    boundary = build_private_bot(OWNER, CHAT, backend=backend_for(sessions=sessions))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    first = chat.messages[anchor].reply_markup.inline_keyboard[0][0].callback_data
    await boundary.callback(chat.press(first), None)
    token = (await card_buttons(chat, boundary, anchor, "Fresh session"))["Fresh session"]
    await boundary.callback(chat.press(token, on=anchor), None)
    return _plain(chat.messages[anchor].text)


async def _fresh_said_in_the_tui(sessions: _Sessions) -> str:
    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=sessions,  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
            ),
            profiles=(ProfileAvailability("claude", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    said: list[str] = []

    async def replace_with_fresh(source, origin) -> None:  # noqa: ANN001
        try:
            await sessions.fresh_successor(source.session_id, origin.folder, confirmed=origin)
        except RuntimeError:
            pass

    app.replace_with_fresh = replace_with_fresh  # type: ignore[method-assign]
    async with app.run_test(size=(120, 50)) as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        detail = app.screen
        detail.announce = lambda message, **_: said.append(message)
        await detail.choose("fresh")
        await pilot.pause()
    return " ".join(" ".join(said).split())


FRESH_SAID = surface_pairs(telegram=_fresh_said_on_telegram, tui=_fresh_said_in_the_tui)


@pytest.mark.parametrize(("surface", "meet"), FRESH_SAID)
@pytest.mark.parametrize("gone", [None, Path("/projects/demo-worktree")])
@pytest.mark.parametrize("preset", [None, PermissionPreset.ASK])
async def test_fresh_names_the_folder_it_opens_in_and_its_permissions(
    surface, meet, gone, preset
) -> None:
    """One read, one result: the folder, the permissions and a gone folder, on both surfaces.

    The double's `fresh_folder` and `gone_folder` disagree with its `fresh_target`, so a
    surface that still reads the folder and the gone folder apart says something else.
    """
    sessions = _Sessions(_record())
    sessions.target = FreshTarget(Path("/projects/demo"), gone)
    sessions.preset = preset

    said = await meet(sessions)

    expected = fresh_sentence(sessions.record.display, sessions.target, preset)
    assert " ".join(expected.split()) in said, f"{surface}: {said!r}"
    assert ("is gone" in said) is (gone is not None), f"{surface}: {said!r}"
    ((_source, folder, origin),) = sessions.fresh_calls
    assert folder == origin.folder == Path("/projects/demo"), surface
    assert origin.permissions == preset, surface
