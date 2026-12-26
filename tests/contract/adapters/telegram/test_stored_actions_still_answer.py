"""Every button a v0.85.1 bot could have left in the owner's chat still answers (DEC-169).

The one-press change took questions away, and a message sent before the upgrade still
carries the buttons that opened them, or that answered them. Each such button is a token the
bot resolves from its own store, which survives the restart, so the upgraded bot receives the
old action string with the mutation flag v0.85.1 minted it with.

`STORED` is that closed set, read from `git show v0.85.1:src/remote_agents/adapters/telegram/`
when this was written and frozen here, with the limits rows' presses as v0.97.0 minted them. It
is not re-derived from today's code, which no longer mints most of it. Each one either acts once
under the act's own checks, redraws the screen its question belonged to and acts on nothing, or
answers that the state it was drawn against has changed. None may answer "That action is no
longer available." and none may raise.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from backends import (
    FakeHostPairingService,
    FakeHostRemoteControl,
    SessionUseCaseDouble,
    backend_for,
    codex_host,
    fake_pairing_reading,
)
from fake_telegram import FakeChat
from schedule_fakes import MemoryScheduleStore

from remote_agents.adapters.agents.claude.limits_source import (
    LIMITS_SOURCE as CLAUDE_LIMITS_SOURCE,
)
from remote_agents.adapters.agents.cursor.limits_source import (
    LIMITS_SOURCE as CURSOR_LIMITS_SOURCE,
)
from remote_agents.adapters.agents.opencode.limits_source import (
    LIMITS_SOURCE as OPENCODE_LIMITS_SOURCE,
)
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application.limit_accounts import LimitAccountSetting
from remote_agents.application.pane_reconnect import ReconnectOutcome
from remote_agents.application.schedule_book import ScheduleBook
from remote_agents.application.schedule_times import next_fire
from remote_agents.application.session_folders import FreshTarget
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.remote_control import HostConnection, RemoteControlState
from remote_agents.ports.host_pairing import RemoteRouteState
from remote_agents.ports.limit_account import AccountId, RowLayout
from remote_agents.ports.provider_descriptor import ComposerScreen, LimitsSourceSpec
from remote_agents.ports.schedules import Repeat, Schedule
from remote_agents.ports.terminal import TerminalObservation

OWNER, CHAT = 7, 11
NO_LONGER = "That action is no longer available."
STALE = "changed since this screen was drawn"
_NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
_BERLIN = ZoneInfo("Europe/Berlin")
_PROJECT = ProjectId("opaque-demo")

_EXAMPLE = ProfileId("example-agent")
_EXAMPLE_SPEC = LimitsSourceSpec(
    title="Example agent limits",
    row="Example agent",
    labels={"off": "off", "on": "on (reads the Example account, calls Example)"},
    short={"off": "off", "on": "example account"},
    cycle=("off", "on"),
    config_key="example_agent_limits_source",
    default="off",
)


# --- The world the buttons land in --------------------------------------------------------


def _record() -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        _PROJECT,
        ProfileId("claude"),
        SessionDisplayIdentity("Demo", "Claude", "regular", 1),
        SessionState.RUNNING,
        _NOW,
    )


@dataclass
class _Reconnect:
    pressed: list[SessionId] = field(default_factory=list)

    async def stale(self, _session_id):
        return True

    async def reconnect(self, session_id):
        self.pressed.append(session_id)
        return ReconnectOutcome.RECONNECTED


class _Sessions(SessionUseCaseDouble):
    """One running session; every act it can be asked for is counted by name."""

    def __init__(self, record: SessionRecord) -> None:
        self.record = record
        self.acts: list[str] = []

    async def list_sessions(self):
        return (self.record,)

    async def get(self, session_id):
        return self.record if session_id == self.record.session_id else None

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None

    async def inspect(self, _query):
        return TerminalObservation(
            self.record.session_id,
            True,
            False,
            project_id=self.record.project_id,
            profile_id=self.record.profile_id,
        )

    async def fresh_target(self, _record):
        return FreshTarget(Path("/projects/demo"))

    async def continuation_permissions(self, _record):
        return None

    async def fresh_ready(self, _session_id):
        return False

    async def fresh_successor(self, predecessor, folder, *, confirmed=None):
        self.acts.append("fresh")
        raise RuntimeError("stopped here: the count is what this test reads")

    async def remote_control_state(self, _session_id):
        return RemoteControlState.INACTIVE

    async def set_remote_control(self, command):
        self.acts.append("remote")
        return command.desired_state


class _Switch:
    def __init__(self) -> None:
        self.value = "off"
        self.writes: list[str] = []

    async def read(self) -> str:
        return self.value

    async def write(self, value: str) -> None:
        self.writes.append(value)
        self.value = value


class _CountingBook(ScheduleBook):
    def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        super().__init__(*args, **kwargs)
        self.deleted: list[str] = []

    async def delete(self, schedule_id):  # noqa: ANN001
        self.deleted.append(schedule_id)
        return await super().delete(schedule_id)


def _book() -> _CountingBook:
    when = Repeat.daily(time(3, 0))
    store = MemoryScheduleStore(
        Schedule(
            id="s1",
            project_id=_PROJECT,
            profile_id=ProfileId("claude"),
            prompt="reply with OK",
            when=when,
            paused=False,
            next_fire_at=next_fire(when, _NOW, _BERLIN),
            created_at=_NOW,
        )
    )
    return _CountingBook(
        store,
        composers={"claude": ComposerScreen(composer=r"(?P<draft>.*)\Z")},
        projects=lambda: (_PROJECT,),
        zone=lambda: _BERLIN,
        now=lambda: _NOW,
    )


@dataclass
class _World:
    record: SessionRecord
    sessions: _Sessions
    reconnect: _Reconnect
    control: FakeHostRemoteControl
    pairing: FakeHostPairingService
    switches: dict[ProfileId, _Switch]
    book: _CountingBook

    def count(self, act: str) -> int:
        if act == "fresh":
            return self.sessions.acts.count("fresh")
        if act == "remote":
            return self.sessions.acts.count("remote")
        if act == "reconnect":
            return len(self.reconnect.pressed)
        if act == "host":
            return sum(1 for call in self.control.calls if call.startswith("set_state"))
        if act == "pair":
            return sum(
                1 for call in self.pairing.calls if isinstance(call, tuple) and call[0] == "confirm"
            )
        if act == "limits":
            return sum(len(switch.writes) for switch in self.switches.values())
        if act == "delete":
            return len(self.book.deleted)
        raise AssertionError(act)


def _world():
    record = _record()
    world = _World(
        record=record,
        sessions=_Sessions(record),
        reconnect=_Reconnect(),
        control=FakeHostRemoteControl(HostConnection.DISABLED),
        pairing=FakeHostPairingService(fake_pairing_reading(route=RemoteRouteState.CONFIGURED)),
        switches={
            ProfileId("claude"): _Switch(),
            ProfileId("cursor"): _Switch(),
            ProfileId("opencode"): _Switch(),
            _EXAMPLE: _Switch(),
        },
        book=_book(),
    )
    specs = {
        ProfileId("claude"): CLAUDE_LIMITS_SOURCE,
        ProfileId("cursor"): CURSOR_LIMITS_SOURCE,
        ProfileId("opencode"): OPENCODE_LIMITS_SOURCE,
        _EXAMPLE: _EXAMPLE_SPEC,
    }
    backend = backend_for(
        sessions=world.sessions,
        pane_reconnect=world.reconnect,
        host_remote_controls=codex_host(world.control),
        host_pairing=world.pairing,
        schedules=world.book,
    )
    backend = replace(
        backend,
        limit_accounts={
            (account := AccountId(str(profile))): LimitAccountSetting(
                account, str(profile), RowLayout.WINDOWS, spec, world.switches[profile]
            )
            for profile, spec in specs.items()
        },
    )
    return world, build_private_bot(OWNER, CHAT, backend=backend)


def _said(chat: FakeChat) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", "\n".join(m.text for m in chat.bot_messages)))


# --- The frozen set -------------------------------------------------------------------------


@dataclass(frozen=True)
class Stored:
    """One button a v0.85.1 message could carry: its action, its entity, its stored flag, and
    what pressing it now must do -- `act` (the counted act runs once, a second tap adds
    nothing), `redraw` (nothing acts) or `stale` (nothing acts, the stale sentence is said)."""

    action: str
    entity: str
    mutation: bool
    expect: str
    act: str


def _entity(stored: Stored, record: SessionRecord) -> str:
    return stored.entity.replace("{sid}", str(record.session_id))


_FRESH_CONFIRM = json.dumps(["{sid}", "/projects/demo", None])

STORED: tuple[Stored, ...] = (
    # The three session openers: plain buttons then, one press each now.
    Stored("session.fresh", "{sid}", False, "act", "fresh"),
    Stored("session.reconnect", "{sid}", False, "act", "reconnect"),
    Stored("remote.control", "{sid}|toggle", False, "act", "remote"),
    # The answers to their questions.
    Stored("session.fresh.confirm", _FRESH_CONFIRM, True, "act", "fresh"),
    Stored("session.reconnect.confirm", "{sid}", True, "act", "reconnect"),
    Stored("remote.confirm", "{sid}|active", True, "act", "remote"),
    # The Codex host: its old question opener redraws; its direction buttons act.
    Stored("host.remote", "host", False, "redraw", "host"),
    Stored("host.remote.confirm", "active", True, "act", "host"),
    # Pairing: every question redraws the list; every answer carries a key that is now old.
    *(
        Stored(f"pair.{name}.ask", "pair", False, "redraw", "pair")
        for name in ("start", "stop", "local", "remote", "route", "revoke")
    ),
    Stored("pair.remote", "pair", False, "redraw", "pair"),
    *(
        Stored(f"pair.{name}.confirm", "an-older-state", True, "stale", "pair")
        for name in ("start", "stop", "route", "revoke")
    ),
    Stored("pair.link", "an-older-state", True, "stale", "pair"),
    Stored("pair.remote.yes", "an-older-state", True, "stale", "pair"),
    # The limits questions redraw the group, whose row press is the write.
    Stored("settings.limits.claude_limits_source.ask", "claude", False, "redraw", "limits"),
    Stored("settings.cursor_limits.ask", "cursor", False, "redraw", "limits"),
    Stored("settings.opencode_limits.ask", "opencode", False, "redraw", "limits"),
    Stored(
        "settings.limits.example_agent_limits_source.ask",
        "example_agent_limits_source",
        False,
        "redraw",
        "limits",
    ),
    # The rows' own presses, until 0.98.0 gave them all one action: a value to write, or the
    # value shown, or on the oldest the agent's name.
    Stored("settings.limits_source", "claude", True, "act", "limits"),
    Stored("settings.limits_source", "off", True, "act", "limits"),
    Stored("settings.limits.claude_limits_source.set", "usage-api", True, "act", "limits"),
    Stored("settings.cursor_limits.set", "usage-api", True, "act", "limits"),
    Stored("settings.opencode_limits.set", "usage-api", True, "act", "limits"),
    # The value left the switch in 0.98.0 (DEC-200): the page it opens has the account's own row.
    Stored("settings.opencode_limits.set", "ollama-cloud", True, "redraw", "limits"),
    # Nor does a value held already. v0.97.0 minted this one where the row showed Ollama Cloud.
    Stored("settings.opencode_limits.set", "off", True, "redraw", "limits"),
    Stored("settings.limits.example_agent_limits_source.set", "on", True, "act", "limits"),
    # A schedule: the question opener redraws; its answer deletes once.
    Stored("schedules.delete", "s1", False, "redraw", "delete"),
    Stored("schedules.deleted", "s1", True, "act", "delete"),
)


async def _anchor(chat: FakeChat, boundary) -> int:  # noqa: ANN001
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    return chat.content_messages[0].message_id


@pytest.mark.parametrize("stored", STORED, ids=lambda s: f"{s.action}[{s.entity[:12]}]")
async def test_every_stored_action_still_answers(stored: Stored) -> None:
    world, boundary = _world()
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    anchor = await _anchor(chat, boundary)
    token = boundary.callbacks.create(
        stored.action,
        _entity(stored, world.record),
        OWNER,
        CHAT,
        anchor,
        mutation=stored.mutation,
    )
    before = len(chat.bot_messages)

    await boundary.callback(chat.press(token, on=anchor), None)
    first = world.count(stored.act)
    said = _said(chat)
    await boundary.callback(chat.press(token, on=anchor), None)
    second = world.count(stored.act)

    assert NO_LONGER not in said, said
    assert len(chat.bot_messages) >= before
    if stored.expect == "act":
        assert first == 1, f"{stored.action} acted {first} times on its press"
        assert second == 1, f"a second tap on {stored.action} acted again"
    else:
        assert first == 0 and second == 0, f"{stored.action} acted ({first}, {second})"
    if stored.expect == "stale":
        assert STALE in said, said


async def test_an_old_answer_for_a_session_that_is_gone_is_refused() -> None:
    """The payload names a session the bot no longer has: nothing acts, and it says so."""
    world, boundary = _world()
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    anchor = await _anchor(chat, boundary)
    token = boundary.callbacks.create(
        "remote.confirm", f"{SessionId.new()}|active", OWNER, CHAT, anchor, mutation=True
    )

    await boundary.callback(chat.press(token, on=anchor), None)

    assert world.count("remote") == 0
    said = _said(chat)
    assert NO_LONGER not in said
    assert "unavailable" in said.lower() or "no longer" in said.lower(), said


#: The strings in `STORED` that only a question or its answer ever carried. Today's screens
#: must not mint any of them: a fresh button carrying one would re-open the flow DEC-169 closed.
_QUESTION_ONLY = frozenset(
    stored.action
    for stored in STORED
    if stored.action.endswith((".ask", ".confirm"))
    or stored.action in {"pair.remote", "host.remote", "schedules.delete"}
)


async def test_no_screen_mints_a_question_or_its_answer_any_more() -> None:
    """Today's one-press buttons carry their own strings (`pair.<action>.run`,
    `host.remote.set`); a `.ask` or `.confirm` from the list belongs to a question or its
    answer, and so do the three question openers."""
    world, boundary = _world()
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    anchor = await _anchor(chat, boundary)
    first = chat.messages[anchor].reply_markup.inline_keyboard[0][0].callback_data
    await boundary.callback(chat.press(first, on=anchor), None)  # the session's card
    screens = [
        await boundary.settings.limits(),
        await boundary.settings.pairing_reply(),
        await boundary.settings.host_reply(),
    ]
    tokens = [
        button.callback_data
        for screen in screens
        for row in screen.keyboard
        for button in row
        if button.callback_data
    ]
    tokens += [
        button.callback_data
        for message in chat.bot_messages
        # The persistent reply keyboard carries no tokens; only inline keyboards do.
        for row in getattr(message.reply_markup, "inline_keyboard", ())
        for button in row
        if button.callback_data
    ]
    minted = {
        state.action
        for token in tokens
        if (state := boundary.callbacks.reread(token, owner_id=OWNER, chat_id=CHAT)) is not None
    }
    assert minted, "no screen drew a button"
    assert not (minted & _QUESTION_ONLY), sorted(minted & _QUESTION_ONLY)
    del world
