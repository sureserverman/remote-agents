"""The permission ask on a "needs your input" notice: when it is read, drawn, sent and answered."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from bot_goldens import keys
from telegram.error import RetryAfter, TimedOut

from remote_agents.adapters.telegram.ask_notice import (
    ANSWER_ON_THE_PAGE,
    IN_THE_PANE,
    NO_LONGER_WAITING,
    NOT_ANSWERED,
    request_markup,
)
from remote_agents.adapters.telegram.callbacks import CallbackStateStore
from remote_agents.adapters.telegram.labels import unmarked
from remote_agents.adapters.telegram.notifications import ActivityNotifier
from remote_agents.adapters.telegram.presenters import MAX_TELEGRAM_TEXT_UNITS
from remote_agents.application.ask_answers import AskOutcome, AskReading
from remote_agents.application.ask_text import PERMISSION_TOO_LONG
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_activity import ActivityConfidence, ActivityKind, AgentActivity
from remote_agents.ports.agent_control import (
    FormField,
    FormOption,
    PendingForm,
    PendingPermission,
    PermissionAnswer,
)

SESSION = SessionId.new()
ASK = PendingPermission("r1", "shell", ("in /work", "rm -rf build"), (), "g1")
NEXT = replace(ASK, request_id="r2", generation="g2")
NOTHING = AskReading(None)
UNREADABLE = AskReading(None, readable=False)


def _reported(kind: ActivityKind, detail: str | None, at: datetime) -> AgentActivity:
    return AgentActivity(str(SESSION), kind, detail, at, ActivityConfidence.REPORTED)


class _Asks:
    def __init__(self, reading: AskReading, outcome: AskOutcome = AskOutcome.ANSWERED) -> None:
        self.reading = reading
        self.outcome = outcome
        self.looks = 0
        self.answers: list[tuple[PendingPermission, PermissionAnswer]] = []
        self.failure: Exception | None = None
        self.gate: asyncio.Event | None = None
        self.slow: asyncio.Event | None = None

    async def waiting_ask(self, session_id: SessionId) -> AskReading:
        assert session_id == SESSION
        self.looks += 1
        reading = self.reading
        if self.slow is not None:
            await self.slow.wait()
            return reading
        if self.failure is not None:
            raise self.failure
        return self.reading

    async def answer_ask(self, session_id, expected, answer) -> AskOutcome:
        assert session_id == SESSION
        self.answers.append((expected, answer))
        if self.failure is not None:
            raise self.failure
        if self.outcome is AskOutcome.ANSWERED:
            self.reading = NOTHING
        if self.gate is not None:
            await self.gate.wait()
        return self.outcome


class _View:
    chat_id = 11

    def __init__(self) -> None:
        self.shown: dict[int, dict] = {}
        self.sent = 0
        self.edits = 0
        self.tries = 0
        self.gate: asyncio.Event | None = None
        self.refuse: Exception | None = None

    async def send_apart(self, _bot, arguments) -> int:
        self.sent += 1
        self.shown[self.sent] = dict(arguments)
        return self.sent

    async def amend_apart(self, _bot, message_id, arguments) -> bool:
        self.tries += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.refuse is not None:
            raise self.refuse
        self.edits += 1
        self.shown[message_id] = dict(arguments)
        return True

    async def retire_notice(self, _bot, message_id) -> bool:
        self.shown.pop(message_id, None)
        return True

    async def sweep_cleanup(self, _bot) -> None:
        return None

    discard = retire_notice


class _Bot:
    def __init__(self, view: _View) -> None:
        self._view = view
        self.refuse = False

    async def edit_message_reply_markup(self, *, message_id, reply_markup, **_chat) -> None:
        if self.refuse:
            raise TimedOut
        self._view.shown[message_id]["reply_markup"] = reply_markup


class _Chat:
    def __init__(self, asks: _Asks | None, *, standing=None, callbacks=None) -> None:
        self.asks = asks
        self.now = datetime(2026, 12, 23, tzinfo=UTC)
        self.view = _View()
        self.callbacks = callbacks or CallbackStateStore()

        async def display(_session_id: str) -> str:
            return "demo"

        self.notifier = ActivityNotifier(
            view=self.view,
            callbacks=self.callbacks,
            owner_user_id=7,
            display=display,
            now=lambda: self.now,
            asks=asks,
            **({} if standing is None else {"standing": standing}),
        )
        self.bot = _Bot(self.view)
        self.notifier.attach(self.bot)

    async def report(self, kind=ActivityKind.NEEDS_ANSWER, detail: str | None = None) -> None:
        self.now += timedelta(seconds=1)
        await self.notifier.deliver([_reported(kind, detail, self.now)])

    async def look(self, reading: AskReading | None = None, seconds: float = 60) -> None:
        assert self.asks is not None
        if reading is not None:
            self.asks.reading = reading
        self.now += timedelta(seconds=seconds)
        await self.notifier.refresh_asks()

    @property
    def text(self) -> str:
        (message,) = self.view.shown.values()
        return message["text"]

    @property
    def buttons(self) -> dict[str, str]:
        (message,) = self.view.shown.values()
        rows = message["reply_markup"].inline_keyboard if message.get("reply_markup") else ()
        return {
            unmarked(button.text.strip(" \u2800")): button.callback_data
            for row in rows
            for button in row
        }

    def answers(self) -> list[str]:
        return [label for label in self.buttons if label in ("Allow once", "Deny")]

    async def press(self, label: str) -> str | None:
        return await self.press_token(self.buttons[label])

    async def press_token(self, token: str) -> str | None:
        taken = self.notifier.take_ask(str(SESSION), token)
        if isinstance(taken, str):
            return taken
        await self.notifier.answer_ask(str(SESSION), *taken)
        return None


async def _asked(outcome: AskOutcome = AskOutcome.ANSWERED) -> _Chat:
    chat = _Chat(_Asks(AskReading(ASK), outcome))
    await chat.report()
    return chat


async def test_the_notice_shows_the_whole_request_with_allow_and_deny() -> None:
    chat = await _asked()

    assert chat.text.startswith("🛡️ <b>Permission request</b> · ")
    assert "\ndemo · shell\n<pre>in /work\nrm -rf build</pre>" in chat.text
    (message,) = chat.view.shown.values()
    drawn = keys(message["reply_markup"].inline_keyboard)
    assert drawn == ["✅ Allow once {success} | 🚫 Deny", "↗ Open session"]
    assert chat.answers() == ["Allow once", "Deny"]
    assert len(chat.buttons) == 3, "and the button that opens the session"
    assert chat.view.sent == 1


@pytest.mark.parametrize(
    ("label", "answer"), (("Allow once", PermissionAnswer.ONCE), ("Deny", PermissionAnswer.REJECT))
)
async def test_a_press_answers_the_ask_it_was_drawn_for_and_says_so(label, answer) -> None:
    chat = await _asked()

    assert await chat.press(label) is None

    assert chat.asks.answers == [(ASK, answer)]
    assert f"✅ Answered: {label}" in chat.text
    assert chat.answers() == []
    assert len(chat.buttons) == 1, "the session can still be opened"


async def test_a_second_press_is_dropped_whichever_button_it_is() -> None:
    chat = await _asked()
    allow, deny = chat.buttons["Allow once"], chat.buttons["Deny"]
    await chat.press_token(allow)

    assert await chat.press_token(allow) == ""
    assert await chat.press_token(deny) == ""
    assert len(chat.asks.answers) == 1


async def test_a_look_during_the_answer_does_not_say_the_pane_answered() -> None:
    chat = await _asked()
    chat.asks.gate = asyncio.Event()
    pressing = asyncio.create_task(chat.press("Allow once"))
    await asyncio.sleep(0)
    await chat.look()
    assert IN_THE_PANE not in chat.text

    chat.asks.gate.set()
    await pressing
    assert "✅ Answered: Allow once" in chat.text and IN_THE_PANE not in chat.text


async def test_an_ask_answered_in_its_pane_loses_its_buttons_and_says_so() -> None:
    chat = await _asked()
    old = chat.buttons["Allow once"]
    await chat.look(NOTHING)

    assert IN_THE_PANE in chat.text
    assert chat.answers() == []
    assert await chat.press_token(old) == NO_LONGER_WAITING
    assert chat.asks.answers == []


async def test_an_ask_only_out_of_sight_gets_its_buttons_back() -> None:
    chat = await _asked()
    await chat.look(NOTHING)
    await chat.look(AskReading(ASK))

    assert IN_THE_PANE not in chat.text
    assert chat.answers() == ["Allow once", "Deny"]


@pytest.mark.parametrize(
    "found",
    (UNREADABLE, AskReading(replace(ASK, resources=()))),
    ids=("unreadable", "its card out of sight"),
)
async def test_an_unreadable_moment_changes_nothing(found) -> None:
    chat = await _asked()
    before, edits = chat.buttons, chat.view.edits
    await chat.look(found)

    assert chat.buttons == before and chat.view.edits == edits


async def test_a_newer_ask_is_shown_at_once_and_the_old_button_answers_neither() -> None:
    chat = await _asked()
    old = chat.buttons["Allow once"]
    await chat.look(AskReading(NEXT))

    assert chat.answers() == ["Allow once", "Deny"]
    assert await chat.press_token(old) == NO_LONGER_WAITING
    assert chat.asks.answers == []
    await chat.press("Deny")
    assert chat.asks.answers == [(NEXT, PermissionAnswer.REJECT)]


@pytest.mark.parametrize("words", (("a", "a"), ("a", "b"), (None, None)), ids=str)
@pytest.mark.parametrize("looked_first", (True, False))
async def test_a_newer_ask_reaches_the_phone_once(words, looked_first) -> None:
    """Whichever comes first: the look that finds it, or the agent's report of it."""
    chat = _Chat(_Asks(AskReading(ASK)))
    await chat.report(detail=words[0])
    chat.asks.reading = AskReading(NEXT)
    if looked_first:
        await chat.look()
        assert chat.view.sent == 1, "a look only edits"
    await chat.report(detail=words[1])
    await chat.look()

    assert chat.view.sent == 2
    assert chat.answers() == ["Allow once", "Deny"]


async def test_an_ask_answered_before_its_report_got_here_is_no_news() -> None:
    chat = _Chat(_Asks(AskReading(ASK)))
    await chat.report(detail="a")
    reported = chat.now + timedelta(seconds=10)
    await chat.look(AskReading(NEXT))
    await chat.press("Allow once")
    await chat.notifier.deliver([_reported(ActivityKind.NEEDS_ANSWER, "b", reported)])

    assert chat.view.sent == 1
    assert "✅ Answered: Allow once" in chat.text

    chat.asks.reading = UNREADABLE
    await chat.report(detail="c")
    assert chat.view.sent == 2, "a later question is news, whatever the look could tell"


@pytest.mark.parametrize("ending", ("in the pane", "from the phone"))
@pytest.mark.parametrize("looked", (True, False))
async def test_a_question_not_answered_from_here_is_news_after_one_that_was(ending, looked) -> None:
    """A choice, a plan, a file edit: nothing can be read for it, and the agent waits all the
    same. It must ring, and must not stand above the settled ask as if that were its text."""
    chat = await _asked()
    if ending == "from the phone":
        await chat.press("Allow once")
    chat.asks.reading = NOTHING
    chat.now += timedelta(seconds=20)
    reported = chat.now
    if looked:
        await chat.look(seconds=5)
    await chat.notifier.deliver([_reported(ActivityKind.NEEDS_ANSWER, "Which colour?", reported)])
    await chat.look()

    assert chat.view.sent == 2
    assert "Which colour?" in chat.text and "rm -rf build" not in chat.text


@pytest.mark.parametrize("found", (AskReading(None, readable=False), NOTHING), ids=("cut", "none"))
@pytest.mark.parametrize("looked", (True, False))
async def test_a_question_that_cannot_be_read_does_not_carry_the_last_ones_words(
    found, looked
) -> None:
    """Grok asks for a command, is answered in the pane, and asks for a file edit."""
    chat = await _asked()
    if looked:
        await chat.look(NOTHING)
    chat.asks.reading = found
    await chat.report()
    await chat.look()

    assert chat.view.sent == 2
    assert "rm -rf build" not in chat.text and chat.answers() == []


async def test_a_settled_ask_the_agent_still_waits_on_stays_settled() -> None:
    chat = await _asked(AskOutcome.NOT_SENT)
    await chat.press("Allow once")
    said = chat.text
    await chat.report(detail="the same one, seen in the title")
    await chat.look()

    assert "rm -rf build" in said and "rm -rf build" in chat.text and chat.answers() == []


async def test_a_question_reported_before_the_press_on_another_is_still_news() -> None:
    """Two at once: the owner allows one, and the other cannot be answered from here."""
    chat = await _asked()
    chat.now += timedelta(seconds=20)
    reported = chat.now
    chat.now += timedelta(seconds=5)
    await chat.press("Allow once")
    await chat.notifier.deliver([_reported(ActivityKind.NEEDS_ANSWER, "Which colour?", reported)])

    assert chat.view.sent == 2


async def test_only_a_press_makes_a_late_report_no_news() -> None:
    """An ask was read and went away by itself. The report may be about another question."""
    chat = _Chat(_Asks(NOTHING))
    await chat.report(detail="Which colour?")
    chat.now += timedelta(seconds=20)
    reported = chat.now
    await chat.look(AskReading(ASK))
    await chat.look(NOTHING)
    await chat.notifier.deliver([_reported(ActivityKind.NEEDS_ANSWER, "Which size?", reported)])

    assert chat.view.sent == 2


@pytest.mark.parametrize("found", (NOTHING, AskReading(NEXT)), ids=("unread", "read"))
async def test_a_question_that_comes_while_a_press_is_on_its_way_is_not_shown_as_the_last(
    found,
) -> None:
    chat = await _asked()
    chat.now += timedelta(minutes=20)
    chat.asks.gate = asyncio.Event()
    press = asyncio.create_task(chat.press("Allow once"))
    await asyncio.sleep(0.01)
    chat.asks.reading = found
    await chat.report(detail="Which colour?")
    assert chat.view.sent == 2 and "rm -rf build" not in chat.text
    chat.asks.gate.set()
    await press
    assert "✅ Answered: Allow once" not in chat.text

    await chat.look(AskReading(NEXT), seconds=5)
    assert chat.answers() == ["Allow once", "Deny"], "an old ask's slow looks are not the new one's"


async def test_the_late_report_of_an_ask_being_answered_keeps_it() -> None:
    chat = _Chat(_Asks(NOTHING))
    await chat.report(detail="Which colour?")
    chat.now += timedelta(seconds=20)
    reported = chat.now
    await chat.look(AskReading(ASK))
    chat.asks.gate = asyncio.Event()
    press = asyncio.create_task(chat.press("Allow once"))
    await asyncio.sleep(0.01)
    await chat.notifier.deliver([_reported(ActivityKind.NEEDS_ANSWER, "rm", reported)])
    chat.asks.gate.set()
    await press
    await chat.look()

    assert "rm -rf build" in chat.text and "✅ Answered: Allow once" in chat.text


async def test_a_request_that_does_not_say_what_it_is_has_no_buttons() -> None:
    chat = _Chat(_Asks(AskReading(replace(ASK, action=None))))
    await chat.report()

    assert PERMISSION_TOO_LONG in chat.text and chat.answers() == []


async def test_a_slow_look_does_not_undo_a_later_one() -> None:
    chat = await _asked()
    chat.asks.slow = asyncio.Event()
    slow = asyncio.create_task(chat.look())
    await asyncio.sleep(0.01)
    chat.asks.slow, held = None, chat.asks.slow
    await chat.look(AskReading(NEXT))
    held.set()
    await slow
    await chat.press("Allow once")

    assert chat.asks.answers == [(NEXT, PermissionAnswer.ONCE)]


async def test_a_failed_redraw_is_tried_again_a_minute_later_not_at_every_pass() -> None:
    chat = await _asked()
    chat.view.refuse = TimedOut()
    tries = chat.view.tries
    chat.asks.reading = NOTHING
    for _ in range(24):  # two minutes of the watch's passes
        await chat.look(seconds=5)
    assert 1 <= chat.view.tries - tries <= 3

    chat.view.refuse = None
    await chat.look()
    assert IN_THE_PANE in chat.text and chat.view.sent == 1


async def test_an_answer_settled_during_a_redraw_is_still_drawn() -> None:
    chat = await _asked()
    chat.asks.reading = AskReading(NEXT)
    chat.view.gate = asyncio.Event()
    drawing = asyncio.create_task(chat.look())
    await asyncio.sleep(0.01)
    chat.notifier.ask_told(str(SESSION), NEXT, "Answered: Deny.", True)
    chat.view.gate.set()
    await drawing
    await chat.look()

    assert "✅ Answered: Deny" in chat.text and chat.answers() == []


async def test_an_answer_that_fails_is_said_to_be_unconfirmed() -> None:
    chat = await _asked()
    chat.asks.failure = RuntimeError("rm -rf build")
    await chat.press("Allow once")

    assert NOT_ANSWERED[AskOutcome.UNCONFIRMED] in chat.text and chat.answers() == []


async def test_a_look_that_fails_does_not_hold_the_notice_back(caplog) -> None:
    chat = _Chat(_Asks(AskReading(ASK)))
    chat.asks.failure = RuntimeError("rm -rf build")
    await chat.report(detail="May I?")
    assert "May I?" in chat.text and chat.answers() == []
    assert "rm -rf build" not in caplog.text

    chat.asks.failure = None
    await chat.look()
    assert chat.answers() == ["Allow once", "Deny"]


async def test_the_open_button_minted_late_does_not_cost_the_answers() -> None:
    chat = _Chat(_Asks(AskReading(ASK)))
    chat.bot.refuse = True
    await chat.report(detail="a")
    assert chat.answers() == ["Allow once", "Deny"] and len(chat.buttons) == 2
    chat.bot.refuse = False
    await chat.report(detail="a")
    await chat.look()

    assert len(chat.buttons) == 3 and chat.answers() == ["Allow once", "Deny"]


@pytest.mark.parametrize("outcome", [one for one in AskOutcome if one is not AskOutcome.ANSWERED])
async def test_a_press_that_did_not_answer_says_what_came_of_it(outcome) -> None:
    chat = await _asked(outcome)
    await chat.press("Allow once")

    assert NOT_ANSWERED[outcome] in chat.text
    assert "Answered:" not in chat.text
    # Only an agent that was not reached can be asked again: the ask still waits, unclaimed.
    assert chat.answers() == (["Allow once", "Deny"] if outcome is AskOutcome.UNREACHABLE else [])


async def test_an_answer_given_on_the_session_page_is_not_called_the_panes() -> None:
    chat = await _asked()
    await chat.look(NOTHING)
    chat.notifier.ask_told(str(SESSION), ASK, "Answered: Always allow.", True)
    await chat.look()

    assert "✅ Answered: Always allow" in chat.text and IN_THE_PANE not in chat.text


@pytest.mark.parametrize(
    "told",
    (
        {"resources": ("x" * 1501,)},
        {"resources": ("a\x1b[2Jb",)},
        {"resources": ("&" * 700,)},
        {"action": "a\u202eb"},
        {"action": "Shell\nAnswered: Allow."},
    ),
    ids=("too long", "a hidden byte", "too long once escaped", "a hidden name", "a forged line"),
)
async def test_a_request_that_cannot_be_shown_whole_has_no_buttons(told) -> None:
    ask = replace(ASK, **told)
    assert request_markup(ask) is None
    chat = _Chat(_Asks(AskReading(ask)))
    await chat.report()

    assert PERMISSION_TOO_LONG in chat.text
    assert chat.answers() == []


async def test_the_longest_request_beside_the_longest_words_fits_one_message() -> None:
    chat = _Chat(_Asks(AskReading(replace(ASK, resources=("w" * 1500,)))))
    await chat.report(ActivityKind.COMPLETED, "&" * 6000)
    await chat.report(detail="<" * 6000)

    assert "w" * 1500 in chat.text
    assert len(chat.text.encode("utf-16-le")) // 2 <= MAX_TELEGRAM_TEXT_UNITS
    assert chat.answers() == ["Allow once", "Deny"]


@pytest.mark.parametrize("asks", (None, _Asks(NOTHING)), ids=("no control", "no ask"))
async def test_a_question_that_is_no_permission_reads_as_it_did(asks) -> None:
    chat = _Chat(asks)
    await chat.report(detail="Which file?")

    assert "Permission request" not in chat.text
    assert len(chat.buttons) == 1


async def test_other_news_is_never_read_for_an_ask() -> None:
    chat = _Chat(_Asks(AskReading(ASK)))
    await chat.report(ActivityKind.COMPLETED)
    await chat.look()

    assert chat.asks.looks == 0
    assert chat.answers() == []


async def test_a_restarted_service_redraws_the_notice_with_buttons_that_work() -> None:
    before = await _asked()
    stale = before.buttons["Allow once"]
    after = _Chat(
        _Asks(AskReading(ASK)),
        standing=before.notifier._standing,  # noqa: SLF001
        callbacks=before.callbacks,
    )
    after.view.shown, after.view.sent = before.view.shown, before.view.sent
    assert await after.press_token(stale) not in (None, "")
    await after.look()

    assert after.view.sent == 1, "a restart is not news"
    assert await after.press_token(stale) == NO_LONGER_WAITING
    await after.press("Allow once")
    assert after.asks.answers == [(ASK, PermissionAnswer.ONCE)]


async def test_a_waiting_ask_is_looked_at_less_often_as_it_ages() -> None:
    chat = await _asked()
    chat.asks.looks = 0
    for _ in range(720):  # an hour of the watch's five-second passes
        await chat.look(seconds=5)

    assert 60 <= chat.asks.looks <= 100
    assert chat.view.edits == 1, "nothing changed, so nothing was drawn"


async def test_a_flood_refusal_holds_the_chat_and_the_redraw_is_still_owed(monkeypatch) -> None:
    chat = await _asked()
    chat.view.refuse = RetryAfter(30)
    await chat.look(NOTHING)
    chat.view.refuse = None
    edits = chat.view.edits
    await chat.look()
    assert chat.view.edits == edits, "no request inside the hold"

    monkeypatch.setattr(chat.notifier._flood, "held", lambda: False)  # noqa: SLF001
    await chat.look()
    assert IN_THE_PANE in chat.text and chat.answers() == []


async def test_later_news_takes_the_ask_and_its_buttons_away() -> None:
    chat = await _asked()
    old = chat.buttons["Allow once"]
    chat.asks.reading = NOTHING
    await chat.report(ActivityKind.COMPLETED, "Done.")
    await chat.look()

    assert "Permission request" not in chat.text and chat.answers() == []
    assert await chat.press_token(old) not in (None, "")
    assert chat.asks.answers == []


async def test_the_answers_are_drawn_only_on_the_message_they_were_minted_for() -> None:
    chat = await _asked()
    (message_id,) = chat.view.shown
    book = chat.notifier._asks  # noqa: SLF001

    assert [len(row) for row in book.view(str(SESSION), message_id).rows] == [2]
    assert book.view(str(SESSION), message_id + 1).rows == ()


HELPER_ASK = replace(ASK, asker="0123456789abcdef")


async def test_a_helpers_ask_says_who_asks_and_the_wait_on_the_notice() -> None:
    from remote_agents.application.ask_text import HELPER_ASK_NOTE

    chat = _Chat(_Asks(AskReading(HELPER_ASK)))
    await chat.report()

    assert HELPER_ASK_NOTE in chat.text
    assert chat.answers() == ["Allow once", "Deny"]


async def test_when_a_helpers_wait_ends_the_notice_loses_its_buttons_and_says_the_pane() -> None:
    from remote_agents.application.ask_text import HELPER_IN_THE_PANE

    chat = _Chat(_Asks(AskReading(HELPER_ASK)))
    await chat.report()
    allowed = chat.buttons["Allow once"]
    await chat.look(NOTHING)

    assert HELPER_IN_THE_PANE in chat.text
    assert chat.answers() == []
    assert await chat.press_token(allowed) == NO_LONGER_WAITING


QUESTION = PendingForm(
    "f1", "Question", (FormField("q", "string", None, "Which <one>?", (FormOption("a", "a"),)),)
)
WONDERS = AskReading(None, question=QUESTION)


async def test_a_question_is_named_and_says_when_it_is_over() -> None:
    chat = _Chat(_Asks(WONDERS))
    await chat.report()
    assert "Which &lt;one&gt;?" in chat.text and "Open the session to answer it." in chat.text
    assert chat.answers() == []
    await chat.look(UNREADABLE)
    assert "Which &lt;one&gt;?" in chat.text and "Answered" not in chat.text
    await chat.look(NOTHING)
    assert "Answered, or no longer waiting." in chat.text


@pytest.mark.parametrize("after", (NOTHING, UNREADABLE), ids=("nothing readable", "unreadable"))
async def test_an_old_question_does_not_stand_under_a_new_report(after) -> None:
    """The agent asks something this version leaves to the pane."""
    chat = _Chat(_Asks(WONDERS))
    await chat.report()
    await chat.look(NOTHING)
    chat.asks.reading = after
    await chat.report(detail="something else")
    assert ANSWER_ON_THE_PAGE not in chat.text and "one&gt;" not in chat.text


async def test_a_permission_and_a_question_follow_each_other() -> None:
    chat = _Chat(_Asks(AskReading(ASK)))
    await chat.report()
    chat.asks.reading = WONDERS
    await chat.report()
    assert "Which &lt;one&gt;?" in chat.text and "rm -rf" not in chat.text
    assert chat.answers() == []
    chat.asks.reading = AskReading(NEXT)
    await chat.report()
    assert "rm -rf build" in chat.text and "one&gt;" not in chat.text
    assert chat.answers() == ["Allow once", "Deny"]


async def test_a_wait_that_was_guessed_and_not_read_is_still_called_a_guess() -> None:
    chat = _Chat(_Asks(WONDERS))

    async def guessed() -> None:
        chat.now += timedelta(seconds=1)
        guess = AgentActivity(
            str(SESSION), ActivityKind.NEEDS_ANSWER, None, chat.now, ActivityConfidence.INFERRED
        )
        await chat.notifier.deliver([guess])

    await guessed()
    assert "guess" not in chat.text
    await chat.look(NOTHING)
    assert "guess" in chat.text
