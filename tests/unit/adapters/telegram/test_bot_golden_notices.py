"""The redesign's notification goldens, drawn by the notifiers that send them."""

from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from backends import SessionUseCaseDouble, backend_for
from bot_goldens import golden_keys, golden_text, keys
from fake_telegram import FakeChat

from remote_agents.adapters.sqlite.database import open_ui_database
from remote_agents.adapters.sqlite.trust_notifications import SQLiteTrustNotificationStore
from remote_agents.adapters.telegram.callbacks import CallbackStateStore
from remote_agents.adapters.telegram.labels import AgentIcons
from remote_agents.adapters.telegram.limit_reset_notifications import LimitResetNotifier
from remote_agents.adapters.telegram.notifications import ActivityNotifier, session_subject
from remote_agents.adapters.telegram.restart_notifications import RestartNotifier
from remote_agents.adapters.telegram.rollover_notifications import RolloverNotifier
from remote_agents.adapters.telegram.schedule_notifications import ScheduleNotifier
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.telegram.trust_notifications import TrustNotifier
from remote_agents.application import relative_time
from remote_agents.application.ask_answers import AskReading
from remote_agents.application.interrupted_resume import ResumeReport
from remote_agents.application.rollover import RolloverReport
from remote_agents.application.schedules import FireOutcome, FireReport
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.rollover import RolloverState
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    LimitHit,
)
from remote_agents.ports.agent_control import FormField, FormOption, PendingForm, PendingPermission
from remote_agents.ports.agent_usage import UsageWindow
from remote_agents.ports.limit_account import AccountId, AccountLimits
from remote_agents.ports.rollover_store import Rollover
from remote_agents.ports.schedules import Repeat, Schedule

#: A Thursday noon in the host's zone, so that a reset on the morrow is worded `Fri 09:00`.
NOW = datetime(2026, 12, 31, 12, 0).astimezone()
ICONS = AgentIcons(glyphs={"claude": "✳️", "codex": "🔷", "opencode": "🔺"})


@pytest.fixture(autouse=True)
def _frozen_ages(monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(relative_time, "datetime", Frozen)


def _record(number: int, project: str, profile: str = "claude", **fields: object) -> SessionRecord:
    record = SessionRecord(
        SessionId.new(),
        ProjectId(project),
        ProfileId(profile),
        SessionDisplayIdentity(project, profile, "regular", number, None),
        SessionState.RUNNING,
        NOW - timedelta(hours=1),
    )
    return replace(record, **fields)


class _View:
    chat_id = 11

    def __init__(self) -> None:
        self.messages: dict[int, dict] = {}

    async def send_apart(self, _bot, arguments) -> int:
        message_id = len(self.messages) + 1
        self.messages[message_id] = dict(arguments)
        return message_id

    async def amend_apart(self, _bot, message_id, arguments) -> bool:
        self.messages[message_id] = dict(arguments)
        return True

    async def retire_notice(self, _bot, message_id) -> bool:
        return self.messages.pop(message_id, None) is not None

    async def sweep_cleanup(self, _bot) -> None:
        return None

    discard = retire_notice

    async def edit_message_reply_markup(self, *, message_id, reply_markup, **_chat) -> None:
        """The bot's half, so that one object is both the view and the bot."""
        self.messages[message_id]["reply_markup"] = reply_markup

    def only(self) -> tuple[str, list[str]]:
        (message,) = self.messages.values()
        markup = message.get("reply_markup")
        return message["text"], keys(markup.inline_keyboard if markup else ())


class _Asks:
    def __init__(self, reading: AskReading) -> None:
        self.reading = reading

    async def waiting_ask(self, _session_id) -> AskReading:
        return self.reading


async def _activity(
    record: SessionRecord,
    kind: ActivityKind,
    minutes: int,
    *,
    detail: str | None = None,
    limit: LimitHit | None = None,
    asks: _Asks | None = None,
) -> tuple[str, list[str]]:
    view = _View()

    async def display(_session_id: str) -> str:
        return session_subject(ICONS, record)

    notifier = ActivityNotifier(
        view=view,
        callbacks=CallbackStateStore(),
        owner_user_id=7,
        display=display,
        now=lambda: NOW,
        **({} if asks is None else {"asks": asks}),
    )
    notifier.attach(view)
    await notifier.deliver(
        [
            AgentActivity(
                str(record.session_id),
                kind,
                detail,
                NOW - timedelta(minutes=minutes),
                ActivityConfidence.REPORTED,
                limit=limit,
            )
        ]
    )
    return view.only()


async def test_notice_finished() -> None:
    text, drawn = await _activity(
        _record(7, "remote-agents"),
        ActivityKind.COMPLETED,
        4,
        detail="Tests pass on the rollover branch. The limits golden files are re-taken.",
    )

    assert text == golden_text("notice-finished")
    assert drawn == golden_keys("notice-finished")


async def test_notice_limit() -> None:
    resets = datetime(2027, 1, 1, 9, 0).astimezone()
    text, drawn = await _activity(
        _record(5, "remote-agents"),
        ActivityKind.LIMIT_REACHED,
        1,
        limit=LimitHit("opus week", resets),
    )

    assert text == golden_text("notice-limit")
    assert drawn == golden_keys("notice-limit")


async def test_notice_permission() -> None:
    command = ("git push origin rollover-limit",)
    ask = PendingPermission("r1", "shell command", command, command, "g1")

    text, drawn = await _activity(
        _record(8, "dotfiles", "codex"),
        ActivityKind.NEEDS_ANSWER,
        1,
        asks=_Asks(AskReading(ask)),
    )

    assert text == golden_text("notice-permission")
    assert drawn == golden_keys("notice-permission")


async def test_notice_question() -> None:
    options = (FormOption("main", "main"), FormOption("limit", "rollover-limit"))
    question = PendingForm(
        "f1",
        "Question",
        (
            FormField(
                "a", "string", None, "Which branch should the fix land on?", options, custom=True
            ),
            FormField("b", "string", None, "And which tag?", options),
        ),
        generation="g1",
    )

    text, drawn = await _activity(
        _record(7, "remote-agents"),
        ActivityKind.NEEDS_ANSWER,
        2,
        asks=_Asks(AskReading(None, question=question)),
    )

    assert text == golden_text("notice-question")
    assert drawn == golden_keys("notice-question")


async def test_notice_limits_reset() -> None:
    def reading(percent: float, at: int, resets: int) -> tuple[AccountLimits, ...]:
        return (
            AccountLimits(
                AccountId("codex"),
                (UsageWindow("week", percent, NOW + timedelta(days=resets)),),
                observed_at=NOW + timedelta(minutes=at),
                stale_source=None,
            ),
        )

    readings = iter((reading(71.0, 0, 3), reading(0.0, 10, 7)))

    async def limits():
        return next(readings)

    view = _View()
    notifier = LimitResetNotifier(
        limits=limits,
        view=view,
        name_for=str,
        now=lambda: NOW,
        icon_for=ICONS.text,
    )
    notifier.attach(view)
    await notifier.pass_once()
    await notifier.pass_once()

    text, drawn = view.only()
    assert text == golden_text("notice-limits-reset")
    assert drawn == golden_keys("notice-limits-reset")


async def test_notice_restart() -> None:
    view = _View()
    notifier = RestartNotifier(view=view, project_name=str, icons=ICONS)
    notifier.attach(view)

    await notifier.notify(
        (
            ResumeReport(_record(7, "remote-agents"), "resumed:n"),
            ResumeReport(_record(8, "dotfiles", "codex"), "resumed:n"),
            ResumeReport(_record(11, "api-gateway", "opencode"), "resumed:n; not nudged:dialog"),
        ),
        0,
    )

    text, drawn = view.only()
    assert text == golden_text("notice-restart")
    assert drawn == golden_keys("notice-restart")


def _rollover_report(predecessor: SessionRecord) -> RolloverReport:
    at = NOW - timedelta(minutes=6)
    row = Rollover(
        id="r1",
        handoff_id="h-0123456789abcdef0123",
        predecessor_session_id=predecessor.session_id,
        successor_session_id=None,
        project_id=predecessor.project_id,
        profile_id=predecessor.profile_id,
        reason="workflow",
        plan=None,
        state=RolloverState.FAILED,
        failure_code="successor-untrusted",
        failure_detail=None,
        requested_at=at,
        updated_at=at,
    )
    return RolloverReport(row, predecessor, None)


def _fire_report(record: SessionRecord) -> FireReport:
    schedule = Schedule(
        id="s1",
        project_id=record.project_id,
        profile_id=record.profile_id,
        prompt="reply with OK",
        when=Repeat.daily(NOW.time()),
        paused=False,
        next_fire_at=NOW,
        created_at=NOW - timedelta(days=1),
    )
    return FireReport(schedule, FireOutcome.STARTED, NOW, session_id=str(record.session_id))


async def test_notice_rollover_failed() -> None:
    record = _record(7, "remote-agents")

    async def session(_session_id: str) -> SessionRecord:
        return record

    view = _View()
    notifier = RolloverNotifier(
        view=view,
        project_name=str,
        icons=ICONS,
        session=session,
        callbacks=CallbackStateStore(),
        owner_user_id=7,
    )
    notifier.attach(view)
    await notifier.notify(_rollover_report(record))

    text, drawn = view.only()
    assert text == golden_text("notice-rollover-failed")
    assert drawn == golden_keys("notice-rollover-failed")


async def test_notice_scheduled() -> None:
    record = _record(10, "remote-agents")

    async def session(_session_id: str) -> SessionRecord:
        return record

    view = _View()
    notifier = ScheduleNotifier(
        view=view,
        project_name=str,
        icons=ICONS,
        session=session,
        callbacks=CallbackStateStore(),
        owner_user_id=7,
    )
    notifier.attach(view)
    await notifier.notify(_fire_report(record))

    text, drawn = view.only()
    assert text == golden_text("notice-scheduled")
    assert drawn == golden_keys("notice-scheduled")


async def test_notice_trust(tmp_path) -> None:
    record = _record(
        3,
        "homelab",
        "codex",
        state=SessionState.UNTRUSTED,
        created_at=NOW - timedelta(minutes=3),
    )

    class Waiting:
        async def list_sessions(self):
            return (record,)

        async def owner_dialog(self, _session_id):
            return None

    view = _View()
    with closing(open_ui_database(tmp_path / "ui.sqlite3")) as db:
        notifier = TrustNotifier(
            sessions=Waiting(),
            store=SQLiteTrustNotificationStore(db),
            view=view,
            callbacks=CallbackStateStore(),
            owner_user_id=7,
            trust_dialogs={"codex": object()},
            icons=ICONS,
        )
        notifier.attach(view)
        await notifier.pass_once()

    text, drawn = view.only()
    assert text == golden_text("notice-trust")
    assert drawn == golden_keys("notice-trust")


@pytest.mark.parametrize("kind", ("rollover", "schedule", "trust"))
async def test_a_press_on_open_shows_the_session_and_takes_the_notice_away(
    tmp_path, kind: str
) -> None:
    """As the activity notice's Open does: the session is drawn on the chat's one screen, not
    over the notice, and the notice is deleted."""
    state = SessionState.UNTRUSTED if kind == "trust" else SessionState.RUNNING
    record = _record(7, "remote-agents", state=state)

    class Sessions(SessionUseCaseDouble):
        async def refresh_readiness(self):
            pass

        async def list_sessions(self):
            return (record,)

        async def owner_dialog(self, _session_id):
            return None

    chat = FakeChat()
    with closing(open_ui_database(tmp_path / "ui.sqlite3")) as db:
        bot = build_private_bot(
            chat.owner_id,
            chat.chat_id,
            backend=backend_for(sessions=Sessions(), rollovers=object(), schedules=object()),
            trust_store=SQLiteTrustNotificationStore(db),
        )
        bot.notifier.attach(chat.bot)
        board = await chat.bot.send_message(chat_id=chat.chat_id, text="Sessions")
        bot.view.adopt(board.message_id)
        before = set(chat.messages)
        if kind == "rollover":
            bot.rollover_notifier.attach(chat.bot)
            await bot.rollover_notifier.notify(_rollover_report(record))
        elif kind == "schedule":
            bot.schedule_notifier.attach(chat.bot)
            await bot.schedule_notifier.notify(_fire_report(record))
        else:
            bot.trust_notifier.attach(chat.bot)
            await bot.trust_notifier.pass_once()
        (notice_id,) = set(chat.messages) - before
        (token,) = (
            button.callback_data
            for row in chat.messages[notice_id].reply_markup.inline_keyboard
            for button in row
            if "Open #7" in button.text
        )

        await bot.callback(chat.press(token), None)

        assert notice_id not in chat.messages
        assert "remote-agents" in chat.messages[board.message_id].text
        assert chat.messages[board.message_id].text != "Sessions"
