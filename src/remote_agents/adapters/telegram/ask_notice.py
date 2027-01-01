"""The ask on the "needs your input" notice, a permission or a question: its words and answers.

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

from remote_agents.adapters.telegram.grammar import expandable
from remote_agents.adapters.telegram.labels import button
from remote_agents.adapters.telegram.navigation import paired_rows
from remote_agents.adapters.telegram.presenters import WHOLE_LABEL_LIMIT, Button, _utf16_units
from remote_agents.application.ask_answers import (
    AskOutcome,
    AskReading,
    out_of_sight,
    shown_whole,
)
from remote_agents.application.ask_text import (
    ASK_TEXT_LIMIT,
    HELPER_ASK_NOTE,
    HELPER_IN_THE_PANE,
    PERMISSION_GONE,
    PERMISSION_LABELS,
    PERMISSION_TOO_LONG,
    PERMISSION_UNCONFIRMED,
    PERMISSION_UNREACHABLE,
    ask_words,
    whole_request,
)
from remote_agents.application.session_form import (
    FORM_IN_ITS_PANE,
    QUESTION_GONE,
    answerable_form,
    form_exact,
    not_the_one_shown,
)
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import PendingForm, PendingPermission, PermissionAnswer
from remote_agents.ports.callback_state import CallbackStatePort

_LOG = logging.getLogger(__name__)

#: The notice's own answers. Not `session.ask.*`, which the session page draws: a press here must
#: not make the notice the chat's one screen.
NOTICE_ANSWERS = {
    "session.notice.allow": PermissionAnswer.ONCE,
    "session.notice.always": PermissionAnswer.ALWAYS,
    "session.notice.deny": PermissionAnswer.REJECT,
}
#: The two a question has: one of the agent's own options, and the owner's own words.
_PICK, _TYPE = "session.notice.pick", "session.notice.type"
NOTICE_ACTIONS = frozenset({*NOTICE_ANSWERS, _PICK, _TYPE})
TYPED = "typed"
"""The choice of an answer the owner will type, where another is the number of an option."""
Choice = PermissionAnswer | int | str
#: The mark and colour each answer is drawn in, by the action of the session page's same button.
_DRAWN_AS = {
    PermissionAnswer.ONCE: "session.ask.once",
    PermissionAnswer.ALWAYS: "session.ask.always",
    PermissionAnswer.REJECT: "session.ask.reject",
}

NO_LONGER_WAITING = PERMISSION_GONE
#: An ask that is not there any more, without a press here. An interrupted turn ends its ask too,
#: and a hook that stopped waiting leaves the question open in the pane.
IN_THE_PANE = "Answered in the pane, or no longer waiting here."
QUESTION_OVER = "Answered, or no longer waiting."
ANSWER_UNCONFIRMED = "The answer was not confirmed. Check the pane before acting again."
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
#: The most options a notice offers.
_MOST_OPTIONS = 8

#: How soon a waiting ask is looked at again: at once while it is new, and a minute apart in the
#: end. A look at Codex's opens a connection, and an ask can wait all night.
_SOONEST = timedelta(seconds=5)
_LATEST = timedelta(seconds=60)

REQUEST_TITLE = "Permission request"
PERMISSION_MARK = "\U0001f6e1\ufe0f"  # 🛡️
QUESTION_MARK = "\u2753"  # ❓
_ACTION_LIMIT = 80


def _card(action: str, body: str) -> str:
    """The request as the session page's card draws it."""
    title = f"{PERMISSION_MARK} <b>{REQUEST_TITLE}</b>" + (f" · {action}" if action else "")
    return f"{title}\n{body}"


def _whole_parts(ask: PendingPermission) -> tuple[str, str] | None:
    """The kind of action and the whole request, each as markup. None when a message cannot hold
    it."""
    action = whole_request((ask.action or "",), _ACTION_LIMIT)
    shown = shown_whole(ask)
    if shown is None or action is None or "\n" in action:
        return None
    action, body = escape(action), f"<pre>{escape(shown)}</pre>"
    if ask.asker is not None:
        body += f"\n<i>{escape(HELPER_ASK_NOTE)}</i>"
    return (action, body) if _utf16_units(_card(action, body)) <= _REQUEST_UNITS else None


def _unanswerable_parts(ask: PendingPermission) -> tuple[str, str]:
    """The same pair for a request that is not answered from here; the kind is empty where none of
    the request can be shown."""
    words = ask_words(ask)
    action = whole_request((ask.action or "",), _ACTION_LIMIT)
    if words is not None and not words.whole and action is not None and "\n" not in action:
        action, body = escape(action), f"<pre>{escape(words.text)}</pre>"
        if _utf16_units(_card(action, body)) <= _REQUEST_UNITS:
            return action, f"{body}\n{PERMISSION_TOO_LONG}"
    return "", PERMISSION_TOO_LONG


def request_markup(ask: PendingPermission) -> str | None:
    """The whole request as Telegram markup: what kind of action it is, and all of its text. None
    when a message cannot hold it."""
    parts = _whole_parts(ask)
    return None if parts is None else _card(*parts)


def unanswerable_markup(ask: PendingPermission) -> str:
    """A request that is not answered from here: as much of it as can be shown, and where to go."""
    return _card(*_unanswerable_parts(ask))


def _grant(ask: PendingPermission, body: str) -> str | None:
    """What `Always allow` would permit beyond the request in `body`, as a line of markup; empty
    where that is the request itself. None where it is not offered: there is nothing to grant, or
    the grant cannot be shown whole beside the request."""
    grants = whole_request(ask.save, ASK_TEXT_LIMIT) if ask.save else None
    if grants is None:
        return None
    if ask.save == ask.resources:
        return ""
    line = f"Always allow would permit <code>{escape(grants)}</code>"
    return line if _utf16_units(f"{body}\n{line}") <= _REQUEST_UNITS else None


def _question_parts(form: PendingForm) -> tuple[str, bool]:
    """The agent's own question as markup, its first when it asks several, and whether the
    notice offers its answers: only where the question and every option are shown whole."""
    first = form.first
    quoted = expandable(form.question or "")
    if first is None or _utf16_units(quoted) > _REQUEST_UNITS:
        return "", False
    meant = "".join(
        f"\n<b>{escape(option.label)}</b>: {escape(option.description)}"
        for option in first.options
        if option.description
    )
    offered = (
        bool(form.generation)
        and answerable_form(form)
        and first.whole
        and len(first.options) <= _MOST_OPTIONS
        and all(len(option.label) <= WHOLE_LABEL_LIMIT for option in first.options)
        and _utf16_units(quoted + meant) <= _REQUEST_UNITS
    )
    return (quoted + meant if offered else quoted), offered


def _question_view(form: PendingForm, tokens: dict[str, Choice]) -> AskView:
    count = len(form.fields)
    content, _ = _question_parts(form)
    rows = paired_rows(
        Button(form.fields[0].options[choice].label, token)
        for token, choice in tokens.items()
        if isinstance(choice, int)
    ) + tuple(
        (button("session.form.type", "Type your own answer", token),)
        for token, choice in tokens.items()
        if choice == TYPED
    )
    return AskView(
        QUESTION_MARK,
        "Waiting for an answer",
        clause="" if count < 2 else f"question 1 of {count}",
        content=content,
        unanswered=ANSWER_ON_THE_PAGE if answerable_form(form) else FORM_IN_ITS_PANE,
        rows=rows,
        waiting=True,
    )


class Asks(Protocol):
    async def waiting_ask(self, session_id: SessionId) -> AskReading: ...

    async def answer_ask(
        self, session_id: SessionId, expected: PendingPermission, answer: PermissionAnswer
    ) -> AskOutcome: ...

    async def pending_form(self, session_id: SessionId) -> PendingForm | None: ...

    async def answer_form(
        self,
        session_id: SessionId,
        form_id: str,
        answer: dict[str, str],
        *,
        expected: PendingForm | None = None,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class AskView:
    """What a session's notice shows of its ask: the headline, the clause its subject line ends
    in, and the lines under it. Everything but the mark and title is markup."""

    mark: str
    title: str
    clause: str = ""
    content: str = ""
    said: str = ""
    """What has become of the ask."""
    unanswered: str = ""
    """Where to answer it, said only while the notice has no button that does."""
    rows: tuple[tuple[Button, ...], ...] = ()
    waiting: bool = False
    """The agent was read to wait on this very ask."""

    @property
    def body(self) -> str:
        where = "" if self.rows else self.unanswered
        return "\n".join(line for line in (self.content, where, self.said) if line)

    @property
    def text(self) -> str:
        """The ask under news that leads the message in its place."""
        head = f"{self.mark} <b>{self.title}</b>" + (f" · {self.clause}" if self.clause else "")
        return "\n".join(line for line in (head, self.body) if line)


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
    tokens: dict[str, Choice] = field(default_factory=dict)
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


def _settled_words(said: str) -> str:
    """What became of an ask, in plain words; `Answered: X.` is what a press and the page say."""
    return f"\u2705 {said.removesuffix('.')}" if said.startswith("Answered: ") else said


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
            not ask.answering or (reading.pending, reading.question) == (ask.pending, ask.question)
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
        """The agent waits on a question of its own."""
        # One a press did not settle is offered on the session's page; one that was only out of
        # sight is offered here again.
        if question == ask.question and ask.said not in (QUESTION_OVER, QUESTION_GONE):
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
            if ask.said:
                return AskView(QUESTION_MARK, "Question", said=escape(_settled_words(ask.said)))
            return _question_view(ask.question, self._tokens_on(ask, message_id))
        whole = _whole_parts(ask.pending)
        action, body = whole or _unanswerable_parts(ask.pending)
        tokens = self._tokens_on(ask, message_id)
        if whole is not None and ask.waiting and (grant := _grant(ask.pending, body)):
            body = f"{body}\n{grant}"
        return AskView(
            PERMISSION_MARK,
            REQUEST_TITLE,
            clause=action,
            content=body,
            said=escape(_settled_words(ask.said or "")),
            rows=paired_rows(
                button(_DRAWN_AS[answer], PERMISSION_LABELS[answer], token)
                for token, answer in tokens.items()
            ),
            waiting=ask.waiting,
        )

    @staticmethod
    def _tokens_on(ask: _Ask, message_id: int | None) -> dict[str, Choice]:
        return ask.tokens if message_id is not None and ask.message_id == message_id else {}

    def arm(self, session_id: str, message_id: int) -> None:
        """Mint the answers for a message that exists, unless it already carries them."""
        ask = self._held.get(session_id)
        if ask is None or ask.answering or (ask.tokens and ask.message_id == message_id):
            return
        choices = self._choices(ask)
        if not choices:
            return
        ask.tokens = {
            self._callbacks.create(
                action,
                session_id,
                self._owner_user_id,
                self._chat_id,
                message_id,
                mutation=True,
            ): choice
            for action, choice in choices
        }
        ask.message_id = message_id

    @staticmethod
    def _choices(ask: _Ask) -> tuple[tuple[str, Choice], ...]:
        """Each answer the notice may give now, under the action of its button."""
        if ask.pending is not None:
            whole = _whole_parts(ask.pending)
            if not ask.waiting or not ask.pending.generation or whole is None:
                return ()
            lasting = _grant(ask.pending, whole[1]) is not None
            return tuple(
                (action, answer)
                for action, answer in NOTICE_ANSWERS.items()
                if answer is not PermissionAnswer.ALWAYS or lasting
            )
        if ask.question is None or ask.said is not None or not _question_parts(ask.question)[1]:
            return ()
        first = ask.question.fields[0]
        picks = tuple((_PICK, number) for number in range(len(first.options)))
        return picks + (((_TYPE, TYPED),) if first.custom else ())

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
        if ask is not None and (ask.waiting or (ask.question is not None and ask.said is None)):
            ask.revision += 1

    def sent(self, session_id: str) -> None:
        """A new message about the session arrived; it has the words and not yet the buttons."""
        if (ask := self._held.get(session_id)) is not None:
            ask.news = False
        self.bare(session_id)

    def take(
        self, session_id: str, token: str
    ) -> tuple[PendingPermission | PendingForm, Choice] | str:
        """The answer this button gives to the ask it was drawn for, once; else what to say.

        No await in here: two presses cannot both be given it."""
        ask = self._held.get(session_id)
        if ask is None:
            return "New buttons are on their way. Use them in a few seconds."
        if token in ask.spent:
            return ""
        answer = ask.tokens.get(token)
        shown = ask.pending or ask.question
        if answer is None or shown is None:
            return NO_LONGER_WAITING
        ask.spent.update(ask.tokens)
        ask.tokens = {}
        ask.news = False  # they have seen it
        return shown, answer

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
            self._settle(
                ask, NOT_ANSWERED.get(outcome) or f"Answered: {PERMISSION_LABELS[answer]}."
            )
            ask.answered = outcome is AskOutcome.ANSWERED

    async def answer_question(self, session_id: str, shown: PendingForm, number: int) -> None:
        """Give the one question of `shown` its option `number`, if it still waits as shown."""
        ask = self._held.get(session_id)
        if ask is not None:
            ask.answering = True
        field_, answered = shown.fields[0], False
        option = field_.options[number]
        try:
            now = await self._asks.pending_form(SessionId.parse(session_id))
            if now is None or form_exact(now) != form_exact(shown):
                said = not_the_one_shown(now)
            else:
                answered = await self._asks.answer_form(
                    SessionId.parse(session_id),
                    shown.form_id,
                    {field_.key: option.value},
                    expected=now,
                )
                said = f"Answered: {option.label}." if answered else ANSWER_UNCONFIRMED
        except Exception as error:
            _LOG.warning("an answer for %s failed: %s", session_id, type(error).__name__)
            said = ANSWER_UNCONFIRMED
        finally:
            if ask is not None:
                ask.answering = False
        if ask is None or ask.question != shown:
            return
        self._settle(ask, said)
        ask.answered = answered

    def told(self, session_id: str, ask: PendingPermission, said: str, answered: bool) -> None:
        """The session page settled this ask."""
        held = self._held.get(session_id)
        open_ended = (None, IN_THE_PANE, NOT_ANSWERED[AskOutcome.UNREACHABLE])
        if held is not None and held.pending == ask and held.said in open_ended:
            self._settle(held, said)
            held.answered = answered
