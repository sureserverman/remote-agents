"""The permission ask on the "needs your input" notice: what it says, and its two buttons.

`ActivityNotifier` owns the message and the lock; this holds what each session's message shows of
its ask. Nothing here is stored: a restarted service reads the asks again and redraws the message,
so a button from before the restart belongs to no ask and answers none.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html import escape
from typing import Protocol

from remote_agents.adapters.telegram.presenters import Button, _utf16_units
from remote_agents.application.ask_answers import (
    AskOutcome,
    AskReading,
    out_of_sight,
    shown_whole,
)
from remote_agents.application.ask_text import (
    HELPER_ASK_NOTE,
    HELPER_IN_THE_PANE,
    PERMISSION_GONE,
    PERMISSION_TOO_LONG,
    PERMISSION_UNCONFIRMED,
    PERMISSION_UNREACHABLE,
    ask_words,
    whole_request,
)
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import PendingForm, PendingPermission, PermissionAnswer
from remote_agents.ports.callback_state import CallbackStatePort

_LOG = logging.getLogger(__name__)

ALLOW_LABEL = "Allow"
DENY_LABEL = "Deny"

#: The notice's own answers. Not `session.ask.*`, which the session page draws: a press here must
#: not make the notice the chat's one screen.
NOTICE_ANSWERS = {
    "session.notice.allow": PermissionAnswer.ONCE,
    "session.notice.deny": PermissionAnswer.REJECT,
}
_LABELS = {PermissionAnswer.ONCE: ALLOW_LABEL, PermissionAnswer.REJECT: DENY_LABEL}

NO_LONGER_WAITING = PERMISSION_GONE
#: An ask that is not there any more, without a press here. An interrupted turn ends its ask too,
#: and a hook that stopped waiting leaves the question open in the pane.
IN_THE_PANE = "Answered in the pane, or no longer waiting here."
QUESTION_OVER = "Answered, or no longer waiting."
ANSWER_ON_THE_PAGE = "Open the session to answer it."
#: What a press that did not answer is told, on this notice and on the session page.
NOT_ANSWERED = {
    AskOutcome.GONE: NO_LONGER_WAITING,
    AskOutcome.REPEATED: "An answer to this was already sent. Nothing more was sent.",
    AskOutcome.UNREACHABLE: PERMISSION_UNREACHABLE,
    AskOutcome.NOT_SENT: "The answer did not reach the agent. Answer it in the pane.",
    AskOutcome.UNCONFIRMED: PERMISSION_UNCONFIRMED,
    AskOutcome.REFUSED: PERMISSION_TOO_LONG,
}

#: What the request may take of a message, once escaped. The rest is the notice's own words.
_REQUEST_UNITS = 2800

#: How soon a waiting ask is looked at again: at once while it is new, and a minute apart in the
#: end. A look at Codex's opens a connection, and an ask can wait all night.
_SOONEST = timedelta(seconds=5)
_LATEST = timedelta(seconds=60)

REQUEST_TITLE = "Permission request"
_ACTION_LIMIT = 80


def request_markup(ask: PendingPermission) -> str | None:
    """The whole request as Telegram markup: what kind of action it is, and all of its text. None
    when a message cannot hold it."""
    action = whole_request((ask.action or "",), _ACTION_LIMIT)
    shown = shown_whole(ask)
    if shown is None or action is None or "\n" in action:
        return None
    markup = f"<b>{REQUEST_TITLE}: {escape(action)}</b>\n<pre>{escape(shown)}</pre>"
    if ask.asker is not None:
        markup += f"\n<i>{escape(HELPER_ASK_NOTE)}</i>"
    return markup if _utf16_units(markup) <= _REQUEST_UNITS else None


def unanswerable_markup(ask: PendingPermission) -> str:
    """A request that is not answered from here: as much of it as can be shown, and where to go."""
    words = ask_words(ask)
    action = whole_request((ask.action or "",), _ACTION_LIMIT)
    if words is not None and not words.whole and action is not None and "\n" not in action:
        markup = f"<b>{REQUEST_TITLE}: {escape(action)}</b>\n<pre>{escape(words.text)}</pre>"
        if _utf16_units(markup) <= _REQUEST_UNITS:
            return f"{markup}\n{PERMISSION_TOO_LONG}"
    return f"<b>{REQUEST_TITLE}</b>\n{PERMISSION_TOO_LONG}"


def question_markup(form: PendingForm) -> str:
    """The agent's own question, its first when it asks several. It is answered on the page."""
    count = len(form.fields)
    title = "Question" if count < 2 else f"Question 1 of {count}"
    markup = f"<b>{title}</b>\n{escape(form.question or '')}\n{ANSWER_ON_THE_PAGE}"
    if _utf16_units(markup) <= _REQUEST_UNITS:
        return markup
    return f"<b>{title}</b>\n{ANSWER_ON_THE_PAGE}"


class Asks(Protocol):
    async def waiting_ask(self, session_id: SessionId) -> AskReading: ...

    async def answer_ask(
        self, session_id: SessionId, expected: PendingPermission, answer: PermissionAnswer
    ) -> AskOutcome: ...


@dataclass(frozen=True, slots=True)
class AskView:
    """What a session's notice shows of its ask."""

    text: str
    buttons: tuple[Button, ...] = ()
    waiting: bool = False
    """The agent was read to wait on this very ask."""


@dataclass(slots=True)
class _Ask:
    since: datetime
    next_look: datetime
    pending: PendingPermission | None = None
    question: PendingForm | None = None
    """The agent's own question, shown while no permission is asked."""
    waiting: bool = False
    said: str | None = None
    #: This ask's buttons, and the message they were drawn on.
    tokens: dict[str, PermissionAnswer] = field(default_factory=dict)
    message_id: int | None = None
    spent: set[str] = field(default_factory=set)
    answering: bool = False
    """A press is on its way to the agent: what a look finds meanwhile is that press's doing."""
    revision: int = 0
    """Counts every change the message has to show; `drawn` is the one it shows."""
    drawn: int = 0
    news: bool = False
    """It replaced an ask the owner was shown, so its report must reach their phone."""
    over: bool = False
    """The last look found nothing waiting but what is already settled here."""
    current: bool = False
    """The last look found this very ask."""
    seen: datetime | None = None
    """When this ask was first read."""
    answered: bool = False
    """The owner's press, here or on the session page, answered it."""
    looks: int = 0
    applied: int = 0
    """Looks started, and the newest one whose finding is in here."""
    draw_from: datetime | None = None
    """A redraw failed; not again before this."""


class AskBook:
    def __init__(
        self,
        asks: Asks,
        callbacks: CallbackStatePort,
        *,
        owner_user_id: int,
        chat_id: int,
        now: Callable[[], datetime],
    ) -> None:
        self._asks = asks
        self._callbacks = callbacks
        self._owner_user_id = owner_user_id
        self._chat_id = chat_id
        self._now = now
        self._held: dict[str, _Ask] = {}

    def keep(self, session_ids: Iterable[str]) -> None:
        """Forget every other session: its notice is gone, or no longer about a question."""
        kept = set(session_ids)
        self._held = {key: ask for key, ask in self._held.items() if key in kept}

    def due(self, session_id: str) -> bool:
        ask = self._held.get(session_id)
        return ask is None or self._now() >= ask.next_look

    def owed(self, session_id: str) -> int | None:
        """The change its message does not show yet, to hand back to `drawn`. None: nothing to
        draw now."""
        ask = self._held.get(session_id)
        if ask is None or ask.drawn == ask.revision:
            return None
        if ask.draw_from is not None and self._now() < ask.draw_from:
            return None
        return ask.revision

    def news(self, session_id: str) -> bool:
        ask = self._held.get(session_id)
        return ask is not None and ask.news

    def answered_since(self, session_id: str, reported_at: datetime) -> bool:
        """Whether a question reported then is the one the owner has answered since. Not for one
        that ended in any other way: the agent may wait on a question this cannot read."""
        ask = self._held.get(session_id)
        return (
            ask is not None
            and ask.over
            and ask.answered
            and ask.seen is not None
            and reported_at <= ask.seen
        )

    def passed(self, session_id: str, reported_at: datetime) -> None:
        """A question was reported that is not the one held here, unless the last look found that
        one still there: its words and its buttons must not stand under the report. A press on its
        way to the agent keeps it only from the report of that ask itself."""
        ask = self._held.get(session_id)
        if ask is None or ask.current or (ask.pending is None and ask.question is None):
            return
        if ask.answering and ask.seen is not None and reported_at <= ask.seen:
            return
        ask.pending, ask.said, ask.answered, ask.waiting, ask.tokens = None, None, False, False, {}
        ask.question = None
        ask.since = ask.next_look = self._now()  # the new question is looked for at once
        ask.revision += 1

    async def look(self, session_id: str, *, standing: bool) -> None:
        """Read what the session waits on. `standing` says a message about it is in the chat."""
        now = self._now()
        ask = self._held.get(session_id)
        if ask is None:
            # A message an earlier process sent may show an ask that is over, with its buttons.
            ask = self._held[session_id] = _Ask(now, now, revision=int(standing))
        ask.next_look = now + min(max((now - ask.since) / 10, _SOONEST), _LATEST)
        ask.looks = number = ask.looks + 1
        try:
            reading = await self._asks.waiting_ask(SessionId.parse(session_id))
        except Exception as error:  # the notice goes out without its ask rather than not at all
            _LOG.warning("no ask could be read for %s: %s", session_id, type(error).__name__)
            reading = AskReading(None, readable=False)
        if number < ask.applied:
            return  # a later look has already told
        if out_of_sight(reading.pending, ask.pending):
            reading = AskReading(None, readable=False)
        ask.applied, ask.over = number, False
        ask.current = (reading.pending or reading.question) is not None and (
            not ask.answering or reading.pending == ask.pending
        )
        if not reading.readable or ask.answering:
            return
        if reading.pending is None and reading.question is not None:
            self._ask_in_words(ask, reading.question)
        elif reading.pending is None:
            if ask.question is not None and ask.said is None:
                self._settle(ask, QUESTION_OVER)
            elif ask.waiting:
                helper = ask.pending is not None and ask.pending.asker is not None
                self._settle(ask, HELPER_IN_THE_PANE if helper else IN_THE_PANE)
            ask.over = True
        elif reading.pending == ask.pending:
            if ask.said in (IN_THE_PANE, NO_LONGER_WAITING):  # it was only out of sight
                ask.waiting, ask.said = True, None
                ask.revision += 1
            ask.over = not ask.waiting
        else:
            ask.news = ask.pending is not None or ask.question is not None
            ask.pending, ask.waiting, ask.said = reading.pending, True, None
            ask.question = None
            ask.tokens, ask.answered, ask.seen = {}, False, self._now()
            ask.revision += 1
            ask.since, ask.next_look = now, now + _SOONEST

    def _ask_in_words(self, ask: _Ask, question: PendingForm) -> None:
        """The agent waits on a question of its own, which has no button on the notice."""
        if question == ask.question and ask.said is None:
            return
        ask.news = ask.pending is not None or ask.question not in (None, question)
        ask.pending, ask.question, ask.said = None, question, None
        ask.waiting, ask.answered, ask.tokens, ask.seen = False, False, {}, self._now()
        ask.revision += 1
        ask.since = self._now()
        ask.next_look = ask.since + _SOONEST

    def _settle(self, ask: _Ask, said: str) -> None:
        ask.waiting, ask.said, ask.tokens = False, said, {}
        ask.revision += 1
        ask.since = self._now()
        ask.next_look = ask.since + _SOONEST

    def view(self, session_id: str, message_id: int | None) -> AskView | None:
        """The ask for that message, or None. Its buttons only on the message they belong to."""
        ask = self._held.get(session_id)
        if ask is None:
            return None
        if ask.pending is None:
            if ask.question is None:
                return None
            over = f"<b>Question</b>\n{ask.said}"
            return (
                AskView(over) if ask.said else AskView(question_markup(ask.question), waiting=True)
            )
        lines = [request_markup(ask.pending) or unanswerable_markup(ask.pending)]
        if ask.said is not None:
            lines.append(escape(ask.said))
        buttons = (
            tuple(Button(_LABELS[answer], token) for token, answer in ask.tokens.items())
            if message_id is not None and ask.message_id == message_id
            else ()
        )
        return AskView("\n".join(lines), buttons, waiting=ask.waiting)

    def arm(self, session_id: str, message_id: int) -> None:
        """Mint the two answers for a message that exists, unless it already carries them."""
        ask = self._held.get(session_id)
        if (
            ask is None
            or not ask.waiting
            or ask.answering
            or ask.pending is None
            or not ask.pending.generation
            or request_markup(ask.pending) is None
            or (ask.tokens and ask.message_id == message_id)
        ):
            return
        ask.tokens = {
            self._callbacks.create(
                action,
                session_id,
                self._owner_user_id,
                self._chat_id,
                message_id,
                mutation=True,
            ): answer
            for action, answer in NOTICE_ANSWERS.items()
        }
        ask.message_id = message_id

    def drawn(self, session_id: str, revision: int) -> None:
        """The message shows `revision`. A press settled while it was being drawn is still owed."""
        if (ask := self._held.get(session_id)) is not None:
            ask.drawn, ask.draw_from = revision, None

    def not_drawn(self, session_id: str) -> None:
        if (ask := self._held.get(session_id)) is not None:
            ask.draw_from = self._now() + _LATEST

    def bare(self, session_id: str) -> None:
        """Its message was given a keyboard without the answers."""
        ask = self._held.get(session_id)
        if ask is not None and ask.waiting:
            ask.revision += 1

    def sent(self, session_id: str) -> None:
        """A new message about the session arrived; it has the words and not yet the buttons."""
        if (ask := self._held.get(session_id)) is not None:
            ask.news = False
        self.bare(session_id)

    def take(self, session_id: str, token: str) -> tuple[PendingPermission, PermissionAnswer] | str:
        """The answer this button gives to the ask it was drawn for, once; else what to say.

        No await in here: two presses cannot both be given it."""
        ask = self._held.get(session_id)
        if ask is None:
            return "New buttons are on their way. Use them in a few seconds."
        if token in ask.spent:
            return ""
        answer = ask.tokens.get(token)
        if answer is None or ask.pending is None:
            return NO_LONGER_WAITING
        ask.spent.update(ask.tokens)
        ask.tokens = {}
        ask.news = False  # they have seen it
        return ask.pending, answer

    async def answer(
        self, session_id: str, expected: PendingPermission, answer: PermissionAnswer
    ) -> None:
        ask = self._held.get(session_id)
        if ask is not None:
            ask.answering = True
        try:
            outcome = await self._asks.answer_ask(SessionId.parse(session_id), expected, answer)
        except Exception as error:
            _LOG.warning("an answer for %s failed: %s", session_id, type(error).__name__)
            outcome = AskOutcome.UNCONFIRMED
        finally:
            if ask is not None:
                ask.answering = False
        if ask is None or ask.pending != expected:
            return
        if outcome is AskOutcome.UNREACHABLE:
            ask.said = NOT_ANSWERED[outcome]  # still waiting, so asked again
            ask.revision += 1
        else:
            self._settle(ask, NOT_ANSWERED.get(outcome) or f"Answered: {_LABELS[answer]}.")
            ask.answered = outcome is AskOutcome.ANSWERED

    def told(self, session_id: str, ask: PendingPermission, said: str, answered: bool) -> None:
        """The session page settled this ask."""
        held = self._held.get(session_id)
        open_ended = (None, IN_THE_PANE, NOT_ANSWERED[AskOutcome.UNREACHABLE])
        if held is not None and held.pending == ask and held.said in open_ended:
            self._settle(held, said)
            held.answered = answered
