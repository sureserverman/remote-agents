from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from telegram.error import RetryAfter, TelegramError

from remote_agents.adapters.telegram import notifications
from remote_agents.adapters.telegram.callbacks import CallbackStateStore
from remote_agents.adapters.telegram.flood import FloodGate
from remote_agents.adapters.telegram.notifications import (
    OPEN_SESSION_LABEL,
    ActivityNotifier,
    render_activity,
)
from remote_agents.adapters.telegram.presenters import MAX_TELEGRAM_TEXT_UNITS
from remote_agents.application.notification_policy import (
    REFUSALS_BEFORE_ABANDONING,
    SessionGroup,
)
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    LimitHit,
)

OPEN = "c1_open_session_token"
DISPLAY = "atlas · claude · fresh · #4"
OBSERVED = datetime(2026, 8, 11, 14, 5, tzinfo=UTC)
REPORTED = ActivityConfidence.REPORTED


def _activity(
    kind: ActivityKind,
    *,
    detail: str | None = None,
    confidence: ActivityConfidence = ActivityConfidence.REPORTED,
    observed_at: datetime = OBSERVED,
    ask: str | None = None,
    limit: LimitHit | None = None,
) -> AgentActivity:
    return AgentActivity(
        session_id="0191f2c2-0000-7000-8000-00000000abcd",
        kind=kind,
        detail=detail,
        observed_at=observed_at,
        confidence=confidence,
        ask=ask,
        limit=limit,
    )


def _group(*activities: AgentActivity) -> SessionGroup:
    """One session's news, for a renderer that no longer takes a lone observation.

    Most of this file's cases are about one observation's wording and are unaffected by
    grouping, so they wrap it here rather than each building a bundle inline.
    """
    return SessionGroup(activities[0].session_id, activities)


def _utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


EVERY_KIND = tuple(ActivityKind)
"""Derived from the enum rather than hand-copied, which it was until 2026-08-30.

A hand-written tuple is a second vocabulary: retiring `QUIET` left it naming a member that no
longer existed, and adding a kind would have left it silently not covering one -- the direction
that fails as a passing test rather than an import error.
"""


@pytest.mark.parametrize("kind", EVERY_KIND)
def test_every_kind_names_the_session_and_offers_to_open_it(kind: ActivityKind) -> None:
    message = render_activity(_group(_activity(kind)), display=DISPLAY, open_session=OPEN)

    assert DISPLAY in message.text
    assert message.keyboard == ((message.keyboard[0][0],),)
    assert message.keyboard[0][0].text == OPEN_SESSION_LABEL
    assert message.keyboard[0][0].callback_data == OPEN


def test_every_kind_says_something_distinct() -> None:
    """No two kinds may render the same sentence — a mapping that collapses tells the owner
    one thing while the service knows another."""
    rendered = {
        other: render_activity(
            _group(_activity(other)),
            display=DISPLAY,
            open_session=OPEN,
        ).text
        for other in EVERY_KIND
    }
    assert len(set(rendered.values())) == len(EVERY_KIND)
    assert all(text.strip() for text in rendered.values())


def test_a_completed_session_carries_what_the_agent_said() -> None:
    message = render_activity(
        _group(
            _activity(ActivityKind.COMPLETED, detail="Refactored the parser and ran the suite.")
        ),
        display=DISPLAY,
        open_session=OPEN,
    )
    assert "Refactored the parser and ran the suite." in message.text


def test_detail_is_escaped_rather_than_rendered_as_markup() -> None:
    message = render_activity(
        _group(_activity(ActivityKind.COMPLETED, detail="<b>bold</b> & <script>alert(1)</script>")),
        display=DISPLAY,
        open_session=OPEN,
    )
    assert "<script>" not in message.text
    assert "&lt;script&gt;" in message.text
    assert "&amp;" in message.text


def test_a_display_identity_carrying_markup_is_escaped_too() -> None:
    message = render_activity(
        _group(_activity(ActivityKind.COMPLETED)),
        display="<i>project</i> · claude",
        open_session=OPEN,
    )
    assert "<i>project</i>" not in message.text
    assert "&lt;i&gt;project&lt;/i&gt;" in message.text


def test_an_unbounded_detail_still_fits_the_telegram_budget() -> None:
    """The application layer bounds detail to 240 characters, and this bounds it again — the
    renderer is not entitled to assume the only caller it has today."""
    message = render_activity(
        _group(_activity(ActivityKind.COMPLETED, detail="x" * 20_000)),
        display="y" * 20_000,
        open_session=OPEN,
    )
    assert _utf16_units(message.text) <= MAX_TELEGRAM_TEXT_UNITS


def test_a_need_for_an_answer_is_stated_plainly_because_the_agent_asked() -> None:
    """The only sources left are a permission prompt and an agent saying it needs input.

    Both are the agent speaking, so the sentence no longer hedges. It used to, for the third
    source — an upstream sixty-second idle timer — which was retired rather than softened: a
    weakened sentence makes a weak signal read better, not become worth sending.
    """
    message = render_activity(
        _group(_activity(ActivityKind.NEEDS_ANSWER, confidence=ActivityConfidence.REPORTED)),
        display=DISPLAY,
        open_session=OPEN,
    )

    assert "❓ <b>Waiting for an answer</b>" in message.text
    assert "may be waiting" not in message.text
    assert "not something it reported" not in message.text


def test_an_inferred_report_says_so_rather_than_asserting_it() -> None:
    """A Codex approval read off a pane title is the one guess left; the hedge keeps it honest.

    The rule is the renderer's rather than the sentence's on purpose: it fires on the
    confidence, so a future inferred kind cannot arrive unhedged by whoever writes its wording.
    That design has now survived its own subject twice -- it was written for an upstream idle
    timer, inherited by pane quiet, and inherited again when pane quiet was retired on
    2026-08-30 -- which is the whole argument for keying it on confidence.
    """
    message = render_activity(
        _group(_activity(ActivityKind.NEEDS_ANSWER, confidence=ActivityConfidence.INFERRED)),
        display=DISPLAY,
        open_session=OPEN,
    )

    assert "not something it reported" in message.text


def test_a_callback_that_is_not_an_opaque_token_is_refused() -> None:
    """A notification's one button is the only thing it can do; a payload that is not a
    server-side token would put application meaning into Telegram's hands."""
    for rejected in ("session.detail:42", "", "c1_" + "x" * 100, "c1_ünicode"):
        with pytest.raises(ValueError):
            render_activity(
                _group(_activity(ActivityKind.COMPLETED)), display=DISPLAY, open_session=rejected
            )


class _RecordingView:
    """The `LiveView` surface a notifier actually uses: send, amend and discard, one chat."""

    chat_id = 11

    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []
        self.ids: list[int] = []
        self.deleted: list[int] = []
        self.amended: list[tuple[int, dict[str, object]]] = []
        #: Every text this chat was made to show, in the order it was written, by whichever
        #: route wrote it. What the owner is looking at is the last of these.
        self.written: list[dict[str, object]] = []
        self.refuse_delete = False
        self.refuse_amend = False
        self._next_id = 900

    async def send_apart(self, _bot: object, arguments: dict[str, object]) -> int:
        self.sent.append(arguments)
        self.written.append(arguments)
        self._next_id += 1
        self.ids.append(self._next_id)
        return self._next_id

    async def amend_apart(
        self, _bot: object, message_id: int, arguments: dict[str, object]
    ) -> bool:
        if self.refuse_amend:
            return False
        self.amended.append((message_id, arguments))
        self.written.append(arguments)
        return True

    async def sweep_cleanup(self, bot) -> None:
        pass

    async def retire_notice(self, bot, message_id: int) -> bool:
        return await self.discard(bot, message_id)

    async def discard(self, _bot: object, message_id: int) -> bool:
        if self.refuse_delete:
            return False
        self.deleted.append(message_id)
        return True


class _SilentBot:
    async def edit_message_reply_markup(self, **_kwargs: object) -> None:
        return None


class _Clock:
    """A clock a test can move, so the rate limit's *expiry* is reachable at all."""

    def __init__(self) -> None:
        self.moment = datetime(2026, 8, 11, 14, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: float) -> None:
        self.moment += timedelta(seconds=seconds)


def _notifier(clock: _Clock, *, callbacks=None, flood=None):
    view = _RecordingView()

    async def display(_session_id: str) -> str:
        return DISPLAY

    notifier = ActivityNotifier(
        view=view,
        callbacks=callbacks if callbacks is not None else CallbackStateStore(),
        owner_user_id=7,
        display=display,
        now=clock,
        flood=flood,
    )
    notifier.attach(_SilentBot())
    return notifier, view


def _showing(view: _RecordingView) -> str:
    """What the session's message says right now.

    The newest text written to the chat by either route, since a repeat is amended into the
    message the owner already has rather than sent as a new one -- so reading `sent` alone
    would report the text as it stood before the last few reports.
    """
    return str(view.written[-1]["text"])


def _messages(view: _RecordingView) -> int:
    """How many of this session's messages are *in the chat*, not how many were ever sent.

    The distinction is the whole delivery shape. An update the owner has not been alerted to
    sends a message and deletes the one it replaces, so the sends climb while the chat holds
    exactly one -- and it is the second number the owner experiences. A repeat does not even
    do that: it is amended into the message they already have and `sent` does not move.
    """
    return len(view.sent) - len(view.deleted)


async def test_a_later_report_of_the_same_kind_never_reaches_the_owner_s_phone_again() -> None:
    """What a second `completed` owes the owner is nothing at all: they have already been told.

    Two shapes were tried before this one and each fixed half of it. The rate limit suppressed
    the repeat and then, once the window passed, sent the later report as a message of its own
    -- three messages about one session, an hour of scrolling between the first and the last.
    Replacing the session's message fixed the chat and not the phone: every replacement is a
    `sendMessage`, so the owner was still buzzed per turn and still watched one message jump
    to the bottom over and over.

    The rule the owner asked for is the one pinned here. `completed` says the session stopped
    and wants them, it says that exactly once, and a fresher copy of it is written into the
    message they have -- silently, where it is.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)
    first = _activity(ActivityKind.COMPLETED, detail="wrote the parser")

    assert await notifier.deliver([first]) == 1
    assert await notifier.deliver([first]) == 0, "the same sentence twice is one sentence"

    clock.advance(121)
    later = _activity(
        ActivityKind.COMPLETED,
        detail="ran the suite",
        observed_at=OBSERVED + timedelta(seconds=121),
    )
    assert await notifier.deliver([later]) == 1

    assert _messages(view) == 1, "the session still occupies one message"
    assert len(view.sent) == 1, "and nothing arrived on the owner's phone a second time"
    assert [message_id for message_id, _ in view.amended] == [view.ids[0]], (
        "the amendment must land on the message the owner already has"
    )
    assert view.amended[-1][1]["reply_markup"] is not None, (
        "an edit that carries no markup takes the Open session button away"
    )
    showing = _showing(view)
    assert "ran the suite" in showing
    assert "wrote the parser" not in showing, "just the last of them, not a pile of them"


async def test_news_of_a_kind_the_owner_has_not_been_told_arrives_as_a_message() -> None:
    """The silence is for repeats. A sentence the message does not carry is worth a buzz.

    `needs_answer` behind a `completed` is the case the whole distinction exists for: the
    session has gone from stopped to blocked on the owner, which is the one thing this service
    knows that they cannot see. Amending it in would leave that sitting silently in a message
    they have already read and scrolled past.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)
    session = _activity(ActivityKind.COMPLETED).session_id

    first = _for(session, ActivityKind.COMPLETED, "done", clock.moment)
    assert await notifier.deliver([first]) == 1
    clock.advance(121)
    assert (
        await notifier.deliver([_for(session, ActivityKind.NEEDS_ANSWER, "May I?", clock.moment)])
        == 1
    )

    assert len(view.sent) == 2, "a kind the owner has not seen has to arrive, not be amended"
    assert _messages(view) == 1, "and it still costs the chat only one message"
    showing = _showing(view)
    assert "May I?" in showing
    assert "done" in showing, "the message it replaced carried news it must not drop"


async def test_a_pass_that_only_amends_does_not_re_send_the_owner_s_menu() -> None:
    """`move_to_bottom` deletes and re-sends the live view, which is itself a message arriving.

    So a pass that put nothing new below the menu must not move it. Left ungated, the silence
    would have been undone one layer out: the notification stays quiet and the menu buzzes in
    its place, once per pass, for as long as the session keeps reporting.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)
    moved: list[object] = []

    async def move_to_bottom(bot: object, *, silent: bool = False) -> int | None:
        moved.append(bot)
        return None

    view.move_to_bottom = move_to_bottom
    session = _activity(ActivityKind.COMPLETED).session_id

    await notifier.deliver([_for(session, ActivityKind.COMPLETED, "one", clock.moment)])
    assert len(moved) == 1, "a first notification does arrive below the menu"

    clock.advance(121)
    await notifier.deliver([_for(session, ActivityKind.COMPLETED, "two", clock.moment)])

    assert len(moved) == 1, "an amendment moved the menu, and moving it is a message"


async def test_an_entry_still_inside_its_window_is_not_forgotten() -> None:
    """The other direction, which the pruning could break silently: forgetting an entry that
    is still suppressing turns the burst collapse off without anything failing."""
    clock = _Clock()
    notifier, view = _notifier(clock)
    activity = _activity(ActivityKind.COMPLETED)

    assert await notifier.deliver([activity]) == 1
    clock.advance(60)
    assert await notifier.deliver([activity]) == 0
    assert len(view.sent) == 1


async def test_a_notification_the_owner_received_is_never_re_queued_as_undelivered() -> None:
    """The guard around the mint and the render is as wide as the send it follows.

    Drawn narrower, a failure between the send and the keyboard escaped as "held for retry"
    over a message the owner already had — and the next pass, finding the rate limit recorded,
    dropped it silently as a collapsed burst. Two false statements about one notification.
    """
    clock = _Clock()
    view = _RecordingView()

    class _RefusingCallbacks(CallbackStateStore):
        """Fails at the *mint*, which is the step the narrow guard left outside itself.

        Not the keyboard call: that one was guarded even before the repair, so a test driving
        it would pass against the defect it claims to cover.
        """

        def create(self, *args: object, **kwargs: object) -> str:
            raise RuntimeError("the callback store refused a token")

    async def display(_session_id: str) -> str:
        return DISPLAY

    notifier = ActivityNotifier(
        view=view,
        callbacks=_RefusingCallbacks(),
        owner_user_id=7,
        display=display,
        now=clock,
    )
    notifier.attach(_SilentBot())

    assert await notifier.deliver([_activity(ActivityKind.COMPLETED)]) == 1
    assert notifier.pending_count() == 0, "a delivered notification was held for retry"
    assert len(view.sent) == 1, "the owner was told once"

    # And the next pass must not report it a second time under a different wrong name.
    assert await notifier.deliver([]) == 0
    assert len(view.sent) == 1


def test_an_output_ceiling_is_not_worded_as_a_usage_limit() -> None:
    """Two facts, two next moves: a rate limit is waited out, an output ceiling is continued
    from. One sentence for both named the alarming one for the routine event."""
    usage = render_activity(
        _group(_activity(ActivityKind.LIMIT_REACHED)), display=DISPLAY, open_session=OPEN
    )
    output = render_activity(
        _group(_activity(ActivityKind.OUTPUT_LIMIT)), display=DISPLAY, open_session=OPEN
    )

    assert "Hit a usage limit" in usage.text
    assert "usage limit" not in output.text
    assert "Hit its output ceiling" in output.text


def test_text_no_encoder_can_carry_is_replaced_rather_than_raising() -> None:
    """A lone surrogate is a legal `str` and an illegal encode.

    `json.loads` decodes `\\udXXX` in a spooled payload straight back into one, and the spool
    tolerates a foreign writer by design — so this arrived from outside, reached the UTF-16
    budget, and raised out of the middle of the render. Because it raised *before* the send,
    the activity was never popped: it sat at the head of the queue and every later
    notification, for every session, queued behind it silently.
    """
    message = render_activity(
        _group(_activity(ActivityKind.COMPLETED, detail="done \ud800 here")),
        display="proj \udcff x",
        open_session=OPEN,
    )

    assert "�" in message.text
    assert message.text.encode("utf-8"), "the rendered message must be sendable"
    assert "done" in message.text and "proj" in message.text


async def test_a_message_the_owner_has_opened_is_replaced_rather_than_edited() -> None:
    """Pressing Open session consumes the message, so the next news needs a new one.

    `service` deletes it and tells the notifier; without that the next report would be edited
    into a message that is no longer in the chat, and the owner would hear nothing at all
    until Telegram got round to refusing the edit.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)
    session = _activity(ActivityKind.COMPLETED).session_id

    assert await notifier.deliver([_for(session, ActivityKind.COMPLETED, "one", clock.moment)]) == 1
    notifier.forget(session)

    clock.advance(121)
    assert await notifier.deliver([_for(session, ActivityKind.COMPLETED, "two", clock.moment)]) == 1

    assert _messages(view) == 2, "a consumed message cannot be amended"
    assert "two" in str(view.sent[-1]["text"])
    assert "one" not in str(view.sent[-1]["text"]), "the new message starts from now"


async def test_the_replacement_carries_the_button_rather_than_minting_a_second() -> None:
    """The token moves onto the new message, so a session reporting all day costs one row.

    `rebind` is the same answer `LiveView.move_to_bottom` gives when it re-sends the menu, and
    for the same two reasons: the store is bounded by size and evicts oldest-first, and a
    keyboard that stopped resolving across the move would be a dead button.

    Driven with a *second kind*, because that is what a replacement is now: a repeat is
    amended into the message it belongs to and never moves anything to rebind.
    """
    clock = _Clock()
    store = CallbackStateStore()
    notifier, view = _notifier(clock, callbacks=store)
    session = _activity(ActivityKind.COMPLETED).session_id

    await notifier.deliver([_for(session, ActivityKind.COMPLETED, "one", clock.moment)])
    after_first = store.active_count()
    clock.advance(121)
    await notifier.deliver([_for(session, ActivityKind.NEEDS_ANSWER, "two", clock.moment)])

    assert store.active_count() == after_first, "a replacement minted a second token"
    store.bind_pending(11, view.ids[-1])
    token = next(
        button.callback_data
        for row in view.sent[-1]["reply_markup"].inline_keyboard
        for button in row
    )
    resolved = store.resolve(token, owner_id=7, chat_id=11, message_id=view.ids[-1])
    assert resolved is not None, "the button on the newest message does not resolve"
    assert resolved.entity_id == session


async def test_a_refused_send_leaves_the_message_the_owner_already_had() -> None:
    """A 429 is Telegram asking for a moment, not a reason to lose what the agent said.

    Send-then-delete is the order that makes this safe: the replacement never landed, so the
    message it was replacing is still in the chat, and the news is still owed.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)
    session = _activity(ActivityKind.COMPLETED).session_id

    await notifier.deliver([_for(session, ActivityKind.COMPLETED, "one", clock.moment)])

    async def refuse(_bot: object, _arguments: dict[str, object]) -> int:
        raise TelegramError("Flood control exceeded")

    view.send_apart = refuse
    clock.advance(121)
    # A second kind, because only news the owner has not been alerted to is *sent* at all.
    assert (
        await notifier.deliver([_for(session, ActivityKind.NEEDS_ANSWER, "two", clock.moment)]) == 0
    )

    assert _messages(view) == 1, "a failed send took away the message the owner had"
    assert view.deleted == [], "nothing may be deleted before its replacement lands"
    assert notifier.pending_count() == 1, "and the news is owed, not spent"


async def test_a_standing_condition_never_becomes_a_second_message() -> None:
    """`needs_answer` repeats for as long as the owner does not answer — all night.

    The backoff was the old answer: double the window so the copies get rarer, twelve
    messages instead of two hundred. One message per session is the stronger answer, because
    the number it bounds is zero. A question still waiting at three in the morning is the
    same question, and it is already on the owner's screen.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)
    waiting = _activity(ActivityKind.NEEDS_ANSWER, detail="May I force-push?")

    assert await notifier.deliver([waiting]) == 1
    for _ in range(20):
        clock.advance(121)
        assert await notifier.deliver([waiting]) == 0, "a repeat is not news"

    assert _messages(view) == 1
    assert "May I force-push?" in _showing(view)


async def test_many_sessions_at_once_are_spread_across_passes_not_fired_at_the_chat() -> None:
    """The per-(session, kind) limit is per key, so it bounds one session and not the chat.

    Twenty sessions stopping together are twenty distinct keys, none suppressing any other.
    Each notification costs two Bot API calls, so an unbounded pass runs past Telegram's
    per-chat rate and the 429s come back as a growing backlog. Nothing is dropped here — the
    remainder waits for the next pass, seconds later.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)
    burst = [
        AgentActivity(
            session_id=f"session-{index}",
            kind=ActivityKind.COMPLETED,
            detail=None,
            observed_at=clock.moment,
        )
        for index in range(25)
    ]

    assert await notifier.deliver(burst) == 10
    assert notifier.pending_count() == 15, "the remainder must wait, not be discarded"

    assert await notifier.deliver([]) == 10
    assert await notifier.deliver([]) == 5
    assert notifier.pending_count() == 0
    assert len(view.sent) == 25, "every observation still reached the owner"


SESSION_A = "0191f2c2-0000-7000-8000-00000000aaaa"
SESSION_B = "0191f2c2-0000-7000-8000-00000000bbbb"


# Rendering a group -- one message per session, however much it has to say -----------------


def test_a_session_with_several_things_to_say_gets_one_message_saying_all_of_them() -> None:
    """The whole point of grouping, at the renderer.

    Three observations, one message, one name, one button. Asserted on the *count* of lines as
    well as their content, because a renderer that concatenated the three into a paragraph
    would satisfy a substring check and be unreadable on a phone.
    """
    # Distinct, ascending timestamps. They shared one until 2026-09-06, and that tie is why
    # this test passed while `activity_text` headlined `shown[0]` -- the STALEST shown line --
    # against its own comment below: with equal stamps the stable sort makes first-appearance
    # and newest the same element, so the assertion could not tell the two apart.
    message = render_activity(
        _group(
            _activity(ActivityKind.COMPLETED, detail="Ran the suite.", observed_at=OBSERVED),
            _activity(
                ActivityKind.NEEDS_ANSWER,
                detail="Overwrite config.toml?",
                observed_at=OBSERVED + timedelta(minutes=1),
            ),
            _activity(ActivityKind.LIMIT_REACHED, observed_at=OBSERVED + timedelta(minutes=2)),
        ),
        display=DISPLAY,
        open_session=OPEN,
    )

    body = message.text.split("\n")
    # The headline is the newest observation's; the identity follows it on its own line; then
    # one bullet per observation, oldest first, each followed by its own collapsed quotation
    # when it has something to quote -- so the bullets read as a timeline while the headline
    # is the latest news, and each quote sits directly beneath the bullet it belongs to.
    # (The details were folded onto the bullets until the owner's decision of 2026-09-06;
    # three observations then rendered 858 characters of uncollapsed text.)
    assert body[0].startswith("⛽ <b>Hit a usage limit</b> · ")
    assert body[1] == DISPLAY
    assert len(body) == 7, (
        "a headline, the identity, three bullets, and a quote under each of the two details"
    )
    assert "Finished its work" in body[2]
    assert body[3] == "<blockquote expandable>Ran the suite.</blockquote>"
    assert "Waiting for an answer" in body[4]
    assert body[5] == "<blockquote expandable>Overwrite config.toml?</blockquote>"
    assert "Hit a usage limit" in body[6], "no detail, so no quotation under it"
    assert len(message.keyboard[0]) == 1


def test_a_lone_observation_still_reads_exactly_as_it_always_has() -> None:
    """The common case must not pay for the rare one.

    Almost every notification carries one observation, and a bullet in front of a single
    sentence is clutter the owner did not have before. The grouped shape appears only when
    there is something to group.
    """
    message = render_activity(
        _group(_activity(ActivityKind.COMPLETED, detail="Ran the suite.")),
        display=DISPLAY,
        open_session=OPEN,
    )

    headline, identity, quoted = message.text.split("\n")
    assert headline.startswith("✅ <b>Finished its work</b> · ")
    assert identity == DISPLAY
    assert quoted == "<blockquote expandable>Ran the suite.</blockquote>"


def test_a_session_that_said_more_than_a_message_can_hold_says_how_much_more() -> None:
    """A cap the owner is told about, rather than a silent truncation.

    Seven observations in one pass is already pathological -- the rate limit collapses a
    burst, and the duplicate collapse folds repeats -- so the cap is a backstop. What it may
    not do is drop four observations and look like a complete account of the session.
    """
    message = render_activity(
        _group(*(_activity(ActivityKind.COMPLETED, detail=f"Step {index}.") for index in range(7))),
        display=DISPLAY,
        open_session=OPEN,
    )

    body = message.text.split("\n")
    assert len(body) == 13, (
        "a headline, the identity, five bullets each with its quotation, and the count of "
        "what is missing"
    )
    assert "2 earlier" in body[-1]
    assert "Step 6." in message.text, "the newest observation is spelled out, not counted"
    assert "Step 0." not in message.text, "the stalest is what the counter stands for"


def test_one_hedge_covers_a_group_however_many_guesses_are_in_it() -> None:
    """The hedge is a property of the message, not a refrain.

    Repeated per line it would read as emphasis -- as though the service were unusually
    unsure this time -- when it is saying the same structural thing about the same kind.
    """
    message = render_activity(
        _group(
            _activity(ActivityKind.NEEDS_ANSWER, confidence=ActivityConfidence.INFERRED),
            _activity(
                ActivityKind.NEEDS_ANSWER,
                confidence=ActivityConfidence.INFERRED,
                observed_at=datetime(2026, 8, 11, 15, 30, tzinfo=UTC),
            ),
        ),
        display=DISPLAY,
        open_session=OPEN,
    )

    assert message.text.count("This is a guess") == 1


def test_a_reported_group_carries_no_hedge_at_all() -> None:
    """The other direction, because a hedge appended unconditionally would be worse than none:
    it would teach the owner to discount the reports that are facts."""
    message = render_activity(
        _group(
            _activity(ActivityKind.COMPLETED, detail="Ran the suite."),
            _activity(ActivityKind.NEEDS_ANSWER, detail="Which file?"),
        ),
        display=DISPLAY,
        open_session=OPEN,
    )

    assert "This is a guess" not in message.text


def test_a_group_of_pathological_details_still_fits_the_telegram_budget() -> None:
    """Five bounded details are not a bounded message.

    The application layer caps each detail at 240 characters, and HTML-escaping can expand a
    character fivefold (`&` becomes `&amp;`), so five details inside one message can reach
    six thousand UTF-16 units against a ceiling of 4096. One observation could never do this,
    which is why the single-observation bound this replaced was sufficient and is not any
    more. Telegram rejects the send outright, so the failure is a notification that never
    arrives rather than one that arrives ugly.
    """
    message = render_activity(
        _group(
            *(
                _activity(
                    ActivityKind.COMPLETED,
                    detail="&" * 240,
                    observed_at=datetime(2026, 8, 11, 14, index, tzinfo=UTC),
                )
                for index in range(5)
            )
        ),
        display="z" * 400,
        open_session=OPEN,
    )

    assert _utf16_units(message.text) <= MAX_TELEGRAM_TEXT_UNITS


def test_a_pathological_name_truncates_itself_rather_than_the_agents_words() -> None:
    """The bounding order, at group scale. A display identity carries an owner-supplied label,
    so it is the attacker-controlled half; the observations are what the message exists to
    deliver. A name fitted first would push them out."""
    message = render_activity(
        _group(
            _activity(ActivityKind.COMPLETED, detail="Ran the suite."),
            _activity(ActivityKind.NEEDS_ANSWER, detail="Which file?"),
        ),
        display="y" * 20_000,
        open_session=OPEN,
    )

    assert _utf16_units(message.text) <= MAX_TELEGRAM_TEXT_UNITS
    assert "Ran the suite." in message.text
    assert "Which file?" in message.text


# Delivering groups -- one message per session per pass ------------------------------------


def _for(session_id: str, kind: ActivityKind, detail: str | None, moment: datetime):
    return AgentActivity(
        session_id=session_id, kind=kind, detail=detail, observed_at=moment, confidence=REPORTED
    )


async def test_a_pass_sends_one_message_per_session_however_much_each_has_to_say() -> None:
    """The cap counts messages now, which is what it was always trying to bound.

    Twenty sessions with two observations each used to be forty sends against a per-chat rate
    limit; it is now twenty, spread across two passes because ten is the per-pass ceiling.
    Nothing is dropped -- the remainder waits.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)
    burst = [
        activity
        for index in range(20)
        for activity in (
            _for(f"session-{index}", ActivityKind.COMPLETED, "Ran it.", clock.moment),
            _for(f"session-{index}", ActivityKind.NEEDS_ANSWER, "Which file?", clock.moment),
        )
    ]

    assert await notifier.deliver(burst) == 10
    assert len(view.sent) == 10, "ten sessions, ten messages, not twenty sends"
    assert notifier.pending_count() == 20, "the other ten sessions' observations wait"

    assert await notifier.deliver([]) == 10
    assert notifier.pending_count() == 0
    assert len(view.sent) == 20
    for message in view.sent:
        assert str(message["text"]).count("•") == 2, "both observations rode in one message"


async def test_a_refused_group_comes_back_whole_and_regroups_with_what_arrives_next() -> None:
    """The queue is the only copy, so a refused group may not be dropped or split.

    `drain_activity` deletes a record before returning it (DEC-013 cost 3), and DEC-026 keeps
    this queue in memory with nothing behind it, so an activity that reaches here and is
    neither sent nor held is gone. The regrouping half matters just as much: a group held from
    an earlier pass must merge with news that arrived since, or the owner gets two messages
    about one session and the grouping has bought nothing.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)

    class _Refusing(_RecordingView):
        chat_id = 11

        def __init__(self) -> None:
            self.sent: list[dict[str, object]] = []
            self.refuse = True

        async def send_apart(self, _bot: object, arguments: dict[str, object]) -> int:
            if self.refuse:
                raise RuntimeError("Telegram is not answering")
            self.sent.append(arguments)
            return 901

    refusing = _Refusing()
    notifier._view = refusing

    first = _for(SESSION_A, ActivityKind.COMPLETED, "Ran it.", clock.moment)
    assert await notifier.deliver([first]) == 0
    assert notifier.pending_count() == 1, "a refused group is held, not lost"

    refusing.refuse = False
    clock.advance(30)
    later = _for(SESSION_A, ActivityKind.NEEDS_ANSWER, "Which file?", clock.moment)

    assert await notifier.deliver([later]) == 1
    assert len(refusing.sent) == 1, "one message, not one for the held half and one for the new"
    text = str(refusing.sent[0]["text"])
    assert "Ran it." in text and "Which file?" in text


async def test_a_kind_the_window_is_holding_is_never_deleted_from_a_message_going_out() -> None:
    """Anything still queued has by construction never been sent, so dropping it loses it.

    The window exists to stop *messages*, and a second line inside one the owner is already
    receiving costs them nothing. Filtering the group by window meant a message went out with
    one line used and four spare while something the agent had said was discarded.

    `completed` here is inside its window and `needs_answer` is not, so the message goes out
    for the second and must carry the first. What it carries of `completed` is the newer
    wording, which is the collapse working rather than a line going missing -- the older words
    are superseded, not withheld.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)

    await notifier.deliver(
        [_for(SESSION_A, ActivityKind.COMPLETED, "wrote the parser", clock.moment)]
    )
    clock.advance(10)
    await notifier.deliver(
        [
            _for(SESSION_A, ActivityKind.COMPLETED, "and then ran the suite", clock.moment),
            _for(SESSION_A, ActivityKind.NEEDS_ANSWER, "May I push?", clock.moment),
        ]
    )

    latest = _showing(view)
    assert "May I push?" in latest
    assert "and then ran the suite" in latest, "a suppressed kind was deleted rather than carried"
    assert _messages(view) == 1
    assert notifier.pending_count() == 0


async def test_a_full_queue_costs_the_session_that_filled_it_not_the_quiet_ones() -> None:
    """Retention was global while delivery was per session, so one session could evict all news.

    The drain deletes a record before returning it, so a quiet session's evicted report is gone
    for good -- there is no second chance anywhere in the system.
    """
    clock = _Clock()
    notifier, _ = _notifier(clock)
    notifier._bot = None  # hold everything: no delivery, so the cap is what is under test

    for index in range(5):
        await notifier.deliver(
            [_for(f"quiet-{index}", ActivityKind.NEEDS_ANSWER, None, clock.moment)]
        )
    for index in range(400):
        await notifier.deliver(
            [_for("loud", ActivityKind.COMPLETED, f"step {index}", clock.moment)]
        )

    held = {activity.session_id for activity in notifier._pending}
    assert {f"quiet-{index}" for index in range(5)} <= held, (
        "the quiet sessions' only reports were evicted by a louder neighbour"
    )


async def test_an_observation_the_message_could_not_hold_is_owed_not_spent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The line cap must not become a second way to lose the highest-value signal.

    Both gate readers found this independently. `activity_text` spells out the newest five
    observations and folds the rest into "and N earlier"; `_send` was stamping the rate limit
    for *every* kind in the group. So a `needs_answer` sitting behind five newer `completed`
    reports was never rendered, recorded as though it had been told to the owner, and then
    dropped -- a successfully sent group is not re-queued. The agent is waiting, nobody is told,
    and the stamp suppresses the next report of it too.

    The cap is driven down to two for this, because collapsing a session's news on the kind
    put it out of ordinary reach: there are fewer kinds than lines, so a real group no longer
    overflows. It is kept, and kept tested, as the backstop for a kind being added -- the two
    defects above are properties of the fold, not of the number, and they would come back with
    it.

    **The folded observation is an output ceiling, not the question it was until 2026-09-29.** A
    question behind newer news is now obsolete rather than owed (`notification_policy.current`,
    limit-lifecycle sub-plan 2), so it would test the new rule instead of the fold. An output
    ceiling is an event, which later news never retires, so it still exercises the fold.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)
    monkeypatch.setattr(notifications, "_MAXIMUM_LINES_PER_MESSAGE", 2)
    waiting = _for(SESSION_A, ActivityKind.OUTPUT_LIMIT, "ceiling at turn 3", clock.moment)
    clock.advance(1)
    newer = [
        _for(SESSION_A, ActivityKind.COMPLETED, "turn 4", clock.moment),
        _for(
            SESSION_A,
            ActivityKind.NEEDS_ANSWER,
            "Which file?",
            clock.moment + timedelta(seconds=1),
        ),
    ]

    assert await notifier.deliver([waiting, *newer]) == 1

    text = str(view.sent[-1]["text"])
    assert "and 1 earlier." in text, "the oldest is the one folded away"
    assert "ceiling at turn 3" not in text
    assert notifier.pending_count() == 1, "it is owed, not spent"

    # The next pass says it, rather than it being lost with the group that could not carry it.
    # It has to claim a slot from a line the message already showed: there is no second
    # message to escape into, so an owed observation that merely re-merged would lose the
    # same contest every pass, forever.
    clock.advance(1)
    assert await notifier.deliver([]) == 1
    assert "ceiling at turn 3" in _showing(view)
    assert _messages(view) == 1


async def test_a_permanently_refused_group_is_dropped_and_stops_blocking_the_chat() -> None:
    """BL-003, closed. Three strikes and the poison goes (DEC-049).

    `deliver` stops the pass on a refusal and holds the group at the head of the queue, which
    is right for a 429 or an outage. For a refusal that will never succeed it meant the same
    group was retried and refused every pass -- and because the refusal stops the pass, **no
    session in the chat was ever notified again**. One poisoned group was a chat-wide outage
    that nothing reported.

    The second assertion is the one that matters. Dropping the poison is only half the fix:
    the pass carries on past a refusal now, so the session waiting behind it is served in the
    same pass rather than after the poison is finally abandoned.

    **Both sessions report on every pass, and that is load-bearing rather than incidental.** A
    strike is only recorded when something else got through in the same pass (DEC-049), which
    is what stops an outage being read as poison -- so a poisoned session that is *alone* in
    the queue accumulates no strikes and is held indefinitely. That is the accepted cost, and
    it is coherent: a group blocking nobody is not the failure BL-003 named.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)
    honest_send = view.send_apart

    async def refuse_the_poisoned_one(bot: object, arguments: dict[str, object]) -> int:
        if "poisoned" in str(arguments["text"]):
            raise TelegramError("400: this message can never be sent")
        return await honest_send(bot, arguments)

    view.send_apart = refuse_the_poisoned_one  # type: ignore[method-assign]

    for attempt in range(REFUSALS_BEFORE_ABANDONING):
        clock.advance(60)
        await notifier.deliver(
            [
                _for(SESSION_A, ActivityKind.COMPLETED, "poisoned", clock.moment),
                _for(
                    SESSION_B, ActivityKind.NEEDS_ANSWER, f"am I ever told? {attempt}", clock.moment
                ),
            ]
        )

    assert "am I ever told?" in _showing(view), (
        "the second session is still waiting behind the poisoned group; dropping the poison "
        "without letting the pass continue only shortens the outage, it does not end it"
    )
    assert not any(activity.session_id == SESSION_A for activity in notifier._pending), (
        "the poisoned group is still queued after its third refusal"
    )


async def test_an_outage_is_not_read_as_poison_and_costs_the_owner_nothing() -> None:
    """The reason a strike is conditional (DEC-049), and the case a bare count gets wrong.

    A refusal on its own says nothing about why: a 400 on a malformed message and a network
    that is down are the same exception here. A plain three-strike rule cannot tell them
    apart, so a sustained outage would quietly abandon a session's news every few passes --
    ten sessions over half an hour at a sixty-second poll, with only journal lines to show for
    it. That is a worse failure than the one BL-003 named, because it destroys news that would
    have gone out fine on the next attempt.

    So a strike is only recorded when *something else got through in the same pass*. Here
    nothing does, for twice the limit, and every observation is still owed at the end.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)

    async def telegram_is_down(_bot: object, _arguments: dict[str, object]) -> int:
        raise TelegramError("network is unreachable")

    view.send_apart = telegram_is_down  # type: ignore[method-assign]

    for attempt in range(REFUSALS_BEFORE_ABANDONING * 2):
        clock.advance(60)
        await notifier.deliver(
            [
                _for(SESSION_A, ActivityKind.COMPLETED, f"a {attempt}", clock.moment),
                _for(SESSION_B, ActivityKind.NEEDS_ANSWER, f"b {attempt}", clock.moment),
            ]
        )

    assert notifier._refusals == {}, (
        "an outage was scored as poison; a bare count cannot tell them apart, which is why "
        "the strike is conditional"
    )
    queued = {activity.session_id for activity in notifier._pending}
    assert queued == {SESSION_A, SESSION_B}, (
        f"the outage cost the owner news that would have gone out on recovery: {queued}"
    )


async def test_a_session_that_recovers_never_reaches_the_limit() -> None:
    """A session that fails twice, recovers, then fails twice more keeps its news.

    A transient refusal is the case the retry exists for. Five refusals across this session's
    life, never three in a row, and its observations are still owed at the end.

    **What this does not prove, stated because the mutation was run.** It does not isolate
    *which* mechanism clears the streak. Removing `delivered_before` entirely leaves this test
    green, because `forget_absent` already drops the count for a session that has left the
    queue -- and a session that delivered has left the queue on every path reachable here. The
    arm only `delivered_before` covers is a session that delivers and *stays* queued, which
    needs a message too small to hold its lines, and there are fewer kinds than lines by
    design. So that arm is carried on argument rather than evidence, and the source says so at
    the call.

    **Two earlier versions of this test proved less than they claimed**, which is why the
    caveat above is here rather than absent. The first used one session, and a lone session
    accrues no strikes at all -- a strike needs another delivery in the same pass (DEC-049) --
    so it passed with the clearing removed. The second refused only `send_apart`, so once the
    session recovered its later reports became amendments and stopped being refused at all.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)
    honest_send = view.send_apart
    honest_amend = view.amend_apart
    refuse_session_a = True

    async def refuse_a_when_told(bot: object, arguments: dict[str, object]) -> int:
        if refuse_session_a and "flaky" in str(arguments["text"]):
            raise TelegramError("429: slow down")
        return await honest_send(bot, arguments)

    async def refuse_amendments_too(
        bot: object, message_id: int, arguments: dict[str, object]
    ) -> bool:
        # Both routes, because once a session has a standing message its next report is an
        # amendment and never reaches `send_apart` at all. A fake that refuses only sends
        # stops refusing the moment the session recovers, which is exactly the shape this
        # test is trying to drive through.
        if refuse_session_a and "flaky" in str(arguments["text"]):
            raise TelegramError("429: slow down")
        return await honest_amend(bot, message_id, arguments)

    view.send_apart = refuse_a_when_told  # type: ignore[method-assign]
    view.amend_apart = refuse_amendments_too  # type: ignore[method-assign]

    async def a_pass(index: int) -> None:
        clock.advance(60)
        await notifier.deliver(
            [
                _for(SESSION_A, ActivityKind.COMPLETED, f"flaky {index}", clock.moment),
                _for(SESSION_B, ActivityKind.COMPLETED, f"steady {index}", clock.moment),
            ]
        )

    await a_pass(0)
    await a_pass(1)
    assert notifier._refusals.get(SESSION_A) == 2, "the premise: two strikes stand"

    refuse_session_a = False
    await a_pass(2)
    assert notifier._refusals.get(SESSION_A) is None, "a delivery did not clear the streak"

    refuse_session_a = True
    await a_pass(3)
    await a_pass(4)

    # Five refusals in this session's life, never three in a row.
    assert notifier._refusals.get(SESSION_A) == 2, (
        "the streak is being counted for the life of the process rather than consecutively"
    )
    assert any(activity.session_id == SESSION_A for activity in notifier._pending), (
        "a session that recovers in between was abandoned; its news would have gone out"
    )


async def test_the_refusal_counts_do_not_grow_for_the_life_of_the_service() -> None:
    """The map this rule needs is the shape of the one DEC-048 deleted, so it is bounded here.

    A session can leave the queue without succeeding *or* being abandoned -- the 200-cap evicts
    it, or `retire_finished` retires it -- and a count nobody will ever clear is exactly the
    unbounded map the taper left behind.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)

    honest_send = view.send_apart

    async def refuse_only_session_a(bot: object, arguments: dict[str, object]) -> int:
        if "held" in str(arguments["text"]):
            raise TelegramError("400")
        return await honest_send(bot, arguments)

    view.send_apart = refuse_only_session_a  # type: ignore[method-assign]

    clock.advance(60)
    # A delivery beside the refusal, because a strike is only recorded when the service is
    # otherwise working (DEC-049).
    await notifier.deliver(
        [
            _for(SESSION_A, ActivityKind.COMPLETED, "held", clock.moment),
            _for(SESSION_B, ActivityKind.COMPLETED, "went out", clock.moment),
        ]
    )
    assert notifier._refusals, "the premise: a refusal was counted"

    # The session's news leaves the queue by a route that is neither success nor abandonment.
    notifier._pending.clear()
    clock.advance(60)
    await notifier.deliver([])

    assert notifier._refusals == {}, "a count outlived every observation it was about"


# What replaced the suppression window (DEC-048) ----------------------------------------------


async def test_a_second_question_reaches_the_owner_rather_than_being_discarded() -> None:
    """BL-002, closed. The case the taper destroyed, now the case that earns an alert.

    A window keyed on `(session, kind)` used to gate this, and a gated observation was neither
    sent nor held: `deliver` dropped it and the drain had already deleted the record, so the
    owner was never told -- not late, not silently, not at all -- that the question they were
    reading had been superseded. `needs_answer` is the kind where that mattered most, because
    the agent is *blocked* on it.

    `unheard` now compares the question rather than the kind, so a different one is news. The
    message count moving is the assertion that matters: an amendment is silent and would leave
    the owner's phone quiet.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)

    assert (
        await notifier.deliver(
            [_for(SESSION_A, ActivityKind.NEEDS_ANSWER, "Which file?", clock.moment)]
        )
        == 1
    )
    assert "Which file?" in _showing(view)
    sends_after_the_first = len(view.sent)

    clock.advance(30)
    assert (
        await notifier.deliver(
            [_for(SESSION_A, ActivityKind.NEEDS_ANSWER, "May I force-push to main?", clock.moment)]
        )
        == 1
    ), "the new question was suppressed; this is exactly BL-002"

    assert "May I force-push to main?" in _showing(view)
    # `len(view.sent)` is the only assertion that says "reached the phone". `deliver`'s return
    # counts amendments, `_messages` is `sent - deleted` and a replacement does both, and
    # `_showing` reads the text either way -- three ways to write a green test that would pass
    # with the exception removed. The first draft of this test used two of them.
    assert len(view.sent) > sends_after_the_first, (
        "the new question was amended in silently; the owner's phone never rang, which is the "
        "half of BL-002 that removing the window alone does not fix"
    )
    assert notifier.pending_count() == 0, "delivered, so nothing is owed"


async def test_the_same_question_asked_again_never_reaches_the_phone() -> None:
    """The taper's real job, done by comparing what was said -- and what that now costs.

    An agent repeating one sentence is the burst case the window was built for, and removing
    the window did not reopen it: the repeat carries no kind the standing message does not
    already carry, so `unheard` is empty and it is **amended in place**. `amend_apart` is the
    silent route, so the owner's phone stays quiet however long the agent repeats itself,
    which is the whole of what the taper protected.

    **The cost, stated because it is real (DEC-048 accepted cost 1).** The window used to gate
    amendments too, so a repeating session cost nothing at all; now it costs one `editMessageText`
    per pass. `merged` stamps the newer `observed_at`, so an ordinary repeat is never byte-equal
    to what is standing and does not take the early return -- that only fires for a re-render
    identical down to the timestamp. It is bounded by `_MAXIMUM_SENDS_PER_PASS`, which counts
    amendments, and it buys the owner never losing a question.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)

    question = _for(SESSION_A, ActivityKind.NEEDS_ANSWER, "Which file?", clock.moment)
    assert await notifier.deliver([question]) == 1
    messages_after_the_first = _messages(view)
    sends_after_the_first = len(view.sent)

    for _ in range(5):
        clock.advance(1)
        await notifier.deliver(
            [_for(SESSION_A, ActivityKind.NEEDS_ANSWER, "Which file?", clock.moment)]
        )

    assert _messages(view) == messages_after_the_first, "a repeat put a second message in the chat"
    assert len(view.sent) == sends_after_the_first, (
        "a repeat sent a message; sending is what arrives on the phone, and an identical "
        "question is not news"
    )
    assert "Which file?" in _showing(view)
    assert notifier.pending_count() == 0, "and it is not owed either -- it is on screen"


async def test_a_fresher_completion_is_still_amended_in_silently() -> None:
    """The exemptions are `needs_answer` and a new limit window, and this is what they are scoped
    against.

    `completed` says the session stopped and says it once, however its last reply is worded --
    so a fresher one carrying different text is the same news in newer words and must not
    buzz. Comparing the observations for *every* kind is what would make every repeat an alert
    again, which is the shape the owner asked to be rid of; this is the other side of that line
    and the reason `unheard` looks past the kind for two kinds rather than for all of them.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)

    assert (
        await notifier.deliver(
            [_for(SESSION_A, ActivityKind.COMPLETED, "wrote a.py", clock.moment)]
        )
        == 1
    )
    sends_after_the_first = len(view.sent)

    clock.advance(30)
    assert (
        await notifier.deliver(
            [_for(SESSION_A, ActivityKind.COMPLETED, "wrote b.py", clock.moment)]
        )
        == 1
    )

    assert "wrote b.py" in _showing(view), "the newer words are written into the message"
    assert len(view.sent) == sends_after_the_first, (
        "a fresher completion reached the phone; it is the same news in newer words, and "
        "alerting for it is the shape DEC-034 removed"
    )


async def test_the_queue_full_warning_names_the_session_that_paid(caplog) -> None:
    """BL-032, closed. The id has to be in the record, not merely in the format string.

    `test_every_operator_facing_sentence_is_the_one_it_has_always_been` pins the sentence, and
    that is the guard that made this a deliberate edit rather than a drive-by reword. But it
    reads the *literal* out of the source and nothing more, so it would pass just as happily
    with the arguments the wrong way round -- "for session 5 (loud-session held)" is a
    different defect wearing the same string. This drives a real eviction and reads the record
    the logger actually emitted.
    """
    clock = _Clock()
    notifier, _view = _notifier(clock)

    loud = [
        _for(SESSION_A, ActivityKind.COMPLETED, f"run {index}", clock.moment)
        for index in range(notifications._MAXIMUM_PENDING + 1)
    ]
    with caplog.at_level(logging.WARNING, logger="remote_agents.adapters.telegram.notifications"):
        # Queued while there is no bot attached, so the pass holds rather than delivers and the
        # cap is genuinely reached.
        notifier._bot = None
        await notifier.deliver(loud)

    warnings = [r for r in caplog.records if "queue is full" in r.getMessage()]
    assert warnings, "the cap was never reached; this test proves nothing"
    message = warnings[-1].getMessage()
    assert f"for session {SESSION_A}" in message, (
        f"the session that paid is not named, or is named in the wrong slot: {message!r}"
    )
    assert "held)" in message and str(notifications._MAXIMUM_PENDING) in message, (
        f"the tally the id sits beside is gone or wrong: {message!r}"
    )


def test_the_bot_has_a_headline_for_every_kind_and_none_it_cannot_reach() -> None:
    """Every surviving kind renders, and nothing renders a kind that no longer exists.

    `_sentence` had a `QUIET` branch ahead of its dictionary lookup, and `_detail_of` had the
    matching one that dropped agent text a quiet observation could never carry. Both are dead
    code the moment the member goes, and dead code in a total function is how the *next* kind
    gets a branch nobody notices is unreachable. Driven through every member rather than
    asserted structurally, because what has to hold is that the lookup does not raise. The
    sentences became headlines (`kind_headline`) in the redesign; the claim is the same.
    """
    from remote_agents.adapters.telegram.notifications import kind_headline

    headlines = {kind_headline(kind) for kind in ActivityKind}
    assert len(headlines) == len(ActivityKind), "two kinds share a headline"
    assert all(headline and not headline.endswith(".") for headline in headlines)


def test_an_inferred_observation_never_renders_agent_text_even_if_one_carries_it() -> None:
    """The regression test that was deleted with the kind it named, restored keyed on confidence.

    `_detail_of` dropped `detail` for `QUIET`, and the case proving it went when the kind did --
    leaving the rule resting on `observe_codex_action_required` passing `detail=None` at the
    source, with nothing at the render boundary. A second reviewer found that gap the same day it
    opened, which is the whole argument for testing the boundary rather than the source: the
    source is one call site today and the boundary is where every future one arrives.

    Constructed deliberately wrong -- an inferred `needs_answer` carrying words no inference
    could have produced -- because a fixture built from what the code does cannot falsify what
    the code does.
    """
    message = render_activity(
        _group(
            _activity(
                ActivityKind.NEEDS_ANSWER,
                detail="I have completed the migration and pushed to main.",
                confidence=ActivityConfidence.INFERRED,
            )
        ),
        display=DISPLAY,
        open_session=OPEN,
    )

    assert "migration" not in message.text
    assert "pushed to main" not in message.text
    assert "This is a guess, not something it reported." in message.text


def test_a_reported_observation_still_carries_the_agent_s_words() -> None:
    """The other direction, because a guard that dropped everything would also pass the above."""
    message = render_activity(
        _group(_activity(ActivityKind.COMPLETED, detail="Ran the suite; 12 green.")),
        display=DISPLAY,
        open_session=OPEN,
    )

    assert "Ran the suite; 12 green." in message.text


# --- the expandable quotation, 2026-09-06 ---------------------------------------------------
#
# `<blockquote expandable>` is the spelling the LIVE API accepts, measured on 2026-09-06 and
# recorded in `docs/acceptance-2026-09-06-telegram-expandable.md`. The documentation's other
# candidate, `<expandable_blockquote>`, is refused outright with
#
#   Bad Request: can't parse entities: Unsupported start tag "expandable_blockquote"
#
# which is why the wrong spelling is asserted against by name below rather than merely left
# untested: emitting it would have the API refuse every notification carrying a detail, and
# under DEC-049 a permanently-refused group stops the whole delivery pass — a chat-wide
# outage rather than one lost message.


def test_activity_text_quotes_a_lone_detail_expandably() -> None:
    """One observation's detail is a collapsed quotation the owner can open."""
    message = render_activity(
        _group(_activity(ActivityKind.COMPLETED, detail="Refactored the parser.")),
        display=DISPLAY,
        open_session=OPEN,
    )
    assert "<blockquote expandable>Refactored the parser.</blockquote>" in message.text


def test_the_blockquote_spelling_is_the_one_the_live_api_accepts() -> None:
    """The refused spelling never appears, on any kind, with or without a detail.

    Swept over the whole kind set rather than checked on the one case above: the tag is
    written in one place today, and this is the assertion that survives it being written in a
    second.
    """
    for kind in EVERY_KIND:
        for detail in ("something the agent said", None):
            message = render_activity(
                _group(_activity(kind, detail=detail)), display=DISPLAY, open_session=OPEN
            )
            assert "<expandable_blockquote" not in message.text, kind
            assert "</expandable_blockquote>" not in message.text, kind


def test_a_message_with_no_detail_carries_no_blockquote_at_all() -> None:
    """An empty collapsed quotation is a control that opens onto nothing."""
    message = render_activity(
        _group(_activity(ActivityKind.COMPLETED, detail=None)),
        display=DISPLAY,
        open_session=OPEN,
    )
    assert "blockquote" not in message.text


def test_a_grouped_message_gives_every_detail_its_own_blockquote() -> None:
    """Two or more observations keep their bullets AND get a quotation each.

    Reversed by the owner on 2026-09-06, and the reversal is recorded rather than quietly
    applied. This asserted the opposite hours earlier, on the renderer's own long-standing
    argument: a detail on its own line gives three observations six lines with nothing saying
    which text belongs to which headline.

    What overturned it was a measurement, not a preference. Three observations rendered 858
    characters with every detail inline, against 310 for one collapsed observation — so the
    message that was harder to take in at a glance was the one that had *not* been collapsed,
    which inverts the argument collapsing was adopted under. Collapsing answers the original
    objection rather than ignoring it: a collapsed quote is about a line tall and sits
    directly under its own bullet.
    """
    message = render_activity(
        _group(
            _activity(ActivityKind.COMPLETED, detail="first thing"),
            _activity(ActivityKind.NEEDS_ANSWER, detail="second thing"),
        ),
        display=DISPLAY,
        open_session=OPEN,
    )
    assert message.text.count("<blockquote expandable>") == 2
    assert "<blockquote expandable>first thing</blockquote>" in message.text
    assert "<blockquote expandable>second thing</blockquote>" in message.text
    # Each quote follows its own bullet rather than being pooled at the end.
    lines = message.text.split("\n")
    for index, line in enumerate(lines):
        if line.startswith("<blockquote"):
            assert lines[index - 1].startswith(notifications._BULLET), lines


def test_activity_text_headlines_the_newest_observation_not_the_oldest() -> None:
    """The headline names the freshest thing the session said, and dates it.

    It did not. `grouped_for_delivery` orders a group **oldest-first** so the message reads as
    a timeline, and `shown_in_message` returns the newest that fit as a tail slice — so within
    `shown`, the newest is at `[-1]` and `shown[0]` is the *stalest* line being shown.
    `activity_text` took `shown[0]`, while its own docstring said "a bold headline for the
    newest observation" and the existing shape test's comment said the same.

    Nothing caught it because every fixture that grouped observations gave them **one shared
    timestamp**, where the stable sort makes first-appearance and newest the same element.
    This one dates them a minute apart, which is the whole of what it takes.

    Why it matters more than a wrong age: the headline is the sentence the owner reads on a
    locked phone. A session that finished, was then asked something, and then hit a limit
    announced itself as "Finished its work" — the one line of the three that needs nothing
    from them — and buried the question in a bullet underneath.
    """
    older = _activity(ActivityKind.COMPLETED, detail="a", observed_at=OBSERVED)
    newer = _activity(
        ActivityKind.NEEDS_ANSWER, detail="b", observed_at=OBSERVED + timedelta(minutes=1)
    )
    message = render_activity(
        SessionGroup(older.session_id, (older, newer)), display=DISPLAY, open_session=OPEN
    )

    headline = message.text.split("\n")[0]
    assert "Waiting for an answer" in headline, headline
    assert "Finished its work" not in headline, headline


def test_activity_text_reserves_the_name_slot_even_when_the_detail_share_is_the_binding_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The session can still be named when a detail is allowed to spend the whole budget.

    `activity_text` measures a fixed skeleton, divides what is left among the details, and
    fits the identity into whatever remains — so the skeleton has to include every character
    the message will actually carry. It did not include the block quotation's own wrapper:
    the skeleton was built with `[None] * len(shown)`, and `_lines` returns `[]` for a falsy
    detail on the single-observation path, so `<blockquote expandable>…</blockquote>` was
    absent from the sum entirely rather than merely stale by the eleven units `expandable`
    added.

    **Why the existing budget test could not see it.** `_MAXIMUM_DETAIL_UNITS` (240) is far
    below the ~4,000-unit share that miscalculation produces, so the cap — not the share —
    decided every real message, and the final `room` step is computed from the *rendered*
    body, which does carry the true tag length. Both masks hold today and neither is a reason
    for the arithmetic to be wrong; raising the detail cap would remove the first, and the
    second only ever protected the 4,096 ceiling, never the name.

    So this raises the cap, which makes `share` the binding bound, and asserts the thing the
    under-count actually costs: **`_RESERVED_NAME_UNITS` worth of room for the identity**.
    Measured, the wrapper's absence spends 37 of those 48 units on the detail instead —
    the name renders in 11 — and a message the owner cannot attribute to a session is the
    failure `_RESERVED_NAME_UNITS`' own docstring is about.
    """
    monkeypatch.setattr(notifications, "_MAXIMUM_DETAIL_UNITS", 100_000)
    message = render_activity(
        _group(_activity(ActivityKind.COMPLETED, detail="d" * 20_000)),
        display="n" * 500,
        open_session=OPEN,
    )

    headline, name, _quoted = message.text.split("\n")
    assert _utf16_units(message.text) <= MAX_TELEGRAM_TEXT_UNITS
    assert _utf16_units(name) >= notifications._RESERVED_NAME_UNITS, (
        f"the identity got {_utf16_units(name)} units of the "
        f"{notifications._RESERVED_NAME_UNITS} reserved for it"
    )
    assert headline.startswith("✅")


def test_the_operator_runbook_quotes_the_headlines_the_code_actually_sends() -> None:
    """The runbook's kind table is checked against the vocabulary, not trusted.

    It drifted for four days without anyone noticing: the four sentences it quoted ("The agent
    has finished its work.") were replaced by headlines on 2026-09-02 and the table still
    carried the old wording on 2026-09-06, when a gate evaluator read it. A runbook is read
    when something is already wrong, which is the worst moment to be reading a description of
    a message that no longer exists.

    Asserted over the whole `ActivityKind` enum rather than the rows that happened to be
    stale, because the failure is a class: any kind added or reworded later drifts the same
    way, silently, and this is the check that will not let it.
    """
    from pathlib import Path

    runbook = Path(__file__).resolve().parents[4] / "docs" / "operator-runbook.md"
    text = runbook.read_text(encoding="utf-8")

    for kind in EVERY_KIND:
        row = f"| `{kind.value}` |"
        assert row in text, f"{kind.value} has no row in the runbook's kind table"
        line = next(line for line in text.splitlines() if line.startswith(row))
        assert notifications._HEADLINES[kind] in line, (
            f"{kind.value}: the runbook says {line!r}, the code sends "
            f"{notifications._HEADLINES[kind]!r}"
        )
        assert notifications._KIND_EMOJI[kind] in line, (
            f"{kind.value}: the runbook's mark is not {notifications._KIND_EMOJI[kind]!r}"
        )


# --- the ask class, worded by this surface, 2026-09-06 --------------------------------------


def test_a_needs_answer_headline_says_what_class_of_thing_is_being_waited_on() -> None:
    """Codex sends a token; the owner reads a sentence.

    DEC-074's whole mechanism: `ask_class` decides what `Bash` means and this adapter decides
    what to call it, so the two surfaces can word it differently and neither renders the token.
    """
    message = render_activity(
        _group(_activity(ActivityKind.NEEDS_ANSWER, ask="Bash")),
        display=DISPLAY,
        open_session=OPEN,
    )
    assert message.text.startswith("❓ <b>Waiting for an answer about a shell command</b> · ")


def test_an_unrecognised_ask_class_adds_no_words_at_all() -> None:
    """`tool_name`'s value space is unverified beyond `Bash`, so most tokens are unknown.

    The headline then reads exactly as it did before the ask existed. "About something" would
    be a word and no information on the most interrupting message this service sends, and the
    token itself would be the conflation DEC-067 refused.
    """
    message = render_activity(
        _group(_activity(ActivityKind.NEEDS_ANSWER, ask="MysteryTool")),
        display=DISPLAY,
        open_session=OPEN,
    )
    headline = message.text.split("\n")[0]
    assert headline.startswith("❓ <b>Waiting for an answer</b> · ")
    assert "MysteryTool" not in message.text, "a token is never the words"
    assert "something" not in message.text


def test_every_ask_token_is_worded_or_dropped_but_never_rendered_raw() -> None:
    """Swept over tokens rather than sampled, because the value space is the unknown here."""
    for token in ("Bash", "Read", "bash", "BASH", "Edit", "Some_Tool-42", "x" * 64):
        message = render_activity(
            _group(_activity(ActivityKind.NEEDS_ANSWER, ask=token)),
            display=DISPLAY,
            open_session=OPEN,
        )
        if token != "Bash":
            assert token not in message.text, f"{token!r} reached the owner as itself"


def test_a_grouped_needs_answer_bullet_carries_the_ask_too() -> None:
    """The bullet and the headline are one function, so they cannot drift apart."""
    older = _activity(ActivityKind.NEEDS_ANSWER, ask="Bash", observed_at=OBSERVED)
    newer = _activity(
        ActivityKind.COMPLETED, detail="done", observed_at=OBSERVED + timedelta(minutes=1)
    )
    message = render_activity(
        SessionGroup(older.session_id, (older, newer)), display=DISPLAY, open_session=OPEN
    )
    assert "❓ Waiting for an answer about a shell command" in message.text


def test_an_inferred_needs_answer_says_nothing_about_what_is_being_asked() -> None:
    """A title-derived wait names no class, because the title does not name one.

    `observe_codex_action_required` matched a fixed marker string and kept one boolean; the
    tool class is not in a title, so there is nothing to classify. The hook path gained an ask
    on 2026-09-06 because a `PermissionRequest` payload *names* the tool; the watcher's path
    did not, and DEC-063 is why — it never read the pane.

    Two failure directions are asserted, not one. The inferred observation must not gain a
    clause, and it must not lose the hedge that says the whole thing is a guess.
    """
    message = render_activity(
        _group(
            _activity(ActivityKind.NEEDS_ANSWER, confidence=ActivityConfidence.INFERRED, ask=None)
        ),
        display=DISPLAY,
        open_session=OPEN,
    )
    headline = message.text.split("\n")[0]
    assert headline.startswith("❓ <b>Waiting for an answer</b> · ")
    assert "about" not in headline
    assert notifications._HEDGE in message.text, "an inference still says it is one"


def test_an_inferred_observation_would_still_drop_words_if_one_ever_carried_them() -> None:
    """`_detail_of`'s guard is keyed on confidence, and the ask does not route around it.

    The guard exists because "an observation nothing reported must not arrive carrying words" —
    the last line of an idle screen rendered under a session's name reads exactly like a parting
    statement the agent chose to make. Adding a second string field is precisely the kind of
    change that quietly opens a second door into the same room, so this asserts the door is
    still shut: an INFERRED observation carrying a detail renders none of it.
    """
    message = render_activity(
        _group(
            _activity(
                ActivityKind.NEEDS_ANSWER,
                detail="a line the watcher never read",
                confidence=ActivityConfidence.INFERRED,
            )
        ),
        display=DISPLAY,
        open_session=OPEN,
    )
    assert "a line the watcher never read" not in message.text
    assert "blockquote" not in message.text


def test_the_hedge_never_trails_a_quotation_of_words_the_agent_really_wrote() -> None:
    """A group mixing a guess and a report puts the caveat first, not last.

    Found by the Stage 3 gate evaluator, and it is a regression this plan introduced: Stage 2's
    remediation asserted in a docstring that no trailer could sit under a quotation, and Stage
    2's *next* change gave every grouped detail its own quotation. The message then read

        • ❓ Waiting for an answer
        • ✅ Finished its work
        <blockquote expandable>Rewrote the parser and all tests pass.</blockquote>
        This is a guess, not something it reported.

    where the disclaimer's nearest referent is a sentence the agent actually wrote.
    """
    inferred = _activity(
        ActivityKind.NEEDS_ANSWER,
        confidence=ActivityConfidence.INFERRED,
        observed_at=OBSERVED,
    )
    reported = _activity(
        ActivityKind.COMPLETED,
        detail="Rewrote the parser and all tests pass.",
        observed_at=OBSERVED + timedelta(minutes=1),
    )
    message = render_activity(
        SessionGroup(inferred.session_id, (inferred, reported)),
        display=DISPLAY,
        open_session=OPEN,
    )
    lines = message.text.split("\n")
    hedge_at = lines.index(f"<i>{notifications._HEDGE}</i>")
    quote_at = next(i for i, line in enumerate(lines) if line.startswith("<blockquote"))
    assert hedge_at < quote_at, "the hedge must precede what it qualifies:\n" + message.text
    assert message.text.count(notifications._HEDGE) == 1, "one hedge covers the group"


def test_an_inferred_observation_cannot_borrow_an_ask_either() -> None:
    """`_ask_of` guards the new field the way `_detail_of` guards the old one.

    The rule is "an observation nothing reported must not arrive carrying words", and it was
    source-side-only for `detail` until a reviewer called that convention-only in 2026-08-30.
    Adding a second string field reopened the same gap, so the guard is at the renderer for
    both. A title-derived wait saying "about a shell command" would be this service describing
    a pane DEC-063 says it never read.
    """
    message = render_activity(
        _group(
            _activity(
                ActivityKind.NEEDS_ANSWER,
                confidence=ActivityConfidence.INFERRED,
                ask="Bash",
            )
        ),
        display=DISPLAY,
        open_session=OPEN,
    )
    assert "shell command" not in message.text
    assert message.text.split("\n")[0].startswith("❓ <b>Waiting for an answer</b> · ")


def test_a_patch_approval_says_what_it_is_about() -> None:
    """22 of the owner's hook-sourced waits were `apply_patch` and said nothing (DEC-043).

    The bot's own sentence, not the feed's: the class is shared, the words are this surface's.
    """
    from remote_agents.adapters.telegram.notifications import kind_headline
    from remote_agents.ports.agent_activity import ActivityKind

    assert kind_headline(ActivityKind.NEEDS_ANSWER, "apply_patch") == (
        "\u2753 Waiting for an answer about editing a file"
    )
    assert kind_headline(ActivityKind.NEEDS_ANSWER, "Bash") == (
        "\u2753 Waiting for an answer about a shell command"
    )
    # An ask this project still does not recognise gains no clause, exactly as before.
    assert kind_headline(ActivityKind.NEEDS_ANSWER, "some_new_tool") == (
        "\u2753 Waiting for an answer"
    )


@pytest.mark.asyncio
async def test_a_held_chat_is_not_written_to_at_all() -> None:
    """The pass reads the ban before spending a request, rather than discovering it again.

    It used to retry every thirty seconds straight through a flood ban -- 245 attempts in two
    hours were observed on 2026-09-14 -- because its own `except Exception` caught the refusal
    and held the activity without ever asking what the refusal said.
    """
    clock = _Clock()
    flood = FloodGate()
    flood.hold_off(600)
    notifier, view = _notifier(clock, flood=flood)

    delivered = await notifier.deliver([_activity(ActivityKind.COMPLETED)])

    assert delivered == 0
    assert view.written == [], "a held chat must not be written to"


@pytest.mark.asyncio
async def test_a_refusal_that_says_when_to_come_back_is_recorded_on_the_shared_gate() -> None:
    """So that every other sender waits too: the ban is the chat's, not this pass's."""
    clock = _Clock()
    flood = FloodGate()
    notifier, view = _notifier(clock, flood=flood)

    async def refuse(_bot: object, _arguments: dict[str, object]) -> int:
        raise RetryAfter(900)

    view.send_apart = refuse

    await notifier.deliver([_activity(ActivityKind.COMPLETED)])

    assert flood.held(), "the refusal named a wait and nothing recorded it"
    assert flood.remaining() > 600


# --- A needs_answer that says what it asks (DEC-098) -----------------------------------------


def test_an_ask_renders_its_class_as_the_headline_and_its_detail_in_the_quote() -> None:
    """The two fields do different jobs in the same message, and both are on screen.

    DEC-043 is what makes this the renderer's test rather than the parser's: the surface turns
    `ask` into its own sentence, and the agent's own words ride underneath untranslated.
    """
    message = render_activity(
        _group(
            _activity(
                ActivityKind.NEEDS_ANSWER,
                ask="Bash",
                detail="Allow writing the report? — $ whoami > /tmp/probe.txt",
            )
        ),
        display=DISPLAY,
        open_session=OPEN,
    )

    assert "shell command" in message.text, "the class stays the headline"
    assert (
        "<blockquote expandable>Allow writing the report? "
        "— $ whoami &gt; /tmp/probe.txt</blockquote>" in message.text
    ), "the words the agent chose ride in the expandable quote, escaped"


def test_an_ask_detail_carrying_markup_is_escaped_before_it_is_quoted() -> None:
    """A command is the first detail source that routinely carries `<`, `>` and `&`.

    `last_assistant_message` is prose and rarely does. A shell one-liner with a redirect and a
    background `&` is ordinary, and unescaped it would either break the parse -- which under
    DEC-049 costs the whole delivery pass, not one message -- or inject markup into a message
    the owner is about to act on.
    """
    message = render_activity(
        _group(
            _activity(
                ActivityKind.NEEDS_ANSWER,
                ask="Bash",
                detail="$ cat <report> & echo 'done' > out.txt",
            )
        ),
        display=DISPLAY,
        open_session=OPEN,
    )

    assert "&lt;report&gt;" in message.text
    assert "&amp; echo" in message.text
    assert "<report>" not in message.text


def test_a_second_ask_with_a_different_command_is_unheard_and_arrives() -> None:
    """DEC-048's whole point, and what admitting real commands makes finally true.

    Under the old wording every Codex ask carried the same words -- "waiting for an answer
    about a shell command" -- so a genuinely different second question was indistinguishable
    from the first being repeated, and the owner was never shown it. The silence was not
    restraint; it was the bug.
    """
    from remote_agents.application.notification_policy import unheard

    first = _activity(ActivityKind.NEEDS_ANSWER, ask="Bash", detail="$ rm -rf build/")
    second = _activity(ActivityKind.NEEDS_ANSWER, ask="Bash", detail="$ git push --force")

    assert unheard((first,), (second,)) == (ActivityKind.NEEDS_ANSWER,)


def test_the_same_ask_and_detail_repeated_is_a_silent_amendment() -> None:
    """The other half of the same rule, asserted so the pair cannot drift apart.

    A burst of identical asks is the agent repeating itself, not a new question, and it is
    amended into the standing message rather than jumping the chat again.
    """
    from remote_agents.application.notification_policy import unheard

    asked = _activity(ActivityKind.NEEDS_ANSWER, ask="Bash", detail="$ rm -rf build/")
    again = _activity(ActivityKind.NEEDS_ANSWER, ask="Bash", detail="$ rm -rf build/")

    assert unheard((asked,), (again,)) == ()


async def test_a_second_stop_on_a_new_limit_window_alerts_and_names_it() -> None:
    """BL-110: a session stopped by its 5-hour window, then by its weekly one, is told twice.

    The second wait is a different length, so it is news; the kind alone would have amended it
    in silently. `len(view.sent)` is the reached-the-phone assertion, as for a new question.
    """
    clock = _Clock()
    notifier, view = _notifier(clock)

    def stop(window: str):
        return replace(
            _for(SESSION_A, ActivityKind.LIMIT_REACHED, None, clock.moment),
            limit=LimitHit(window, None),
        )

    assert await notifier.deliver([stop("5h")]) == 1
    sends_after_the_first = len(view.sent)

    clock.advance(30)
    assert await notifier.deliver([stop("week")]) == 1

    assert len(view.sent) > sends_after_the_first, "the new window was amended in silently"
    assert "Hit the weekly limit" in _showing(view)


def _local(month: int, day: int, hour: int, minute: int = 0) -> datetime:
    """A wall-clock instant in the host's own zone, the zone the bot writes a reset in.

    Built from a naive wall time for **each** instant, never by adding a `timedelta` to another:
    `astimezone()` on a naive time applies that date's own offset, so a DST change between the
    stop and its reset leaves the expected clock intact in whatever zone the suite runs.
    """
    return datetime(2026, month, day, hour, minute).astimezone()


LOCAL_OBSERVED = _local(9, 29, 9)  # a Tuesday


def _stop(window: str | None, resets_at: datetime | None = None, **kwargs) -> str:
    return render_activity(
        _group(
            _activity(
                ActivityKind.LIMIT_REACHED,
                observed_at=LOCAL_OBSERVED,
                limit=LimitHit(window, resets_at),
                **kwargs,
            )
        ),
        display=DISPLAY,
        open_session=OPEN,
    ).text


@pytest.mark.parametrize(
    ("window", "words"),
    [
        ("5h", "Hit the 5-hour limit"),
        ("week", "Hit the weekly limit"),
        ("month", "Hit the monthly limit"),
        ("day", "Hit the daily limit"),
        ("opus week", "Hit the Opus weekly limit"),
        ("sonnet week", "Hit the Sonnet weekly limit"),
        ("fable week", "Hit the Fable weekly limit"),
        ("2h", "Hit the 2-hour limit"),
        ("3d", "Hit the 3-day limit"),
        ("90m", "Hit the 90-minute limit"),
    ],
)
def test_limit_window_is_named_in_the_headline(window: str, words: str) -> None:
    text = _stop(window)

    assert text.splitlines()[0].startswith(f"⛽ <b>{words}</b> · ")
    assert "usage limit" not in text


@pytest.mark.parametrize("limit", [None, LimitHit(None, None), LimitHit("fortnightly", None)])
def test_limit_window_unknown_keeps_the_window_blind_phrase(limit: LimitHit | None) -> None:
    message = render_activity(
        _group(_activity(ActivityKind.LIMIT_REACHED, limit=limit)),
        display=DISPLAY,
        open_session=OPEN,
    )

    assert message.text.startswith("⛽ <b>Hit a usage limit</b> · ")
    assert "resets" not in message.text


@pytest.mark.parametrize(
    ("resets_at", "clause"),
    [
        ((9, 29, 10, 50), "resets 10:50"),
        ((9, 30, 9, 0), "resets Wed 09:00"),
        ((10, 5, 11, 0), "resets Mon 11:00"),
        ((10, 2, 0, 0), "resets Fri 00:00"),
        ((10, 6, 9, 0), "resets 6 Oct"),
        ((11, 1, 9, 0), "resets 1 Nov"),
    ],
)
def test_limit_window_reset_is_a_clock_a_weekday_or_a_date(
    resets_at: tuple[int, int, int, int], clause: str
) -> None:
    """A clock today, a weekday this week, a date beyond it -- in the host's zone, measured from
    the stop rather than from now, so an amended message never rewrites its own reset."""
    text = _stop("5h", _local(*resets_at))

    head, about = text.splitlines()[:2]
    assert head.startswith("⛽ <b>Hit the 5-hour limit</b> · ")
    assert about == f"{DISPLAY} · {clause}"


def test_limit_window_reset_is_kept_when_only_the_window_is_unknown() -> None:
    text = _stop(None, _local(9, 29, 10, 50))

    head, about = text.splitlines()[:2]
    assert head.startswith("⛽ <b>Hit a usage limit</b> · ")
    assert about == f"{DISPLAY} · resets 10:50"


def test_limit_window_is_named_on_a_grouped_bullet_too() -> None:
    message = render_activity(
        _group(
            _activity(ActivityKind.COMPLETED, detail="done", observed_at=LOCAL_OBSERVED),
            _activity(
                ActivityKind.LIMIT_REACHED,
                observed_at=LOCAL_OBSERVED + timedelta(minutes=1),
                limit=LimitHit("week", _local(9, 30, 9)),
            ),
        ),
        display=DISPLAY,
        open_session=OPEN,
    )

    assert "• ⛽ Hit the weekly limit · resets Wed 09:00" in message.text.splitlines()


def test_limit_window_inferred_stop_is_worded_as_seen_on_its_screen() -> None:
    """A stop read off the pane is a measured sentence, not a guess -- but it is still not
    something the agent reported, and the message says which of the two it is."""
    text = _stop("5h", confidence=ActivityConfidence.INFERRED, detail="You've hit your usage limit")

    assert "Hit the 5-hour limit" in text
    assert notifications._SEEN_ON_SCREEN in text
    assert notifications._HEDGE not in text
    assert "You've hit" not in text, "an inferred observation still carries no words"


def test_limit_window_a_guess_beside_a_screen_stop_keeps_the_guess_hedge() -> None:
    message = render_activity(
        _group(
            _activity(
                ActivityKind.NEEDS_ANSWER,
                confidence=ActivityConfidence.INFERRED,
                observed_at=LOCAL_OBSERVED,
            ),
            _activity(
                ActivityKind.LIMIT_REACHED,
                confidence=ActivityConfidence.INFERRED,
                observed_at=LOCAL_OBSERVED + timedelta(minutes=1),
                limit=LimitHit("5h", None),
            ),
        ),
        display=DISPLAY,
        open_session=OPEN,
    )

    assert message.text.count(notifications._HEDGE) == 1
    assert notifications._SEEN_ON_SCREEN not in message.text


@pytest.mark.parametrize("resets_at", [(9, 29, 9, 0), (9, 29, 8, 0), (9, 28, 12, 0)])
def test_limit_window_reset_already_past_at_the_stop_is_not_said(
    resets_at: tuple[int, int, int, int],
) -> None:
    """A reset at or before the stop is a stale or skewed figure; "resets 28 Sep" on a stop made
    on the 29th would tell the owner to wait for something already behind them."""
    text = _stop("5h", _local(*resets_at))

    assert text.startswith("⛽ <b>Hit the 5-hour limit</b> · ")
    assert "resets" not in text


# Lines later news made obsolete (limit-lifecycle sub-plan 2 Task 1.2) ------------------------


async def test_obsolete_question_is_dropped_on_the_silent_amend_path() -> None:
    """Completed, then a question, then completed again: an amendment, and no question in it."""
    clock = _Clock()
    notifier, view = _notifier(clock)
    await notifier.deliver([_for(SESSION_A, ActivityKind.COMPLETED, "turn 1", clock.moment)])
    clock.advance(60)
    await notifier.deliver(
        [_for(SESSION_A, ActivityKind.NEEDS_ANSWER, "Which file?", clock.moment)]
    )
    assert "Which file?" in _showing(view)
    amended_before = len(view.amended)

    clock.advance(60)
    await notifier.deliver([_for(SESSION_A, ActivityKind.COMPLETED, "turn 2", clock.moment)])

    assert len(view.amended) == amended_before + 1, "a repeat of completed is amended in"
    assert "Which file?" not in _showing(view)
    assert "turn 2" in _showing(view)
    assert _messages(view) == 1


async def test_obsolete_question_is_dropped_on_the_replace_path() -> None:
    """A question, then news of a kind not yet shown: a new message, and no question in it."""
    clock = _Clock()
    notifier, view = _notifier(clock)
    await notifier.deliver(
        [_for(SESSION_A, ActivityKind.NEEDS_ANSWER, "Which file?", clock.moment)]
    )
    sent_before = len(view.sent)

    clock.advance(60)
    await notifier.deliver([_for(SESSION_A, ActivityKind.COMPLETED, "done", clock.moment)])

    assert len(view.sent) == sent_before + 1, "completed is unheard, so it arrives"
    assert "Which file?" not in _showing(view)
    assert _messages(view) == 1


async def test_obsolete_limit_line_is_dropped_by_later_news() -> None:
    clock = _Clock()
    notifier, view = _notifier(clock)
    await notifier.deliver([_for(SESSION_A, ActivityKind.LIMIT_REACHED, None, clock.moment)])
    assert "Hit a usage limit" in _showing(view)

    clock.advance(60)
    await notifier.deliver([_for(SESSION_A, ActivityKind.COMPLETED, "done", clock.moment)])

    assert "usage limit" not in _showing(view)


async def test_obsolete_question_heard_in_the_same_pass_is_neither_sent_nor_owed() -> None:
    """A question and a later finish drained together: the question is already answered, and
    it must not be held for the next pass either, or it would be re-queued forever."""
    clock = _Clock()
    notifier, view = _notifier(clock)
    asked = _for(SESSION_A, ActivityKind.NEEDS_ANSWER, "Which file?", clock.moment)
    finished = _for(SESSION_A, ActivityKind.COMPLETED, "done", clock.moment + timedelta(seconds=5))

    assert await notifier.deliver([asked, finished]) == 1

    assert "Which file?" not in _showing(view)
    assert "done" in _showing(view)
    assert notifier.pending_count() == 0


async def test_obsolete_lines_stay_gone_from_what_the_standing_message_remembers() -> None:
    """The pruned set is what is stored, so the next amendment cannot bring the line back."""
    clock = _Clock()
    notifier, view = _notifier(clock)
    await notifier.deliver(
        [_for(SESSION_A, ActivityKind.NEEDS_ANSWER, "Which file?", clock.moment)]
    )
    clock.advance(60)
    await notifier.deliver([_for(SESSION_A, ActivityKind.COMPLETED, "turn 1", clock.moment)])
    clock.advance(60)
    await notifier.deliver([_for(SESSION_A, ActivityKind.COMPLETED, "turn 2", clock.moment)])

    assert "Which file?" not in _showing(view)
    standing = notifier._recall(SESSION_A)
    assert standing is not None
    assert [activity.kind for activity in standing.activities] == [ActivityKind.COMPLETED]


async def test_obsolete_rule_never_drops_a_late_question_or_owes_it_twice() -> None:
    """A question stamped before what the message already carries is still shown, and alerts.

    Stamps come from different sources -- a hook stamps when the event fires, the pane watch
    when it polls -- so "older than the message" is not proof the question was answered. Only
    a newer *arrival* retires a line. The pass owes nothing afterwards: `merged` drops no
    arrival, so none is re-queued (the Stage 1 gate review's trace)."""
    clock = _Clock()
    notifier, view = _notifier(clock)
    await notifier.deliver(
        [_for(SESSION_A, ActivityKind.COMPLETED, "done", clock.moment + timedelta(minutes=5))]
    )
    sent_before = len(view.sent)

    at = clock.moment
    await notifier.deliver(
        [
            _for(SESSION_A, ActivityKind.OUTPUT_LIMIT, "ceiling", at + timedelta(minutes=2)),
            _for(SESSION_A, ActivityKind.NEEDS_ANSWER, "Which file?", at + timedelta(minutes=3)),
        ]
    )

    assert "Which file?" in _showing(view)
    assert len(view.sent) == sent_before + 1, "an unheard question arrives"
    assert notifier.pending_count() == 0


# A lifted limit stop's line leaves the message (limit-lifecycle sub-plan 2 Task 2.2) -------


def _stop_at(clock: _Clock, seconds: float = 0) -> AgentActivity:
    return _for(
        SESSION_A, ActivityKind.LIMIT_REACHED, None, clock.moment + timedelta(seconds=seconds)
    )


async def test_retire_line_drops_the_limit_line_and_keeps_the_rest() -> None:
    clock = _Clock()
    notifier, view = _notifier(clock)
    stop = _stop_at(clock, 1)
    await notifier.deliver(
        [_for(SESSION_A, ActivityKind.OUTPUT_LIMIT, "ceiling", clock.moment), stop]
    )
    assert "Hit a usage limit" in _showing(view)
    sent = len(view.sent)

    assert await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at
    )

    assert len(view.sent) == sent, "retiring a line is an amendment, never an alert"
    assert "usage limit" not in _showing(view)
    assert "Hit its output ceiling" in _showing(view)
    assert "reply_markup" in view.written[-1], "the Open session button survives the edit"
    standing = notifier._recall(SESSION_A)
    assert standing is not None
    assert [a.kind for a in standing.activities] == [ActivityKind.OUTPUT_LIMIT]


async def test_retire_line_deletes_a_message_it_was_the_only_line_of() -> None:
    clock = _Clock()
    notifier, view = _notifier(clock)
    stop = _stop_at(clock)
    await notifier.deliver([stop])
    message_id = view.ids[-1]

    assert await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at
    )

    assert view.deleted == [message_id]
    assert notifier._recall(SESSION_A) is None


async def test_retire_line_amends_to_lifted_when_the_delete_is_refused() -> None:
    """Past Telegram's 48 hours a bot may not delete its message (DEC-082's fallback)."""
    clock = _Clock()
    notifier, view = _notifier(clock)
    stop = _stop_at(clock)
    await notifier.deliver([stop])
    view.refuse_delete = True

    assert await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at
    )

    assert view.deleted == []
    assert _showing(view).startswith("⛽ <b>Limit lifted</b>")
    assert DISPLAY.split(" · ")[0] in _showing(view)
    assert notifier._recall(SESSION_A) is None, "a lifted message is not this session's news"


async def test_retire_line_with_nothing_to_retire_touches_nothing_and_is_done() -> None:
    """No message, or one without the stop's line (later news retired it): nothing is owed."""
    clock = _Clock()
    notifier, view = _notifier(clock)
    assert await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=clock.moment
    )
    await notifier.deliver([_for(SESSION_A, ActivityKind.COMPLETED, "done", clock.moment)])
    written = len(view.written)

    assert await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=clock.moment
    )

    assert len(view.written) == written
    assert view.deleted == []
    assert notifier._recall(SESSION_A) is not None


async def test_retire_line_leaves_a_newer_stop_s_line_alone() -> None:
    """The lift pass decided about one stop; a newer stop that arrived since is still in force."""
    clock = _Clock()
    notifier, view = _notifier(clock)
    older = _stop_at(clock)
    newer = _stop_at(clock, 600)
    await notifier.deliver([newer])
    written = len(view.written)

    assert await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=older.observed_at
    )

    assert len(view.written) == written
    assert "Hit a usage limit" in _showing(view)


async def test_retire_line_is_not_done_while_the_stop_waits_to_be_sent() -> None:
    """A stop still queued would reach the owner after its lift, with nothing left to retire it."""
    clock = _Clock()
    notifier, view = _notifier(clock)

    async def refused(_bot: object, _arguments: dict[str, object]) -> int:
        raise RuntimeError("Telegram is unreachable")

    view.send_apart = refused  # type: ignore[method-assign]
    stop = _stop_at(clock)
    await notifier.deliver([stop])
    assert notifier.pending_count() == 1

    assert not await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at
    )


async def test_retire_line_waits_for_a_delivery_already_in_flight() -> None:
    """The two write the same standing record; interleaved at an await, one erased the other."""
    import asyncio

    clock = _Clock()
    notifier, view = _notifier(clock)
    stop = _stop_at(clock)
    await notifier.deliver([stop])
    release = asyncio.Event()
    amend = view.amend_apart

    async def slow_amend(bot: object, message_id: int, arguments: dict[str, object]) -> bool:
        await release.wait()
        return await amend(bot, message_id, arguments)

    view.amend_apart = slow_amend  # type: ignore[method-assign]
    clock.advance(60)
    # A repeat of the stop's own kind, newer: amended in silently -- and held mid-amend.
    newer = _stop_at(clock)
    delivering = asyncio.create_task(notifier.deliver([newer]))
    await asyncio.sleep(0)
    retiring = asyncio.create_task(
        notifier.retire_line(SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at)
    )
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(delivering, retiring)

    standing = notifier._recall(SESSION_A)
    assert view.deleted == [], "the older stop's retirement deleted the newer stop's message"
    assert standing is not None, "the newer stop's message was taken for the older one's"
    assert [a.observed_at for a in standing.activities] == [newer.observed_at]
    assert "Hit a usage limit" in _showing(view)


async def test_retire_line_without_a_bot_raises_so_the_lift_is_tried_again() -> None:
    clock = _Clock()
    notifier, _view = _notifier(clock)
    stop = _stop_at(clock)
    await notifier.deliver([stop])
    notifier._bot = None

    with pytest.raises(RuntimeError):
        await notifier.retire_line(
            SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at
        )


async def test_retire_line_refuses_a_kind_a_lift_never_retires() -> None:
    clock = _Clock()
    notifier, _view = _notifier(clock)

    with pytest.raises(ValueError):
        await notifier.retire_line(SESSION_A, ActivityKind.COMPLETED, observed_at=clock.moment)


async def test_retire_line_takes_an_older_stop_s_line_with_it() -> None:
    """The standing message can lag the record: a second stop that never reached the chat is
    what the lift was decided about, and the first stop's line is just as over (gate review)."""
    clock = _Clock()
    notifier, view = _notifier(clock)
    first = _stop_at(clock)
    await notifier.deliver([first])
    message_id = view.ids[-1]

    assert await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=first.observed_at + timedelta(hours=1)
    )

    assert view.deleted == [message_id]
    assert notifier._recall(SESSION_A) is None


async def test_retire_line_is_not_done_while_an_older_stop_waits_to_be_sent() -> None:
    clock = _Clock()
    notifier, view = _notifier(clock)

    async def refused(_bot: object, _arguments: dict[str, object]) -> int:
        raise RuntimeError("Telegram is unreachable")

    view.send_apart = refused  # type: ignore[method-assign]
    first = _stop_at(clock)
    await notifier.deliver([first])

    assert not await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=first.observed_at + timedelta(hours=1)
    )


async def test_retire_line_spends_no_request_on_a_held_chat() -> None:
    clock = _Clock()
    flood = FloodGate()
    notifier, view = _notifier(clock, flood=flood)
    stop = _stop_at(clock)
    await notifier.deliver([stop])
    written = len(view.written)
    flood.hold_off(600)

    assert not await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at
    )
    assert len(view.written) == written
    assert view.deleted == []


async def test_retire_line_records_a_refusal_that_says_when_to_come_back() -> None:
    clock = _Clock()
    flood = FloodGate()
    notifier, view = _notifier(clock, flood=flood)
    stop = _stop_at(clock)
    await notifier.deliver([stop])

    async def refuse(_bot: object, _message_id: int) -> bool:
        raise RetryAfter(900)

    view.discard = refuse  # type: ignore[method-assign]

    assert not await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at
    )
    assert flood.held()
    assert notifier._recall(SESSION_A) is not None, "nothing was retired, so nothing is forgotten"


# A lift whose nudge was not sent amends the line instead (limit-lifecycle sub-plan 2 Task 3.3)


async def test_not_resumed_note_amends_the_only_line_rather_than_deleting_it() -> None:
    from remote_agents.application.limit_resume import NUDGE

    clock = _Clock()
    notifier, view = _notifier(clock)
    stop = _stop_at(clock)
    await notifier.deliver([stop])
    sent = len(view.sent)

    assert await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at, note="dialog"
    )

    assert view.deleted == [], "the owner must still see that nothing was sent"
    assert len(view.sent) == sent, "an amendment, never an alert"
    said = _showing(view)
    assert said.startswith("⛽ <b>Limit lifted</b>"), said
    assert f"didn't send “{NUDGE}”" in said and "a dialog was open" in said, said
    assert "reply_markup" in view.written[-1]
    assert notifier._recall(SESSION_A) is None, "the next report starts a new message"


async def test_not_resumed_note_is_appended_below_the_lines_that_stay() -> None:
    clock = _Clock()
    notifier, view = _notifier(clock)
    stop = _stop_at(clock, 1)
    await notifier.deliver(
        [_for(SESSION_A, ActivityKind.OUTPUT_LIMIT, "ceiling", clock.moment), stop]
    )

    assert await notifier.retire_line(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at, note="busy"
    )

    said = _showing(view)
    assert "Hit its output ceiling" in said
    assert "Hit a usage limit" not in said
    assert "Limit lifted" in said and "stayed busy" in said, said
    standing = notifier._recall(SESSION_A)
    assert standing is not None
    assert [a.kind for a in standing.activities] == [ActivityKind.OUTPUT_LIMIT]


async def test_every_not_resumed_reason_reads_differently_and_no_key_leaks() -> None:
    from remote_agents.application.limit_resume import NotResumed

    shown: dict[str, str] = {}
    for reason in NotResumed:
        clock = _Clock()
        notifier, view = _notifier(clock)
        stop = _stop_at(clock)
        await notifier.deliver([stop])
        await notifier.retire_line(
            SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at, note=reason.value
        )
        shown[reason.value] = _showing(view).split("\n", 1)[0]

    assert len(set(shown.values())) == len(NotResumed), shown
    assert not any("not_resumed" in line or "_" in line for line in shown.values()), shown


async def test_line_settled_is_false_while_the_stop_waits_to_be_sent_or_the_chat_is_held() -> None:
    clock = _Clock()
    flood = FloodGate()
    notifier, view = _notifier(clock, flood=flood)
    stop = _stop_at(clock)
    await notifier.deliver([stop])

    assert await notifier.line_settled(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at
    )
    flood.hold_off(600)
    assert not await notifier.line_settled(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at
    )


async def test_line_settled_is_false_for_a_stop_still_queued() -> None:
    clock = _Clock()
    notifier, view = _notifier(clock)

    async def refused(_bot: object, _arguments: dict[str, object]) -> int:
        raise RuntimeError("Telegram is unreachable")

    view.send_apart = refused  # type: ignore[method-assign]
    stop = _stop_at(clock)
    await notifier.deliver([stop])

    assert not await notifier.line_settled(
        SESSION_A, ActivityKind.LIMIT_REACHED, observed_at=stop.observed_at
    )
