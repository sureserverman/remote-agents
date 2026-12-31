"""One joined Stage 3 journey: both frontends, one root, one answer, one interrupt, one queue.

The gate asks for a single run in which a pending question is answered, a turn is interrupted,
a queued message is handled, and a later successful turn is reported against the session it
belongs to. This drives the bot and the console over **one** backend double, in sequence, so
each step's effect is the state the next step reads -- not two independent fixtures that agree
by construction.

The final notice is checked through the two renderers the surfaces actually use: the bot's
`activity_text` and the console's feed, both handed the same observation for the root.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from textual.widgets import OptionList

from remote_agents.adapters.telegram.notifications import activity_text
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.notification_policy import SessionGroup
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.session_actions import InterruptOutcome
from remote_agents.application.session_queue import (
    QUEUE_DELIVERY,
    QueueEntry,
    QueueMutation,
    QueueReceipt,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_activity import ActivityConfidence, ActivityKind, AgentActivity
from remote_agents.ports.agent_control import FormField, FormOption, PendingForm

PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")
OPENCODE = ProfileId("opencode")
OWNER, CHAT = 7, 11
DISPLAY = "existing · opencode · regular · #1"
TURN_STARTED = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
FINAL_WORDS = "the drill finished on the original root"


@dataclass(slots=True)
class _Sessions(SessionUseCaseDouble):
    """One session's provider facts, shared by both frontends exactly as production shares them."""

    record: SessionRecord = field(
        default_factory=lambda: SessionRecord(
            SessionId.new(),
            ProjectId(PROJECT.opaque_id),
            OPENCODE,
            SessionDisplayIdentity("existing", "opencode", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )
    )
    form: PendingForm | None = None
    queue_items: tuple[QueueEntry, ...] = ()
    running: bool = True
    form_answers: list[dict[str, str]] = field(default_factory=list)
    interrupts: list[object] = field(default_factory=list)
    cancels: list[QueueEntry] = field(default_factory=list)
    replaces: list[tuple[str, str, str]] = field(default_factory=list)

    async def list_sessions(self):
        return (self.record,)

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None

    async def pending_form(self, _session_id):
        return self.form

    async def answer_form(self, _session_id, form_id, answer, *, expected):
        self.form_answers.append(dict(answer))
        self.form = None
        return True

    async def cancel_form(self, _session_id, _form_id, *, expected):
        self.form = None
        return True

    async def working(self, _session_id):
        return self.running

    async def running_turn(self, _session_id):
        return TURN_STARTED if self.running else None

    async def interrupt(self, _session_id, *, expected_started_at=None):
        self.interrupts.append(expected_started_at)
        self.running = False
        return InterruptOutcome.INTERRUPTED

    async def queued(self, _session_id):
        return self.queue_items

    async def cancel_queued(self, _session_id, entry):
        self.cancels.append(entry)
        self.queue_items = tuple(item for item in self.queue_items if item.item_id != entry.item_id)
        return QueueReceipt(QueueMutation.CANCELLED)

    async def replace_queued(self, _session_id, entry, text):
        self.replaces.append((entry.item_id, entry.text, text))
        self.queue_items = tuple(
            QueueEntry(item.item_id, item.delivery, text) if item.item_id == entry.item_id else item
            for item in self.queue_items
        )
        return QueueReceipt(QueueMutation.REPLACED)

    async def pending_permission(self, _session_id):
        return None


def _backend(sessions: _Sessions, activity=()):
    async def feed():
        return tuple(activity)

    return backend_for(
        sessions=sessions,  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        catalogue=(PROJECT,),
        refresh_catalogue=lambda: (PROJECT,),
        activity_feed=feed,
    )


def _two_field_form() -> PendingForm:
    return PendingForm(
        form_id="frm_journey",
        title="Questions",
        fields=(
            FormField(
                key="q0",
                type="string",
                title="Target",
                description="Which target?",
                options=(FormOption("local", "Local machine"), FormOption("remote", "Remote")),
            ),
            FormField(
                key="q1",
                type="string",
                title="Mode",
                options=tuple(FormOption(f"o{i}", f"Option {i}") for i in range(1, 6)),
            ),
        ),
    )


def _label(message) -> list[str]:
    rows = getattr(getattr(message, "reply_markup", None), "inline_keyboard", ())
    return [unpadded(button.text) for row in rows for button in row]


def _token(message, text: str) -> str:
    for row in message.reply_markup.inline_keyboard:
        for button in row:
            if text in unpadded(button.text):
                return button.callback_data
    raise AssertionError(f"no {text!r} in {_label(message)}")


async def _bot_detail(chat, bot, session_value: str) -> int:
    await bot.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await bot.callback(chat.press(_token(chat.messages[anchor], "existing")), None)
    return anchor


async def test_one_joined_journey_answers_interrupts_queues_and_reports_the_same_root() -> None:
    sessions = _Sessions(
        form=_two_field_form(), queue_items=(QueueEntry("in_1", QUEUE_DELIVERY, "old"),)
    )
    bot = build_private_bot(
        OWNER,
        CHAT,
        backend=_backend(sessions),
        profiles=(ProfileAvailability("opencode", True, None),),
    )
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)

    # 1. The question is answered once, from the bot, and the console sees it gone.
    anchor = await _bot_detail(chat, bot, str(sessions.record.session_id))
    assert "❓ Answer question" in _label(chat.messages[anchor])
    await bot.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)
    await bot.callback(chat.press(_token(chat.messages[anchor], "Local machine")), None)
    await bot.callback(chat.press(_token(chat.messages[anchor], "Option 5")), None)
    await bot.callback(chat.press(_token(chat.messages[anchor], "Submit answers")), None)
    assert sessions.form_answers == [{"q0": "local", "q1": "o5"}]

    # 2. The turn is interrupted once, from the bot, bound to the turn it showed.
    sessions.running = True
    await _bot_detail(chat, bot, str(sessions.record.session_id))
    await bot.callback(chat.press(_token(chat.messages[anchor], "Interrupt")), None)
    assert sessions.interrupts == [TURN_STARTED]

    # 3. The queued message is cancelled once, from the console, and the bot's detail agrees.
    app = RemoteAgentsTui(
        TuiContext(
            backend=_backend(sessions),
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("attach", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        rows = [
            str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options
        ]
        assert any(row.startswith("Cancel queued message") for row in rows), rows
        await app.screen.choose("queue-cancel.0")
        await pilot.pause()
    assert [entry.item_id for entry in sessions.cancels] == ["in_1"]

    anchor = await _bot_detail(chat, bot, str(sessions.record.session_id))
    labels = _label(chat.messages[anchor])
    assert not any(label.startswith("✕") for label in labels), "the queue is empty now"
    assert "❓ Answer question" not in labels, "the form stayed answered"

    # 4. A queued message is replaced once, while the session is idle -- the only condition
    #    under which a removal cannot be a delivery. Typed, reviewed by the use case, one call.
    sessions.queue_items = (QueueEntry("in_2", QUEUE_DELIVERY, "old text"),)
    sessions.running = False
    anchor = await _bot_detail(chat, bot, str(sessions.record.session_id))
    await bot.callback(chat.press(_token(chat.messages[anchor], "Replace it")), None)
    await bot.text(chat.message_update("new text"), None)
    assert sessions.replaces == [("in_2", "old text", "new text")]

    # 5. The successful turn's notice names this session and carries its own words.
    activity = AgentActivity(
        session_id=str(sessions.record.session_id),
        kind=ActivityKind.COMPLETED,
        detail=FINAL_WORDS,
        observed_at=datetime(2026, 12, 16, 12, 5, tzinfo=UTC),
        confidence=ActivityConfidence.REPORTED,
    )
    said = activity_text(
        SessionGroup(str(sessions.record.session_id), (activity,)), display=DISPLAY
    )
    assert FINAL_WORDS in said
    assert DISPLAY in said

    console = RemoteAgentsTui(
        TuiContext(
            backend=_backend(sessions, activity=(activity,)),
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("attach", f"={session_id}"),
        )
    )
    async with console.run_test() as pilot:
        await pilot.pause()
        pane = console.screen.query_one("#feed-pane")
        feed = [str(option.prompt) for option in pane.options]
    # The notice's words are the bot's message (asserted above); the console's feed carries
    # the same observation under the same root, which is what "belongs to the original root"
    # means on that surface. Its row is a narrow summary, so it names the session, not the
    # sentence.
    assert any("existing" in row for row in feed), feed
    assert len(feed) == 1, feed
