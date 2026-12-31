"""The chat holds one message, and every screen is that message being redrawn."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest

from remote_agents.adapters.telegram.callbacks import CallbackStateStore
from remote_agents.adapters.telegram.live_view import ChatViewStore, LiveView

CHAT = 11
OWNER = 7


class _Bot:
    """The Telegram surface a live view actually uses, and nothing else.

    Deliberately not a `Message` double: the live view addresses a message id in a chat
    rather than replying to whatever arrived, which is the whole difference between one
    screen being redrawn and a transcript accumulating.
    """

    def __init__(
        self,
        *,
        first_id: int = 100,
        edit_error: Exception | None = None,
        delete_error: Exception | None = None,
    ) -> None:
        self.sent: list[dict[str, object]] = []
        self.edits: list[dict[str, object]] = []
        self.deleted: list[dict[str, object]] = []
        self.edit_error = edit_error
        self.delete_error = delete_error
        self._next_id = first_id

    async def send_message(self, **kwargs: object) -> SimpleNamespace:
        self.sent.append(kwargs)
        message_id = self._next_id
        self._next_id += 1
        return SimpleNamespace(message_id=message_id)

    async def edit_message_text(self, **kwargs: object) -> None:
        if self.edit_error is not None:
            raise self.edit_error
        self.edits.append(kwargs)

    async def delete_message(self, **kwargs: object) -> None:
        if self.delete_error is not None:
            raise self.delete_error
        self.deleted.append(kwargs)


def _view(
    *, callbacks: CallbackStateStore | None = None, anchors: ChatViewStore | None = None
) -> LiveView:
    return LiveView(
        chat_id=CHAT,
        callbacks=callbacks or CallbackStateStore(),
        anchors=anchors or ChatViewStore(),
    )


@pytest.mark.asyncio
async def test_a_first_render_sends_the_message_and_records_it_as_the_anchor() -> None:
    anchors = ChatViewStore()
    bot = _Bot(first_id=100)
    view = _view(anchors=anchors)

    message_id = await view.render(bot, {"text": "Home"})

    assert message_id == 100
    assert anchors.anchor(CHAT) == 100
    assert [sent["text"] for sent in bot.sent] == ["Home"]
    assert bot.sent[0]["chat_id"] == CHAT
    assert bot.edits == []


@pytest.mark.asyncio
async def test_a_second_render_edits_the_recorded_anchor_rather_than_sending_again() -> None:
    anchors = ChatViewStore()
    bot = _Bot(first_id=100)
    view = _view(anchors=anchors)
    await view.render(bot, {"text": "Home"})

    message_id = await view.render(bot, {"text": "Sessions"})

    assert message_id == 100, "the anchor is redrawn, never replaced"
    assert len(bot.sent) == 1, "a second screen must not become a second message"
    assert bot.edits == [{"chat_id": CHAT, "message_id": 100, "text": "Sessions"}]
    assert anchors.anchor(CHAT) == 100


@pytest.mark.asyncio
async def test_a_render_that_changes_nothing_is_guarded_and_raises_nothing() -> None:
    """The dead-button gotcha: a no-op edit *raises* rather than doing nothing.

    Telegram answers an identical edit with `Message is not modified`, and letting that
    reach the handler is what strands the owner on a screen whose buttons appear dead.
    """
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    bot = _Bot(edit_error=BadRequest("Message is not modified: specified new message content"))
    view = _view(anchors=anchors)

    message_id = await view.render(bot, {"text": "Home"})

    assert message_id == 100
    assert anchors.anchor(CHAT) == 100, "a refused no-op leaves the anchor exactly where it was"


@pytest.mark.asyncio
async def test_a_refused_no_op_keeps_the_buttons_that_are_still_on_screen() -> None:
    """Nothing changed on screen, so nothing on screen may stop resolving."""
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    callbacks = CallbackStateStore()
    standing = callbacks.create("nav.home", "home", OWNER, CHAT)
    callbacks.bind_pending(CHAT, 100)
    bot = _Bot(edit_error=BadRequest("Message is not modified"))
    view = _view(callbacks=callbacks, anchors=anchors)

    await view.render(bot, {"text": "Home"})

    assert callbacks.resolve(standing, owner_id=OWNER, chat_id=CHAT, message_id=100) is not None, (
        "pruning a screen the edit never replaced is what kills a live button"
    )


@pytest.mark.asyncio
async def test_a_render_retires_the_replaced_keyboard_and_adopts_the_drawn_one() -> None:
    """Edit, then prune, then bind — the order is the whole correctness argument."""
    anchors = ChatViewStore()
    callbacks = CallbackStateStore()
    bot = _Bot(first_id=100)
    view = _view(callbacks=callbacks, anchors=anchors)
    first = callbacks.create("nav.home", "home", OWNER, CHAT)
    await view.render(
        bot,
        {
            "text": "Home",
            "reply_markup": InlineKeyboardMarkup(
                [[InlineKeyboardButton("Go", callback_data=first)]]
            ),
        },
    )
    second = callbacks.create("sessions.open", "sessions", OWNER, CHAT)

    await view.render(
        bot,
        {
            "text": "Sessions",
            "reply_markup": InlineKeyboardMarkup(
                [[InlineKeyboardButton("Go", callback_data=second)]]
            ),
        },
    )

    assert callbacks.resolve(first, owner_id=OWNER, chat_id=CHAT, message_id=100) is None
    assert callbacks.resolve(second, owner_id=OWNER, chat_id=CHAT, message_id=100) is not None


@pytest.mark.asyncio
async def test_an_edit_failure_that_is_not_a_no_op_is_not_swallowed() -> None:
    """Only the identical-content refusal is benign; Task 2.2 answers the rest."""
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    bot = _Bot(edit_error=BadRequest("CHAT_WRITE_FORBIDDEN"))
    view = _view(anchors=anchors)

    with pytest.raises(BadRequest):
        await view.render(bot, {"text": "Home"})


@pytest.mark.asyncio
async def test_an_interstitial_render_leaves_the_action_it_interrupts_still_claimable() -> None:
    """The wait screen must not prune the token whose action it is waiting for.

    The pressed token is bound to this message, so a retiring render would discard it
    before the action it names has been claimed — the button resolves, the wait appears,
    and nothing ever happens.
    """
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    callbacks = CallbackStateStore()
    in_flight = callbacks.create("session.graceful", "abc", OWNER, CHAT, mutation=True)
    callbacks.bind_pending(CHAT, 100)
    view = _view(callbacks=callbacks, anchors=anchors)

    await view.render(_Bot(), {"text": "Stopping the session…"}, retire=False)

    assert callbacks.claim_mutation(in_flight, owner_id=OWNER, chat_id=CHAT, message_id=100)


@pytest.mark.asyncio
async def test_a_retiring_render_is_what_discards_the_keyboard_it_replaces() -> None:
    """The opposite of the case above, so `retire` is proved to mean something."""
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    callbacks = CallbackStateStore()
    replaced = callbacks.create("session.graceful", "abc", OWNER, CHAT, mutation=True)
    callbacks.bind_pending(CHAT, 100)
    view = _view(callbacks=callbacks, anchors=anchors)

    await view.render(_Bot(), {"text": "Sessions"})

    assert not callbacks.claim_mutation(replaced, owner_id=OWNER, chat_id=CHAT, message_id=100)


def test_adopting_recovers_an_anchor_that_was_never_recorded() -> None:
    anchors = ChatViewStore()
    view = _view(anchors=anchors)

    view.adopt(100)

    assert anchors.anchor(CHAT) == 100


def test_adopting_never_walks_a_recorded_anchor_onto_an_older_screen() -> None:
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    view = _view(anchors=anchors)

    view.adopt(50)

    assert anchors.anchor(CHAT) == 100


def test_the_anchor_store_answers_nothing_for_a_chat_it_has_never_drawn_into() -> None:
    assert ChatViewStore().anchor(CHAT) is None


@pytest.mark.parametrize("message_id", [0, -1])
@pytest.mark.parametrize("record", ["record_anchor", "adopt_anchor"])
def test_the_in_memory_store_refuses_the_unbound_sentinel_as_its_sibling_does(
    record: str, message_id: int
) -> None:
    """Zero is `UNBOUND`. Anchoring to it would address a message that does not exist."""
    with pytest.raises(ValueError):
        getattr(ChatViewStore(), record)(CHAT, message_id)


def test_adopting_an_anchor_reports_whether_it_was_the_one_that_took() -> None:
    """One statement, one answer — the caller never re-reads to find out who won."""
    anchors = ChatViewStore()

    assert anchors.adopt_anchor(CHAT, 100) is True
    assert anchors.adopt_anchor(CHAT, 205) is False
    assert anchors.anchor(CHAT) == 100


def test_adopting_answers_false_even_for_the_anchor_already_stored() -> None:
    """The same narrowed contract its SQLite sibling gives — True means *this* call wrote.

    Pinned on both implementations because a port whose two halves answer differently is a
    contract only one caller at a time can rely on.
    """
    anchors = ChatViewStore()
    anchors.adopt_anchor(CHAT, 100)

    assert anchors.adopt_anchor(CHAT, 100) is False
    assert anchors.anchor(CHAT) == 100


# --- Task 2.2: the 48-hour edit window, and a message that is simply gone ------------------

REFUSALS = [
    "Message can't be edited",
    "Message to edit not found",
    "MESSAGE_ID_INVALID",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", REFUSALS)
async def test_a_resend_answers_an_edit_telegram_refuses(refusal: str) -> None:
    """Past 48 hours Telegram will not edit a message. The button must not notice.

    The owner asked for a screen; they get a screen. That the old message could not be
    edited is an implementation detail of Telegram's retention, not news for the owner.
    """
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    bot = _Bot(first_id=500, edit_error=BadRequest(refusal))
    view = _view(anchors=anchors)

    message_id = await view.render(bot, {"text": "Sessions"})

    assert message_id == 500, "the live view moved to the message that could be written"
    assert [sent["text"] for sent in bot.sent] == ["Sessions"]
    assert anchors.anchor(CHAT) == 500, "chat_views follows the screen, or the next edit is lost"
    assert bot.deleted == [{"chat_id": CHAT, "message_id": 100}], (
        "leaving the retired message would leave a second screen in the chat"
    )


@pytest.mark.asyncio
async def test_a_resend_retires_the_dead_message_s_tokens_and_binds_the_new_screen_s() -> None:
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    callbacks = CallbackStateStore()
    retired = callbacks.create("nav.home", "home", OWNER, CHAT)
    callbacks.bind_pending(CHAT, 100)
    drawn = callbacks.create("sessions.open", "sessions", OWNER, CHAT)
    bot = _Bot(first_id=500, edit_error=BadRequest("Message can't be edited"))
    view = _view(callbacks=callbacks, anchors=anchors)

    await view.render(
        bot,
        {
            "text": "Sessions",
            "reply_markup": InlineKeyboardMarkup(
                [[InlineKeyboardButton("Go", callback_data=drawn)]]
            ),
        },
    )

    assert callbacks.resolve(retired, owner_id=OWNER, chat_id=CHAT, message_id=100) is None
    assert callbacks.resolve(drawn, owner_id=OWNER, chat_id=CHAT, message_id=500) is not None


@pytest.mark.asyncio
async def test_a_resend_survives_a_message_that_someone_already_deleted() -> None:
    """The refusal and the failed delete are the same fact arriving twice."""
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    bot = _Bot(
        first_id=500,
        edit_error=BadRequest("Message to edit not found"),
        delete_error=BadRequest("Message to delete not found"),
    )
    view = _view(anchors=anchors)

    assert await view.render(bot, {"text": "Sessions"}) == 500
    assert anchors.anchor(CHAT) == 500


@pytest.mark.asyncio
async def test_an_interstitial_resend_keeps_the_action_it_is_waiting_for_claimable() -> None:
    """A button on a three-day-old screen is exactly what Stage 1 made possible.

    Pressing it refuses the interstitial edit and forces a re-send *while the action is in
    flight* — so this is the one resend that must not retire the pressed token, which is
    still bound to the message being deleted.
    """
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    callbacks = CallbackStateStore()
    in_flight = callbacks.create("session.graceful", "abc", OWNER, CHAT, mutation=True)
    callbacks.bind_pending(CHAT, 100)
    bot = _Bot(first_id=500, edit_error=BadRequest("Message can't be edited"))
    view = _view(callbacks=callbacks, anchors=anchors)

    await view.render(bot, {"text": "Stopping the session…"}, retire=False)

    assert callbacks.claim_mutation(in_flight, owner_id=OWNER, chat_id=CHAT, message_id=100), (
        "the stop resolved and showed its wait screen; pruning here is what makes it vanish"
    )


@pytest.mark.asyncio
async def test_the_next_retiring_render_collects_the_tokens_an_interstitial_resend_left() -> None:
    """The deferred half of the case above: kept alive for the action, not forever."""
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    callbacks = CallbackStateStore()
    stranded = callbacks.create("session.graceful", "abc", OWNER, CHAT, mutation=True)
    callbacks.bind_pending(CHAT, 100)
    view = _view(callbacks=callbacks, anchors=anchors)
    await view.render(
        _Bot(first_id=500, edit_error=BadRequest("Message can't be edited")),
        {"text": "Stopping the session…"},
        retire=False,
    )

    await view.render(_Bot(), {"text": "The session has ended."})

    assert callbacks.resolve(stranded, owner_id=OWNER, chat_id=CHAT, message_id=100) is None
    assert callbacks.active_count() == 0


@pytest.mark.asyncio
async def test_a_retiring_render_that_is_itself_a_resend_still_collects_what_is_owed() -> None:
    """The collecting render can refuse too, and it is the one that must not skip the drain.

    Reachable: the owner deletes the freshly re-sent interstitial in the seconds before the
    action returns, so the render carrying the result is refused in turn. Draining only
    inside the ordinary edit path skips the deferred prune exactly when two refusals land
    back to back.
    """
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    callbacks = CallbackStateStore()
    stranded = callbacks.create("session.graceful", "abc", OWNER, CHAT, mutation=True)
    callbacks.bind_pending(CHAT, 100)
    view = _view(callbacks=callbacks, anchors=anchors)
    await view.render(
        _Bot(first_id=500, edit_error=BadRequest("Message can't be edited")),
        {"text": "Stopping the session…"},
        retire=False,
    )

    await view.render(
        _Bot(first_id=900, edit_error=BadRequest("Message to edit not found")),
        {"text": "The session has ended."},
    )

    assert callbacks.resolve(stranded, owner_id=OWNER, chat_id=CHAT, message_id=100) is None
    assert callbacks.active_count() == 0


@pytest.mark.asyncio
async def test_two_interstitial_resends_in_a_row_lose_neither_deferred_prune() -> None:
    """One owed prune overwriting another is how the first message's tokens outlive it."""
    anchors = ChatViewStore()
    anchors.record_anchor(CHAT, 100)
    callbacks = CallbackStateStore()
    first = callbacks.create("session.graceful", "abc", OWNER, CHAT, mutation=True)
    callbacks.bind_pending(CHAT, 100)
    view = _view(callbacks=callbacks, anchors=anchors)
    await view.render(
        _Bot(first_id=500, edit_error=BadRequest("Message can't be edited")),
        {"text": "Stopping…"},
        retire=False,
    )
    second = callbacks.create("session.cleanup", "abc", OWNER, CHAT, mutation=True)
    callbacks.bind_pending(CHAT, 500)
    await view.render(
        _Bot(first_id=700, edit_error=BadRequest("Message can't be edited")),
        {"text": "Cleaning up…"},
        retire=False,
    )

    await view.render(_Bot(), {"text": "Done."})

    assert callbacks.resolve(first, owner_id=OWNER, chat_id=CHAT, message_id=100) is None
    assert callbacks.resolve(second, owner_id=OWNER, chat_id=CHAT, message_id=500) is None
    assert callbacks.active_count() == 0


# --- Which screen is on the anchor -------------------------------------------------------
#
# Until 2026-09-12 this object knew *what arguments* it last drew and nothing about what they
# meant. That was enough while every redraw followed a press: the presser knew which screen
# they were on. A redraw triggered by the store has no presser, so something has to be able to
# ask "is the sessions list what the owner is looking at right now" before editing it.


@pytest.mark.asyncio
async def test_a_render_remembers_which_screen_it_drew() -> None:
    bot = _Bot()
    view = _view()

    await view.render(bot, {"text": "the sessions list"}, screen="sessions")

    assert view.showing("sessions")
    assert not view.showing("detail")


@pytest.mark.asyncio
async def test_a_later_screen_replaces_the_tag_rather_than_adding_to_it() -> None:
    """The owner is on exactly one screen, which is the whole premise of this class."""
    bot = _Bot()
    view = _view()

    await view.render(bot, {"text": "the sessions list"}, screen="sessions")
    await view.render(bot, {"text": "one session"}, screen="detail")

    assert view.showing("detail")
    assert not view.showing("sessions"), "a detail screen must not be redrawn as a list"


@pytest.mark.asyncio
async def test_an_untagged_render_clears_the_tag() -> None:
    """Untagged is the default and means "some other screen", not "keep the last answer".

    Most replies pass no tag, so a tag that survived them would make the *previous* sessions
    list look like what is on screen for as long as the owner stayed anywhere else -- and the
    store-driven redraw would then edit a message showing something entirely different.
    """
    bot = _Bot()
    view = _view()
    await view.render(bot, {"text": "the sessions list"}, screen="sessions")

    await view.render(bot, {"text": "something else"})

    assert not view.showing("sessions")


@pytest.mark.asyncio
async def test_a_screen_that_is_not_remembered_is_not_showing_either() -> None:
    """`remember=False` exists for a screen whose content is a secret shown once.

    It already refuses to be re-sent by `move_to_bottom`; it must equally refuse to be the
    thing a store change redraws over, for the same reason and with more urgency -- that path
    needs no owner action at all.
    """
    bot = _Bot()
    view = _view()

    await view.render(bot, {"text": "a pairing code"}, screen="sessions", remember=False)

    assert not view.showing("sessions")


async def test_a_failed_edit_cannot_be_replayed_as_the_current_menu() -> None:
    view = _view()
    bot = _Bot()
    await view.render(bot, {"text": "Sessions"}, screen="sessions")
    bot.edit_error = BadRequest("invalid markup")
    with pytest.raises(BadRequest):
        await view.render(bot, {"text": "Settings"}, screen="settings")
    await view.move_to_bottom(bot)
    assert bot.sent[-1]["text"] == "Sessions"
    assert view.showing("sessions")


async def test_refused_menu_delete_removes_the_old_keyboard() -> None:
    class Bot(_Bot):
        async def edit_message_reply_markup(self, **kwargs):
            self.edits.append(kwargs)

    view = _view()
    bot = Bot(delete_error=BadRequest("Message can't be deleted"))
    old = await view.render(bot, {"text": "Sessions"})
    new = await view.move_to_bottom(bot)
    assert new != old
    assert {"chat_id": CHAT, "message_id": old, "reply_markup": None} in bot.edits


async def test_background_render_queued_during_navigation_cannot_replace_it():
    import asyncio

    entered, release = asyncio.Event(), asyncio.Event()

    class PausingBot(_Bot):
        async def edit_message_text(self, **kwargs):
            entered.set()
            await release.wait()
            await super().edit_message_text(**kwargs)

    bot, view = PausingBot(), _view()
    await view.render(bot, {"text": "Sessions"})
    revision = view.revision
    navigation = asyncio.create_task(view.render(bot, {"text": "Settings"}, screen="settings"))
    await entered.wait()
    stale = asyncio.create_task(view.render(bot, {"text": "Sessions"}, expected_revision=revision))
    release.set()
    await navigation
    assert await stale is None
    assert view.showing("settings")
    assert [edit["text"] for edit in bot.edits] == ["Settings"]


async def test_transport_outage_retries_after_backoff_without_sending(monkeypatch):
    from remote_agents.adapters.telegram import live_view

    anchors, bot = ChatViewStore(), _Bot(delete_error=OSError("offline"))
    view = _view(anchors=anchors)
    monkeypatch.setattr(live_view, "time", lambda: 20)
    assert await view.retire_notice(bot, 31) is None
    assert anchors.due_cleanup(CHAT, 49) == ()
    bot.delete_error = None
    monkeypatch.setattr(live_view, "time", lambda: 50)
    assert await view.sweep_cleanup(bot) == {31}
    assert anchors.due_cleanup(CHAT, 50) == ()
    assert bot.sent == []


async def test_double_refusal_logs_visible_residue_once(caplog):
    class RefusingBot(_Bot):
        async def edit_message_reply_markup(self, **kwargs):
            raise BadRequest("message can't be edited")

    view = _view()
    bot = RefusingBot(
        delete_error=BadRequest("message can't be deleted"),
        edit_error=BadRequest("message can't be edited"),
    )
    assert await view.retire_notice(bot, 17) is None
    assert await view.sweep_cleanup(bot) == set()
    assert caplog.text.count("obsolete message may still be visible") == 1


async def test_cleanup_flood_hold_survives_restart_until_telegram_allows_retry(
    tmp_path, monkeypatch
):
    from telegram.error import RetryAfter

    from remote_agents.adapters.sqlite.chat_view_store import SQLiteChatViewStore
    from remote_agents.adapters.sqlite.database import open_ui_database
    from remote_agents.adapters.telegram import live_view

    path = tmp_path / "ui.sqlite3"
    db = open_ui_database(path)
    view = _view(anchors=SQLiteChatViewStore(db))
    monkeypatch.setattr(live_view, "time", lambda: 100)
    assert await view.retire_notice(_Bot(delete_error=RetryAfter(8)), 17) is None
    db.close()

    db = open_ui_database(path)
    view = _view(anchors=SQLiteChatViewStore(db))
    bot = _Bot()
    assert await view.sweep_cleanup(bot) == set()
    monkeypatch.setattr(live_view, "time", lambda: 108)
    assert await view.sweep_cleanup(bot) == {17}
    assert bot.deleted == [{"chat_id": CHAT, "message_id": 17}]
    assert not bot.sent
    db.close()


@pytest.mark.asyncio
async def test_a_keyboard_that_fails_to_send_is_asked_again_on_the_next_press() -> None:
    """A failed keyboard send must not stop the press from drawing its screen."""
    from telegram.error import NetworkError

    class _Failing(_Bot):
        fail = True

        async def send_message(self, **kwargs: object) -> SimpleNamespace:
            if self.fail:
                raise NetworkError("connection reset")
            return await super().send_message(**kwargs)

    bot = _Failing()
    view = _view()

    await view.ensure_keyboard(bot)
    assert not bot.sent

    bot.fail = False
    await view.ensure_keyboard(bot)
    assert len(bot.sent) == 1 and "reply_markup" in bot.sent[0]


@pytest.mark.asyncio
async def test_a_flood_answer_to_the_keyboard_holds_further_sends_until_it_runs_out() -> None:
    """A `RetryAfter` on the keyboard used to be swallowed like any other fault, so every press
    during the ban sent it again and earned a longer one."""
    from telegram.error import RetryAfter

    from remote_agents.adapters.telegram.flood import FloodGate

    class _Flooded(_Bot):
        async def send_message(self, **kwargs: object) -> SimpleNamespace:
            self.sent.append(kwargs)
            raise RetryAfter(30)

    bot = _Flooded()
    flood = FloodGate()
    view = LiveView(
        chat_id=CHAT, callbacks=CallbackStateStore(), anchors=ChatViewStore(), flood=flood
    )

    await view.ensure_keyboard(bot)
    await view.ensure_keyboard(bot)

    assert flood.held()
    assert len(bot.sent) == 1, "the keyboard was sent again during Telegram's hold"


@pytest.mark.asyncio
async def test_a_restore_skipped_during_a_flood_hold_is_sent_after_it() -> None:
    """/start during a hold used to be dropped: the flag still said the keyboard was shown, so
    no later press sent it."""
    from remote_agents.adapters.telegram.flood import FloodGate

    bot = _Bot()
    flood = FloodGate()
    view = LiveView(
        chat_id=CHAT, callbacks=CallbackStateStore(), anchors=ChatViewStore(), flood=flood
    )
    await view.ensure_keyboard(bot)
    assert len(bot.sent) == 1

    flood.hold_off(30)
    await view.ensure_keyboard(bot, restore=True)
    assert len(bot.sent) == 1

    flood._until = 0  # noqa: SLF001 - the hold has run out
    await view.ensure_keyboard(bot)
    assert len(bot.sent) == 2, "the restore asked during the hold was never sent"


async def test_a_menu_moved_silently_makes_no_sound_and_the_next_move_does() -> None:
    view = _view()
    bot = _Bot()
    await view.render(bot, {"text": "Sessions"})

    await view.move_to_bottom(bot, silent=True)
    await view.move_to_bottom(bot)

    assert [sent.get("disable_notification") for sent in bot.sent] == [None, True, None]
