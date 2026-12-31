"""What the owner is told when an agent stops working, and how carefully it is said.

This is the only place in the project where the service speaks first. Every other screen
answers something the owner pressed, so a wrong word costs them a tap; here a wrong word
arrives on a phone at two in the morning and is acted on. The whole module is therefore about
the difference between what was *reported* and what was *guessed*, and about never letting the
second borrow the grammar of the first.

Two rules carry that, and both are structural rather than editorial:

**An inferred observation says so, in its own line.** `ActivityConfidence.INFERRED` covers
one guess -- a Codex pane title carrying the native approval marker (DEC-063) -- and it is not
worth telling the owner as a fact. The hedge is appended by the renderer, not left to whoever
writes the next sentence, and that stays structural now that it fires for a single kind: it has
outlived two guesses already, an upstream idle timer and pane quiet, each retired rather than
hedged better, and the rule is what stops the next one arriving in the grammar of something the
agent actually said.

**An observation that carries no words of its own must not borrow any.** The rule was written
for `quiet`, whose report was dropped again at `_detail_of` even though the classifier already
set `detail=None`, because the failure mode is silent and specific: the last line of an idle
screen rendered under the session's name reads exactly like a parting statement the agent chose
to make. `quiet` was retired on 2026-08-30 and the rule was not -- `needs_answer` inferred from
a title is content-free for the same reason, and the next such kind will be too.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from html import escape, unescape

from telegram import InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import RetryAfter

from remote_agents.adapters.telegram.ask_notice import (
    NO_LONGER_WAITING,
    AskBook,
    Asks,
    AskView,
    Choice,
)
from remote_agents.adapters.telegram.flood import FloodGate
from remote_agents.adapters.telegram.grammar import Html, subject
from remote_agents.adapters.telegram.grammar import notice as grammar_notice
from remote_agents.adapters.telegram.labels import AgentIcons, button, marked
from remote_agents.adapters.telegram.live_view import LiveView
from remote_agents.adapters.telegram.presenters import (
    MAX_TELEGRAM_TEXT_UNITS,
    Button,
    RenderedMessage,
    _bounded_escaped,
    _utf16_units,
    _validate_callback,
    render_message,
    uniform_keyboard,
)
from remote_agents.adapters.telegram.screen import inline_button
from remote_agents.application.limit_resume import NUDGE, NotResumed
from remote_agents.application.notification_policy import (
    REFUSALS_BEFORE_ABANDONING,
    SessionGroup,
    current,
    enqueue,
    for_update,
    forget_absent,
    grouped_for_delivery,
    merged,
    retired_with,
    shown_in_message,
    unheard,
    unsaid,
)
from remote_agents.application.notification_policy import (
    delivered as delivered_before,
)
from remote_agents.application.notification_policy import (
    refused as refused_too_often,
)
from remote_agents.application.relative_time import age_short
from remote_agents.application.session_views import paused_line, session_generation
from remote_agents.domain.models import SessionRecord
from remote_agents.ports.agent_activity import (
    MAXIMUM_DETAIL_CHARACTERS,
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    AskClass,
    BackgroundWork,
    LimitHit,
    ask_class,
)
from remote_agents.ports.agent_control import PendingForm, PendingPermission, PermissionAnswer
from remote_agents.ports.callback_state import CallbackStatePort
from remote_agents.ports.standing_notification import (
    StandingNotification,
    StandingNotificationPort,
)

_LOG = logging.getLogger(__name__)

OPEN_SESSION_LABEL = marked("open", "Open session")
"""The one thing a notification can do, where its subject gives no number; see `open_button`.

A notification is not a screen: it is sent apart from the live view and it is not the anchor,
so it may not carry navigation. One button leads to the session the message is about, under the
answers to any ask it shows.
"""

NOTIFIED_DETAIL_ACTION = "session.detail.notified"
"""`session.detail`, reached from a notification rather than from a screen.

It exists so the press can be told apart at the boundary, which needs it for exactly one
decision: a notification is sent *apart* from the live view, so pressing it must not let it be
adopted as the live view. `service` normalizes it back to `session.detail` the moment that
decision is taken -- it is a fact about which message the button was on, not about the action.

Defined here rather than in `service` because the dependency runs this way: `service` imports
this module to build the notifier, so the constant has to live on this side of it.
"""

_HEDGE = "This is a guess, not something it reported."
"""Leads the observations of every group holding an inferred one, and of no reported group.

The one exception is a group whose only inferred observations are limit stops read off the
screen, which leads with `_SEEN_ON_SCREEN` instead."""

_SEEN_ON_SCREEN = "Read off its screen, not something it reported."
"""The hedge for a group whose only inferred observations are limit stops (DEC-107).

A stop read off the pane is a measured sentence the agent printed, anchored and matched on its
last lines, so calling it a guess would undersell it. It is still not something the agent
*reported*, and the owner is told which of the two it is. A group that also holds a real guess
keeps `_HEDGE`: one hedge covers a group, and the weaker claim is the one it must make.
"""

_HEADLINES: dict[ActivityKind, str] = {
    ActivityKind.NEEDS_ANSWER: "Waiting for an answer",
    ActivityKind.COMPLETED: "Finished its work",
    ActivityKind.PAUSED: paused_line(None),
    ActivityKind.INTERRUPTED: "Interrupted",
    ActivityKind.LIMIT_REACHED: "Hit a usage limit",
    ActivityKind.OUTPUT_LIMIT: "Hit its output ceiling",
    ActivityKind.MODEL_CHANGED: "Changed its model",
}
"""One headline per kind, the redesign's first line: what happened, with the subject dropped.

These replaced four sentences ("The agent has finished its work.") on 2026-09-02. The subject
was being said twice -- the identity is the very next line -- and a sentence is not scannable on
a phone at the size a headline is. Title-cased and bare, with the mark in front from `_KIND_EMOJI`
and the observation's age behind. The sentences' one structural job survives them: every kind
still has a distinct headline, and the test that asserts the table covers the enum exactly
still does.
"""

_RETIRED_HEADLINES: dict[ActivityKind, str] = {
    ActivityKind.LIMIT_REACHED: "Limit lifted",
}
"""What a message says when the one line it held was retired and Telegram refused the delete.

Past 48 hours a bot may not delete its own message, and DEC-082's fallback is to amend it to
say the thing is over. Only the kinds a lift retires are here; a kind without an entry is not
retired by `retire_line` at all.
"""

_NOT_RESUMED_WORDS: dict[str, str] = {
    NotResumed.BUSY: f"didn't send “{NUDGE}”: it stayed busy",
    NotResumed.DIALOG: f"didn't send “{NUDGE}”: a dialog was open",
    NotResumed.COMPOSING: f"didn't send “{NUDGE}”: its composer held a draft",
    NotResumed.UNRECOGNISED: f"didn't send “{NUDGE}”: its screen wasn't recognised",
    NotResumed.UNCONFIRMED: f"“{NUDGE}” was sent but not seen to land",
    NotResumed.PERMISSIONS: f"didn't send “{NUDGE}”: its permissions could not be applied",
}
"""What a lifted stop's line says when the service's nudge was not sent (DEC-043: the
application hands over the key, this surface words it). Appended to the retired headline."""

_KIND_EMOJI: dict[ActivityKind, str] = {
    ActivityKind.NEEDS_ANSWER: "\u2753",  # ❓
    ActivityKind.COMPLETED: "\u2705",  # ✅
    ActivityKind.PAUSED: "\u23f8\ufe0f",  # ⏸️
    ActivityKind.INTERRUPTED: "\u23f9\ufe0f",  # ⏹️
    ActivityKind.LIMIT_REACHED: "\u26fd",  # ⛽
    ActivityKind.OUTPUT_LIMIT: "\U0001f4cf",  # 📏
    ActivityKind.MODEL_CHANGED: "\U0001f500",  # 🔀
}


_ASK_WORDS: dict[AskClass, str] = {
    AskClass.SHELL: "about a shell command",
    AskClass.EDIT: "about editing a file",
    AskClass.ACCESS: "about wider permissions",
    AskClass.QUESTION: "to a question",
}
"""**The bot's** words for an ask class -- not the application's, and not the feed's (DEC-043).

The class is the shared decision; the sentence is each surface's, because a chat message and a
73-column table row are not sized the same and a shared renderer is how one surface's wording
quietly becomes the other's.

`AskClass.UNKNOWN` is deliberately absent, and absence is the answer rather than an oversight:
an ask this project does not recognise gets **no clause at all**, so the headline reads
"Waiting for an answer" exactly as it did before. Inventing "about something" for it would add
a word and no information, on the most interrupting message this service sends.
"""


_WINDOW_WORDS: dict[str, str] = {
    "5h": "5-hour",
    "week": "weekly",
    "month": "monthly",
    "day": "daily",
    "opus week": "Opus weekly",
    "sonnet week": "Sonnet weekly",
    "fable week": "Fable weekly",
}
"""**The bot's** words for a limit stop's window label (`LimitHit.window`, DEC-107).

The labels are provider figures -- the readers' `5h` and `week`, Cursor's `month`, Claude's
model weeks -- and the sentence is this surface's (DEC-043). A span label Codex derives from
`window_minutes` (`2h`, `3d`) is worded by `_SPAN` instead. A label neither knows gets no window
at all, and the headline stays "Hit a usage limit": naming a window this surface cannot read
would be inventing it.
"""

_SPAN = re.compile(r"(?P<count>[1-9][0-9]*)(?P<unit>[mhdw])")
_SPAN_UNITS = {"m": "minute", "h": "hour", "d": "day", "w": "week"}

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
"""Spelled here rather than taken from `strftime`, whose `%a` and `%b` follow the host locale."""


def _limit_headline(limit: LimitHit | None) -> str | None:
    """`Hit the 5-hour limit`, or `None` when no window is named that this surface can word."""
    window = limit.window if limit is not None else None
    if window is None:
        return None
    words = _WINDOW_WORDS.get(window)
    if words is None and (span := _SPAN.fullmatch(window)):
        words = f"{span['count']}-{_SPAN_UNITS[span['unit']]}"
    return f"Hit the {words} limit" if words else None


def _reset_clause(limit: LimitHit | None, observed_at: datetime) -> str:
    """` · resets 10:50`, ` · resets Tue 09:00` or ` · resets 2 Oct`; nothing when unpublished.

    A clock when the reset falls on the stop's own day, a weekday within the six after it, a date
    beyond that. A reset at or before the stop is a stale or skewed figure and is not said:
    "resets 28 Sep" on a stop of the 29th would have the owner wait for something already past.
    **Measured from the stop, not from now**, so a standing message amended hours later never
    rewrites its own reset. The host's zone, as every clock this bot prints.
    """
    if limit is None or limit.resets_at is None or limit.resets_at <= observed_at:
        return ""
    resets = limit.resets_at.astimezone()
    days = (resets.date() - observed_at.astimezone().date()).days
    if days == 0:
        when = f"{resets:%H:%M}"
    elif 0 < days < 7:
        when = f"{_WEEKDAYS[resets.weekday()]} {resets:%H:%M}"
    else:
        when = f"{resets.day} {_MONTHS[resets.month - 1]}"
    return f" · resets {when}"


def _headline_words(
    kind: ActivityKind,
    ask: str | None,
    limit: LimitHit | None,
    background: BackgroundWork | None = None,
) -> str:
    """The headline without its mark: the kind's words, or the window's, then the ask clause.

    A pause says what still runs, in the line every surface says it with."""
    if kind is ActivityKind.PAUSED:
        return paused_line(background)
    words = _ASK_WORDS.get(ask_class(ask)) if ask else None
    clause = f" {words}" if words else ""
    named = _limit_headline(limit) if kind is ActivityKind.LIMIT_REACHED else None
    return f"{named or _HEADLINES[kind]}{clause}"


def kind_headline(
    kind: ActivityKind,
    ask: str | None = None,
    *,
    limit: LimitHit | None = None,
    observed_at: datetime | None = None,
    background: BackgroundWork | None = None,
) -> str:
    """`❓ Waiting for an answer about a shell command` -- the mark, the headline, the ask.

    The one place the three are joined, so the grouped shape and the lone shape cannot start
    marking a kind differently. Plain text; the bolding is `activity_text`'s.

    The ask clause is **the class's, never the token's**: `ask_class` decides what a provider's
    `Bash` means and `_ASK_WORDS` decides what this surface calls it, so a token nobody has
    measured cannot reach the owner as itself (DEC-067's whole argument, DEC-074's mechanism).

    A limit stop names its window and, given the stop's instant, its reset
    (`⛽ Hit the 5-hour limit · resets 10:50`).
    """
    reset = _reset_clause(limit, observed_at) if observed_at is not None else ""
    return f"{_KIND_EMOJI[kind]} {_headline_words(kind, ask, limit, background)}{reset}"


class Subject(Html):
    """A session as a notification names it, as markup, with the number its Open button says."""

    number: int

    def __new__(cls, markup: str, number: int) -> Subject:
        made = super().__new__(cls, markup)
        made.number = number
        return made


def session_subject(
    icons: AgentIcons, record: SessionRecord, project: str | None = None
) -> Subject:
    """`grammar.subject`, carrying the session's number, and under `project` where a sender names
    the project itself. Composed rather than renamed on the record, whose identity refuses a
    directory name with a space in it."""
    if project is None:
        return Subject(subject(icons, record), record.display.sequence)
    generation = session_generation(record)
    unverified = f" ({escape(generation)})" if generation else ""
    return Subject(
        f"{icons.text(record.profile_id)}#{record.display.sequence} {escape(project)}{unverified}",
        record.display.sequence,
    )


def unnumbered_subject(icons: AgentIcons, profile_id: object, project: str, agent: str) -> Html:
    """A subject with no session to number: the icon and project, and the agent in words where it
    has no icon to say it. `agent` is markup, `project` plain text."""
    icon = icons.text(profile_id)
    return Html(f"{icon}{escape(project)}" if icon else f"{escape(project)} · {agent}")


def open_button(number: int | None, callback: str) -> Button:
    """`↗ Open #7`."""
    if number is None:
        return Button(OPEN_SESSION_LABEL, callback)
    return button("open", f"Open #{number}", callback)


async def attach_open(
    bot: object,
    callbacks: CallbackStatePort,
    *,
    owner_user_id: int,
    chat_id: int,
    session_id: str,
    number: int,
    message_id: int,
) -> None:
    """Give a notice already sent its `↗ Open #n`, minted against that message as the activity
    notice's is. A failure costs the button and nothing else. Never raises."""
    try:
        token = callbacks.create(
            NOTIFIED_DETAIL_ACTION, session_id, owner_user_id, chat_id, message_id
        )
        await bot.edit_message_reply_markup(  # type: ignore[attr-defined]
            chat_id=chat_id,
            message_id=message_id,
            reply_markup=_markup(((open_button(number, token),),)),
        )
    except Exception:
        _LOG.warning("a notification was sent without its Open session button")


class RelayNotice(str):
    """A queued-message notice, holding whom it is about for its Open button."""

    session_value: str
    number: int | None

    def __new__(cls, text: str, session_value: str, number: int | None) -> RelayNotice:
        made = super().__new__(cls, text)
        made.session_value, made.number = session_value, number
        return made


def _name(display: str, room: int) -> str:
    """The subject in `room` units. A `Subject` is markup already; one too long, and any plain
    name, is escaped and cut."""
    if isinstance(display, Html):
        if _utf16_units(display) <= room:
            return display
        display = unescape(re.sub(r"<[^>]*>", "", display))
    return _bounded_escaped(display, room)


# The UTF-16 budget, the escape-then-fit routine and the callback shape are imported from
# `presenters` rather than copied, private names and all: an escaper and a budget that exist
# twice are two escapers and two budgets, and only one of them ever gets fixed.


_MAXIMUM_LINES_PER_MESSAGE = 5
"""How many of a session's OBSERVATIONS one message will spell out.

**It has never counted rendered lines, and since 2026-09-06 the gap is wider.** A grouped
observation now draws a bullet *and* its own collapsed quotation, so five observations occupy
up to eleven physical lines. Every consumer reads this as an observation count -- it is spent
as `group.activities[-limit:]` -- so the doubling invalidates nothing; the name is what is
misleading, and it was already misleading before the quotations existed.

A backstop, and since `grouped_for_delivery` collapses a session's news on the *kind* it is out
of ordinary reach: there are fewer kinds than lines here, so a real group no longer overflows it
at all. Kept rather than deleted because the fold below is what a kind being added would need,
and because the two defects that fold answers -- a `needs_answer` dropped silently, and a kind
stamped as told to an owner who never saw it -- are properties of folding rather than of the
number. `tests/unit/adapters/telegram/test_notifications.py` drives the cap down to two to keep
exercising it.

What this may not do is drop the rest silently -- a message that looks like a complete account of
a session and is not is worse than one that says how much it left out, which is why the count
below is part of the rule rather than a nicety.
"""

_MAXIMUM_DETAIL_UNITS = MAXIMUM_DETAIL_CHARACTERS
"""One detail's ceiling in UTF-16 units, which is not the same quantity as its character cap.

Numerically the application layer's `MAXIMUM_DETAIL_CHARACTERS`, and named apart from it because
they are different measurements that happen to agree: that one truncates raw agent text by
character count before it is escaped, this one bounds an *escaped* line against Telegram's
budget. Reusing the import directly type-checked and read fine, and meant that raising the raw
cap for some unrelated reason would silently widen what one line may spend here, with nobody
editing this module.
"""

_BULLET = "• "
"""Worn only when there is more than one line to tell apart. See `activity_text`."""

_UNIT = "x"
"""One UTF-16 unit of stand-in detail, so a wrapper that only renders around a non-empty detail
is measured rather than skipped. Subtracted again by the caller; never rendered."""

_RESERVED_NAME_UNITS = 48
"""The slice of the budget the observations may not spend, so the session can still be named.

An untitled message is not a cheaper message, it is an unusable one: the owner reads these on a
phone, several sessions deep, and a wall of sentences with no idea which agent produced them
cannot be acted on at all.
"""


def activity_text(group: SessionGroup, *, display: str, ask: AskView | None = None) -> str:
    """One session's news as the whole message the owner receives about it.

    Split out from `render_activity` because the delivery order is send-then-mint: the
    notification's token is bound to the message the send answers with, so the text has to
    exist before the token does. Nothing about the wording depends on the button, which is
    what makes that order available at all.

    **The shape, since the redesign:** a bold headline for the newest observation with its mark
    in front and its age behind (`❓ <b>Waiting for an answer</b> · 2m`), then the subject
    (`✳️ #7 remote-agents`, with a limit's reset clause), then what the agent said in a collapsed
    `<blockquote expandable>` the owner opens with a tap.

    **That attribute spelling is measured, not read.** The API documentation's own HTML section
    was read as naming the tag `<expandable_blockquote>`; sent, that is refused outright --
    `can't parse entities: Unsupported start tag "expandable_blockquote"` -- which would cost
    every notification carrying a detail, not merely its formatting, and under DEC-049 a
    permanently-refused group stops the whole delivery pass. `<blockquote expandable>` is what
    the live API accepts, and it answers with an `expandable_blockquote` entity.
    `docs/acceptance-2026-09-06-telegram-expandable.md` is the measurement. A client too old to
    draw one shows the text unquoted rather than refusing the message, which is the same
    argument the plain block quote was adopted under.

    **A group of two or more keeps that shape and lists its members underneath.** The headline
    is the newest observation's; each member gets a bullet with its own headline words and its
    detail folded onto the line. A lone observation gets no bullet, because almost every
    notification carries one observation and a bullet in front of it would be clutter added to
    the common case for the sake of the rare one -- and in a group the fold is not cosmetic:
    with each detail on its own line, three observations produce six lines with nothing saying
    which text belongs to which headline.

    **The budget is spent outward from the observations.** The application layer caps each
    detail at `MAXIMUM_DETAIL_CHARACTERS`, but escaping can quintuple a character (`&` becomes
    `&amp;`), so five capped details can reach six thousand UTF-16 units against a ceiling of
    4096, and Telegram refuses the send outright. So the details share what is left after the
    headline, the subject's reserved slot and its clause, the bullets and the trailers, and the
    subject is fitted last into whatever remains -- a long name truncates itself rather than
    deleting what an agent said, which is the right way round, since the observations are what
    the message exists to deliver.

    **One hedge covers the group.** Repeated per line it would read as emphasis -- as though
    the service were less sure this time -- when it is saying the same structural thing about
    the same kind. It has two wordings: `_SEEN_ON_SCREEN` when every inferred observation is a
    limit stop read off the pane, and `_HEDGE` otherwise, because the weaker claim is the one a
    mixed group must make.

    **The hedge leads the observations; only the counter trails them.** That is a correction,
    and the paragraph it replaces is worth keeping in mind: it argued that neither trailer could
    ever sit under a collapsed quotation, because a lone inferred observation has no quotation
    (`_detail_of` drops its detail) and `and N earlier` forces the bulleted path. Both halves
    were true when written and one stopped being true two commits later, when a group's details
    each gained a quotation of their own. A group holding an inferred `needs_answer` and a
    reported `completed` then put "This is a guess, not something it reported." immediately
    below a block quote of words the agent really did write.

    Leading it is the repair. Per-line hedging was the alternative and was declined: the hedge
    is deliberately one statement about the group, and repeating it would read as emphasis. A
    statement that qualifies what *follows* cannot be captured by whatever happens to end the
    message.

    **An `ask` ends the message, whole, and is paid for first**: the owner answers it from what is
    written here, so everything else is what gets shortened. While it waits, or is the newest
    thing here, **the notice is the ask**: its headline and subject clause lead, it stands for the
    group's `needs_answer` lines, and any other news is listed between the subject and the ask.
    """
    shown = shown_in_message(group, limit=_MAXIMUM_LINES_PER_MESSAGE)
    hidden = len(group.activities) - len(shown)
    # `[-1]`, not `[0]`. `grouped_for_delivery` orders a group oldest-first so the message
    # reads as a timeline, and `shown_in_message` returns the newest that fit as a **tail**
    # slice -- so the newest of what is shown is at the end. Taking `[0]` headlined the
    # stalest line being displayed, which for a session that finished, was asked something and
    # then hit a limit announced "Finished its work" and buried the question below it. Every
    # fixture that grouped observations had given them one shared timestamp, where the stable
    # sort makes first-appearance and newest the same element, so nothing failed.
    newest = shown[-1]

    # A guessed wait that the agent was not read to have stays news, with its hedge.
    leads = ask is not None and (
        ask.waiting
        or (
            newest.kind is ActivityKind.NEEDS_ANSWER
            and newest.confidence is ActivityConfidence.REPORTED
        )
    )
    if ask is not None and leads:
        questions = [one for one in shown if one.kind is ActivityKind.NEEDS_ANSWER]
        newest = questions[-1] if questions else newest
        shown = tuple(one for one in shown if one.kind is not ActivityKind.NEEDS_ANSWER)
        headline = grammar_notice(ask.mark, ask.title, age=age_short(newest.observed_at))
        suffix = f" · {ask.clause}" if ask.clause else ""
        asked = ask.body
    else:
        words = _headline_words(newest.kind, _ask_of(newest), newest.limit, newest.background)
        headline = grammar_notice(
            _KIND_EMOJI[newest.kind], words, age=age_short(newest.observed_at)
        )
        suffix = _reset_clause(newest.limit, newest.observed_at)
        asked = "" if ask is None else ask.text
    limit = MAX_TELEGRAM_TEXT_UNITS - (_utf16_units(asked) + 1 if asked else 0)
    bulleted = leads or len(shown) > 1
    details = [_detail_of(activity) for activity in shown]
    inferred = [
        activity for activity in shown if activity.confidence is ActivityConfidence.INFERRED
    ]

    # The hedge leads; only the counter trails. Until 2026-09-06 both sat at the end, and the
    # docstring above asserted that neither could ever follow a quotation -- true when written,
    # and falsified two commits later by the change that gave each grouped detail its own
    # quotation. A group holding one inferred observation and one `completed` then rendered
    # "This is a guess, not something it reported." directly beneath a block quote of words the
    # agent really did write, whose nearest referent it appeared to be.
    #
    # Leading is the fix rather than per-line hedging because the hedge is deliberately one
    # statement about the group (see below): placed first it qualifies what follows, which is
    # what it always meant, and it cannot acquire a referent by adjacency.
    if not inferred:
        leaders = []  # a guessed wait is not listed where the agent's own ask leads instead
    elif all(activity.kind is ActivityKind.LIMIT_REACHED for activity in inferred):
        leaders = [f"<i>{_SEEN_ON_SCREEN}</i>"]
    else:
        leaders = [f"<i>{_HEDGE}</i>"]
    trailers = [f"and {hidden} earlier."] if hidden else []
    # Measured with each detail reduced to ONE unit rather than to nothing, and that unit
    # subtracted again below. Passing `None` -- which this did until 2026-09-06 -- makes
    # `_lines` return `[]` on the single-observation path, so the quotation's own wrapper was
    # never counted at all: not under-counted by the eleven units `expandable` added, but
    # absent from the arithmetic entirely, and equally absent before that attribute existed.
    #
    # It reached the API safely on two accidents rather than on this sum: `_MAXIMUM_DETAIL_UNITS`
    # caps each detail far below the inflated `share` this produced, and `room` below is
    # computed from the *rendered* body, which does carry the true tag length. Neither is a
    # reason for the mid-point measurement to be wrong, and both would stop covering it the
    # moment the detail cap was raised.
    #
    # The placeholder is measured through `_lines` itself rather than by adding the tag's
    # length here, so a change to the wrapper cannot leave this stale -- which is the failure
    # being fixed, one layer up.
    skeleton = _lines(shown, [_UNIT if detail else None for detail in details], bulleted)
    fixed = "\n".join([headline, suffix, *leaders, *skeleton, *trailers])
    spent = _utf16_units(fixed) - sum(1 for detail in details if detail)
    share = (limit - _RESERVED_NAME_UNITS - spent) // max(1, sum(1 for detail in details if detail))

    bounded = [
        _bounded_escaped(detail, min(_MAXIMUM_DETAIL_UNITS, share)) if detail else None
        for detail in details
    ]
    body = "\n".join(leaders + _lines(shown, bounded, bulleted) + trailers)
    room = limit - _utf16_units("\n".join([headline, suffix, body]))
    named = _name(display, room) + suffix
    return "\n".join(line for line in (headline, named, body, asked) if line)


def _lines(
    shown: tuple[AgentActivity, ...], details: list[str | None], bulleted: bool
) -> list[str]:
    """Every observation's detail as a collapsed quotation: alone, or under its own bullet.

    A detail is already escaped by the time it reaches here.

    **`<blockquote expandable>`, and never `<expandable_blockquote>`.** The second is what the
    API documentation's own HTML section was read as naming, and it is refused outright --
    `can't parse entities: Unsupported start tag` -- which takes down every notification
    carrying a detail, not merely its formatting, and under DEC-049 a permanently-refused
    group stops the whole delivery pass. Measured against the live API on 2026-09-06:
    `docs/acceptance-2026-09-06-telegram-expandable.md`.

    **A group's details are quoted too, by the owner's decision of 2026-09-06.** This folded
    each detail onto its bullet until then, on the argument -- recorded in `activity_text`'s
    docstring and still worth reading -- that a detail on its own line gives three
    observations six lines with nothing saying which text belongs to which headline. The
    measurement that overturned it: three observations rendered 858 characters, all of it
    inline, against 310 for one collapsed observation, so the message that was *harder* to
    take in at a glance was the one that had not been collapsed. Collapsing answers the
    original objection rather than ignoring it -- a collapsed quote occupies about a line, and
    it sits directly beneath the bullet it belongs to.
    """
    if not bulleted:
        detail = details[0] if details else None
        return [_quote(detail)] if detail else []
    lines: list[str] = []
    for activity, detail in zip(shown, details, strict=True):
        lines.append(
            f"{_BULLET}"
            + kind_headline(
                activity.kind,
                _ask_of(activity),
                limit=activity.limit,
                observed_at=activity.observed_at,
                background=activity.background,
            )
        )
        if detail:
            lines.append(_quote(detail))
    return lines


def _quote(detail: str) -> str:
    """One collapsed quotation. The single place the tag is spelled."""
    return f"<blockquote expandable>{detail}</blockquote>"


def render_activity(
    group: SessionGroup, *, display: str, open_session: str | None, ask: AskView | None = None
) -> RenderedMessage:
    """Render one session's group as the whole message the owner receives about it.

    Pure, and deliberately ignorant of Telegram's transport: it is handed the session's
    display identity and an already-minted callback token because resolving either would mean
    this renderer reaching for a store, and the rendering is the part worth testing
    exhaustively.
    """
    return _notification(
        activity_text(group, display=display, ask=ask),
        open_session,
        () if ask is None else ask.rows,
        number=getattr(display, "number", None),
    )


def _notification(
    text: str,
    open_session: str | None,
    answers: tuple[tuple[Button, ...], ...] = (),
    *,
    number: int | None = None,
) -> RenderedMessage:
    """A notification's text under its buttons: the single barless render this module makes.

    The answers to an ask the text shows, then `↗ Open #n` alone on its row.

    Shared by every message a notification can become -- the news itself, and a line retired to
    "Limit lifted" -- so the choke-point sweep counts one call however many shapes it takes.
    """
    for row in answers:
        for answer in row:
            _validate_callback(answer.callback_data)
    keyboard = answers
    if open_session is not None:
        _validate_callback(open_session)
        keyboard = (*keyboard, (open_button(number, open_session),))
    return render_message(text, keyboard)


def _silence(heard: SessionGroup) -> dict[str, object]:
    """What a new message is sent with so that it makes no sound: only when all it brings is a
    pause. `heard` is what this pass heard, not the older lines a replacement carries."""
    if all(activity.kind is ActivityKind.PAUSED for activity in current(heard.activities)):
        return {"disable_notification": True}
    return {}


def _asks(activities: Iterable[AgentActivity]) -> bool:
    return any(activity.kind is ActivityKind.NEEDS_ANSWER for activity in activities)


def _ask_of(activity: AgentActivity) -> str | None:
    """The ask class, or nothing at all when nothing reported one.

    The sibling of `_detail_of`, and it exists for the reason that one exists. `_detail_of`'s
    guard was source-side-only until a reviewer on 2026-08-30 called it convention-only and it
    was moved to the boundary that renders. Adding `ask` beside `detail` reopened exactly that
    gap: the rule "an observation nothing reported must not arrive carrying words" rested again
    on `observe_codex_action_required` remembering not to set one, with nothing at the
    renderer.

    So the guard is keyed on confidence here too. An inferred observation may not borrow words
    from *either* field -- a title-derived wait that said "about a shell command" would be this
    service describing a pane it deliberately never read.
    """
    return None if activity.confidence is ActivityConfidence.INFERRED else activity.ask


def _detail_of(activity: AgentActivity) -> str | None:
    """What the agent said, or nothing at all when nothing said it.

    **Keyed on confidence, not on a kind, and that is the correction.** This dropped `detail`
    for one named kind until 2026-08-30, which made the guard structural for exactly as long as
    that kind existed and convention-only the moment it was retired: the rule then rested
    entirely on `observe_codex_action_required` remembering to pass `detail=None` at the source,
    with nothing at the boundary that renders it. A second reviewer found the gap the same day
    it was opened.

    The rule the old branch was really enforcing is not about `quiet`. It is that **an
    observation nothing reported must not arrive carrying words**, because the failure is silent
    and specific: the last line of an idle screen, or a title, rendered under the session's name
    reads exactly like a parting statement the agent chose to make. `ActivityConfidence.INFERRED`
    is precisely the set that rule covers, so it is what this asks.

    A future inferred kind that legitimately carries the agent's own words would need an
    exception here, deliberately -- which is the right way round. Defaulting to drop costs such
    a kind one edit in one place; defaulting to pass costs the owner a sentence they believe.
    """
    return None if activity.confidence is ActivityConfidence.INFERRED else activity.detail


class StandingNotificationStore:
    """The process-local sibling of
    :class:`~remote_agents.adapters.sqlite.standing_notification_store.SQLiteStandingNotificationStore`.

    For a composition with no database behind it. A notifier composed on this one sends a
    session a *second* notification after a restart instead of amending the one already in the
    chat; that is acceptable in a test or a scratch composition and is not what the service
    runs -- `_private_boundary` hands it the durable store, for the reason
    :class:`~remote_agents.ports.standing_notification.StandingNotificationPort` records.
    """

    def __init__(self) -> None:
        self._standing: dict[tuple[int, str], StandingNotification] = {}

    def standing(self, chat_id: int) -> tuple[StandingNotification, ...]:
        return tuple(
            notification
            for (chat, _session), notification in self._standing.items()
            if chat == chat_id
        )

    def notification(self, chat_id: int, session_id: str) -> StandingNotification | None:
        return self._standing.get((chat_id, session_id))

    def record(self, chat_id: int, notification: StandingNotification) -> None:
        if notification.message_id <= 0:
            raise ValueError("a standing notification must name a real Telegram message")
        self._standing[(chat_id, notification.session_id)] = notification

    def forget(self, chat_id: int, session_id: str, message_id: int | None = None) -> None:
        key = chat_id, session_id
        held = self._standing.get(key)
        if held and (message_id is None or held.message_id == message_id):
            del self._standing[key]


_MAXIMUM_SENDS_PER_PASS = 10
"""The ceiling the per-(session, kind) limit cannot provide, because it is per key.

That limit collapses one session repeating itself; it says nothing about many sessions
speaking at once. Twenty managed sessions stopping together are twenty *distinct* keys, none
suppressing any other, and each notification costs two Bot API calls -- past Telegram's
per-chat rate, at which point the 429s land in the retry queue and the backlog grows against
its own cap.

Ten per pass against a thirty-second poll averages a third of a message per second. *Averages*
is the honest word and was not the word here before: the sends are not paced within a pass, so
ten of them go out back to back -- ten `sendMessage`, ten `editMessageReplyMarkup`, and the live
view's delete-and-resend -- and no `AIORateLimiter` is installed on the application. The bound is
therefore a burst ceiling that happens to be under the *average* rate, not a rate limiter.

It degrades safely, which is why the number stands rather than the pacing being built: a 429
raises out of the send, `deliver` holds that group and stops the pass, and the rest waits. So the
failure mode of the optimistic reading is a slower pass, not a lost notification. Nothing is
dropped: the remainder stays queued and the next pass takes it, so a genuine burst arrives spread
out rather than refused. This is the only bound here that is about the *chat* rather than about
one session's news.
"""

_MAXIMUM_PENDING = 200
"""How many undelivered notifications are worth holding while Telegram is unreachable.

The drain has already deleted the spool files by the time a send is refused, so this queue is
the only remaining copy -- which is the argument for holding some, and the reason it cannot be
unbounded. An outage long enough to overflow this has produced news too stale to send anyway,
so the oldest is dropped and said out loud.

**Two hundred, and the number is `application.activity.MAXIMUM_DRAIN`'s rather than a taste.**
At a hundred it was half of what one drain may hand over in a single call, so a service that had
been down -- exactly the case `MAXIMUM_DRAIN`'s own docstring contemplates -- evicted a hundred
records inside `application.notification_policy.enqueue` before a single send was
attempted, and the drain had already unlinked
them from disk. `drain_activity` goes to real trouble to take the *oldest* records so its bound
cannot truncate whole sessions; the notifier then discarded exactly that oldest half. The two
bounds were set against each other across the seam. It is not imported, and the reason given
here used to be that an adapter importing the application layer would invert this project's
dependencies (DEC-001). That was false: `check_imports.py` has let the two *driver* adapters,
`telegram` and `tui`, reach `remote_agents.application` since the local terminal landed, and
this module imports `application.notification_policy` a few dozen lines above. The honest
reason is smaller. The two bounds answer different questions -- how much one drain hands over
in a call, how much this queue holds while Telegram is unreachable -- and they only happen to
want the same number today, so the coupling is written down where a reader meets it rather than
made structural. The drain's constant is still the one to look at if either moves, and if they
are ever meant to be one number then importing it is permitted and is the better answer.

That there is nothing *behind* this cap is DEC-026 rather than an omission. A durable queue was
weighed and declined: it buys back a convenience at the price of a schema migration and a second
spool that must then be drained, bounded and reasoned about forever. So this number is the only
bound there is, and what it turns away is dropped rather than spilled anywhere.
"""


class ActivityNotifier:
    """Send each observation to the owner, at least once, and never as a storm.

    *At least once*, not exactly once, and the difference is not pedantry. The Bot API offers
    no idempotency key on `sendMessage`, so a send that succeeds on Telegram's side and then
    times out on the way back is indistinguishable here from one that never landed -- and the
    only safe answer to that ambiguity is to retry, which can duplicate. The rate limit is what
    bounds the consequence: a duplicate of the same kind for the same session inside the window
    is collapsed. Claiming "exactly once" would be claiming a guarantee the transport does not
    offer.

    It holds three pieces of state, and each answers a failure the others cannot:

    - **`_pending`** is the retry queue. `drain_activity` deletes a record before returning it,
      so an activity that reaches this object and is not sent exists nowhere else. A send that
      Telegram refuses therefore leaves the activity at the head of the queue rather than
      dropping it, and the next pass tries again. *Nowhere else* includes disk: DEC-026 keeps
      this queue in memory with no durable counterpart, so a restart takes whatever it is
      holding with it.
    - **`_standing`** is which message each session's notification is, and it is the one piece
      of this object's state that is *not* process-local. It has to outlive the process for the
      same reason the live view's anchor does: a restart that forgets which message a session
      owns sends it a second one on the session's next report, and leaves the first sitting in
      the chat with nobody able to collect it. That is a durable store rather than a dict
      (`StandingNotificationPort`), and it is not the durable queue DEC-026 declined -- nothing
      here is drained, and a row names a message the owner is already looking at.
    - **`_bot`** arrives after construction. The boundary is built by the composition root
      long before there is a Telegram application to speak through, and a pass that runs
      before `attach` holds its activities rather than losing them.

    Delivery is **send, then mint, then attach the keyboard**, which is the one ordering with
    no race in it. `bind_pending` adopts every unbound token in the chat, so a token minted
    before an awaited send can be claimed by a render that interleaved with it -- binding the
    notification's button to the live view, where nothing draws it, and binding the live view's
    buttons to a notification. Minting against a message id that already exists closes that
    window rather than narrowing it.
    """

    def __init__(
        self,
        *,
        view: LiveView,
        callbacks: CallbackStatePort,
        owner_user_id: int,
        display: Callable[[str], Awaitable[str | None]],
        standing: StandingNotificationPort | None = None,
        finished: Callable[[tuple[str, ...]], Awaitable[tuple[str, ...]]] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        flood: FloodGate | None = None,
        asks: Asks | None = None,
    ) -> None:
        #: What each session's message shows of the permission it waits on, or None where the
        #: composition can answer none.
        self._asks = (
            None
            if asks is None
            else AskBook(
                asks, callbacks, owner_user_id=owner_user_id, chat_id=view.chat_id, now=now
            )
        )
        #: The chat-wide "not yet", shared with every other sender, or a private one where a
        #: composition wired none. Read before a pass and written when Telegram refuses: this
        #: pass used to retry straight through a flood ban every thirty seconds, because its
        #: own `except Exception` caught the refusal and held the activity for retry without
        #: ever asking what the refusal said.
        self._flood = flood if flood is not None else FloodGate()
        self._view = view
        self._callbacks = callbacks
        self._owner_user_id = owner_user_id
        self._display = display
        self._now = now
        self._bot: object | None = None
        self._pending: deque[AgentActivity] = deque()
        #: Consecutive refusals per session, for DEC-049's three-strike rule. The rule is
        #: `application/notification_policy`'s; the count stays here (DEC-044).
        self._refusals: dict[str, int] = {}
        #: Whether the pass that just ran delivered anything, so `_report_backlog` can tell an
        #: outage from an ordinary pass that merely deferred a group past the per-pass ceiling.
        self._sent_this_pass = False
        self._standing = standing if standing is not None else StandingNotificationStore()
        #: Which of the sessions holding a notification have stopped being worth one, or None
        #: in a composition with no lifecycle to ask. See `retire_finished`.
        self._unsaved: dict[str, StandingNotification] = {}
        self._finished = finished
        #: Serialises a delivery pass and a lift's `retire_line`, which each read the standing
        #: record, await Telegram, and write it back. Not every writer: the owner's press path
        #: forgets a record outside it, and a press racing either one is left as it was.
        self._lock = asyncio.Lock()

    def attach(self, bot: object) -> None:
        """Learn which Telegram application to speak through, once there is one."""
        self._bot = bot

    def forget(self, session_id: str, message_id: int | None = None) -> None:
        """Give up the standing message for a session, so its next news starts a new one.

        Called when the message has left the chat: the owner pressed its button and `service`
        discarded it. Without this the next report would send a replacement and then try to
        delete a message that is already gone -- harmless, since `discard` treats "already
        gone" as the wanted state, but it would also carry the consumed message's lines into
        the new one. The owner has read those and acted on them; the new message is about
        what has happened since.

        **`message_id` names the message that was actually discarded, and a mismatch means
        forget nothing.** A stale notification can outlive the record of it -- the chat holds
        whatever was sent before this table existed, and a mint that fails leaves a message
        with no record at all -- so the button the owner pressed is not always the button on
        the message this session currently owns. Forgetting on the strength of the session id
        alone then threw away the record of a message still standing in the chat, and the next
        report started a *third* one beside it: the very accumulation this is here to prevent,
        triggered by pressing the button on the leftover. Passed None, it forgets regardless,
        which is the older contract and is what a caller with no message in hand gets.
        """
        if message_id is not None:
            standing = self._recall(session_id)
            if standing is not None and standing.message_id != message_id:
                _LOG.info(
                    "a notification the owner pressed was not this session's current one; "
                    "the standing message is kept"
                )
                return
        self._standing.forget(self._view.chat_id, session_id, message_id)
        self._unsaved.pop(session_id, None)

    async def dismiss(self, bot, session_id: str, message_id: int) -> None:
        async with self._lock:
            self._callbacks.prune_for_message(self._view.chat_id, message_id)
            if await self._view.retire_notice(bot, message_id) is not False:
                self.forget(session_id, message_id)

    def _recall(self, session_id: str) -> StandingNotification | None:
        """Which message this session owns, whichever process put it there."""
        return self._unsaved.get(session_id) or self._standing.notification(
            self._view.chat_id, session_id
        )

    def _remember(
        self, session_id: str, message_id: int, activities: tuple[AgentActivity, ...], token: str
    ) -> None:
        self._save(StandingNotification(session_id, message_id, activities, token))

    def _save(self, notice: StandingNotification) -> None:
        try:
            self._standing.record(self._view.chat_id, notice)
        except Exception:
            # Telegram accepted the message. Retry the local write without another send.
            self._unsaved[notice.session_id] = notice
            _LOG.warning("deferring the standing record of an accepted activity notification")
        else:
            self._unsaved.pop(notice.session_id, None)

    async def retire_finished(self) -> int:
        async with self._lock:
            return await self._retire_finished()

    async def _retire_finished(self) -> int:
        """Take out of the chat every notification whose session has stopped being one.

        A notification makes one claim -- *an agent was working, and it has stopped, and you
        may want to open it* -- and a session the owner has stopped, force-stopped or closed
        has already answered that. The message then sits in the chat offering to open something
        that has ended, and it goes on pushing the menu up the screen. `_display_for` has
        always refused to send a *new* one about such a session; what it could not do is
        collect the one already sent.

        **Asked of the lifecycle on every delivery pass, because the stop is not always
        ours.** The local console stops sessions in a different process against the same
        database (DEC-005's second writer), so a notifier that only heard about the presses it
        served would leave the console's stops standing forever -- and a stop that happened
        while this process was not running would be heard about by nobody. Polling the records
        covers all three with one path.

        `service` also calls this the moment it serves a stop itself. That is about timing and
        nothing more: it makes the owner watch their own stop take its notification with it
        rather than find it gone half a minute later, and removing it would cost the speed,
        never the guarantee.

        Only the *message* is retired. The observation stays in `agent_activity`, so the local
        feed still shows what the agent did -- the owner asked for the alert to go, not the
        history, and those are two different surfaces reading two different things.

        Never raises: this runs inside the delivery pass, and a sweep that fails is not a
        reason for notifications to stop being delivered.
        """
        if self._bot is None or self._finished is None:
            return 0
        try:
            held = self._standing.standing(self._view.chat_id)
            if not held:
                return 0
            finished = set(await self._finished(tuple(one.session_id for one in held)))
        except Exception:
            _LOG.warning("could not ask which notified sessions have finished")
            return 0
        retired = 0
        for notification in held:
            if notification.session_id in self._unsaved or notification.session_id not in finished:
                continue
            try:
                # Pruned before the delete, for `service`'s reason on the press path: a token
                # that outlives its message is the dead button the callback store exists to
                # make impossible.
                self._callbacks.prune_for_message(self._view.chat_id, notification.message_id)
                removed = await self._view.retire_notice(self._bot, notification.message_id)
                if removed is False:
                    continue
                self._standing.forget(
                    self._view.chat_id, notification.session_id, notification.message_id
                )
            except Exception:
                # Left standing, deliberately. The record is what says the message is ours to
                # collect, so dropping it here would strand the message in the chat with
                # nothing able to try again -- and the next pass is thirty seconds away.
                _LOG.warning("could not remove the notification of a session that has finished")
                continue
            retired += int(removed is True)
        return retired

    async def deliver(self, activities: Iterable[AgentActivity]) -> int:
        """Take a pass's observations and answer how many reached the owner.

        Never raises. This runs on the periodic task beside the one that serves the owner, and
        a notification failing is not a reason for the service to stop noticing things.

        Held under the lock `retire_line` shares, for the reason given there.
        """
        async with self._lock:
            return await self._deliver(activities)

    async def _deliver(self, activities: Iterable[AgentActivity]) -> int:
        """`deliver`'s pass, run under the lock."""
        for session_id, held in enqueue(self._pending, activities, maximum=_MAXIMUM_PENDING):
            # The rule is the policy's; the sentence is this surface's (DEC-043). It now names
            # the session that paid -- BL-032, taken deliberately and on its own, which is the
            # only way it was ever going to be taken. The relocation that made it possible
            # (the policy hands back who paid) deliberately did *not* take it: an operator
            # greps this line, so its text is behaviour, and a nicer sentence is the easiest
            # kind of behaviour change to ship unnoticed inside a refactor -- no test would
            # have objected and the diff reads as cleanup. So it was reverted then and the
            # wording pinned, and taking it now meant editing that pin on purpose.
            #
            # The count stays beside the id rather than being replaced by it. A session id
            # answers "whose news was lost" and the tally answers "how much of the queue that
            # session was holding when it paid", which is what says whether this is one chatty
            # session or a queue under pressure everywhere.
            #
            # One thing here also moved at the relocation: the line used to be written inside
            # `_evict`, as each deletion happened, and is now written once per batch after
            # `enqueue` returns. Count, order and the pre-deletion tally are identical and
            # nothing else logs in between, so no operator can tell.
            _LOG.warning(
                "the notification queue is full; dropping the oldest held for session %s (%d held)",
                session_id,
                held,
            )
        if self._bot is None:
            return 0
        for notice in tuple(self._unsaved.values()):
            self._save(notice)
        if self._flood.held():
            # Telegram has told this chat to wait. Holding the queue is what this pass already
            # does with a refusal; doing it without spending the request is the whole
            # difference, and it is the difference between waiting a ban out and extending it.
            _LOG.debug(
                "activity notifications held: %.0fs left on the chat's flood hold",
                self._flood.remaining(),
            )
            return 0
        # Before the sends, not after. A session the owner has just stopped may also be
        # holding an observation in the queue; retiring first means its message leaves the
        # chat and `_display_for` then declines the leftover, rather than the pass amending a
        # message one line above the one that deletes it.
        await self._view.sweep_cleanup(self._bot)
        await self._retire_finished()
        if self._flood.held():
            return 0
        self._sent_this_pass = False
        # Grouped from the *whole* queue rather than from this pass's arrivals, which is what
        # makes a held group merge with news that came in since: an activity Telegram refused
        # last pass and one spooled a minute later belong to the same session and must leave
        # as one message, or the grouping has bought the owner nothing.
        held: list[AgentActivity] = []
        sent = 0
        arrived_at_the_bottom = rang = False
        refused_sessions: list[str] = []
        for group in grouped_for_delivery(self._pending):
            if group.session_id in self._unsaved or sent >= _MAXIMUM_SENDS_PER_PASS:
                held.extend(group.activities)
                continue
            try:
                delivered, alerted, still_owed = await self._send(group)
            except Exception as refusal:
                # Held whole. The record is already off disk -- the drain deletes before it
                # returns (DEC-013 cost 3) and DEC-026 keeps this queue in memory with nothing
                # behind it -- so an activity neither sent nor held here is gone outright.
                #
                # **The pass no longer stops here (DEC-049), and giving that up is the price
                # of telling poison from an outage.** It used to stop, to keep the order and
                # to avoid hammering a Telegram that had just refused us. But a refusal on its
                # own says nothing about *why*: a 400 on a malformed message and a network
                # that is down look identical from here. The one signal that separates them is
                # whether anything else got through in the same pass, and reading that signal
                # means attempting the other sessions instead of stopping at the first
                # refusal. So the strike is applied after the loop, not inside it.
                if isinstance(refusal, RetryAfter):
                    # The one refusal that says when to come back. Recorded on the shared gate
                    # so every sender waits it out, not just this pass.
                    remaining = refusal.retry_after
                    self._flood.hold_off(
                        remaining.total_seconds()
                        if hasattr(remaining, "total_seconds")
                        else float(remaining)
                    )
                _LOG.warning("could not deliver an activity notification; holding it for retry")
                held.extend(group.activities)
                refused_sessions.append(group.session_id)
                continue
            # A backstop, and disclosed as one: on every reachable path today `forget_absent`
            # below already clears this, because a session that delivered has left the queue.
            # The arm that needs it is a session that delivers *and stays queued* -- one whose
            # message could not hold every line -- and that is out of ordinary reach for the
            # same reason `unsaid`'s own test records: there are fewer kinds than the five
            # lines a message carries. Mutating this line away fails no test in the suite, so
            # it is kept on the argument rather than on evidence: without it such a session
            # would carry its old strikes into its next refusal and be abandoned for failures
            # it had already recovered from.
            delivered_before(self._refusals, group.session_id)
            sent += int(delivered)
            arrived_at_the_bottom = arrived_at_the_bottom or alerted
            rang = rang or (alerted and not _silence(group))
            # What the message could not spell out is owed, not spent.
            held.extend(still_owed)
        if sent and refused_sessions:
            # **A strike counts only when the service was otherwise working.** Something
            # reached the owner this pass, so Telegram is up and the credentials are good;
            # a session refused *in that pass* is being refused about itself. When nothing
            # got through, every refusal is evidence about the outage rather than about any
            # one session, and no strike is recorded -- which is what stops a half-hour of
            # Telegram being unreachable from quietly eating a session's news every three
            # passes.
            abandoned = {
                session_id
                for session_id in refused_sessions
                if refused_too_often(self._refusals, session_id, limit=REFUSALS_BEFORE_ABANDONING)
            }
            for session_id in abandoned:
                # Dropped silently, by the owner's decision: this is the notification path, so
                # telling them here means sending a message about a message that could not be
                # sent, to the chat that just refused one. The journal is where it goes, which
                # is where every other drop in this module goes.
                _LOG.warning(
                    "giving up on an activity notification after %d refusals; "
                    "dropping %d observation(s) for session %s",
                    REFUSALS_BEFORE_ABANDONING,
                    sum(1 for activity in held if activity.session_id == session_id),
                    session_id,
                )
            if abandoned:
                held = [activity for activity in held if activity.session_id not in abandoned]
        await self._draw_owed_asks()
        if sent:
            # A console stop can commit while Telegram is accepting an alert.
            await self._retire_finished()
        self._sent_this_pass = sent > 0
        # What is held is the *collapsed* set, not what arrived: two identical observations are
        # one thing said twice, and re-holding both would resurrect a duplicate the next pass
        # has already been told to fold.
        self._pending = deque(held)
        forget_absent(self._refusals, (activity.session_id for activity in self._pending))
        if arrived_at_the_bottom:
            # Once per pass, not once per message: the menu only has to end up below the last
            # notification, and moving it five times to get there would delete and re-send the
            # owner's screen five times.
            #
            # And only when something actually *arrived* at the bottom. A pass that merely
            # amended standing messages moved nothing below the menu, and moving it anyway
            # would delete and re-send the owner's screen -- a message arriving on their phone,
            # which is the whole cost the silent amendment was chosen to avoid.
            try:
                # A pause arrives without a sound, and the menu sent below it must not ring for it.
                await self._view.move_to_bottom(self._bot, silent=not rang)
            except Exception:
                # The notifications are delivered and that is the part that matters. A menu
                # that stayed where it was is the behaviour of every build before this one.
                _LOG.warning("could not move the live view below the notifications")
        self._report_backlog()
        return sent

    def _ask_view(self, group: SessionGroup, message_id: int | None) -> AskView | None:
        """The ask `group`'s message shows, while it still has a question on it. `message_id` is
        None for a message not sent yet: its answers are minted once it exists."""
        if self._asks is None or not _asks(group.activities):
            return None
        return self._asks.view(group.session_id, message_id)

    async def refresh_asks(self) -> None:
        """Keep the asks on the standing messages true: one answered in its pane loses its buttons,
        and one that replaced it is shown. Only edits, and only when something changed: a message
        that arrives is a report's to send (DEC-034)."""
        if self._asks is None or self._bot is None or self._flood.held():
            return
        # Read before the lock: an agent slow to say must not hold up another's notice.
        due = [one for one in self._asking() if self._asks.due(one)]
        await asyncio.gather(*(self._asks.look(one, standing=True) for one in due))
        await self._draw_asks()

    def _asking(self) -> dict[str, StandingNotification]:
        """The standing messages with a question on them."""
        try:
            held = {one.session_id: one for one in self._standing.standing(self._view.chat_id)}
        except Exception:
            _LOG.warning("could not read which notices stand", exc_info=True)
            return {}
        held |= self._unsaved
        return {key: one for key, one in held.items() if _asks(one.activities)}

    async def _draw_asks(self) -> None:
        async with self._lock:
            await self._draw_owed_asks()

    async def _draw_owed_asks(self) -> None:
        """`_draw_asks`, under the lock."""
        if self._asks is None or self._bot is None or self._flood.held():
            return
        asking = self._asking()
        self._asks.keep(asking)
        for session_id, standing in asking.items():
            try:
                await self._draw_ask(standing)
            except RetryAfter as refusal:
                self._hold_off(refusal)
                return
            except Exception:
                self._asks.not_drawn(session_id)
                _LOG.warning(
                    "the permission ask on a notice for %s could not be redrawn",
                    session_id,
                    exc_info=True,
                )

    async def _draw_ask(self, standing: StandingNotification) -> None:
        """Make one standing message say what its ask is now, if it does not already."""
        assert self._asks is not None
        session_id = standing.session_id
        revision = self._asks.owed(session_id)
        if revision is None:
            return
        display = await self._display(session_id)
        if display is not None:
            # Text and keyboard in one edit, with no await between: a button never stands under
            # another ask's words.
            revision = self._asks.owed(session_id) or revision
            self._asks.arm(session_id, standing.message_id)
            group = SessionGroup(session_id, standing.activities)
            rendered = render_activity(
                group,
                display=display,
                open_session=standing.token or None,
                ask=self._ask_view(group, standing.message_id),
            )
            if not await self._view.amend_apart(
                self._bot,
                standing.message_id,
                {
                    "text": rendered.text,
                    "parse_mode": ParseMode.HTML,
                    "reply_markup": _markup(rendered.keyboard),
                },
            ):
                _LOG.warning("a notice for %s can no longer show its permission ask", session_id)
        self._asks.drawn(session_id, revision)

    def take_ask(
        self, session_id: str, token: str
    ) -> tuple[PendingPermission | PendingForm, Choice] | str:
        """`AskBook.take`: what a press on a notice's answer gives, or what to say instead."""
        return NO_LONGER_WAITING if self._asks is None else self._asks.take(session_id, token)

    async def answer_ask(
        self, session_id: str, expected: PendingPermission, answer: PermissionAnswer
    ) -> None:
        """Answer the ask a press took, and have the notice say what came of it."""
        assert self._asks is not None
        await self._asks.answer(session_id, expected, answer)
        await self._draw_asks()

    async def answer_question(self, session_id: str, shown: PendingForm, number: int) -> None:
        """The same for the one question of `shown`, answered with its option `number`."""
        assert self._asks is not None
        await self._asks.answer_question(session_id, shown, number)
        await self._draw_asks()

    async def offer_again(self, session_id: str) -> None:
        """A press on a question went nowhere: its notice gets new buttons, or what replaced it."""
        if self._asks is None:
            return
        self._asks.bare(session_id)
        await self._asks.look(session_id, standing=True)
        await self._draw_asks()

    def ask_told(self, session_id: str, ask: PendingPermission, said: str, answered: bool) -> None:
        """The session page answered this ask; its notice says so at the next pass."""
        if self._asks is not None:
            self._asks.told(session_id, ask, said, answered)

    def _hold_off(self, refusal: RetryAfter) -> None:
        remaining = refusal.retry_after
        self._flood.hold_off(
            remaining.total_seconds() if hasattr(remaining, "total_seconds") else float(remaining)
        )

    def pending_count(self) -> int:
        """How many observations are waiting on a Telegram that is not answering."""
        return len(self._pending)

    def _report_backlog(self) -> None:
        """Say, every pass, that undelivered notifications are being held in this process.

        The queue is process-local and there is no durable counterpart, which is a deliberate
        limitation rather than an oversight -- the spool it came from deletes before it
        delivers, so the same "lost on a crash" cost is already accepted one layer down.
        DEC-026 is where that cost was looked at again at the size an outage reaches, a hundred
        held notifications rather than the one DEC-013 reasoned about, and left where DEC-013
        recorded it: the session itself is the authoritative record of what an agent did, so
        what a restart destroys is the owner being *told* rather than the fact. What was
        missing was any way for an operator to *know* it applies right now: a restart
        during an outage takes the whole backlog with it, and nothing said the backlog existed.
        Saying it on every pass makes the window visible in the journal while it is open,
        rather than inferable afterwards from a notification that never came.
        """
        if self._pending and not self._sent_this_pass:
            # Guarded on *nothing having been sent*, because an ordinary pass that deferred a
            # group past the per-pass ceiling also leaves a non-empty queue, and warning on
            # that made the line fire on eight of forty healthy passes in simulation -- which
            # is how a warning added to make an outage visible becomes something an operator
            # learns to scroll past.
            _LOG.warning(
                "holding %d undelivered notification(s) in memory; a restart now loses them",
                len(self._pending),
            )

    async def _send(self, group: SessionGroup) -> tuple[bool, bool, tuple[AgentActivity, ...]]:
        """Deliver one session's news as one message, and answer what is still owed.

        Returns whether a message went out, and the observations it did *not* spell out --
        which the caller holds for the next pass rather than dropping. A group larger than
        `_MAXIMUM_LINES_PER_MESSAGE` is folded into "and N earlier", and those observations
        have then been neither shown nor sent; discarding them loses agent output permanently,
        since the drain deleted the record before it ever reached this queue.

        Declining is not failing: a group the rate limit emptied and a session that can no
        longer be named are both finished business, so the caller drops them rather than
        holding them. Only a raise means "try again".

        **There is no suppression window; what a message carries is decided by comparing
        what was said.** A window used to gate this, and the history is worth keeping because
        both of its defects were about suppression outliving its reason. It first filtered the
        *group*, deleting a queued observation while a message to that very session went out
        with four of its five lines unused. Corrected to gate the whole message, it then read
        its own suppression as evidence: a kind held back by its window was absent from the
        message, and the window's own bookkeeping scored that absence as "the session
        reported something different, so the held kind is not repeating", so a standing
        condition backed off to
        sixty-four minutes was absent from sixty-three of every sixty-four minutes' messages
        and never advanced past the first step -- measured at 75 to 255 notifications overnight
        where the taper intended 12.

        Both are gone with the window itself (DEC-048). What remains does the same job without
        destroying anything: an identical re-render returns early below, and news already
        alerted is amended in silently. The taper's last argument was a Bot API call per
        session per pass, and `_MAXIMUM_SENDS_PER_PASS` bounds that already.

        **A repeat is written into the message the owner already has; only news they have not
        been alerted to is allowed to arrive (DEC-034).** This is the second correction the
        owner asked for, and it is about the phone rather than the chat. Replacing a standing
        message keeps the chat at one message per session -- the whole of the previous fix, and it
        worked -- but every replacement is a `sendMessage`, so an agent finishing a turn every
        few minutes still buzzed the phone every few minutes and left the owner watching one
        message jump to the bottom of the chat over and over. `unheard` is the test: a kind the
        standing message does not already carry has never been put in front of them and earns a
        message that arrives, while a fresher `completed` behind a `completed` is the same news
        in newer words and is amended in silently. The first alert is as fast as it ever was;
        what is taken away is the second and later copies of it.

        **`needs_answer` is the exception, and it is the reason the window could go (DEC-048).**
        A second question is not the first one asked again -- it is the agent blocked on
        something else, and the owner cannot answer what they were never shown. So a
        `needs_answer` whose text matches none of the standing ones counts as unheard and
        arrives. A `limit_reached` on a window the standing message does not already name is
        the second exception (BL-110): a 5-hour stop and then a weekly one are two different
        waits. Every other kind keeps the kind-only rule above.

        """
        # What later news made obsolete is gone before anything is shown or owed: a question
        # drained in the same pass as a newer finish is already answered, and holding it as
        # unsaid would re-queue it every pass. The standing paths prune again through `merged`,
        # which also retires the lines the message was carrying (limit-lifecycle sub-plan 2).
        group = SessionGroup(group.session_id, current(group.activities))
        standing = self._recall(group.session_id)
        # **No suppression window. Removed 2026-08-23 by the owner's decision (DEC-048).**
        #
        # A window gated every delivery here, an amendment included, and a gated observation
        # was neither sent nor held -- `deliver` dropped it, and the drain had already deleted
        # the record, so it was gone outright. That was BL-002: a genuinely new question
        # arriving behind a repeating `needs_answer` was destroyed rather than delayed, and the
        # owner was never told, at any later pass, that the question they were reading had been
        # superseded.
        #
        # What the window was for is now done, better, by comparing what was actually said. An
        # identical repeat returns early below ("the re-render would say exactly what the
        # message already says") and costs nothing; news the owner has already been alerted to
        # is amended into the standing message silently, which is the whole of the 3am problem
        # the taper was built for. The one cost the window's own comment claimed to bound --
        # "a Bot API call per session per pass" -- is bounded already by
        # `_MAXIMUM_SENDS_PER_PASS`, which counts amendments too (`sent += int(delivered)`).
        #
        # So the taper was suppressing content while two later mechanisms suppressed the
        # interruption, and only the content suppression was ever irreversible.
        display = await self._display(group.session_id)
        if display is None:
            # Two refusals arrive as one `None`, and this module is deliberately unable to
            # tell them apart: the session cannot be named, or it is no longer one worth
            # speaking about. Both are finished business rather than a failed send, so both
            # get the same treatment here -- dropped, not held for retry. Which of the two it
            # was is decided and logged by the boundary that owns the lifecycle
            # (`service._display_for`), because a notifier that branched on session state
            # would be a driver adapter making lifecycle policy (DEC-001).
            _LOG.info("dropping an activity this service will not speak about")
            return False, False, ()

        # A second ask is news however alike the agent words it (DEC-048), and one the owner
        # answered before its report got here is not.
        news = settled = False
        newest = max(activity.observed_at for activity in group.activities)
        if self._asks is not None and _asks(group.activities):
            await self._asks.look(group.session_id, standing=standing is not None)
            news = self._asks.news(group.session_id)
            settled = self._asks.answered_since(group.session_id, newest)
        if standing is not None:
            carried = merged(standing.activities, group.activities)
            if carried == standing.activities and not news:
                if not standing.token:
                    token = await self._mint(group, standing.message_id, display=display)
                    if token:
                        self._remember(group.session_id, standing.message_id, carried, token)
                # The re-render would say exactly what the message already says -- the burst
                # case, an agent repeating one sentence. Nothing is sent, and nothing is held
                # either: the observations are already on the owner's screen, so they are
                # finished business rather than a debt. This is the collapse the rate limit
                # used to perform, now performed by comparing against what was actually said.
                return False, False, ()
            updated = for_update(
                group.session_id,
                carried,
                group.activities,
                limit=_MAXIMUM_LINES_PER_MESSAGE,
            )
            shown = shown_in_message(updated, limit=_MAXIMUM_LINES_PER_MESSAGE)
            fresh = unheard(standing.activities, shown)
            if settled and set(fresh) <= {ActivityKind.NEEDS_ANSWER}:
                fresh = ()
            if self._asks is not None and not news and ActivityKind.NEEDS_ANSWER in fresh:
                self._asks.passed(group.session_id, newest)
            if not news and not fresh:
                # Nothing here the owner has not already been alerted to, so this is the same
                # news in newer words: written into the message they have rather than sent as
                # one more. An amendment that answers False is not a failed delivery to retry
                # -- Telegram no longer accepts edits to this message. The fresh send takes
                # it, carrying the whole story rather than only what arrived this pass.
                # Rendered whole, keyboard included, because `editMessageText` replaces a
                # message's markup with whatever it is given -- and given none, it takes the
                # keyboard away. Sending only the text would have left the owner an amended
                # notification with no way to open the session it is about, which is most of
                # what the message is for and would have degraded on the *second* report
                # rather than the first.
                amended = render_activity(
                    updated,
                    display=display,
                    open_session=standing.token or None,
                    ask=self._ask_view(updated, standing.message_id),
                )
                if await self._view.amend_apart(
                    self._bot,
                    standing.message_id,
                    {
                        "text": amended.text,
                        "parse_mode": ParseMode.HTML,
                        "reply_markup": _markup(amended.keyboard),
                    },
                ):
                    token = standing.token or await self._mint(
                        updated, standing.message_id, display=display
                    )
                    self._remember(group.session_id, standing.message_id, shown, token or "")
                    return True, False, unsaid(group.activities, shown)
            await self._replace(standing, updated, shown, heard=group, display=display)
            return True, True, unsaid(group.activities, shown)

        return await self._send_afresh(group, group, display=display)

    async def _send_afresh(
        self,
        outgoing: SessionGroup,
        group: SessionGroup,
        *,
        display: str,
    ) -> tuple[bool, bool, tuple[AgentActivity, ...]]:
        """Start a session's message over, saying `outgoing` and owing against `group`.

        Two groups because the two questions differ once a message can be amended. `outgoing`
        is what the new message says -- the whole story when a standing message has been lost,
        so nothing the owner never read is silently dropped on the way to a fresh one -- while
        `group` is what this pass actually heard, and so what is still owed if a line did not
        fit.
        """
        message_id = await self._view.send_apart(
            self._bot,
            {
                "text": activity_text(
                    outgoing, display=display, ask=self._ask_view(outgoing, None)
                ),
                "parse_mode": ParseMode.HTML,
                **_silence(group),
            },
        )
        if self._asks is not None:
            self._asks.sent(group.session_id)
        shown = shown_in_message(outgoing, limit=_MAXIMUM_LINES_PER_MESSAGE)
        self._remember(group.session_id, message_id, shown, "")
        token = await self._mint(outgoing, message_id, display=display)
        if token:
            self._remember(group.session_id, message_id, shown, token)
        return True, True, unsaid(group.activities, shown)

    async def line_settled(
        self, session_id: str, kind: ActivityKind, *, observed_at: datetime
    ) -> bool:
        """Whether the stop's line is out of the queue and the chat free to be edited.

        Asked before the service's nudge (limit-lifecycle sub-plan 2 Task 3.3): a stop still
        waiting to be sent would reach the owner after the nudge, with nothing left to change
        its line, and a held chat could not be told the nudge was not sent.
        """
        async with self._lock:
            if self._bot is None or self._flood.held():
                return False
            return not any(
                retired_with(queued, session_id, kind, observed_at) for queued in self._pending
            )

    async def retire_line(
        self,
        session_id: str,
        kind: ActivityKind,
        *,
        observed_at: datetime,
        note: str | None = None,
    ) -> bool:
        """Take one line whose news is over out of the session's standing message.

        A lifted limit is the one case (limit-lifecycle sub-plan 2): the stop was news, and the
        lift is not -- DEC-031/097 admit no lift *message* -- so the line goes quietly. The line
        is the one observed at `observed_at`, never "the limit line": a newer stop that arrived
        since the lift was decided is still in force and keeps its line. The other lines stay
        and are amended in place, button and all. A message the line was the only line of is
        deleted, and one Telegram will no longer delete is amended to say the limit lifted
        (DEC-082's fallback) and then left alone: it is not this session's news any more, so its
        next report starts a new message.

        **Answers whether the stop is done with.** Without a nudge the lift pass records its
        outcome only then; after a nudge it has already recorded it, and keeps asking until
        this answers done. Done: the line was retired, or no message carries it -- later news
        retired it (Stage 1), the owner pressed it away, or a pass that crashed before recording
        already did this. Not done: the stop is still waiting in the queue to be sent, and
        would reach the owner after its lift with nothing left to retire it; or the session
        cannot be named right now. **Raises** when it cannot act at all -- no bot yet -- and
        for a kind no lift retires.

        **With a `note`** -- a `limit_resume.NotResumed` key -- the line is not dropped quietly:
        the service lifted the stop and could not send its nudge, and the owner must still see
        that. The line becomes "Limit lifted · didn't send …", below the lines that stay, or as
        the whole message when it was the only line. That only-line message is left alone
        afterwards, as the fallback's is; below kept lines, the note lasts until the session's
        next news redraws the message from what it keeps.

        Held under the delivery lock: both read the standing record, await Telegram, and write
        it back, and interleaved at an await one erased the other's news.
        """
        headline = _RETIRED_HEADLINES.get(kind)
        if headline is None:
            raise ValueError(f"a lift never retires a {kind.value} line")
        async with self._lock:
            if self._bot is None:
                raise RuntimeError("the notifier has no bot to speak through yet")
            if self._flood.held():
                # The chat's ban is every sender's (DEC-049): no request is spent inside it.
                return False
            try:
                return await self._retire_line(session_id, kind, observed_at, headline, note)
            except RetryAfter as refusal:
                remaining = refusal.retry_after
                self._flood.hold_off(
                    remaining.total_seconds()
                    if hasattr(remaining, "total_seconds")
                    else float(remaining)
                )
                return False

    async def _retire_line(
        self,
        session_id: str,
        kind: ActivityKind,
        observed_at: datetime,
        headline: str,
        note: str | None = None,
    ) -> bool:
        """`retire_line`'s work, under its lock and outside a flood hold."""
        noted = (
            None
            if note is None
            else f"{_KIND_EMOJI[kind]} <b>{headline}</b> · "
            + _NOT_RESUMED_WORDS.get(note, _NOT_RESUMED_WORDS[NotResumed.UNRECOGNISED])
        )
        if any(retired_with(queued, session_id, kind, observed_at) for queued in self._pending):
            return False
        standing = self._recall(session_id)
        if standing is None:
            return True
        kept = tuple(
            activity
            for activity in standing.activities
            if not retired_with(activity, session_id, kind, observed_at)
        )
        if len(kept) == len(standing.activities):
            return True
        display = await self._display(session_id)
        if kept:
            if display is None:
                return False
            still = SessionGroup(session_id, kept)
            ask = self._ask_view(still, standing.message_id)
            rendered = render_activity(
                still, display=display, open_session=standing.token or None, ask=ask
            )
            if noted is not None:
                text = f"{rendered.text}\n{noted}"
                if _utf16_units(text) <= MAX_TELEGRAM_TEXT_UNITS:
                    rendered = _notification(
                        text,
                        standing.token or None,
                        () if ask is None else ask.rows,
                        number=getattr(display, "number", None),
                    )
            if await self._view.amend_apart(
                self._bot,
                standing.message_id,
                {
                    "text": rendered.text,
                    "parse_mode": ParseMode.HTML,
                    "reply_markup": _markup(rendered.keyboard),
                },
            ):
                self._remember(session_id, standing.message_id, kept, standing.token)
            else:
                self._callbacks.prune_for_message(self._view.chat_id, standing.message_id)
                if await self._view.retire_notice(self._bot, standing.message_id) is False:
                    return False
                self.forget(session_id, standing.message_id)
            return True
        if noted is not None or not await self._view.discard(self._bot, standing.message_id):
            name = _name(display or "", MAX_TELEGRAM_TEXT_UNITS - _RESERVED_NAME_UNITS)
            lifted = _notification(
                "\n".join(
                    line
                    for line in (noted or f"{_KIND_EMOJI[kind]} <b>{headline}</b>", name)
                    if line
                ),
                None,
            )
            if not await self._view.amend_apart(
                self._bot,
                standing.message_id,
                {
                    "text": lifted.text,
                    "parse_mode": ParseMode.HTML,
                    "reply_markup": _markup(lifted.keyboard),
                },
            ):
                if await self._view.retire_notice(self._bot, standing.message_id) is False:
                    return False
        self._callbacks.prune_for_message(self._view.chat_id, standing.message_id)
        self.forget(session_id, standing.message_id)
        return True

    async def _replace(
        self,
        standing: StandingNotification,
        group: SessionGroup,
        shown: tuple[AgentActivity, ...],
        *,
        heard: SessionGroup,
        display: str,
    ) -> None:
        """Publish the new message before transferring ownership of the old one."""
        rendered = render_activity(
            group,
            display=display,
            open_session=standing.token or None,
            ask=self._ask_view(group, None),
        )
        message_id = await self._view.send_apart(
            self._bot,
            {
                "text": rendered.text,
                "parse_mode": ParseMode.HTML,
                "reply_markup": _markup(rendered.keyboard),
                **_silence(heard),
            },
        )
        if self._asks is not None:
            self._asks.sent(group.session_id)
        # Persist the accepted message and transfer its predecessor before callback work.
        self._remember(group.session_id, message_id, shown, "")
        try:
            moved = self._callbacks.rebind(self._view.chat_id, standing.message_id, message_id)
        except Exception:
            _LOG.warning("could not move the Open session callback", exc_info=True)
            moved = 0
        if moved and standing.token:
            self._remember(group.session_id, message_id, shown, standing.token)
        else:
            token = await self._mint(group, message_id, display=display)
            if token:
                self._remember(group.session_id, message_id, shown, token)
        try:
            await self._view.retire_notice(self._bot, standing.message_id)
        except Exception:
            # Replacement is already recorded, including cleanup of its predecessor.
            _LOG.warning(
                "could not remove the notification a replacement supersedes", exc_info=True
            )

    async def _mint(self, group: SessionGroup, message_id: int, *, display: str) -> str | None:
        """Give a message that already exists its Open session button, or answer that it has none.

        Shared by the first send and by a replacement whose rebind found nothing to move. The
        guard is wide on purpose, and the width is the point: an earlier version wrapped only
        the API call, so a raise from the mint or the render escaped into `deliver`, which
        logged "holding it for retry" over a notification the owner had already received.
        """
        try:
            token = self._callbacks.create(
                # Spelled apart from `session.detail` so a press on this message cannot make
                # it the chat's live view -- see `service._NOTIFIED_DETAIL`. It opens the same
                # screen; it just says where the thumb was.
                NOTIFIED_DETAIL_ACTION,
                group.session_id,
                self._owner_user_id,
                self._view.chat_id,
                message_id,
            )
            rendered = render_activity(group, display=display, open_session=token)
            await self._bot.edit_message_reply_markup(
                chat_id=self._view.chat_id,
                message_id=message_id,
                reply_markup=_markup(rendered.keyboard),
            )
            if self._asks is not None:
                self._asks.bare(group.session_id)
        except Exception:
            # The words are what the notification is for; the button is how it is convenient.
            # A message that arrived without one is degraded, and re-sending it to fix that
            # would be the storm this class exists to prevent.
            _LOG.warning("an activity notification was sent without its Open session button")
            return None
        return token


def _markup(keyboard: tuple[tuple[Button, ...], ...]) -> InlineKeyboardMarkup:
    """The keyboard half of `service._reply_arguments`, which cannot be shared with it.

    `service` imports this module to build the notifier, so the dependency only runs one way.
    Duplicating eight lines of adapter glue is the cheaper of the two prices; the wording and
    the bounding, which are the parts worth having one copy of, are not duplicated.
    """
    return InlineKeyboardMarkup(
        [[inline_button(button) for button in row] for row in uniform_keyboard(keyboard)]
    )
