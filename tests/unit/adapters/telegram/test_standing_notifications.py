"""One notification per session — across a restart, and gone once the session has finished.

Both cases here were reported from the chat rather than found by reading the code, and both are
about the same piece of state: which message a session's notification *is*.

The first is the 2026-08-20 transcript. The service restarted at 21:23; the session it had
already sent a notification about reported again at 21:35; the notifier, having held that
message id in process memory, sent a second message. The live view could not even collect the
first — `LiveView._last_arguments` is process-local too, so `move_to_bottom` declined after the
restart — leaving the owner one notification above the menu and one below it, for one session.

The second is the same state read the other way round: a session the owner has stopped has
already answered the question its notification asked, so the message is obsolete and goes. The
observation stays where the local feed reads it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from remote_agents.adapters.telegram.callbacks import CallbackStateStore
from remote_agents.adapters.telegram.notifications import (
    ActivityNotifier,
    StandingNotificationStore,
)
from remote_agents.ports.agent_activity import ActivityConfidence, ActivityKind, AgentActivity

SESSION = "7a729881-8115-41fb-8613-160182188f40"
DISPLAY = "remote-agents · claude · main · #4"
STARTED = datetime(2026, 8, 20, 21, 13, tzinfo=UTC)


def _activity(
    kind: ActivityKind = ActivityKind.COMPLETED,
    *,
    detail: str | None = None,
    minutes: int = 0,
    session_id: str = SESSION,
) -> AgentActivity:
    return AgentActivity(
        session_id=session_id,
        kind=kind,
        detail=detail,
        observed_at=STARTED + timedelta(minutes=minutes),
        confidence=ActivityConfidence.REPORTED,
    )


class _Chat:
    """The Telegram chat, which outlives any one process that speaks into it.

    Shared by both notifiers in the restart cases on purpose: the point of those is that the
    *chat* is the thing with memory, and a restart must not make the service forget what is
    already in it.
    """

    chat_id = 11

    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []
        self.amended: list[tuple[int, dict[str, object]]] = []
        self.deleted: list[int] = []
        self.moved = 0
        self.moved_silently: list[bool] = []
        self._next_id = 1100

    async def send_apart(self, _bot: object, arguments: dict[str, object]) -> int:
        self._next_id += 1
        self.sent.append(arguments)
        return self._next_id

    async def amend_apart(
        self, _bot: object, message_id: int, arguments: dict[str, object]
    ) -> bool:
        self.amended.append((message_id, arguments))
        return True

    async def sweep_cleanup(self, bot) -> None:
        pass

    async def retire_notice(self, bot, message_id: int) -> bool:
        return await self.discard(bot, message_id)

    async def discard(self, _bot: object, message_id: int) -> bool:
        self.deleted.append(message_id)
        return True

    async def move_to_bottom(self, _bot: object, *, silent: bool = False) -> int | None:
        self.moved += 1
        self.moved_silently.append(silent)
        return None

    def standing_messages(self) -> int:
        """How many of this session's notifications are in the chat, not how many were sent."""
        return len(self.sent) - len(self.deleted)


class _SilentBot:
    async def edit_message_reply_markup(self, **_kwargs: object) -> None:
        return None


def _notifier(
    chat: _Chat,
    standing: StandingNotificationStore,
    *,
    callbacks: CallbackStateStore,
    finished: tuple[str, ...] = (),
    now: datetime = STARTED,
):
    """One process's notifier, speaking into `chat` and remembering through `standing`."""

    async def display(_session_id: str) -> str:
        return DISPLAY

    async def which_finished(session_values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(value for value in session_values if value in finished)

    notifier = ActivityNotifier(
        view=chat,
        callbacks=callbacks,
        owner_user_id=7,
        display=display,
        standing=standing,
        finished=which_finished,
        now=lambda: now,
    )
    notifier.attach(_SilentBot())
    return notifier


@pytest.mark.asyncio
async def test_a_restart_amends_the_notification_it_already_sent(tmp_path) -> None:
    """The reported defect. Two reports from one session, a restart between them, and the
    owner is owed exactly one message — not one above the menu and one below."""
    chat, standing, callbacks = _Chat(), StandingNotificationStore(), CallbackStateStore()
    before = _notifier(chat, standing, callbacks=callbacks)

    assert await before.deliver([_activity(detail="Found it.")]) == 1
    assert len(chat.sent) == 1

    # The restart: a new process, the same chat and the same durable record of it.
    after = _notifier(chat, standing, callbacks=callbacks, now=STARTED + timedelta(minutes=23))
    assert await after.deliver([_activity(detail="It's working now.", minutes=23)]) == 1

    assert len(chat.sent) == 1, "the restart sent the session a second notification"
    assert chat.amended, "the surviving message was never brought up to date"
    assert chat.standing_messages() == 1


@pytest.mark.asyncio
async def test_a_restart_replaces_rather_than_accumulates_when_the_news_is_new() -> None:
    """A kind the message does not carry still earns a message that *arrives* — it is news the
    owner has not been alerted to. What it must not do is arrive beside the old one."""
    chat, standing, callbacks = _Chat(), StandingNotificationStore(), CallbackStateStore()
    before = _notifier(chat, standing, callbacks=callbacks)
    await before.deliver([_activity()])
    first = chat.sent[0]

    after = _notifier(chat, standing, callbacks=callbacks, now=STARTED + timedelta(minutes=23))
    await after.deliver([_activity(ActivityKind.NEEDS_ANSWER, minutes=23)])

    assert len(chat.sent) == 2, "the new kind was not put in front of the owner"
    assert chat.deleted, "the superseded notification was left in the chat"
    assert chat.standing_messages() == 1
    assert chat.sent[0] is first


@pytest.mark.asyncio
async def test_a_finished_session_loses_its_notification() -> None:
    """The owner stopped it, so the alert reports their own action back at them and goes."""
    chat, standing, callbacks = _Chat(), StandingNotificationStore(), CallbackStateStore()
    notifier = _notifier(chat, standing, callbacks=callbacks)
    await notifier.deliver([_activity()])
    message_id = standing.notification(chat.chat_id, SESSION).message_id

    stopped = _notifier(
        chat, standing, callbacks=callbacks, finished=(SESSION,), now=STARTED + timedelta(hours=1)
    )
    assert await stopped.retire_finished() == 1

    assert chat.deleted == [message_id]
    assert chat.standing_messages() == 0
    assert standing.notification(chat.chat_id, SESSION) is None
    assert callbacks.active_count() == 0, "a token outlived the message it was drawn on"


@pytest.mark.asyncio
async def test_a_running_session_keeps_its_notification() -> None:
    """The sweep is not a expiry: an agent still running is still worth opening."""
    chat, standing, callbacks = _Chat(), StandingNotificationStore(), CallbackStateStore()
    notifier = _notifier(chat, standing, callbacks=callbacks)
    await notifier.deliver([_activity()])

    assert await notifier.retire_finished() == 0
    assert chat.deleted == []
    assert standing.notification(chat.chat_id, SESSION) is not None


@pytest.mark.asyncio
async def test_a_delivery_pass_collects_a_finished_session_on_its_own() -> None:
    """The console stops sessions in another process, so nothing tells this one directly.
    A pass with nothing to deliver still has to collect what the other surface ended."""
    chat, standing, callbacks = _Chat(), StandingNotificationStore(), CallbackStateStore()
    await _notifier(chat, standing, callbacks=callbacks).deliver([_activity()])

    stopped = _notifier(chat, standing, callbacks=callbacks, finished=(SESSION,))
    assert await stopped.deliver([]) == 0

    assert chat.standing_messages() == 0


@pytest.mark.asyncio
async def test_one_session_finishing_leaves_another_session_alone() -> None:
    other = "51b582fd-68b5-4c52-afcd-9d5bf77bd2b6"
    chat, standing, callbacks = _Chat(), StandingNotificationStore(), CallbackStateStore()
    notifier = _notifier(chat, standing, callbacks=callbacks)
    await notifier.deliver([_activity(), _activity(session_id=other)])
    assert len(chat.sent) == 2

    stopped = _notifier(chat, standing, callbacks=callbacks, finished=(SESSION,))
    assert await stopped.retire_finished() == 1

    assert standing.notification(chat.chat_id, SESSION) is None
    assert standing.notification(chat.chat_id, other) is not None
    assert chat.standing_messages() == 1


@pytest.mark.asyncio
async def test_a_refused_delete_leaves_the_notification_to_be_collected_again() -> None:
    """The record is the only thing that says the message is ours to remove, so a refusal
    must not drop it — the next pass is the retry."""
    chat, standing, callbacks = _Chat(), StandingNotificationStore(), CallbackStateStore()
    notifier = _notifier(chat, standing, callbacks=callbacks)
    await notifier.deliver([_activity()])

    async def refuse(_bot: object, _message_id: int) -> bool:
        raise RuntimeError("Telegram refused the delete")

    stopped = _notifier(chat, standing, callbacks=callbacks, finished=(SESSION,))
    chat.discard = refuse  # type: ignore[method-assign]
    assert await stopped.retire_finished() == 0
    assert standing.notification(chat.chat_id, SESSION) is not None

    chat.discard = _Chat.discard.__get__(chat)  # type: ignore[method-assign]
    assert await stopped.retire_finished() == 1
    assert standing.notification(chat.chat_id, SESSION) is None


@pytest.mark.asyncio
async def test_a_lifecycle_that_will_not_answer_keeps_every_notification() -> None:
    """Deleting the owner's alerts on the strength of a failed read is not a trade worth
    making. A sweep that cannot ask leaves the chat exactly as it found it."""
    chat, standing, callbacks = _Chat(), StandingNotificationStore(), CallbackStateStore()
    await _notifier(chat, standing, callbacks=callbacks).deliver([_activity()])

    async def display(_session_id: str) -> str:
        return DISPLAY

    async def refuses(_session_values: tuple[str, ...]) -> tuple[str, ...]:
        raise RuntimeError("the session store did not answer")

    blind = ActivityNotifier(
        view=chat,
        callbacks=callbacks,
        owner_user_id=7,
        display=display,
        standing=standing,
        finished=refuses,
        now=lambda: STARTED,
    )
    blind.attach(_SilentBot())

    assert await blind.retire_finished() == 0
    assert chat.deleted == []
    assert standing.notification(chat.chat_id, SESSION) is not None


@pytest.mark.asyncio
async def test_pressing_a_leftover_notification_keeps_the_standing_one() -> None:
    """The chat outlives the record of it, so the button pressed is not always the current one.

    Observed on 2026-08-21: a notification sent before this table existed was still in the
    chat when the deploy restarted the service, and the next report quite correctly started a
    fresh message beside it. Pressing the leftover's button discards *that* message — right —
    and used to forget the session's standing record with it, so the report after that started
    a third message while the second stood. Each press would have cost one more.
    """
    chat, standing, callbacks = _Chat(), StandingNotificationStore(), CallbackStateStore()
    notifier = _notifier(chat, standing, callbacks=callbacks)
    await notifier.deliver([_activity()])
    current = standing.notification(chat.chat_id, SESSION)

    notifier.forget(SESSION, current.message_id - 2)

    kept = standing.notification(chat.chat_id, SESSION)
    assert kept is not None and kept.message_id == current.message_id


@pytest.mark.asyncio
async def test_pressing_the_current_notification_still_forgets_it() -> None:
    """The behaviour the guard above must not cost: the message is gone, so the record goes."""
    chat, standing, callbacks = _Chat(), StandingNotificationStore(), CallbackStateStore()
    notifier = _notifier(chat, standing, callbacks=callbacks)
    await notifier.deliver([_activity()])

    notifier.forget(SESSION, standing.notification(chat.chat_id, SESSION).message_id)

    assert standing.notification(chat.chat_id, SESSION) is None


@pytest.mark.asyncio
async def test_a_restart_reloads_a_pruned_standing_message_as_pruned(tmp_path) -> None:
    """Limit-lifecycle sub-plan 2. Later news retires a question, and what is written to the
    durable store is the pruned message: a process started on that database, amending on the
    next report, must not bring the question back."""
    from remote_agents.adapters.sqlite.database import open_ui_database
    from remote_agents.adapters.sqlite.standing_notification_store import (
        SQLiteStandingNotificationStore,
    )

    database = tmp_path / "ui.sqlite3"
    chat, callbacks = _Chat(), CallbackStateStore()
    first = open_ui_database(database)
    before = _notifier(chat, SQLiteStandingNotificationStore(first), callbacks=callbacks)
    await before.deliver([_activity(ActivityKind.NEEDS_ANSWER, detail="Which file?", minutes=1)])
    await before.deliver([_activity(detail="Found it.", minutes=2)])
    first.close()

    second = open_ui_database(database)
    store = SQLiteStandingNotificationStore(second)
    reloaded = store.notification(chat.chat_id, SESSION)
    assert reloaded is not None
    assert [activity.kind for activity in reloaded.activities] == [ActivityKind.COMPLETED]

    after = _notifier(chat, store, callbacks=callbacks, now=STARTED + timedelta(minutes=3))
    assert await after.deliver([_activity(detail="Still fine.", minutes=3)]) == 1
    second.close()

    latest = str(chat.amended[-1][1]["text"])
    assert "Still fine." in latest
    assert "Which file?" not in latest
    assert chat.standing_messages() == 1


async def test_boolean_refusal_retains_ownership_until_cleanup_can_run():
    chat, standing, callbacks = _Chat(), StandingNotificationStore(), CallbackStateStore()
    await _notifier(chat, standing, callbacks=callbacks).deliver([_activity()])
    stopped = _notifier(chat, standing, callbacks=callbacks, finished=(SESSION,))

    async def refuse(bot, message_id):
        return False

    chat.discard = refuse
    assert await stopped.retire_finished() == 0
    assert standing.notification(chat.chat_id, SESSION) is not None
    chat.discard = _Chat.discard.__get__(chat)
    assert await stopped.retire_finished() == 1
    assert chat.standing_messages() == 0


async def test_accepted_message_is_not_resent_while_its_local_record_is_unwritable():
    class Unwritable(StandingNotificationStore):
        failed = True

        def record(self, chat_id, notification):
            if self.failed:
                raise OSError("disk unavailable")
            super().record(chat_id, notification)

    chat, standing = _Chat(), Unwritable()
    notifier = _notifier(chat, standing, callbacks=CallbackStateStore())
    event = _activity(detail="Finished.")
    assert await notifier.deliver([event]) == 1
    assert await notifier.deliver([event]) == 0
    assert standing.notification(chat.chat_id, SESSION) is None
    standing.failed = False
    await notifier.deliver([])
    assert len(chat.sent) == 1
    assert standing.notification(chat.chat_id, SESSION).message_id == 1101


async def test_stop_during_send_retires_the_accepted_text_even_when_markup_fails():
    finished = []

    class StoppingChat(_Chat):
        async def send_apart(self, bot, arguments):
            message_id = await super().send_apart(bot, arguments)
            finished.append(SESSION)
            return message_id

    class UnavailableKeyboard:
        async def edit_message_reply_markup(self, **kwargs):
            raise OSError("no markup transport")

    chat, standing = StoppingChat(), StandingNotificationStore()
    notifier = _notifier(chat, standing, callbacks=CallbackStateStore(), finished=finished)
    notifier.attach(UnavailableKeyboard())
    await notifier.deliver([_activity()])
    await notifier.deliver([])
    assert len(chat.sent) == 1
    assert chat.standing_messages() == 0
    assert standing.notification(chat.chat_id, SESSION) is None


async def test_a_pause_that_opens_a_message_makes_no_sound_and_a_finish_does() -> None:
    chat = _Chat()
    notifier = _notifier(chat, StandingNotificationStore(), callbacks=CallbackStateStore())

    await notifier.deliver([_activity(ActivityKind.PAUSED)])
    assert [sent.get("disable_notification") for sent in chat.sent] == [True]

    await notifier.deliver([_activity(ActivityKind.COMPLETED, detail="Done.", minutes=5)])
    assert len(chat.sent) == 2 and "disable_notification" not in chat.sent[1]
    assert "Paused" not in chat.sent[1]["text"]


async def test_a_pause_edits_the_message_the_owner_has() -> None:
    chat = _Chat()
    notifier = _notifier(chat, StandingNotificationStore(), callbacks=CallbackStateStore())
    await notifier.deliver([_activity(ActivityKind.LIMIT_REACHED)])

    await notifier.deliver([_activity(ActivityKind.PAUSED, minutes=5)])

    assert len(chat.sent) == 1
    ((_message_id, amended),) = chat.amended
    assert "Paused" in amended["text"]


async def test_a_pause_that_must_replace_an_uneditable_message_makes_no_sound() -> None:
    chat = _Chat()
    notifier = _notifier(chat, StandingNotificationStore(), callbacks=CallbackStateStore())
    await notifier.deliver([_activity(ActivityKind.OUTPUT_LIMIT)])

    async def refuses(*_arguments: object) -> bool:
        return False

    chat.amend_apart = refuses  # type: ignore[method-assign]
    await notifier.deliver([_activity(ActivityKind.PAUSED, minutes=5)])

    assert chat.sent[-1]["disable_notification"] is True
    assert chat.moved_silently == [False, True]


async def test_the_menu_that_follows_a_pause_makes_no_sound_unless_other_news_rings() -> None:
    """The menu is sent again below what arrived, so with a sound it would ring for the pause."""
    chat = _Chat()
    notifier = _notifier(chat, StandingNotificationStore(), callbacks=CallbackStateStore())
    other = "11111111-8115-41fb-8613-160182188f40"
    third = "22222222-8115-41fb-8613-160182188f40"

    # A finish and the pause after it, drained together, are the pause alone.
    await notifier.deliver(
        [_activity(ActivityKind.COMPLETED), _activity(ActivityKind.PAUSED, minutes=1)]
    )
    assert chat.sent[-1].get("disable_notification") is True
    await notifier.deliver(
        [
            _activity(ActivityKind.COMPLETED, session_id=other),
            _activity(ActivityKind.PAUSED, session_id=third, minutes=1),
        ]
    )

    assert chat.moved_silently == [True, False]
