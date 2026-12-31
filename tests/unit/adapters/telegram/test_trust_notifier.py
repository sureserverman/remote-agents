"""The pass that asks the folder-trust question on its own, and answers itself once settled.

The three properties worth having, and each one is a way the pass could be wrong:
one message per session however many passes run; a state change amends in place rather than
arriving again (DEC-034, DEC-048); and a chat that keeps refusing is given up on rather than
hammered forever (DEC-049).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from telegram.error import BadRequest, TelegramError

from remote_agents.adapters.agents.registry import profile_trust_dialogs
from remote_agents.adapters.telegram.trust_notifications import TrustNotifier
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)

_SESSION = SessionId.new()


def _record(state: SessionState = SessionState.UNTRUSTED, profile: str = "claude") -> SessionRecord:
    return SessionRecord(
        _SESSION,
        ProjectId("opaque-editor"),
        ProfileId(profile),
        SessionDisplayIdentity("editor", profile, "regular", 7),
        state,
        datetime.now(UTC),
    )


class _Sessions:
    def __init__(self, record: SessionRecord) -> None:
        self.record = record

    async def refresh_readiness(self):
        pass

    async def list_sessions(self):
        return (self.record,)


class _Store:
    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    #: How many writes to refuse, for the "sent but not recorded" interleaving.
    refuse_writes: int = 0

    async def remember(self, session_id, *, chat_id: int, message_id: int) -> None:
        if self.refuse_writes:
            self.refuse_writes -= 1
            raise RuntimeError("the database is busy")
        self.rows[str(session_id)] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "settled": False,
        }

    async def standing_for(self, session_id):
        from remote_agents.ports.trust_notifications import StandingTrustQuestion

        row = self.rows.get(str(session_id))
        return (
            None
            if row is None
            else StandingTrustQuestion(
                session_id, row["chat_id"], row["message_id"], row["settled"]
            )
        )

    async def unsettled(self):
        from remote_agents.ports.trust_notifications import StandingTrustQuestion

        return tuple(
            StandingTrustQuestion(SessionId.parse(key), row["chat_id"], row["message_id"], False)
            for key, row in self.rows.items()
            if not row["settled"]
        )

    async def questions(self, chat_id):
        return tuple(
            [
                await self.standing_for(SessionId.parse(key))
                for key, row in self.rows.items()
                if row["chat_id"] == chat_id
            ]
        )

    async def forget(self, standing):
        if await self.standing_for(standing.session_id) == standing:
            del self.rows[str(standing.session_id)]

    async def settle(self, session_id) -> None:
        self.rows[str(session_id)]["settled"] = True


class _View:
    chat_id = 11

    def __init__(self, *, refuse: int = 0, schedule: list[bool] | None = None) -> None:
        self.sent: list[dict] = []
        self.amended: list[tuple[int, dict]] = []
        #: Message ids actually taken out of the chat.
        self.discarded: list[int] = []
        self.discard_attempts: list[int] = []
        self._refuse = refuse
        #: Per-send refusal flags, for the tests that need an outage to *end* and then a
        #: later, separate one to begin. A bare count cannot express that.
        self._schedule = list(schedule or [])

    #: Sessions whose sends are refused, by the text that names them. Lets a pass have one
    #: session refused and another delivered, which is the only way to express DEC-049's
    #: "something else got through" clause.
    poison: str = ""

    async def send_apart(self, bot, arguments):
        del bot
        if self.poison and self.poison in arguments["text"]:
            raise BadRequest("chat not found")
        if self._schedule:
            if self._schedule.pop(0):
                raise BadRequest("chat not found")
        elif self._refuse:
            self._refuse -= 1
            raise BadRequest("chat not found")
        self.sent.append(arguments)
        return 100 + len(self.sent)

    #: How many amendments to refuse before letting one through. The keyboard attach is an
    #: amendment too, so this is how a "sent but not decorated" message is produced.
    refuse_amends: int = 0

    #: How many deletions Telegram *declines* -- answered `False`, not raised. That is the
    #: real 48-hour case: the message survives and the caller must stop treating it as
    #: standing, which is what the amend fallback is for.
    refuse_discards: int = 0

    #: How many deletions fail outright. A different thing from a refusal, and the pass has to
    #: keep going for every other session when one does it.
    #:
    #: **A `TelegramError`, deliberately, and not the `BadRequest` this first used.** The text
    #: it raised was `message to delete not found` -- which is `live_view._ALREADY_GONE`, the
    #: one string the real `_delete` maps to *success*. So the fixture simulated an exception
    #: that provably cannot escape the real `discard`, while reading as though it were the
    #: ordinary failure case. What genuinely escapes is a transport error.
    raise_discards: int = 0

    #: Message ids whose deletion raises on *every* attempt, and each attempt made at all.
    #: A transport error that never clears is the case DEC-049's bound exists for (BL-054);
    #: a count would let the next pass succeed and hide the retry loop.
    explode_discards_of: frozenset[int] = frozenset()

    async def amend_apart(self, bot, message_id, arguments):
        del bot
        if self.refuse_amends:
            self.refuse_amends -= 1
            raise BadRequest("message could not be edited")
        self.amended.append((message_id, arguments))
        return True

    async def discard(self, bot, message_id: int) -> bool:
        del bot
        self.discard_attempts.append(message_id)
        if message_id in self.explode_discards_of:
            raise TelegramError("connection reset")
        if self.raise_discards:
            self.raise_discards -= 1
            raise TelegramError("connection reset")
        if self.refuse_discards:
            self.refuse_discards -= 1
            return False
        self.discarded.append(message_id)
        return True

    def queue_retirement(self, message_id):
        self.discard_attempts.append(message_id)

    def anchor(self):
        return None

    async def retire_notice(self, bot, message_id):
        return await self.discard(bot, message_id)

    @property
    def settlements(self) -> list[dict]:
        """The amendments that *answer* the question, not the one that attaches its keyboard.

        Delivery is send-then-mint-then-attach, so the keyboard arrives as an amendment too.
        Counting raw amendments would therefore count the ask as an answer.
        """
        return [
            arguments
            for _, arguments in self.amended
            if "Trusted" in arguments["text"] or "Closed without trusting" in arguments["text"]
        ]


class _Callbacks:
    def __init__(self) -> None:
        self.minted = 0

    def prune_for_message(self, chat_id, message_id):
        pass

    def create(self, action, entity, owner_id, chat_id, message_id, *, mutation=False):
        del action, entity, owner_id, chat_id, message_id, mutation
        self.minted += 1
        return f"c1_{'x' * 20}{self.minted:04d}"


def _notifier(sessions, store, view, callbacks=None) -> TrustNotifier:
    notifier = TrustNotifier(
        sessions=sessions,
        store=store,
        view=view,
        callbacks=callbacks or _Callbacks(),
        owner_user_id=7,
        # The real mapping, read off the registry rather than restated: a literal here would
        # agree with the shipped verticals on the day it was written and answer to nothing
        # afterwards, which is exactly the failure the frozenset it replaced had.
        trust_dialogs=profile_trust_dialogs(),
    )
    notifier.attach(object())
    return notifier


async def test_one_message_per_session_however_many_passes_run() -> None:
    sessions, store, view = _Sessions(_record()), _Store(), _View()
    notifier = _notifier(sessions, store, view)

    for _ in range(3):
        await notifier.pass_once()

    assert len(view.sent) == 1, "the question was asked more than once"


async def test_a_session_that_became_ready_has_its_question_taken_out_of_the_chat() -> None:
    """DEC-082: the question disappears once answered, rather than becoming a receipt.

    It used to be amended in place to *Trusted. The agent is running.* with a way into the
    session — DEC-034's rule for an amendment — and the message then stayed in the chat for
    good. The owner asked for it to go: the sessions list is already the record of what
    exists, so a trusted session needs no standing message to say so.
    """
    sessions, store, view = _Sessions(_record()), _Store(), _View()
    notifier = _notifier(sessions, store, view)
    await notifier.pass_once()
    asked = view.sent[0]

    sessions.record = replace(sessions.record, state=SessionState.RUNNING)
    await notifier.pass_once()

    assert len(view.sent) == 1, "the answer arrived as a second message"
    assert view.discarded == [101], "the answered question is still in the chat"
    assert view.settlements == [], "it was amended into a receipt instead of removed"
    assert "Waiting to be trusted" in asked["text"], "sanity: that was the question"
    assert store.rows[str(_SESSION)]["settled"] is True


async def test_a_settled_question_is_removed_exactly_once() -> None:
    """The durable row is what stops a second pass trying to delete a message again."""
    sessions, store, view = _Sessions(_record()), _Store(), _View()
    notifier = _notifier(sessions, store, view)
    await notifier.pass_once()
    sessions.record = replace(sessions.record, state=SessionState.ENDED)

    await notifier.pass_once()
    await notifier.pass_once()

    assert view.discarded == [101], "a settled row was acted on again"


async def test_a_declined_session_has_its_question_removed_too() -> None:
    """Both endings, one rule — which is why the owner chose *delete both*.

    A declined session used to leave *Closed without trusting.* standing. It is the only
    trace that the session ever existed, which is an argument for keeping it; the argument
    that won is that the decline press already answers with that sentence as a transient
    notice, so the persistent copy adds nothing but accumulation.
    """
    sessions, store, view = _Sessions(_record()), _Store(), _View()
    notifier = _notifier(sessions, store, view)
    await notifier.pass_once()

    sessions.record = replace(sessions.record, state=SessionState.ENDED)
    await notifier.pass_once()

    assert view.discarded == [101]
    assert view.settlements == [], "the declined ending was left standing in the chat"


async def test_a_whole_pass_that_got_nothing_through_records_no_strike(caplog) -> None:
    """DEC-049's load-bearing clause, and the one a bare three-strike counter gets wrong.

    When *nothing* got through, the refusals are evidence about an outage rather than about
    any one session. At a five-second cadence a bare counter turns a fifteen-second Telegram
    hiccup into permanent silence for every standing question — which is the failure DEC-049
    was written to prevent, and it is sharper here than for the activity pass because this
    message is short and structural, so almost every refusal it can see is an outage.
    """
    sessions, store, view = _Sessions(_record()), _Store(), _View(refuse=99)
    notifier = _notifier(sessions, store, view)

    with caplog.at_level("WARNING"):
        for _ in range(6):
            await notifier.pass_once()

    assert "giving up" not in caplog.text, "an outage abandoned a session"

    view._refuse = 0
    await notifier.pass_once()
    assert len(view.sent) == 1, "the question was never asked once the outage ended"


async def test_a_session_refused_while_others_get_through_is_abandoned(caplog) -> None:
    """The other half: refusals that *are* about the session still reach the bound."""
    poisoned = _record()

    def _healthy(n: int) -> SessionRecord:
        record = _record()
        object.__setattr__(record, "session_id", SessionId.new())
        object.__setattr__(
            record, "display", SessionDisplayIdentity(f"ok{n}", "claude", "regular", n)
        )
        return record

    class _Growing:
        """A fresh untrusted session each pass, so every pass has a delivery in it.

        Needed because a trust question is delivered *once per session ever*: after the first
        pass a standing row makes `_ask` return early, so a fixture with one healthy session
        supplies a delivery on pass 1 and none afterwards — and under DEC-049 that means one
        strike, not three. The decision's accepted consequence is that a lone refusing session
        on a quiet chat is retried rather than abandoned; reaching the bound requires the chat
        to be demonstrably reachable on each of the three passes.
        """

        def __init__(self) -> None:
            self.records = [poisoned]

        async def list_sessions(self):
            self.records.append(_healthy(len(self.records)))
            return tuple(self.records)

    store, view = _Store(), _View()
    view.poison = "editor"
    notifier = _notifier(_Growing(), store, view)

    with caplog.at_level("WARNING"):
        for _ in range(4):
            await notifier.pass_once()

    assert len(view.sent) >= 3, "the healthy sessions were not delivered"
    assert "giving up" in caplog.text
    assert sum("giving up" in r.message for r in caplog.records) == 1, (
        "the journal line is written once, not on every pass"
    )


async def test_an_outage_that_ends_does_not_spend_the_abandon_budget() -> None:
    """Consecutive, not cumulative, and the difference needs two *separate* outages to show.

    A single outage cannot distinguish the two rules: once the send succeeds the row exists
    and the session is never asked again, so a cumulative counter is never consulted a third
    time. This asks twice, with the outage ending in between — two refusals, a success, the
    session answered, then the *same* session untrusted again and one further refusal. That
    is three refusals in total and only one in a row. A cumulative counter abandons here; a
    consecutive one asks again.

    Written this way because the first version of it was vacuous: removing the reset changed
    nothing it could see.
    """
    sessions, store = _Sessions(_record()), _Store()
    view = _View(schedule=[True, True, False, True, False])
    notifier = _notifier(sessions, store, view)

    await notifier.pass_once()  # refused (1 in a row)
    await notifier.pass_once()  # refused (2 in a row)
    await notifier.pass_once()  # sent — the outage has ended
    sessions.record = replace(sessions.record, state=SessionState.RUNNING)
    await notifier.pass_once()  # answered, so the row settles
    sessions.record = replace(sessions.record, state=SessionState.UNTRUSTED)
    await notifier.pass_once()  # refused again (1 in a row, 3 in total)
    await notifier.pass_once()  # must ask again

    assert len(view.sent) == 2, (
        "the third refusal abandoned a session whose earlier outage had already ended, so "
        "the counter is cumulative rather than consecutive"
    )


async def test_a_pass_before_the_bot_is_attached_sends_nothing_and_forgets_nothing() -> None:
    """The composition root builds this long before there is a Telegram to speak through."""
    sessions, store, view = _Sessions(_record()), _Store(), _View()
    notifier = TrustNotifier(
        sessions=sessions,
        store=store,
        view=view,
        callbacks=_Callbacks(),
        owner_user_id=7,
        trust_dialogs=profile_trust_dialogs(),
    )

    await notifier.pass_once()
    assert view.sent == []

    notifier.attach(object())
    await notifier.pass_once()
    assert len(view.sent) == 1


@pytest.mark.parametrize("state", [SessionState.RUNNING, SessionState.FAILED])
async def test_a_session_that_was_never_untrusted_is_never_asked(state: SessionState) -> None:
    sessions, store, view = _Sessions(_record(state)), _Store(), _View()

    await _notifier(sessions, store, view).pass_once()

    assert view.sent == []
    assert store.rows == {}


async def test_a_send_whose_row_could_not_be_written_is_not_sent_again() -> None:
    """The duplicate-message interleaving: the message landed, the bookkeeping did not.

    `remember` runs after the send, so a write that fails leaves no row — and a pass that
    read the store alone would see "never asked" and send the owner a second copy of a
    question they are already looking at. What is owed is the *rest* of the delivery, not
    another message.
    """
    sessions, view = _Sessions(_record()), _View()
    store = _Store()
    store.refuse_writes = 1
    notifier = _notifier(sessions, store, view)

    await notifier.pass_once()
    await notifier.pass_once()

    assert len(view.sent) == 1, "the owner was sent the same question twice"
    assert store.rows, "the row was never written, so a restart would ask again"


async def test_a_question_whose_keyboard_failed_gets_its_buttons_on_the_next_pass() -> None:
    """The stranding interleaving, and it is the worse of the two.

    `remember` succeeds and the keyboard amend fails, so the row says "already asked" while
    the message on the owner's phone has no buttons on it. A pass that trusted the row alone
    would skip this session forever: a question that can be read and not answered, with no
    retry and nothing in the journal saying so.
    """
    sessions, store, view = _Sessions(_record()), _Store(), _View()
    view.refuse_amends = 1
    notifier = _notifier(sessions, store, view)

    await notifier.pass_once()
    assert view.amended == [], "the keyboard attach was supposed to fail"

    await notifier.pass_once()

    assert len(view.sent) == 1, "a retry of the keyboard re-sent the whole message"
    assert view.amended, "the question is still on the owner's phone with no buttons"
    assert "Trust this project" in str(view.amended[0][1]["reply_markup"])


async def test_one_session_failing_does_not_defer_every_other_session_s_answer() -> None:
    """Per-session isolation in the settle loop. One refusing chat is not a stalled pass."""
    first, second = _record(), _record()
    object.__setattr__(second, "session_id", SessionId.new())

    class _Two:
        def __init__(self):
            self.records = [first, second]

        async def list_sessions(self):
            return tuple(self.records)

    sessions, store, view = _Two(), _Store(), _View()
    notifier = _notifier(sessions, store, view)
    await notifier.pass_once()
    assert len(view.sent) == 2

    sessions.records = [
        replace(first, state=SessionState.RUNNING),
        replace(second, state=SessionState.RUNNING),
    ]
    view.raise_discards = 1
    await notifier.pass_once()

    assert len(view.discarded) == 1, "one session's failure took the other's answer with it"


async def test_a_question_already_on_the_owner_s_screen_is_not_sent_as_a_message() -> None:
    """The bot's own launch reply *is* the question, so the pass must stand down.

    Without this the pass finds an UNTRUSTED record with no standing row five seconds later
    and sends the same two buttons again — the "never sent twice" property failing on the one
    path where the owner is certainly looking at the first copy.
    """
    sessions, store, view = _Sessions(_record()), _Store(), _View()
    notifier = _notifier(sessions, store, view)

    notifier.note_asked_on_screen(sessions.record.session_id)
    await notifier.pass_once()
    await notifier.pass_once()

    assert view.sent == [], "the owner got a message for a question already on their screen"


@pytest.mark.parametrize(
    "action,settled",
    [("session.trust", False), ("session.decline", False), ("session.detail", True)],
)
async def test_standing_and_menu_trust_buttons_route_by_their_message(action, settled):
    from unittest.mock import AsyncMock

    from backends import backend_for
    from fake_telegram import FakeChat

    from remote_agents.adapters.telegram.service import build_private_bot

    sessions, store, chat = _Sessions(_record()), _Store(), FakeChat()
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=sessions), trust_store=store)
    message = await chat.bot.send_message(chat_id=11, text="standing question")
    await store.remember(_SESSION, chat_id=11, message_id=message.message_id)
    if settled:
        await store.settle(_SESSION)
    token = boundary.callbacks.create(action, str(_SESSION), 7, 11, message.message_id)
    reply = AsyncMock(return_value={"text": "new menu"})
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(type(boundary), "_reply_for", reply)
        await boundary.callback(chat.press(token, on=message.message_id), None)
        assert chat.messages[message.message_id].text == "standing question"
        anchor = boundary.view.anchor()
        assert anchor != message.message_id and chat.messages[anchor].text == "new menu"
        reply.assert_awaited_once()
        stale = await chat.bot.send_message(chat_id=11, text="superseded menu")
        stale_token = boundary.callbacks.create(action, str(_SESSION), 7, 11, stale.message_id)
        update = chat.press(stale_token, on=stale.message_id)
        await boundary.callback(update, None)
        assert update.callback_query.answers == ["That button was out of date."]
        assert boundary.view.anchor() == anchor
        reply.assert_awaited_once()
        current = boundary.callbacks.create(action, str(_SESSION), 7, 11, anchor)
        await boundary.callback(chat.press(current, on=anchor), None)
        assert reply.await_count == 2


async def test_open_on_a_trust_question_shows_the_session_and_leaves_the_question() -> None:
    """It is asked once, so a look at the session must not take it out of the chat."""
    from backends import SessionUseCaseDouble, backend_for
    from fake_telegram import FakeChat

    from remote_agents.adapters.telegram.service import build_private_bot

    class Asking(_Sessions, SessionUseCaseDouble):
        pass

    sessions, store, chat = Asking(_record()), _Store(), FakeChat()
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=sessions), trust_store=store)
    boundary.trust_notifier.attach(chat.bot)
    boundary.notifier.attach(chat.bot)
    await boundary.trust_notifier.pass_once()
    asked = (await store.standing_for(_SESSION)).message_id
    keys = {
        key.text.strip(): key.callback_data
        for row in chat.messages[asked].reply_markup.inline_keyboard
        for key in row
    }
    (press,) = (token for text, token in keys.items() if text.startswith("↗"))

    await boundary.callback(chat.press(press, on=asked), None)

    assert boundary.view.anchor() != asked and asked in chat.messages
    for token in keys.values():
        assert boundary.callbacks.resolve(token, owner_id=7, chat_id=11, message_id=asked)


@pytest.mark.asyncio
async def test_the_notification_gates_on_the_profile_and_the_detail_screen_on_the_pane() -> None:
    """The two surfaces do **not** check the same thing, and that asymmetry is deliberate.

    A regression pin rather than a fix: the code was already right and its docstring was not.
    `service._awaiting_trust` claimed the state gate was "the detail screen agreeing with its
    sibling rather than a new rule", which is true of the *state* filter -- this pass skips any
    record that is not `UNTRUSTED` -- and was read as covering the pane read too. It does not:
    the notification offers Trust on `answerable(profile_id, ...)` alone, with no capture taken.

    **Why it must stay that way.** The detail screen is re-rendered on demand, so a capture
    taken as it draws describes the pane the owner is looking at. A notification is sent once
    and outlives its own read by any amount of time, so a pane gate here would bind the button
    to an observation that was already stale when it was minted. The press is protected where it
    can be: `answer_trust` re-reads the pane before sending anything, and since BL-053's second
    finding it reports a refusal as a refusal instead of returning what success returns.

    So this asserts both halves. If someone "fixes" the asymmetry by taking a capture here, the
    first assertion fails and this docstring is what they read.
    """

    class _CountingSessions(_Sessions):
        def __init__(self, record) -> None:
            super().__init__(record)
            self.trust_state_calls = 0

        async def trust_state(self, session_id):
            del session_id
            self.trust_state_calls += 1
            from remote_agents.domain.trust import TrustState

            return TrustState.UNKNOWN

    sessions = _CountingSessions(_record(profile="claude"))
    view = _View()
    await _notifier(sessions, _Store(), view).pass_once()

    assert sessions.trust_state_calls == 0, (
        "the notification takes no capture -- a read here is stale before the owner sees it"
    )
    offered = [
        button.text
        for _, arguments in view.amended
        for row in arguments["reply_markup"].inline_keyboard
        for button in row
    ]
    assert any("Trust this project" in label for label in offered), (
        "an answerable profile is still offered the answer; the profile is this surface's gate"
    )


@pytest.mark.asyncio
async def test_the_notification_still_shares_the_state_filter_it_was_credited_with() -> None:
    """The half of the claim that *was* true, pinned so the correction does not overshoot.

    Correcting "the two surfaces agree" must not turn into "the two surfaces share nothing".
    They share the state filter, and that is the whole of what this asserts.

    **It deliberately claims nothing about DEC-081.** That no pane read can set `untrusted` is
    true since 2026-10-09, but it is pinned where it is decided
    (`test_no_pane_read_sets_untrusted_from_any_state` and `_on_a_list_open`), not here. A test
    docstring making a claim its body never checks is the defect an earlier draft of this one
    had, so the claim stays out.
    """
    view = _View()
    await _notifier(_Sessions(_record(state=SessionState.RUNNING)), _Store(), view).pass_once()

    assert view.sent == [], "a running session is not asking, so no question is sent about it"


async def test_a_question_too_old_to_delete_is_amended_so_it_stops_asking() -> None:
    """The 48-hour case, and the reason `render_trust_settled` is still here.

    Telegram refuses to delete a message past 48 hours, so a question answered days late
    cannot be removed. The wrong answer is to settle the row and walk away: that leaves the
    owner a message still headed *Waiting to be trusted*, with two live answers on it, for a
    session that stopped waiting long ago. So a refused deletion falls back to the amendment
    — the message stays, but it stops asking.

    `discard` answering `False` rather than raising is what makes this reachable; that is the
    distinction its own docstring draws between "deleted" and "refused".
    """
    sessions, store, view = _Sessions(_record()), _Store(), _View()
    notifier = _notifier(sessions, store, view)
    await notifier.pass_once()

    view.refuse_discards = 1
    sessions.record = replace(sessions.record, state=SessionState.RUNNING)
    await notifier.pass_once()

    assert view.discarded == [], "Telegram refused, so nothing was removed"
    assert len(view.settlements) == 1, "a refused deletion must still stop the message asking"
    assert "Trusted" in view.settlements[0]["text"]
    assert store.rows[str(_SESSION)]["settled"] is True, (
        "the row must settle on both paths, or every pass retries this for as long as the "
        "record survives"
    )


async def test_a_refused_deletion_is_not_retried_forever() -> None:
    """Settling on the fallback path is what bounds it, and this is why that matters.

    A message Telegram will not delete will still not be deletable on the next pass, and the
    pass runs every five seconds. Without the row settling on the fallback path, each one
    would attempt the delete and then rewrite the same amendment, for as long as the record
    exists.
    """
    sessions, store, view = _Sessions(_record()), _Store(), _View()
    notifier = _notifier(sessions, store, view)
    await notifier.pass_once()

    # Refused on *every* pass, not just the first -- a message too old to delete stays too
    # old. With only the first refused, later passes would simply succeed and the retry loop
    # this test exists for could never appear.
    view.refuse_discards = 9
    sessions.record = replace(sessions.record, state=SessionState.RUNNING)
    await notifier.pass_once()
    await notifier.pass_once()
    await notifier.pass_once()

    assert len(view.settlements) == 1, "the fallback amendment was rewritten on later passes"


def _another(n: int) -> SessionRecord:
    """A separate untrusted session, so a pass has something else to deliver."""
    record = _record()
    object.__setattr__(record, "session_id", SessionId.new())
    object.__setattr__(record, "display", SessionDisplayIdentity(f"ok{n}", "claude", "regular", n))
    return record


class _Traffic:
    """The session under test, plus a fresh untrusted one every pass.

    DEC-049 counts a strike only when another send succeeded in the same pass, so a bound can
    only be reached on a chat that is demonstrably reachable each time. A new session each
    pass is what supplies that delivery: a trust question is sent once per session ever.
    """

    def __init__(self, record: SessionRecord) -> None:
        self.record = record
        self.others: list[SessionRecord] = []

    async def list_sessions(self):
        self.others.append(_another(len(self.others) + 1))
        return (self.record, *self.others)


def _settle_warnings(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelname == "WARNING" and "settl" in record.getMessage()
    ]


async def test_a_settle_that_keeps_raising_is_abandoned_after_three_strikes_with_one_warning(
    caplog,
) -> None:
    """BL-054: `_settle` had no bound, so a transport error that never clears was retried
    every five seconds, with a traceback each time, for as long as the record lived."""
    traffic, store, view = _Traffic(_record()), _Store(), _View()
    notifier = _notifier(traffic, store, view)
    await notifier.pass_once()
    message_id = store.rows[str(_SESSION)]["message_id"]
    view.explode_discards_of = frozenset({message_id})
    traffic.record = replace(traffic.record, state=SessionState.RUNNING)

    with caplog.at_level("WARNING"):
        for _ in range(6):
            await notifier.pass_once()

    assert view.discard_attempts.count(message_id) == 3, "a fourth settle was attempted"
    warnings = _settle_warnings(caplog)
    assert len(warnings) == 1, warnings
    assert str(_SESSION) in warnings[0] and "3" in warnings[0]
    assert store.rows[str(_SESSION)]["settled"] is False, "the row stays, so a restart retries"


async def test_a_raising_settle_spends_no_budget_during_an_outage(caplog) -> None:
    """Nothing else got through in any of these passes, so none of them is a strike."""
    sessions, store, view = _Sessions(_record()), _Store(), _View()
    notifier = _notifier(sessions, store, view)
    await notifier.pass_once()
    message_id = store.rows[str(_SESSION)]["message_id"]
    view.explode_discards_of = frozenset({message_id})
    sessions.record = replace(sessions.record, state=SessionState.RUNNING)

    with caplog.at_level("WARNING"):
        for _ in range(5):
            await notifier.pass_once()

    assert view.discard_attempts.count(message_id) == 5, "an outage spent the settle budget"
    assert _settle_warnings(caplog) == []


async def test_a_successful_settle_resets_the_settle_streak() -> None:
    """Consecutive, not cumulative: two raises, a success, then a fresh question's settle
    gets its own three attempts. A cumulative count would abandon it after one."""
    traffic, store, view = _Traffic(_record()), _Store(), _View()
    notifier = _notifier(traffic, store, view)
    await notifier.pass_once()
    first = store.rows[str(_SESSION)]["message_id"]
    view.explode_discards_of = frozenset({first})
    traffic.record = replace(traffic.record, state=SessionState.RUNNING)
    await notifier.pass_once()  # strike 1
    await notifier.pass_once()  # strike 2
    view.explode_discards_of = frozenset()
    await notifier.pass_once()  # settles; the streak is cleared
    assert store.rows[str(_SESSION)]["settled"] is True

    traffic.record = replace(traffic.record, state=SessionState.UNTRUSTED)
    await notifier.pass_once()  # asked again, as a new message
    second = store.rows[str(_SESSION)]["message_id"]
    assert second != first
    view.explode_discards_of = frozenset({second})
    traffic.record = replace(traffic.record, state=SessionState.RUNNING)
    for _ in range(5):
        await notifier.pass_once()

    assert view.discard_attempts.count(second) == 3


async def test_a_question_asked_again_after_its_settle_was_abandoned_is_settled() -> None:
    """Abandoning a settle is about that message. The same session asked again later has a
    new one, and leaving it on the old give-up would strand it "Waiting to be trusted"."""
    traffic, store, view = _Traffic(_record()), _Store(), _View()
    notifier = _notifier(traffic, store, view)
    await notifier.pass_once()
    first = store.rows[str(_SESSION)]["message_id"]
    view.explode_discards_of = frozenset({first})
    traffic.record = replace(traffic.record, state=SessionState.RUNNING)
    for _ in range(4):
        await notifier.pass_once()
    assert view.discard_attempts.count(first) == 3, "the premise: it was abandoned"

    traffic.record = replace(traffic.record, state=SessionState.UNTRUSTED)
    store.rows[str(_SESSION)]["settled"] = True  # as an answer from the detail screen leaves it
    await notifier.pass_once()
    second = store.rows[str(_SESSION)]["message_id"]
    assert second != first
    traffic.record = replace(traffic.record, state=SessionState.RUNNING)
    await notifier.pass_once()

    assert second in view.discarded
    assert store.rows[str(_SESSION)]["settled"] is True


# --- Sub-plan 5 Task 3.1: a dialog only the owner may answer gets no answers (BL-146) --------


class _OwnerDialogSessions(_Sessions):
    def __init__(self, record, dialog) -> None:
        super().__init__(record)
        self.dialog = dialog

    async def owner_dialog(self, session_id):
        del session_id
        return self.dialog


def _offered(view: _View) -> list[str]:
    return [
        button.text
        for _, arguments in view.amended
        for row in arguments["reply_markup"].inline_keyboard
        for button in row
    ]


async def test_a_question_sent_over_a_hook_review_says_so_and_offers_no_trust_row() -> None:
    sessions = _OwnerDialogSessions(_record(profile="codex"), "a hook review")
    view = _View()

    await _notifier(sessions, _Store(), view).pass_once()

    assert len(view.sent) == 1
    assert "waits on a hook review - answer it in its pane" in view.sent[0]["text"]
    assert "Nothing runs until you answer." not in view.sent[0]["text"]
    assert not any("trust" in label.lower() for label in _offered(view)), _offered(view)
    assert view.amended == [], "no keyboard is attached: nothing here presses on the dialog"


async def test_a_folder_trust_question_on_codex_still_offers_the_trust_row() -> None:
    sessions = _OwnerDialogSessions(_record(profile="codex"), None)
    view = _View()

    await _notifier(sessions, _Store(), view).pass_once()

    assert "Nothing runs until you answer." in view.sent[0]["text"]
    assert any("Trust this project" in label for label in _offered(view)), _offered(view)


async def test_a_failing_owner_dialog_read_falls_back_to_the_folder_question() -> None:
    class _Raising(_Sessions):
        async def owner_dialog(self, session_id):
            raise RuntimeError("tmux went away")

    view = _View()

    await _notifier(_Raising(_record(profile="codex")), _Store(), view).pass_once()

    assert any("Trust this project" in label for label in _offered(view)), _offered(view)


@pytest.mark.parametrize(
    "terminal_state",
    [
        SessionState.STOP_REQUESTED,
        SessionState.PRESERVED,
        SessionState.FAILED,
        SessionState.ENDED,
        SessionState.ORPHANED,
    ],
)
async def test_legacy_trust_receipt_retires_on_terminal_state_after_restart(terminal_state):
    from remote_agents.adapters.telegram.callbacks import CallbackStateStore

    sessions, store, view = _Sessions(_record()), _Store(), _View()
    callbacks = CallbackStateStore()
    notifier = _notifier(sessions, store, view, callbacks)
    await notifier.pass_once()
    trust = view.amended[0][1]["reply_markup"].inline_keyboard[0][0].callback_data
    view.refuse_discards = 1
    sessions.record = replace(sessions.record, state=SessionState.RUNNING)
    await notifier.pass_once()
    detail = view.settlements[0]["reply_markup"].inline_keyboard[0][0].callback_data
    restarted = _notifier(sessions, store, view, callbacks)
    assert await restarted.question_for_message(str(_SESSION), 101)
    assert await restarted.question_for_message(str(_SESSION), 102) is None
    assert callbacks.resolve(trust, owner_id=7, chat_id=11, message_id=101) is None
    assert callbacks.resolve(detail, owner_id=7, chat_id=11, message_id=101)
    view.refuse_discards = 1
    sessions.record = replace(sessions.record, state=terminal_state)
    await restarted.pass_once()
    assert callbacks.resolve(detail, owner_id=7, chat_id=11, message_id=101) is None
    assert await store.standing_for(_SESSION)
    await restarted.pass_once()
    assert await store.standing_for(_SESSION) is None
    assert view.discarded == [101]


@pytest.mark.parametrize("failed_first_write", [False, True])
async def test_a_stop_during_the_trust_question_send_retires_it_in_the_same_pass(
    failed_first_write,
):
    sessions, store = _Sessions(_record()), _Store()
    store.refuse_writes = int(failed_first_write)

    class StoppingView(_View):
        async def send_apart(self, bot, arguments):
            sessions.record = replace(sessions.record, state=SessionState.ENDED)
            return await super().send_apart(bot, arguments)

    view = StoppingView()
    notifier = _notifier(sessions, store, view)
    await notifier.pass_once()
    assert view.discarded == [101]
    assert await store.standing_for(_SESSION) is None


@pytest.mark.parametrize(
    "carrier", ["question", "receipt", "newer_menu", "unknown", "race", "flood"]
)
async def test_legacy_trust_anchor_is_recovered_only_when_its_keyboard_still_owns_the_message(
    tmp_path, carrier, monkeypatch
):
    from contextlib import closing

    from backends import backend_for
    from fake_telegram import FakeChat

    from remote_agents.adapters.sqlite.callback_state_store import SQLiteCallbackStateStore
    from remote_agents.adapters.sqlite.chat_view_store import SQLiteChatViewStore
    from remote_agents.adapters.sqlite.database import open_ui_database
    from remote_agents.adapters.sqlite.trust_notifications import SQLiteTrustNotificationStore
    from remote_agents.adapters.telegram.service import build_private_bot

    chat, sessions = FakeChat(), _Sessions(_record(state=SessionState.ENDED))
    message = await chat.bot.send_message(chat_id=11, text=carrier)
    msg_id = message.message_id
    path = tmp_path / "ui.sqlite3"
    with closing(open_ui_database(path)) as db:
        store = SQLiteTrustNotificationStore(db)
        await store.remember(_SESSION, chat_id=11, message_id=msg_id)
        SQLiteChatViewStore(db).record_anchor(11, msg_id)
        callbacks = SQLiteCallbackStateStore(db)
        if carrier == "receipt":
            await store.settle(_SESSION)
        action = {
            "question": "session.trust",
            "receipt": "session.detail",
            "newer_menu": "settings",
            "race": "session.trust",
            "flood": "session.decline",
        }
        token = None
        if carrier in action:
            token = callbacks.create(action[carrier], str(_SESSION), 7, 11, msg_id)
            from telegram import InlineKeyboardButton, InlineKeyboardMarkup

            await chat.bot.edit_message_reply_markup(
                chat_id=11,
                message_id=msg_id,
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton(carrier, callback_data=token)]]
                ),
            )
    with closing(open_ui_database(path)) as db:
        store = SQLiteTrustNotificationStore(db)
        callbacks = SQLiteCallbackStateStore(db)
        boundary = build_private_bot(
            7,
            11,
            backend=backend_for(sessions=sessions),
            callbacks=callbacks,
            anchors=SQLiteChatViewStore(db),
            trust_store=store,
        )
        notifier = boundary.trust_notifier
        notifier.attach(chat.bot)
        if carrier == "flood":
            from telegram.error import RetryAfter

            from remote_agents.adapters.telegram import flood

            now = 100.0
            monkeypatch.setattr(flood, "monotonic", lambda: now)
            chat.bot.edit_error = RetryAfter(30)
            await notifier.pass_once()
            assert boundary.flood.held()
            chat.bot.edit_error = None
            await notifier.pass_once()
            assert await store.standing_for(_SESSION) is not None
            assert chat.messages[msg_id].text == carrier
            now += 31
        if carrier == "race":
            from remote_agents.adapters.telegram.sessions import SessionScreens

            build_sessions = SessionScreens._sessions_reply

            async def open_settings_during_recovery(screen, *args, **kwargs):
                arguments = await build_sessions(screen, *args, **kwargs)
                await boundary.settings_command(chat.message_update("/settings"), None)
                return arguments

            monkeypatch.setattr(SessionScreens, "_sessions_reply", open_settings_during_recovery)
            await notifier.pass_once()
            assert await store.standing_for(_SESSION) is not None
            assert "Settings" in chat.messages[msg_id].text
            await notifier.pass_once()
            assert await store.standing_for(_SESSION) is None
            assert "Settings" in chat.messages[msg_id].text
            return
        if carrier in {"receipt", "question"}:
            chat.bot.edit_error = TelegramError("no connection")
            await notifier.pass_once()
            assert await store.standing_for(_SESSION) is not None
            assert chat.messages[msg_id].text == carrier
            chat.bot.edit_error = None
        await notifier.pass_once()
        assert boundary.view.anchor() == msg_id
        if carrier == "unknown":
            assert await store.standing_for(_SESSION) is not None
            assert chat.messages[msg_id].text == carrier
            return
        assert await store.standing_for(_SESSION) is None
        resolved = callbacks.resolve(token, owner_id=7, chat_id=11, message_id=msg_id)
        if carrier == "newer_menu":
            assert resolved and chat.messages[msg_id].text == carrier
        else:
            assert resolved is None
            assert "Sessions" in chat.messages[msg_id].text
            for row in chat.messages[msg_id].reply_markup.inline_keyboard:
                for button in row:
                    assert callbacks.resolve(
                        button.callback_data, owner_id=7, chat_id=11, message_id=msg_id
                    )


@pytest.mark.parametrize(
    ("state", "labels"),
    [
        (SessionState.RUNNING, ("Stop and close",)),
        (SessionState.PRESERVED, ("Clean up",)),
        (SessionState.RUNNING, ("More", "Force stop", "Force stop")),
        (SessionState.UNTRUSTED, ("Don't trust",)),
    ],
    ids=["graceful", "cleanup", "confirmed-force", "decline"],
)
async def test_each_drawn_button_that_ends_a_session_takes_its_trust_question_away(
    tmp_path, state, labels
):
    """Pressed as the session's page draws it: a stop's token names the profile too (BL-182),
    and "Don't trust" names the session alone."""
    from contextlib import closing

    from backends import SessionUseCaseDouble, backend_for
    from fake_telegram import FakeChat
    from stop_results import a_clean_stop
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    from remote_agents.adapters.sqlite.database import open_ui_database
    from remote_agents.adapters.sqlite.trust_notifications import SQLiteTrustNotificationStore
    from remote_agents.adapters.telegram.service import build_private_bot

    class Ending(SessionUseCaseDouble):
        record = _record(state)

        async def refresh_readiness(self):
            pass

        async def list_sessions(self):
            return (self.record,)

        async def _end(self, _command):
            self.record = replace(self.record, state=SessionState.ENDED)
            return a_clean_stop(_SESSION)

        graceful_stop = cleanup = force_stop = decline_trust = _end

    chat, sessions = FakeChat(), Ending()
    with closing(open_ui_database(tmp_path / "ui.sqlite3")) as db:
        store = SQLiteTrustNotificationStore(db)
        boundary = build_private_bot(
            chat.owner_id, chat.chat_id, backend=backend_for(sessions=sessions), trust_store=store
        )
        boundary.trust_notifier.attach(chat.bot)
        question = await chat.bot.send_message(chat_id=chat.chat_id, text="the trust question")
        await store.remember(_SESSION, chat_id=chat.chat_id, message_id=question.message_id)
        open_page = boundary.callbacks.create(
            "session.detail", str(_SESSION), chat.owner_id, chat.chat_id, question.message_id + 1
        )
        board = await chat.bot.send_message(
            chat_id=chat.chat_id,
            text="Sessions",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("open", callback_data=open_page)]]
            ),
        )
        await boundary.callback(chat.press(open_page), None)
        for label in labels:
            (token,) = (
                button.callback_data
                for row in chat.messages[board.message_id].reply_markup.inline_keyboard
                for button in row
                if label in button.text
            )
            await boundary.callback(chat.press(token), None)

        assert sessions.record.state is SessionState.ENDED
        assert await store.standing_for(_SESSION) is None
