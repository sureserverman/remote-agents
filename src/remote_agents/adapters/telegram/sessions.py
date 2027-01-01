"""Telegram session list, details and session-specific actions."""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from html import escape
from math import ceil
from pathlib import Path

from remote_agents.adapters.telegram.ask_notice import (
    ANSWER_UNCONFIRMED,
    NOT_ANSWERED,
    request_markup,
    unanswerable_markup,
)
from remote_agents.adapters.telegram.grammar import (
    SESSION_ENDED,
    STALE,
    expandable,
    subject,
)
from remote_agents.adapters.telegram.grammar import result as result_line
from remote_agents.adapters.telegram.inspection import InspectionResult, inspection_text
from remote_agents.adapters.telegram.labels import MARKS, button, marked
from remote_agents.adapters.telegram.limits_block import TITLE, WIDTH, limits_line, limits_pages
from remote_agents.adapters.telegram.navigation import (
    _page_number,
    back_label,
    notice_line,
    paging_row,
    paired_rows,
)
from remote_agents.adapters.telegram.presenters import (
    MAX_TELEGRAM_TEXT_UNITS,
    WHOLE_LABEL_LIMIT,
    Button,
    RenderedMessage,
    _utf16_units,
    bounded_text,
)
from remote_agents.adapters.telegram.screen import ScreenActions
from remote_agents.adapters.telegram.screen import reply_arguments as _reply_arguments
from remote_agents.adapters.telegram.stops import CONFIRMED_FORCE, StopController
from remote_agents.application.ask_answers import AskOutcome
from remote_agents.application.ask_text import (
    ASK_TEXT_LIMIT,
    PERMISSION_CHANGED,
    PERMISSION_GONE,
    PERMISSION_GRANT_UNSHOWN,
    PERMISSION_LABELS,
    whole_request,
)
from remote_agents.application.commands import (
    AnswerHookReviewCommand,
    AnswerTrustCommand,
    DeclineTrustCommand,
    InspectQuery,
    RemoteControlCommand,
)
from remote_agents.application.errors import SessionNotFoundError, StopNotPermittedError
from remote_agents.application.last_answer import LAST_ANSWER_LABEL, last_answer_offered
from remote_agents.application.pane_reconnect import (
    RECONNECT_WARNING,
    STUCK_PANE,
    ReconnectOutcome,
    reconnect_offered,
    reconnect_sentence,
)
from remote_agents.application.permission_apply import permission_inspection_fact
from remote_agents.application.permission_presets import (
    permission_change_sentence,
    permission_label,
    permission_refusal_sentence,
)
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.session_actions import (
    ACTION_LABELS,
    CANCEL_ROLLOVER,
    COMPACT_LABEL,
    FORCE,
    INTERRUPT_ALL_LABEL,
    INTERRUPT_LABEL,
    NOTE_ROLLOVER,
    RECONNECT_LABEL,
    REMOTE_CONTROL_LABELS,
    RETRY_ROLLOVER,
    ROLLOVER,
    ROLLOVER_ACTION_LABELS,
    CompactOutcome,
    CompactResult,
    InterruptOutcome,
    RemoteControlDirection,
    StopFailure,
    available_actions,
    compact_offered,
    compact_sentence,
    decline_trust_available,
    explain_state,
    interrupt_all_offered,
    interrupt_all_sentence,
    interrupt_offered,
    interrupt_sentence,
    message_available,
    pane_is_attachable,
    remote_control_available,
    remote_control_directions,
    remote_control_reading,
    remote_control_refusal,
    remote_control_result,
    remote_control_target,
    trust_available,
)
from remote_agents.application.session_folders import fresh_sentence
from remote_agents.application.session_form import (
    FORM_IN_ITS_PANE,
    MAX_ANSWER_CHARS,
    QUESTION_GONE,
    answerable_form,
    form_exact,
    not_the_one_shown,
    settles_inline,
)
from remote_agents.application.session_queue import (
    QueueEntry,
    QueueMutation,
    QueueReceipt,
    queue_sentence,
)
from remote_agents.application.session_views import (
    AGENT_SAID_LABEL,
    LimitRow,
    RolloverMark,
    SessionGit,
    StateGroup,
    active_lines,
    agent_said,
    context_mark,
    git_line,
    group_counts,
    group_emoji,
    limit_rows,
    message_line,
    owner_dialog,
    paused_lines,
    queued_sentence,
    rollover_marks,
    server_line,
    session_generation,
    session_row_parts,
    spend_line,
    state_emoji,
    state_group,
    steered_sentence,
    usage_lines,
    waiting_sessions,
    work_lines,
)
from remote_agents.application.stops import ROLLOVER_CANCELLED, execute_stop
from remote_agents.domain.models import (
    ProfileId,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import RemoteControlState
from remote_agents.domain.trust import TrustState
from remote_agents.domain.trust import answerable as trust_answerable
from remote_agents.ports.agent_control import (
    PendingForm,
    PendingPermission,
    PermissionAnswer,
)
from remote_agents.ports.agent_usage import AgentUsage, ContextWindow, LimitsAbsence
from remote_agents.ports.hook_review import HookAnswer
from remote_agents.ports.host_remote_control import CodexRemoteControlBusy
from remote_agents.ports.limit_account import AccountLimits
from remote_agents.ports.message_relay import (
    CLAIM_ABANDONED_AFTER_FOR_MESSAGES,
    MessageRelay,
    RelayOutcome,
    RelayResult,
    WaitingMessage,
)
from remote_agents.ports.session_store import FreshOrigin
from remote_agents.ports.terminal import PromptReason, RemoteControlRefused

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class FormProgress:
    """One form being answered, field by field, from a chat.

    Held in memory beside the answer bindings and for the same reason: it describes what the
    owner has seen and chosen, and a restart forgets it rather than replaying a half-finished
    form into a session that has moved on.
    """

    owner_user_id: int
    session_value: str
    form_id: str
    form: PendingForm
    """The form as it was shown: what the answers are answers to."""
    answers: dict[str, str]
    index: int
    page: int = 0
    revision: int = 0
    misses: int = 0
    """How many reads of the form failed since the last one that did not."""

    def advanced(self, *, answers=None, index=None, page=None) -> FormProgress:
        return replace(
            self,
            answers=self.answers if answers is None else answers,
            index=self.index if index is None else index,
            page=self.page if page is None else page,
            revision=self.revision + 1,
        )


def _queue_preview(text: str) -> str:
    """One short line of a queued message, for a button that cannot hold the whole of it.

    The button carries an opaque handle and never the text; this is only what the owner reads
    to tell two queued messages apart.
    """
    line = " ".join(str(text).split())
    return line if len(line) <= 24 else line[:23] + "…"


def _one_press_settles(form: PendingForm) -> bool:
    """Whether the card draws the options themselves. Four is what fits it legibly; a fifth would
    be hidden there with no sign it exists, so a wider field opens the paged flow instead. So do
    options whose words would take the card past one message."""
    return (
        len(form.fields) == 1
        and settles_inline(form.fields[0])
        and len(form.fields[0].options) <= 4
        and sum(map(_utf16_units, _long_labels(form))) <= _CARD_LABEL_UNITS
    )


def _long_labels(form: PendingForm) -> list[str]:
    """The options of the first field that a phone would cut on their buttons, as markup."""
    return [
        f"<b>{escape(option.label)}</b>"
        for option in form.fields[0].options
        if len(option.label) > WHOLE_LABEL_LIMIT
    ]


def _review_text(form: PendingForm, answers: Mapping[str, str]) -> str:
    """Every answer under its question's name, in one message. Where they do not fit, the long ones
    are cut, each with a mark, and the message says that they are sent whole."""
    heading = marked("session.form.review", "<b>Review your answers</b>")
    said = []
    for field in form.fields:
        value = answers[field.key]
        label = next((option.label for option in field.options if option.value == value), value)
        said.append((field.title or field.key, label))

    def drawn(limit: int, count: int) -> str:
        lines = [heading]
        for title, answer in said[:count]:
            title, answer = bounded_text(title, limit=limit), bounded_text(answer, limit=limit)
            lines.append(f"{escape(title)}: <b>{escape(answer)}</b>")
        if count < len(said):
            lines.append(f"And {len(said) - count} more answers.")
        if limit < MAX_TELEGRAM_TEXT_UNITS:
            lines.append("<i>Long answers are cut here. They are sent whole.</i>")
        return "\n".join(lines)

    limit, count = MAX_TELEGRAM_TEXT_UNITS, len(said)
    while _utf16_units(text := drawn(limit, count)) > MAX_TELEGRAM_TEXT_UNITS:
        if limit > _SHORTEST_CUT:
            limit //= 2
        else:
            count -= 1
    return text


@dataclass(frozen=True)
class AskBinding:
    """What one press of an answer button is allowed to settle, fixed when it was drawn.

    The button carries an opaque handle and nothing else, so a callback row in SQLite holds no
    request data. This is the data: the owner it was drawn for, the session, the request's own
    identity and the exact payload -- resources, save rules, field keys and option values, in
    order -- that the owner was shown. A press that finds a different payload at the server is
    refused, which is the difference between answering what was displayed and answering
    whatever replaced it.
    """

    owner_user_id: int
    session_value: str
    kind: str
    request_id: str
    exact: tuple
    chosen: tuple = ()


#: How many drawn answers one process remembers. A handful per running session is the ordinary
#: case; the bound is what keeps a long-lived bot from growing a map nothing prunes.
#: The openers v0.85.1 drew as plain buttons (`mutation = 0`), each of which opened a question.
#: Since DEC-169 they act on their press, so a button an owner still has from before the
#: upgrade acts too -- once, through `claim_opener`. Closed: the set a v0.85.1 bot could send.
_OLD_OPENERS = frozenset({"session.fresh", "session.reconnect", "remote.control"})

_ASK_BINDINGS_MAX = 256

#: How many options one page of a form field shows.
_FORM_OPTIONS_PER_PAGE = 8
#: The fewest characters of an answer that a review cuts it to, before it leaves answers out.
_SHORTEST_CUT = 16
#: How much of a card the options that a phone would cut on their buttons may take.
_CARD_LABEL_UNITS = 1000
_FORM_UNREAD = "The question could not be read just now."
_OPTIONS_LEFT_OUT = "Some options do not fit here. Answer in the pane to choose one of them."

#: What each answer is called on its button and in the sentence that replaces it -- one word for
#: both, so a press and its outcome cannot disagree.
ASK_LABELS = {answer.value: label for answer, label in PERMISSION_LABELS.items()}

#: The callback actions that settle a pending permission request, and the answer each means.
ASK_CALLBACKS = {
    "session.ask.once": PermissionAnswer.ONCE,
    "session.ask.always": PermissionAnswer.ALWAYS,
    "session.ask.reject": PermissionAnswer.REJECT,
}

_GROUP_TITLES: dict[StateGroup, str] = {
    StateGroup.NEEDS_ATTENTION: "Needs attention",
    StateGroup.ACTIVE: "Active",
    StateGroup.IN_TRANSITION: "In transition",
    StateGroup.PRESERVED: "Preserved",
}
"""What each bucket is headed on the sessions list, in the order this surface lists them. The
bucket is the shared decision (`session_views.StateGroup`); the heading and the order are this
surface's (DEC-043): on a phone, what waits for the owner comes first."""

_GROUP_ORDER = tuple(_GROUP_TITLES)

_FACT_LABEL_WIDTH = 8
"""`context`, `remote`, `pane` padded to eight columns, so the values in the detail's fact block
start in one column."""

_RELAY_REASON_WORDS: dict[PromptReason, str] = {
    PromptReason.EMPTY: "the message was empty",
    PromptReason.SHELL: "a message starting with ! would run as a shell command",
    PromptReason.NOT_RUNNING: "the session isn't running",
    PromptReason.NO_COMPOSER: "this agent's input can't be read",
    PromptReason.GENERATION_UNVERIFIED: (
        "it isn't verified that this session runs Grok; attach to it to type there"
    ),
    PromptReason.BUSY: "the agent is working",
    PromptReason.BUSY_ON_SCREEN: "the agent is working",
    PromptReason.TURN_RUNNING: "the agent is working",
    PromptReason.COMPOSING: "the agent's input already holds text",
    PromptReason.DIALOG: "the agent is asking a question",
    PromptReason.STUCK_PANE: (
        "the pane is stuck on a question that is no longer waiting; open the session and choose "
        "Reconnect"
    ),
    PromptReason.UNRECOGNISED: "the agent's screen wasn't recognised",
    PromptReason.DRAFT_NOT_SEEN: "the text never showed in the input, so Enter wasn't pressed",
    PromptReason.MENU: "the agent's command menu couldn't confirm that / command",
    PromptReason.SUBMIT_NOT_SEEN: "Enter was pressed, but the input wasn't seen to clear",
    PromptReason.TIMEOUT: "tmux didn't answer in time",
    PromptReason.KEYS_BUSY: "something else was typing into the session",
    PromptReason.TMUX_ERROR: "tmux failed partway through",
    PromptReason.NOT_CONFIRMED: "the agent didn't confirm that it took the message",
    PromptReason.NO_TURN: "the agent isn't working",
    PromptReason.CANNOT_STEER: "the message couldn't go into the running turn",
    PromptReason.MODE_CHANGING: "its permissions are being changed",
    PromptReason.PRESET_PENDING: "this session's permissions are not back yet. Send it again",
    PromptReason.PRESET_FAILED: (
        "this session's permissions could not be set again. Pick its mode on the session's page, "
        "then send the message again"
    ),
}
"""Why a relayed message did not simply go, in the owner's words (DEC-099). Every reason has
one, so a new reason fails the Send message flow tests rather than reaching the chat as a key."""

_REMOTE_CONTROL_WORDS: dict[RemoteControlState, str] = {
    RemoteControlState.ACTIVE: "on",
    RemoteControlState.INACTIVE: "off",
}
"""How the detail's `remote` fact line reads the last observation. Anything else is `unknown`.

Since the button became a toggle this line is the only place the bot still *states* a
direction, which is the right place for these words: it reports what the pane was last seen
doing, where the button can only propose. The two are read at different moments and may
honestly disagree — this line is as old as the last toggle, the confirmation below is as old
as the press."""

_ROLLOVER_CALLBACKS: dict[str, str] = {
    ROLLOVER: "session.rollover",
    NOTE_ROLLOVER: "session.rollover.note",
    CANCEL_ROLLOVER: "session.rollover.cancel",
    RETRY_ROLLOVER: "session.rollover.retry",
}
"""The press each shared rollover action rides on (DEC-046). Under `session.` so the marker
stays on the sessions tab, as every other press about one session does."""

_ROLLOVER_OF_CALLBACK = {callback: action for action, callback in _ROLLOVER_CALLBACKS.items()}

_ROLLOVER_MUTATIONS = frozenset({ROLLOVER, NOTE_ROLLOVER, RETRY_ROLLOVER})
"""The rollover presses claimed once: each writes a request that later types, launches and
stops sessions unattended. A cancel is not, for `session.unqueue`'s reason."""

_QUEUED_LINE_WIDTH = 48
"""How much of a waiting message's first line the session screen shows."""


def git_facts(read: SessionGit | None) -> tuple[tuple[str, str], ...]:
    """The detail's `git` fact, or none: the shared `git_line`, labelled at `_FACT_LABEL_WIDTH`
    like every other fact (DEC-091). No summary -- no reader, a folder outside git, a read that
    failed or ran out of time -- draws no line rather than one saying so."""
    if read is None:
        return ()
    return (("git", git_line(read.summary, shared=read.shared)),)


def session_words(
    record: SessionRecord,
    context: ContextWindow | None,
    rollover: RolloverMark | None,
    *,
    mark_at: int | None = None,
    waiting: bool = False,
    unreported: bool = False,
    paused: str | None = None,
) -> str:
    """What a row of the list says after the name: only what its group's heading does not.

    `3h · context 62%` under Active, `untrusted · 3m` under Needs attention. A note that already
    states the context (`context_mark`) stands in for the figure."""
    parts = session_row_parts(
        record,
        context,
        rollover,
        mark_at=mark_at,
        waiting=waiting,
        unreported=unreported,
        paused=paused,
    )
    said = [parts.age]
    if waiting or parts.group in {StateGroup.NEEDS_ATTENTION, StateGroup.IN_TRANSITION}:
        said.insert(0, parts.state)
    if parts.gauge is not None and context_mark(context, mark_at) is None:
        # The share without its bar, or the bare count where no ceiling is known (DEC-061).
        said.append(f"context {parts.gauge.rpartition(' ')[2]}")
    if parts.note is not None:
        said.append(parts.note)
    return " · ".join(said)


def fact_lines(label: str, value: str) -> list[str]:
    """One fact as the lines a phone shows whole: it breaks at a ` · ` and goes on under itself.

    With no label the value is a line of its own words, and starts at the edge."""
    lines: list[str] = []
    line = label.ljust(_FACT_LABEL_WIDTH) + " " if label else ""
    begun = False
    for part in value.split(" · "):
        if begun and len(line) + 3 + len(part) > WIDTH:
            lines.append(line)
            line, begun = " " * (_FACT_LABEL_WIDTH + 1), False
        line += f" · {part}" if begun else part
        begun = True
    return [*lines, line]


def session_label(record: SessionRecord) -> str:
    """`#7 remote-agents`: a session on a button and in a title, as plain words."""
    return f"#{record.display.sequence} {record.display.project_slug}"


def _lines(*parts: str) -> str:
    return "\n".join(part for part in parts if part)


def _sentence(words: str) -> str:
    """A shared reason, which starts in lower case and has no stop, as a sentence of its own."""
    words = words[:1].upper() + words[1:]
    return words if not words or words.endswith((".", "?", "!")) else f"{words}."


def _first_line(text: str) -> str:
    """A waiting message as its first non-blank line, cut to fit the session screen."""
    line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if len(line) > _QUEUED_LINE_WIDTH:
        return line[: _QUEUED_LINE_WIDTH - 1] + "…"
    return line


def read_time() -> datetime:
    """The instant a limits read lands, stamped on `/limits` as local `HH:MM`.

    A module function, looked up at each call, because the bot builds `SessionScreens` afresh
    on every access: a test replaces this one name to freeze the stamp.
    """
    return datetime.now(UTC)


@dataclass
class SessionListState:
    page: int = 1
    waiting: frozenset[str] | None = frozenset()
    """The sessions the page on screen says wait for input; None while that is not known."""
    paused: dict[str, str] = dataclass_field(default_factory=dict)
    """The `paused_line` of each session the page on screen says is paused."""


@dataclass(kw_only=True)
class SessionScreens(ScreenActions):
    list_state: SessionListState
    mark_screen: Callable[[str], None]
    _inspection_result: Callable[[str], Awaitable[InspectionResult | None]]
    _listed_records: Callable[[], Awaitable[tuple[SessionRecord, ...]]]
    _record: Callable[[str], Awaitable[SessionRecord | None]]
    _named: Callable[[tuple[SessionRecord, ...]], Awaitable[tuple[SessionRecord, ...]]]
    _session_name: Callable[[str], Awaitable[str]]
    names: Mapping[str, str]
    profiles: tuple[ProfileAvailability, ...]
    trust_dialogs: Mapping[str, object]
    message_relay: MessageRelay | None
    relayable: frozenset[str]
    session_page_size: int
    stops: StopController
    ask_bindings: dict[str, AskBinding]
    form_progress: dict[str, FormProgress]
    ask_told: Callable[[str, PendingPermission, str, bool], None]

    async def _sessions_reply(
        self,
        page: int = 1,
        *,
        notice: str | None = None,
        mark: bool = True,
        records: tuple[SessionRecord, ...] | None = None,
        waiting: Mapping[str, str] | None = None,
        paused: dict[str, str] | None = None,
    ) -> RenderedMessage:
        """Render one page of managed sessions: grouped, one line a row, a picker per row.

        This list is unbounded in a way the project list is not — every launch adds a row
        and only reconciliation takes one away — so it pages for the same reason: a keyboard
        tall enough to push the message off the screen is unusable on a phone, and Telegram
        caps the buttons one keyboard may carry.

        **The rows live in the message text, not on the buttons.** The text says what each
        session is doing; the buttons are short pickers -- `<icon> #7 remote-agents`, the icon
        being the agent's (`icons`), absent for a profile that declares none -- in the same
        order as the text, two to a row.

        **Grouped by `StateGroup`, in this surface's order (`_GROUP_ORDER`), and a bucket with
        nothing in it is not drawn.** The grouping is the shared decision
        (`session_views.state_group`); the headings are this surface's words. Each heading's
        count is of the *whole* listing rather than the page, and never from a second read -- two
        reads can disagree, because a session can end between them.

        `notice` is the lead line an action that *ended somewhere else* leaves here — the
        outcome of a stop, which lands on this list rather than on a screen of its own. It is
        rendered above the heading rather than below it so the owner reads what happened
        before they read the list it happened to. It reaches the empty branch too.

        Every string here passes `escape()` and then `presenters._message` (DEC-014).
        """
        # Handed in by the store-driven redraw, which has already read them to decide whether
        # this page is worth drawing at all. Every other caller reads them here as before.
        records = await self._listed_records() if records is None else records
        # Read once, above the branch, because both branches render it. The empty branch needs
        # it for the reason `notice` already reaches there: stopping the last session is exactly
        # when this list is empty, and an agent's week window does not stop existing because
        # nothing is running against it right now.
        spent = await self._limit_block()
        # Marked here, above the empty-list return, and not once at the bottom. Below the
        # return it missed the "Nothing is running." screen entirely -- so the one page an
        # owner is most likely to have open when they launch was the one page a store change
        # could never redraw, which is the 0 -> 1 transition this whole mechanism is for.
        #
        # `mark=False` is for the caller that already knows what it built and renders it
        # itself. The mark is shared state read after an await, so a caller that does not need
        # one must not leave one where a concurrent render can take it.
        if mark:
            self.mark_screen("sessions")
        title = f"{notice_line(notice)}{marked('sessions', '<b>Sessions</b>')} · {len(records)}"
        if not records:
            self.list_state.page = 1
            self.list_state.waiting = frozenset()
            self.list_state.paused = {}
            # No way on in the body: the keyboard carries Projects.
            return self._message(f"{title}\n\nNothing is running.{spent}", self._schedules_entry())
        page_count = max(1, ceil(len(records) / self.session_page_size))
        index = min(max(page, 1), page_count)
        # After the clamp, not before: `_sessions_page` is read as the page to *return* to, so
        # it has to be a page that exists. A request past the end renders the last one, and
        # remembering the request rather than the render would send Back somewhere emptier.
        self.list_state.page = index
        shown = self.on_page(records, index)
        counts = group_counts(records)
        sections: list[str] = []
        pickers: list[Button] = []
        # Through the one backend, as the local surface reads it (DEC-046, DEC-091), and as
        # total as it is there: a rollover read that fails costs the notes, never the list.
        try:
            rollovers = await rollover_marks(
                self.backend.rollovers,
                shown,
                sessions=self.backend.sessions,
                catalogue=self.backend.catalogue,
            )
        except Exception:
            _LOG.debug("the session rollover marks could not be read", exc_info=True)
            rollovers = {}
        if waiting is None:
            waiting = await waiting_sessions(self.backend.waiting_reason, shown)
        self.list_state.waiting = frozenset(waiting)
        if paused is None:
            paused = await self.paused_on(shown)
        self.list_state.paused = paused
        unreported = self.backend.activity_unreported
        for group in _GROUP_ORDER:
            members = [record for record in shown if state_group(record.state) is group]
            if not members:
                continue
            lines = [f"{group_emoji(group)} <b>{_GROUP_TITLES[group]}</b> · {counts[group]}"]
            for record in members:
                words = session_words(
                    record,
                    await self._context_for(record),
                    rollovers.get(str(record.session_id)),
                    mark_at=self.backend.mark_at.get(str(record.profile_id)),
                    waiting=str(record.session_id) in waiting,
                    unreported=unreported is not None and unreported(record.profile_id),
                    paused=paused.get(str(record.session_id)),
                )
                label = session_label(record)
                name = " · ".join(filter(None, (label, record.display.custom_label)))
                generation = session_generation(record)
                lines.append(
                    f"{self.icons.text(record.profile_id)}<b>{escape(name)}</b>"
                    + (f" ({escape(generation)})" if generation else "")
                    + f" — {escape(words)}"
                )
                pickers.append(
                    self.icons.button(
                        record.profile_id,
                        label,
                        self._callback("session.detail", str(record.session_id)),
                    )
                )
            sections.append("\n".join(lines))
        paging = paging_row(
            self._callback("sessions.page", str(index - 1)) if index > 1 else None,
            self._callback("sessions.page", str(index + 1)) if index < page_count else None,
        )
        if page_count > 1:
            title += f" · page {index}/{page_count}"
        body = "\n\n".join(sections)
        return self._message(
            f"{title}\n\n{body}{spent}",
            paired_rows(pickers) + paging + self._schedules_entry(),
        )

    def on_page(self, records: tuple[SessionRecord, ...], page: int) -> tuple[SessionRecord, ...]:
        """The records one page of the list shows; a page past the end is the last one.

        Put in the groups' order first, so that what needs attention is on the first page however
        many sessions there are."""
        records = tuple(
            sorted(records, key=lambda record: _GROUP_ORDER.index(state_group(record.state)))
        )
        last = max(1, ceil(len(records) / self.session_page_size))
        start = (min(max(page, 1), last) - 1) * self.session_page_size
        return records[start : start + self.session_page_size]

    async def paused_on(self, records: Sequence[SessionRecord]) -> dict[str, str]:
        """The `paused_line` of each running session of `records` that is paused."""
        return await paused_lines(
            self.backend.paused_turns,
            [str(one.session_id) for one in records if one.state is SessionState.RUNNING],
        )

    def _schedules_entry(self) -> tuple[tuple[Button, ...], ...]:
        """The sessions page's way to the schedules, where this host manages any."""
        if self.backend.schedules is None:
            return ()
        return ((button("schedule", "Schedules", self._callback("schedules.open", "schedules")),),)

    async def _context_for(self, record: SessionRecord) -> ContextWindow | None:
        """One RUNNING session's context window for its row gauge, or nothing at all.

        Read only for a RUNNING row -- `session_row_parts` draws no gauge for any other state,
        so a read there would be a provider sweep for a figure nobody renders. The broad
        `except` is `_usage`'s trade: the gauge is a decoration on a list whose real
        content is the way into each session, and a provider that changed its file format must
        not cost the owner the list. Reads are not cached here; a page holds at most eight rows
        and the bot drew this screen on a press and never on a timer.

        **The second half of that sentence stopped being true on 2026-09-12** and is kept
        because it is the premise the no-caching decision rested on. This page is now redrawn
        when the *store* changes, so these reads are paid per write rather than per press.
        What bounds them is not a timer either: `_REDRAW_INTERVAL_SECONDS` floors edits at one
        per two seconds, which caps this at four provider reads a second on a page of eight
        during a burst of launches, and at nothing at all when the store is quiet. Judged
        worth it rather than overlooked -- but a cache belongs here the day that floor is
        lowered or the page grows.
        """
        if self.backend.usage is None or record.state is not SessionState.RUNNING:
            return None
        try:
            usage = await self.backend.usage(record.session_id)
        except Exception:
            logging.getLogger(__name__).debug("usage read failed", exc_info=True)
            return None
        return None if usage is None else usage.context

    def _sessions_back(self) -> str:
        """A Back that lands on the page of the sessions list the owner actually left.

        `sessions.page` rather than `sessions.open`, because the two differ by exactly the
        thing this fixes: `sessions.open` renders `_sessions_reply()` at its default first
        page. Opening a row from page 3 and pressing Back used to answer page 1, and the only
        way back to page 3 was Refresh — which is now gone, so this is the whole route.

        `sessions.open` keeps meaning *the top of the list*, which is what the navigation
        bar's Sessions button, `/sessions` and `/start` should all do. Only the detail, which
        was opened from a known page, is entitled to return to one.
        """
        return self._callback("sessions.page", str(self.list_state.page))

    async def _detail_reply(
        self,
        session_value: str,
        message_id: int = 0,
        *,
        require_present: bool = False,
        notice: str | None = None,
        more: bool = False,
    ) -> RenderedMessage:
        """One session: its facts, then what can be done about it.

        Two keyboards share the text. The card has the answers, what is done often and the way to
        stop; `more` has the rest. An action is on exactly one of them, where its gate allows it.
        `notice` leads the text, as it does on the list."""
        record = await self._record(session_value)
        if record is None:
            if require_present:
                raise ValueError("The replacement card is unavailable.")
            # Reached by opening a row that ended under the owner, so the list they came
            # from is exactly where they need to go — not Home, and not its first page.
            return await self._ended_reply()
        # **What this surface offers differs from the terminal's in three ways on purpose**
        # (`adapters/tui/screens/sessions.py: detail_entries`): Inspect is unconditional here and
        # gated on `backend.capture is not None` there; Copy attach is gated on
        # `_attach_row_is_offered` here and unconditional there, which is the row's *presence* and
        # a separate question from DEC-021's ownership predicate (`pane_is_attachable`, shared);
        # and the label is "Inspect" here, "Inspect output" there. Everything else is shared
        # policy: `trust_available`, `remote_control_directions`, `available_actions` with
        # `ACTION_LABELS`, and the parity contract pins the last two on both surfaces.
        attachable = await self._attach_row_is_offered(record)
        waiting = self._waiting_message(record.session_id)
        answers: list[Button] = []
        # Dismissing a question must not sit beside an answer to it.
        answer_alone: list[Button] = []
        # The agent's own queue (measured inbox), listed separately from the local one and
        # labelled with the provider's delivery word: these are items the agent holds, and
        # cancelling one goes through its server rather than through this project's store.
        queued = await self.backend.sessions.queued(record.session_id)
        # A replacement removes before it enqueues, and a removal while a turn runs cannot be
        # told from a delivery -- so the row is offered only when no turn is running, which is
        # the one condition under which the removal can only have been our cancel.
        # Read once for the whole page, and only for the keyboard that draws it: a look may start
        # a program and wait on a daemon, and the bot answers nobody meanwhile. An interrupt
        # re-checks the turn when it is pressed.
        turn_running, turn_started = (False, None) if more else await self._turn(record)
        idle = not turn_running
        queue_block = ""
        queue_buttons: list[Button] = []
        if queued:
            lines = ["", "", "<b>Waiting in the agent's queue</b>"]
            replace_buttons: list[Button] = []
            for entry in queued:
                preview = _queue_preview(entry.text)
                lines.append(f"• {escape(preview)} <i>({escape(entry.delivery)})</i>")
                if more:
                    continue
                binding = AskBinding(
                    owner_user_id=self.owner_user_id,
                    session_value=session_value,
                    kind="queue",
                    request_id=entry.item_id,
                    exact=(entry.delivery, entry.text),
                )
                handle = self._bind(binding)
                queue_buttons.append(
                    button(
                        "session.queue.cancel",
                        preview,
                        self._callback("session.queue.cancel", handle, mutation=True),
                    )
                )
                if entry.replaceable and idle and not replace_buttons:
                    replace_buttons.append(
                        button(
                            "session.queue.replace",
                            "Replace it",
                            self._callback("session.queue.replace", handle),
                        )
                    )
            queue_buttons += replace_buttons
            queue_block = "\n".join(lines)
        # **A permission request answered from the chat**, for every agent that declares a way to
        # be answered from outside its pane. Read now rather than stored: the answer needs the
        # request's own identifier, and the only honest source for it is the agent at this
        # moment. Mutation tokens, because a
        # replayed answer would settle whatever ask is pending *next*.
        pending_permission = None
        pending_form = None
        ask_block = ""
        if record.state is SessionState.RUNNING:
            asked = await self.backend.sessions.waiting_ask(record.session_id)
            pending_permission, pending_form = asked.pending, asked.question
        if pending_permission is not None:
            # The approval view: the request's own text, whole. A surface that shows a preview
            # and then authorises the whole thing is asking for a decision nobody made.
            shown = request_markup(pending_permission)
            if shown is None:
                ask_block = f"\n\n{unanswerable_markup(pending_permission)}"
            else:
                grants = whole_request(pending_permission.save, ASK_TEXT_LIMIT)
                lines = ["", "", shown]
                if grants is not None and pending_permission.save:
                    lines.append(f"Always allow would permit <code>{escape(grants)}</code>")
                ask_block = "\n".join(lines)
                if not more:
                    binding = AskBinding(
                        owner_user_id=self.owner_user_id,
                        session_value=session_value,
                        kind="permission",
                        request_id=pending_permission.request_id,
                        exact=(pending_permission,),
                    )
                    handle = self._bind(binding)
                    answers.extend(
                        button(
                            f"session.ask.{choice}",
                            ASK_LABELS[choice],
                            self._callback(f"session.ask.{choice}", handle, mutation=True),
                        )
                        for choice in ("once", "always", "reject")
                        if choice != "always" or grants is not None
                    )
        elif pending_form is not None:
            # **A form is answered as a whole.** One field that a button can settle keeps its
            # inline row; anything else opens the paged flow, because a field the owner never
            # saw must not be settled by the first one.
            asked_in = [marked("session.form.open", "<b>Question</b>")]
            if pending_form.question is not None:
                asked_in.append(escape(pending_form.question))
            if not answerable_form(pending_form):
                asked_in.append(FORM_IN_ITS_PANE)
            elif not more and _one_press_settles(pending_form):
                asked_in.extend(_long_labels(pending_form))
            if len(asked_in) > 1:
                ask_block = "\n".join(("", "", *asked_in))
            if not more:
                *options, dismiss = self._form_buttons(session_value, pending_form)
                answers.extend(options)
                answer_alone.append(dismiss)
        # A dialog only the owner may answer is said as a fact below and gets no trust row,
        # whatever the trust reading says: it is the dialog drawn, and nothing is pressed on it
        # (BL-146). One pane read, for both.
        waits = await owner_dialog(self.backend.sessions, record)
        review = None
        if waits is not None:
            try:
                review = await self.backend.sessions.hook_review(record.session_id)
            except Exception:
                _LOG.exception("reading hook review for %s failed", record.session_id)
        if review and not more:
            entity = f"{session_value}|{review.identity}"
            answers.extend(
                button(action, label, self._callback(action, entity, mutation=True))
                for label, action in (
                    ("Trust all and continue", "session.hooks.trust"),
                    ("Continue without trusting", "session.hooks.decline"),
                )
            )
        if not more and waits is None:
            answers.extend(await self._trust_buttons(record))
        # The status line: the dot of the session's group, the shared state word, the short age.
        # Then what the state means, for every state but a running one. Then the fact block --
        # `<code>` lines with the label padded to eight so the values align, and a line is
        # drawn only where it has something to say. Escaped like every other line here even
        # where the value is digits and fixed words — the escape is a property of this
        # boundary (DEC-014), not a judgement about each string's provenance.
        asks = bool(await waiting_sessions(self.backend.waiting_reason, (record,)))
        paused = (await self.paused_on((record,))).get(str(record.session_id))
        parts = session_row_parts(record, waiting=asks, paused=paused)
        finish = fresh = False
        facts: list[tuple[str, str]] = []
        if attachable:
            origin = await self.backend.sessions.fresh_origin(record.session_id)
            source = await self.backend.sessions.fresh_source(origin.source) if origin else None
            if source is not None:
                (source,) = await self._named((source,))
            if source is not None and source.closed:
                facts.append(("original", f"{source.display.rendered} already closed."))
            if source is not None and source.state in {
                SessionState.RUNNING,
                SessionState.PRESERVED,
            }:
                facts.extend(
                    (
                        ("replaces", source.display.rendered),
                        ("folder", str(origin.folder)),
                        ("permissions", self._fresh_permissions(origin)),
                    )
                )
                if source.state is SessionState.PRESERVED:
                    facts.append(("original", "Exited. Open its card and choose Clean up."))
                elif await self.backend.sessions.fresh_ready(record.session_id):
                    finish = True
                else:
                    facts.append(
                        ("original", "Kept open. Reopen this card when the replacement is ready.")
                    )
            elif record.state is SessionState.RUNNING and waits is None:
                fresh = True
        if review:
            count = "1 hook is" if review.count == 1 else f"{review.count} hooks are"
            facts.append(("dialog", f"{count} new or changed."))
            facts.append(
                (
                    "trust",
                    "Codex remembers trusted hook versions. They can run outside the sandbox.",
                )
            )
            facts.append(("decline", "Continue this session without the reviewed hooks."))
        elif waits is not None:
            facts.append(("dialog", waits))
        settings = self.backend.permission_presets
        if settings is not None and record.profile_id in settings.profiles:
            try:
                preset = await self.backend.sessions.permission_preset(record.session_id)
                fact = permission_inspection_fact(
                    preset,
                    await self.backend.sessions.permission_state(record.session_id),
                    changes_live=settings.changes_live(record.profile_id),
                    agent_label=record.display.agent_label,
                    retries_failure=not settings.restores_on_failure(record.profile_id),
                )
            except Exception:
                _LOG.exception("the launch permission snapshot could not be read")
                fact = "Launch permissions: snapshot unavailable"
            facts.append(("permissions", fact))
        read, usage = await self._usage(record)
        # No reader, or a read that failed, draws no usage line at all; a read that answered
        # nothing is `usage_lines`' own sentence.
        for value in usage_lines(usage) if read else ():
            facts.append(("context", value))
        # The owner's threshold, said under the context it is about (BL-119), in the row's words.
        at_mark = (
            context_mark(usage.context, self.backend.mark_at.get(str(record.profile_id)))
            if usage is not None and record.state is SessionState.RUNNING
            else None
        )
        if at_mark is not None:
            facts.append(("context", at_mark))
        spent = spend_line(None if usage is None else usage.spend)
        if spent is not None:
            facts.append(("", spent))
        facts.extend(git_facts(await self._git_read(record)))
        server = server_line(self._shared_server(record))
        if server is not None:
            facts.append(("server", server))
        way = await message_line(self.backend.message_delivery, record)
        if way is not None:
            facts.append(("messages", way))
        if remote_control_available(record):
            facts.append(
                (
                    "remote",
                    _REMOTE_CONTROL_WORDS.get(record.remote_control_state, "unknown"),
                )
            )
        if waiting is not None:
            facts.append(("queued", _first_line(waiting.text)))
        # The agent's own words after the measured facts, outside their `<code>` block and
        # quoted: a claim, not a fact (BL-122). Escaped like every line here.
        body = [
            f"<code>{escape(line)}</code>"
            for label, value in facts
            for line in fact_lines(label, value)
        ]
        said = (await self._agent_said((record,))).get(str(record.session_id))
        if said is not None:
            body.append(expandable(said.removeprefix(f"{AGENT_SAID_LABEL}: ")))
        display = record.display
        generation = session_generation(record)
        head = [
            f"{self.icons.text(record.profile_id)}<b>{escape(display.project_slug)}</b>"
            f" · {escape(display.agent_label)}"
            + (f" ({escape(generation)})" if generation else "")
            + (f" · {escape(display.custom_label)}" if display.custom_label else "")
            + f" <b>#{parts.sequence}</b>",
            f"{state_emoji(record.state)} {escape(parts.state)} · {parts.age}",
        ]
        if record.state is not SessionState.RUNNING:
            head.append(escape(explain_state(record.state, record.orphan_provenance)))
        elif paused is not None:
            head.append(escape(paused))
        # A page that asks says no step: the call it would name has not been allowed yet.
        waits_on_owner = asks or waits is not None or bool(ask_block)
        busy = turn_running and paused is None and not waits_on_owner
        at_work = busy or (paused is not None and not waits_on_owner)
        # `<code>`, as the facts are: Telegram fetches a bare link for its preview, and one in a
        # command may work only once.
        doing = await work_lines(self.backend.current_work, record, busy=busy)
        active = await active_lines(self.backend.last_active, record, at_work=at_work)
        head.extend(f"<code>{escape(line)}</code>" for line in (*doing, *active))
        detail = (
            notice_line(notice)
            + "\n\n".join("\n".join(block) for block in (head, body) if block)
            + queue_block
        )
        if (
            pending_permission is None
            and pending_form is None
            and await reconnect_offered(self.backend.pane_reconnect, record)
        ):
            ask_block = (
                f"\n\n{marked('session.reconnect', '<b>Pane stuck</b>')}\n"
                f"{escape(STUCK_PANE)}\n{escape(RECONNECT_WARNING)}"
            )
            if not more:
                # One press acts (DEC-169): the button is the reconnect, claimed once.
                answers.insert(
                    0,
                    button(
                        "session.reconnect",
                        RECONNECT_LABEL,
                        self._callback("session.reconnect", session_value, mutation=True),
                    ),
                )
        if ask_block and bounded_text(detail + ask_block) != detail + ask_block:
            return self._message(
                "Open the pane to review the complete request.",
                back=self._sessions_back(),
                back_label=back_label("Sessions"),
            )
        if more:
            return self._message(
                detail + ask_block,
                await self._more_rows(record, fresh=fresh),
                back=self._callback("session.detail", session_value),
                back_label=back_label(session_label(record)),
            )
        acts: list[Button] = []
        # The relay's button (DEC-099): Send message where the relay can type into this agent, and
        # Cancel on a row of its own while a message waits. Never among the answers or the stops:
        # typing into a session is not answering its question or ending it.
        if self.message_relay is not None and message_available(
            record.state, record.profile_id, self.relayable
        ):
            acts.append(
                button(
                    "session.message",
                    "Send message",
                    self._callback("session.message", session_value),
                )
            )
        # Interrupt only while a turn is verified running *and its start time is known*: that time
        # is what the press is bound to, so a stale control cannot stop a turn that began after
        # the one it showed.
        if interrupt_offered(record.state, turn_running, turn_started):
            binding = AskBinding(
                owner_user_id=self.owner_user_id,
                session_value=session_value,
                kind="interrupt",
                request_id="interrupt",
                exact=(str(turn_started),),
            )
            acts.append(
                button(
                    "session.interrupt",
                    INTERRUPT_LABEL,
                    self._callback("session.interrupt", self._bind(binding), mutation=True),
                )
            )
        acts.append(
            button("session.inspect", "Inspect", self._callback("session.inspect", session_value))
        )
        if attachable:
            acts.append(
                button(
                    "session.attach",
                    "Copy attach",
                    self._callback("session.attach", session_value),
                )
            )
        alone: list[Button] = []
        if waiting is not None:
            # Not a mutation token, unlike trust and decline: a second press of a cancel finds
            # nothing waiting and says so, which is harmless where a replayed keypress is not.
            alone.append(
                button(
                    "session.unqueue",
                    "Cancel queued message",
                    self._callback("session.unqueue", session_value),
                )
            )
        if finish:
            alone.append(
                button(
                    "session.fresh.finish",
                    "Finish replacement",
                    self._callback("session.fresh.finish", session_value, mutation=True),
                )
            )
        # **The answers are rows of their own, first, and never share one with a stop.** Telegram
        # has no separator, so the row is the only grouping there is, and answering a question
        # must never sit beside ending the session. `test_the_trust_row_never_touches_the_stop_row`
        # pins it. Force stop is one press further, under More.
        return self._message(
            detail + ask_block,
            (
                *paired_rows(answers),
                *((one,) for one in answer_alone),
                *paired_rows(acts),
                *((one,) for one in alone),
                *paired_rows(queue_buttons),
                (
                    *self._stop_buttons(record, force=False),
                    button("session.more", "More", self._callback("session.more", session_value)),
                ),
            ),
            back=self._sessions_back(),
            back_label=back_label("Sessions"),
        )

    async def _more_rows(
        self, record: SessionRecord, *, fresh: bool
    ) -> tuple[tuple[Button, ...], ...]:
        """The card's second keyboard: what is done now and then, and Force stop last."""
        session_value = str(record.session_id)
        paired = []
        if last_answer_offered(record.state):
            paired.append(
                button(
                    "session.answer",
                    LAST_ANSWER_LABEL,
                    self._callback("session.answer", session_value),
                )
            )
        # Renaming changes what the session is called and nothing about what it is doing.
        paired.append(
            button("session.rename", "Rename", self._callback("session.rename", session_value))
        )
        # Permissions (DEC-033): one action, then one pick, as on the console. Offered where a
        # change could be asked for at all; the use case refuses the rest by name.
        if self._live_permissions_offered(record):
            paired.append(
                button(
                    "session.permissions",
                    "Permissions",
                    self._callback("session.permissions", session_value),
                )
            )
        paired.extend(
            button(
                "remote.control",
                REMOTE_CONTROL_LABELS[direction],
                self._callback(
                    "remote.control", f"{session_value}|{direction.value}", mutation=True
                ),
            )
            for direction in remote_control_directions(record, record.remote_control_state)
        )
        # It stops nothing, and what it drops is gone for good. Claimed once.
        if compact_offered(record.state, self.backend.sessions.compacts(record.profile_id)):
            paired.append(
                button(
                    "session.compact",
                    COMPACT_LABEL,
                    self._callback("session.compact", session_value, mutation=True),
                )
            )
        # Rollover now / Rollover with a note / Cancel rollover (DEC-046, DEC-115, BL-119):
        # exactly what the shared policy
        # offers over the switch and this session's open rollover, read through
        # `Backend.rollovers`. Asking for a rollover
        # writes one row and stops nothing. Both asks are mutation tokens, claimed once,
        # because the request it writes is what later launches and stops sessions unattended;
        # a cancel is not, for `session.unqueue`'s reason -- a second press finds nothing.
        rollover = {
            action: button(
                _ROLLOVER_CALLBACKS[action],
                ROLLOVER_ACTION_LABELS[action],
                self._callback(
                    _ROLLOVER_CALLBACKS[action],
                    session_value,
                    mutation=action in _ROLLOVER_MUTATIONS,
                ),
            )
            for action in await self._rollover_offer(record)
        }
        noted = rollover.pop(NOTE_ROLLOVER, None)
        paired.extend(rollover.values())
        if fresh:
            paired.append(
                button(
                    "session.fresh",
                    "Fresh session",
                    self._callback("session.fresh", session_value, mutation=True),
                )
            )
        alone = [] if noted is None else [noted]
        family_running = await self._family_at_work(record)
        if interrupt_all_offered(record.state, family_running):
            binding = AskBinding(
                owner_user_id=self.owner_user_id,
                session_value=session_value,
                kind="interrupt_all",
                request_id="interrupt_all",
                exact=(family_running,),
            )
            alone.append(
                button(
                    "session.interrupt_all",
                    INTERRUPT_ALL_LABEL,
                    self._callback("session.interrupt_all", self._bind(binding), mutation=True),
                )
            )
        alone.extend(self._stop_buttons(record, force=True))
        return (*paired_rows(paired), *((one,) for one in alone))

    def _stop_buttons(self, record: SessionRecord, *, force: bool) -> list[Button]:
        """The stops this state offers: Force stop alone, or the others without it."""
        stops: list[Button] = []
        for action in available_actions(record.state, record.orphan_provenance):
            if (action == FORCE) is not force:
                continue
            token = self.stops.offer(
                record.session_id,
                record.profile_id,
                record.state,
                record.orphan_provenance,
                action,
                self.owner_user_id,
                self.owner_chat_id,
            )
            if token is not None:
                stops.append(button(action, ACTION_LABELS[action], token))
        return stops

    def _form_buttons(self, session_value: str, form: PendingForm) -> list[Button]:
        """A pending question's buttons: its options where one press settles it, else the way into
        the paged flow where that can answer it, and the way to dismiss it."""
        exact = form_exact(form)
        buttons: list[Button] = []
        if _one_press_settles(form):
            buttons = [
                Button(
                    option.label,
                    self._bind_callback(
                        "session.form",
                        AskBinding(
                            owner_user_id=self.owner_user_id,
                            session_value=session_value,
                            kind="form",
                            request_id=form.form_id,
                            exact=exact,
                            chosen=(index, option.value),
                        ),
                    ),
                )
                for index, option in enumerate(form.fields[0].options)
            ]
        elif answerable_form(form):
            buttons = [
                button(
                    "session.form.open",
                    "Answer question",
                    self._callback("session.form.open", session_value),
                )
            ]
        cancel = AskBinding(
            owner_user_id=self.owner_user_id,
            session_value=session_value,
            kind="form-cancel",
            request_id=form.form_id,
            exact=exact,
        )
        buttons.append(
            button(
                "session.form.dismiss",
                "Dismiss question",
                self._callback("session.form.cancel", self._bind(cancel), mutation=True),
            )
        )
        return buttons

    async def _trust_buttons(self, record: SessionRecord) -> list[Button]:
        """The two answers to the folder-trust question, each where it can act.

        **Offered on different conditions, so there are two only when both hold.** Saying yes
        means typing into the agent's dialog, so it is confined to the profiles this project can
        read and costs a pane capture to decide. Saying no does not: it ends a session that never
        started, which is reachable for codex and cursor-agent too and needs only the record. So a
        session whose dialog nobody parses gets exactly one of these two buttons rather than a
        Trust that would refuse itself when pressed.

        This is the fallback rather than the primary route -- the notification is -- and it exists
        because DEC-049 abandons a message after three refusals, which would otherwise leave that
        session with no way to be answered at all."""
        session_value = str(record.session_id)
        buttons: list[Button] = []
        if await self._awaiting_trust(record):
            buttons.append(
                button(
                    "session.trust",
                    "Trust this project",
                    # A mutation token: this button sends a keypress into a live pane, so
                    # it is claimed once and never replayed, exactly like the confirmed
                    # stop and resume buttons.
                    self._callback("session.trust", session_value, mutation=True),
                )
            )
        if decline_trust_available(record):
            buttons.append(
                button(
                    "session.decline",
                    "Don't trust — close it",
                    self._callback("session.decline", session_value, mutation=True),
                )
            )
        return buttons

    async def _ended_reply(self) -> RenderedMessage:
        """What a press about a session that is gone gets: that, over the page it came from."""
        return await self._sessions_reply(self.list_state.page, notice=SESSION_ENDED)

    async def _stale_reply(self, session_value: str | None = None) -> RenderedMessage:
        """What an old button gets: that it was old, over the screen as it is now -- the card of
        the session it was about, or the list."""
        if session_value is None:
            return await self._sessions_reply(self.list_state.page, notice=STALE)
        return await self._detail_reply(session_value, notice=STALE)

    async def _outcome_reply(
        self,
        session_value: str,
        verb: str,
        why: str = "",
        *,
        worked: bool = True,
        mark: str | None = None,
        also: str = "",
        keyboard: tuple[tuple[Button, ...], ...] = (),
    ) -> RenderedMessage:
        """What came of one press about a session, over the way back to its card.

        `why` is plain words, `also` is markup put after them."""
        record = await self._record(session_value)
        about = "" if record is None else subject(self.icons, record)
        text = result_line(verb, about, worked=worked, mark=mark, why=why) + also
        if record is None:
            return self._message(
                text, keyboard, back=self._sessions_back(), back_label=back_label("Sessions")
            )
        return self._message(
            text,
            keyboard,
            back=self._callback("session.detail", session_value),
            back_label=back_label(session_label(record)),
        )

    def _bind(self, binding: AskBinding) -> str:
        """Remember one drawn answer under an opaque handle, and return the handle.

        Bounded: the oldest handle is dropped when the map is full, so a long-lived process
        does not grow one entry per ask it ever drew. A dropped handle is simply unknown when
        pressed, which is the same honest answer as never having drawn it.
        """
        if len(self.ask_bindings) >= _ASK_BINDINGS_MAX:
            self.ask_bindings.pop(next(iter(self.ask_bindings)), None)
        handle = secrets.token_urlsafe(16)
        self.ask_bindings[handle] = binding
        return handle

    def _bind_callback(self, action: str, binding: AskBinding) -> str:
        """A callback token for an answer whose binding is the handle rather than a value."""
        return self._callback(action, self._bind(binding), mutation=True)

    @staticmethod
    def _fresh_permissions(origin: FreshOrigin) -> str:
        return permission_label(origin.permissions) if origin.permissions else "Provider default"

    async def handle_fresh(
        self,
        action: str,
        entity: str,
        token: str,
        message_id: int,
        publish: Callable[[RenderedMessage], Awaitable[None]],
        *,
        pending_target: str | None,
    ) -> None:
        if not self._claim_press(action, token, message_id):
            return
        sessions = self.backend.sessions
        successor = None
        source = None
        said = ""
        try:
            if action in {"session.fresh", "session.fresh.confirm"}:
                # "session.fresh" is the card's one press (DEC-169): the origin is read here,
                # at the press, once. "session.fresh.confirm" is a button an older bot drew
                # under its question; it still acts on the origin that question showed.
                if action == "session.fresh":
                    sid, path, preset = entity, None, None
                else:
                    sid, path, preset = json.loads(entity)
                source = await self._record(sid)
                if source is None or source.state is not SessionState.RUNNING:
                    source = await sessions.fresh_source(SessionId.parse(sid))
                    successor = await sessions.latest_fresh_replacement(source.session_id)
                    if not source.closed or successor is None:
                        raise ValueError(
                            "The selected session is no longer running."
                            if path is None
                            else "The original is no longer available. Open Sessions."
                        )
                    detail = await self._detail_reply(str(successor.session_id), message_id)
                    source, successor = await self._named((source, successor))
                    await publish(
                        RenderedMessage(
                            f"{result_line('Already replaced', subject(self.icons, source))}\n"
                            f"Its replacement is {escape(session_label(successor))}."
                            f"\n\n{detail.text}",
                            detail.keyboard,
                        )
                    )
                    return
                if pending_target == sid:
                    raise ValueError("Finish or cancel the pending input for the original first.")
                if path is None:
                    target = await sessions.fresh_target(source)
                    origin = FreshOrigin(
                        source.session_id,
                        target.folder,
                        await sessions.continuation_permissions(source),
                    )
                    (named,) = await self._named((source,))
                    said = result_line(
                        "Fresh session",
                        subject(self.icons, named),
                        mark=MARKS["session.fresh"].glyph,
                        why=fresh_sentence(named.display, target, origin.permissions),
                    )
                else:
                    origin = FreshOrigin(
                        source.session_id, Path(path), PermissionPreset(preset) if preset else None
                    )
                successor = await sessions.fresh_successor(
                    source.session_id, origin.folder, confirmed=origin
                )
            else:
                successor = await self._record(entity)
                origin = await sessions.fresh_origin(successor.session_id) if successor else None
                if origin is None:
                    raise ValueError("The replacement is no longer available.")
                source = await sessions.fresh_source(origin.source)
                if pending_target == str(origin.source):
                    raise ValueError("Finish or cancel the pending input for the original first.")
            detail = await self._detail_reply(
                str(successor.session_id), message_id, require_present=True
            )
            if said:
                detail = RenderedMessage(f"{said}\n\n{detail.text}", detail.keyboard)
            await publish(detail)
            if not await sessions.fresh_ready(successor.session_id):
                return
            await sessions.close_fresh_predecessor(source, successor, origin.folder)
        except Exception as error:
            _LOG.info("Fresh could not finish", exc_info=True)
            pair = await self._named(tuple(r for r in (source, successor) if r is not None))
            details = ", ".join(subject(self.icons, record) for record in pair)
            await publish(
                self._message(
                    (f"{said}\n\n" if said else "")
                    + result_line("Fresh could not finish", details, worked=False, why=str(error))
                    + "\nOpen Sessions to inspect the pair.",
                    back=self._sessions_back(),
                    back_label=back_label("Sessions"),
                )
            )
            return
        detail = await self._detail_reply(str(successor.session_id), message_id)
        (source,) = await self._named((source,))
        try:
            await publish(
                RenderedMessage(
                    (f"{said}\n\n" if said else "")
                    + result_line("Original closed", subject(self.icons, source))
                    + f"\n\n{detail.text}",
                    detail.keyboard,
                )
            )
        except Exception:
            _LOG.info("Fresh closed the original before acknowledgement failed", exc_info=True)
            await publish(detail)

    async def _hook_reply(
        self, entity: str, token: str, message_id: int, *, trust: bool
    ) -> dict[str, object]:
        session_value, _, identity = entity.partition("|")
        record = await self._record(session_value)
        if record is None or not identity:
            return _reply_arguments(await self._ended_reply())
        if not self.callbacks.claim_mutation(
            token, owner_id=self.owner_user_id, chat_id=self.owner_chat_id, message_id=message_id
        ):
            return _reply_arguments(await self._stale_reply(session_value))
        command = AnswerHookReviewCommand(record.session_id, identity, trust, token)
        try:
            answered = await self.backend.sessions.answer_hook_review(command)
        except Exception:
            _LOG.exception("hook answer for %s could not be verified", record.session_id)
            answered = HookAnswer.UNCERTAIN
        continued = {
            HookAnswer.TRUSTED: "Codex trusted the reviewed hooks. Its composer is open.",
            HookAnswer.TRUSTED_OTHER: (
                "Codex trusted the hooks it loaded at start and continued. Its composer is "
                "open. The hook files have changed since, so the next session will ask again."
            ),
            HookAnswer.DECLINED: (
                "Codex continued without trusting the reviewed hooks. Its composer is open."
            ),
        }
        if answered in continued:
            text = continued[answered]
            try:
                bound = await self.backend.sessions.verified_thread_binding(record)
            except Exception:
                bound = None
            text += (
                " The session's thread binding is verified."
                if bound is True
                else " The thread binding is unverified. Bound operations may still be waiting."
            )
            verb = "Continued without trusting"
            if answered is not HookAnswer.DECLINED:
                verb = "Hooks trusted"
        elif answered is HookAnswer.CHANGED:
            verb = "Not answered"
            text = "The review changed or could not be verified. Inspect the session again."
        else:
            verb = "Not confirmed"
            text = "Could not verify the result. Inspect the session before answering again."
        about = subject(self.icons, record)
        lead = result_line(verb, about, worked=answered in continued, why=text)
        return _reply_arguments(await self._detail_reply(session_value, message_id, notice=lead))

    async def _relay_reply(self, session_value: str, result: RelayResult) -> RenderedMessage:
        """Say what became of the owner's message, and offer the way back to its session.

        A queued reply carries its own Cancel, because the owner has just been told a message
        will be sent later and the moment to change their mind is now, not after finding
        the session again.
        """
        why = _RELAY_REASON_WORDS.get(result.reason, "") if result.reason else ""
        keyboard: tuple[tuple[Button, ...], ...] = ()
        mark = None
        worked = False
        if result.outcome is RelayOutcome.SENT:
            verb, said, worked = "Sent", "", True
        elif result.outcome is RelayOutcome.STEERED:
            verb, said, worked = "Sent", steered_sentence("the session"), True
        elif result.outcome is RelayOutcome.QUEUED:
            verb, mark = "Queued", "⏳"
            said = f"{_sentence(why)} {queued_sentence(result.reason)}"
            keyboard = (
                (
                    button(
                        "session.unqueue",
                        "Cancel queued message",
                        self._callback("session.unqueue", session_value),
                    ),
                ),
            )
        elif result.reason is PromptReason.NOT_CONFIRMED:
            # Nobody typed it, so the input says nothing about it: sent again from an empty input,
            # it could run twice.
            verb = "Not confirmed"
            said = (
                f"{_sentence(why)} The message was handed over and may have arrived; check the "
                "session before sending it again."
            )
        elif result.outcome is RelayOutcome.UNCONFIRMED:
            # Not "Sent": `Enter` may never have been pressed, and the text may be sitting in
            # the agent's input, where the next `Enter` at the desk would submit it.
            verb = "Not confirmed"
            said = (
                f"{_sentence(why)} The text was typed and may still be in the agent's input; "
                "check the session before sending it again."
            )
        else:
            verb, said = "Not sent", _sentence(why)
        if result.replaced:
            said = f"{said} It replaced the message that was waiting.".lstrip()
        return await self._outcome_reply(
            session_value, verb, said, worked=worked, mark=mark, keyboard=keyboard
        )

    def _waiting_message(self, session_id: SessionId) -> WaitingMessage | None:
        """The session's waiting message, or None -- also when the UI store cannot answer.

        A failed read costs the `queued` line and its Cancel, never the session screen: the
        screen carries the stop buttons, and a locked `ui.sqlite3` must not take them away.
        """
        if self.message_relay is None:
            return None
        try:
            return self.message_relay.pending(session_id)
        except Exception:
            _LOG.exception("reading the waiting message for %s failed", session_id)
            return None

    async def _rollover_offer(self, record: SessionRecord) -> tuple[str, ...]:
        """The rollover actions this session offers, or none where the backend wires no book.

        Total: a failed read costs the row, never the detail it sits on.
        """
        book = self.backend.rollovers
        if book is None:
            return ()
        try:
            return await book.offered(record, self.backend.auto_rollover)
        except Exception:
            _LOG.exception("reading the rollover offer for %s failed", record.session_id)
            return ()

    async def _rollover_reply(
        self, action: str, session_value: str, token: str, message_id: int
    ) -> dict[str, object]:
        """Rollover now or Cancel rollover, pressed: one row written or withdrawn, then the
        shared outcome words (`RolloverBook.press`). Nothing is launched, typed or stopped here;
        the pass in `serve` acts on the request at the workflow's own gate (brief §32)."""
        book = self.backend.rollovers
        record = await self._record(session_value)
        if book is None or record is None:
            return _reply_arguments(await self._ended_reply())
        if action in _ROLLOVER_MUTATIONS and not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(await self._stale_reply(session_value))
        mark = MARKS["session.rollover"].glyph
        try:
            said = await book.press(action, record, self.backend.auto_rollover)
        except Exception:
            _LOG.exception("the rollover press %s for %s failed", action, session_value)
            mark = None
            said = "The rollover could not be recorded; nothing was changed."
        return _reply_arguments(
            await self._outcome_reply(session_value, "Rollover", said, worked=False, mark=mark)
        )

    def _live_permissions_offered(self, record: SessionRecord) -> bool:
        settings = self.backend.permission_presets
        return (
            record.state is SessionState.RUNNING
            and settings is not None
            and bool(settings.live_choices(record.profile_id))
        )

    async def _live_permissions_question(self, session_value: str) -> RenderedMessage:
        """The live choices the session's agent declares, its current one marked."""
        record = await self._record(session_value)
        if record is None or not self._live_permissions_offered(record):
            return await self._outcome_reply(
                session_value,
                "Not changed",
                "That session's permissions cannot be changed now.",
                worked=False,
            )
        try:
            refusal = await self.backend.sessions.permission_change_refusal(record.session_id)
        except Exception:
            # Offered as before: a pick is still refused by the use case if it must be.
            _LOG.exception("whether %s's permissions can change could not be read", session_value)
            refusal = None
        if refusal is not None:
            # Said before any mode is offered, not after a pick (close-out demo, DEC-091).
            return await self._outcome_reply(
                session_value,
                "Not changed",
                _sentence(permission_refusal_sentence(refusal)),
                worked=False,
            )
        try:
            state = await self.backend.sessions.permission_state(record.session_id)
        except Exception:
            _LOG.exception("the permission state of %s could not be read", session_value)
            state = None
        current = None if state is None else state.requested
        settings = self.backend.permission_presets
        live = () if settings is None else settings.live_choices(record.profile_id)
        choices = tuple(
            (
                button(
                    "session.permissions",
                    choice.label
                    + (f" · {choice.note}" if choice.note else "")
                    + (" ✓" if choice.value == current else ""),
                    self._callback(
                        "session.permissions.set",
                        f"{choice.value.value}:{session_value}",
                        mutation=True,
                    ),
                ),
            )
            for choice in live
        )
        return self._message(
            f"{marked('session.permissions', '<b>Permissions</b>')} · "
            f"{escape(session_label(record))}\n"
            "<i>Changes this session's mode now. Its continuations keep it; the Settings default "
            "stays unchanged.</i>",
            choices,
            back=self._callback("session.detail", session_value),
            back_label=back_label(session_label(record)),
        )

    async def _live_permissions_reply(
        self, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        """A pick: claimed once, so a redelivered press changes nothing (DEC-011), then the
        shared outcome sentence (DEC-091)."""
        value, _, session_value = entity_id.partition(":")
        try:
            preset = PermissionPreset(value)
        except ValueError:
            preset = None
        record = await self._record(session_value)
        settings = self.backend.permission_presets
        live = (
            () if record is None or settings is None else settings.live_choices(record.profile_id)
        )
        if preset is None or preset not in {choice.value for choice in live}:
            return _reply_arguments(await self._stale_reply(session_value))
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(await self._stale_reply(session_value))
        changed = False
        try:
            change = await self.backend.change_session_permissions(
                SessionId.parse(session_value), preset
            )
            changed, said = change.changed, permission_change_sentence(change)
        except Exception:
            _LOG.exception("the permission change for %s failed", session_value)
            said = "not changed: the change could not be recorded"
        return _reply_arguments(
            await self._outcome_reply(session_value, "Permissions", _sentence(said), worked=changed)
        )

    # -- a form, field by field -----------------------------------------------------------

    async def _form_open(self, session_value: str) -> RenderedMessage:
        """Start answering this session's form, or say why this surface cannot."""
        try:
            session_id = SessionId.parse(session_value)
        except ValueError:
            return await self._stale_reply()
        reading = await self.backend.sessions.waiting_form(session_id)
        if not reading.readable:
            return await self._outcome_reply(
                session_value, "Not opened", f"{_FORM_UNREAD} Try again.", worked=False
            )
        form = reading.question
        if form is None:
            return await self._stale_reply(session_value)
        if not answerable_form(form):
            # A multi-select field has no single keyed answer, and a field with neither
            # options nor a typed route has nothing this surface knows how to fill. Both are
            # answered in the pane rather than guessed at here.
            return await self._outcome_reply(
                session_value,
                "Not answered here",
                "This question needs typing or several values, so answer it in the pane.",
                worked=False,
            )
        return await self._form_render(self._form_begin(session_value, form))

    async def form_from_notice(self, session_value: str, shown: PendingForm) -> str | None:
        """The handle of a flow opened on the question a notice showed; None where that is over."""
        form = await self.backend.sessions.pending_form(SessionId.parse(session_value))
        if form is None or form_exact(form) != form_exact(shown):
            return None
        return self._form_begin(session_value, form)

    def _form_begin(self, session_value: str, form: PendingForm) -> str:
        if len(self.form_progress) >= _ASK_BINDINGS_MAX:
            self.form_progress.pop(next(iter(self.form_progress)), None)
        handle = secrets.token_urlsafe(16)
        self.form_progress[handle] = FormProgress(
            owner_user_id=self.owner_user_id,
            session_value=session_value,
            form_id=form.form_id,
            form=form,
            answers={},
            index=0,
        )
        return handle

    async def _form_render(self, handle: str, notice: str = "") -> RenderedMessage:
        """Draw the field the owner is on, with its options and the way onward, under a `notice`
        of why it is drawn again."""
        progress = self.form_progress.get(handle)
        if progress is None:
            return await self._stale_reply()
        form = await self._form_now(handle, progress)
        if isinstance(form, RenderedMessage):
            return form
        if form is None:
            return await self._form_unread(handle)
        index = max(0, min(progress.index, len(form.fields) - 1))
        field = form.fields[index]
        lines = [
            *((escape(notice),) if notice else ()),
            marked("session.form.open", f"<b>Question {index + 1} of {len(form.fields)}</b>"),
        ]
        if field.title is not None:
            lines.append(f"<b>{escape(field.title)}</b>")
        if field.description is not None:
            lines.append(escape(field.description))
        chosen = progress.answers.get(field.key)
        rows: list[tuple[Button, ...]] = []
        # **Every option is reachable.** The first version drew only the first eight, which hid
        # a ninth (or a fifth, on the inline path) with no sign that it existed. Options are
        # paged instead, and the page is part of the progress so a press binds the option that
        # page showed.
        pages = max(1, (len(field.options) + _FORM_OPTIONS_PER_PAGE - 1) // _FORM_OPTIONS_PER_PAGE)
        page = max(0, min(progress.page, pages - 1))
        start = page * _FORM_OPTIONS_PER_PAGE
        left_out = False
        for position in range(start, min(start + _FORM_OPTIONS_PER_PAGE, len(field.options))):
            option = field.options[position]
            mark = "• " if chosen == option.value else ""
            words = option.label
            if option.description:
                # Beside the press rather than elsewhere on the page: the explanation belongs
                # to the choice the owner is about to make, and a line separated from its
                # button is one the owner can pair with the wrong one.
                words = f"{words} — {option.description}"
            if option.description or len(option.label) > WHOLE_LABEL_LIMIT:
                # And whole in the message: a phone cuts a long button. One with no room there
                # is not offered, since only what is shown whole is answered.
                meant = f"<b>{escape(option.label)}</b>"
                if option.description:
                    meant += f": {escape(option.description)}"
                body = "\n".join((*lines, meant, _OPTIONS_LEFT_OUT))
                if bounded_text(body) != body:
                    left_out = True
                    continue
                lines.append(meant)
            rows.append(
                (
                    Button(
                        f"{mark}{words}",
                        self._callback(f"session.form.pick.{position}", handle),
                    ),
                )
            )
        if left_out:
            lines.append(_OPTIONS_LEFT_OUT)
        rows.extend(
            paging_row(
                self._callback("session.form.page.back", handle) if page > 0 else None,
                self._callback("session.form.page.next", handle) if page + 1 < pages else None,
            )
        )
        if field.custom:
            # The provider offered a typed answer for this field, so the surface offers the
            # route to it. What is typed is bound to *this* field: the text step carries the
            # handle and the field index, and the answer is re-checked against the form that
            # is still pending when it arrives.
            rows.append(
                (
                    button(
                        "session.form.type",
                        "Type your own answer",
                        self._callback("session.form.type", f"{handle}:{index}"),
                    ),
                )
            )
        # Between questions, each button names the one it opens.
        rows.extend(
            paging_row(
                self._callback("session.form.back", handle) if index > 0 else None,
                self._callback("session.form.next", handle)
                if index + 1 < len(form.fields)
                else None,
                words=(f"Question {index}", f"Question {index + 2}"),
            )
        )
        if index + 1 == len(form.fields):
            rows.append(
                (
                    button(
                        "session.form.review",
                        "Review",
                        self._callback("session.form.review", handle),
                    ),
                )
            )
        rows.append((self._dismiss_button(handle),))
        return await self._form_screen(progress.session_value, "\n".join(lines), tuple(rows))

    async def _form_now(
        self, handle: str, progress: FormProgress
    ) -> PendingForm | RenderedMessage | None:
        """The form as it waits now, None where it could not be read. Where it is no longer the
        one that is being answered, what to say of that."""
        try:
            session_id = SessionId.parse(progress.session_value)
        except ValueError:
            return await self._stale_reply()
        reading = await self.backend.sessions.waiting_form(session_id)
        if not reading.readable:
            return None
        form = reading.question
        if form is None or form_exact(form) != form_exact(progress.form):
            self.form_progress.pop(handle, None)
            return await self._not_answered(progress.session_value, not_the_one_shown(form))
        if progress.misses and handle in self.form_progress:
            self.form_progress[handle] = replace(self.form_progress[handle], misses=0)
        return form

    async def _form_unread(self, handle: str) -> RenderedMessage:
        """A read that failed says nothing of the question, so what was answered is kept."""
        progress = self.form_progress.get(handle)
        if progress is None:
            return await self._stale_reply()
        again = progress.misses > 0
        self.form_progress[handle] = replace(progress, misses=progress.misses + 1)
        lines = [f"{_FORM_UNREAD} Nothing was sent."]
        if again:
            lines.append("It may be gone. Check the pane.")
        if progress.answers:
            lines.append("Your answers so far are kept.")
        answered = all(field.key in progress.answers for field in progress.form.fields)
        action = "session.form.review" if answered else "session.form.reviewback"
        return await self._form_screen(
            progress.session_value,
            "\n".join(lines),
            ((Button("Try again", self._callback(action, handle)),),),
        )

    async def _form_pick(self, handle: str, position: int) -> RenderedMessage:
        """Record one choice for the field on screen, after re-checking the whole form."""
        progress = self.form_progress.get(handle)
        if progress is None:
            return await self._stale_reply()
        form = await self._form_now(handle, progress)
        if isinstance(form, RenderedMessage):
            return form
        unread = form is None
        # What the owner gave is kept, and is an answer to the form as it was shown to them: the
        # review and the submission read it again before anything is sent.
        form = form or progress.form
        field = form.fields[progress.index]
        if position >= len(field.options):
            return await self._form_render(handle)
        answers = dict(progress.answers)
        answers[field.key] = field.options[position].value
        last = progress.index + 1 == len(form.fields)
        self.form_progress[handle] = progress.advanced(
            answers=answers, index=min(progress.index + 1, len(form.fields) - 1), page=0
        )
        if unread:
            return await self._form_unread(handle)
        return await self._form_review(handle) if last else await self._form_render(handle)

    async def _form_typed(self, payload: str, value: str) -> RenderedMessage:
        """Record a typed answer for the field the owner was on, if that is still the field.

        The text step carries `handle:index`, and everything is re-checked here: the handle
        must still be open, the form must still be the one that was shown, the owner must still
        be on that field, and the field must still declare `custom`. Only then is the typed
        sentence recorded -- as a value for that one field and nothing else. It is never read
        as a command, a path, a key or input for the pane.
        """
        handle, _, position = payload.rpartition(":")
        progress = self.form_progress.get(handle)
        if progress is None:
            return await self._stale_reply()
        try:
            index = int(position)
        except ValueError:
            return await self._stale_reply()
        form = await self._form_now(handle, progress)
        if isinstance(form, RenderedMessage):
            return form
        unread = form is None
        # What the owner gave is kept, and is an answer to the form as it was shown to them: the
        # review and the submission read it again before anything is sent.
        form = form or progress.form
        if index != progress.index or index >= len(form.fields):
            return await self._not_answered(
                progress.session_value,
                "That field is no longer the one on screen. Nothing was sent.",
            )
        field = form.fields[index]
        if not field.custom:
            return await self._not_answered(
                progress.session_value, "That field does not take a typed answer. Nothing was sent."
            )
        answer = value.strip()
        if not answer:
            return await self._not_answered(progress.session_value, "An empty answer was not sent.")
        if len(answer) > MAX_ANSWER_CHARS:
            return await self._form_render(
                handle, f"Use an answer of up to {MAX_ANSWER_CHARS} characters. Nothing was sent."
            )
        answers = dict(progress.answers)
        answers[field.key] = answer
        last = index + 1 == len(form.fields)
        self.form_progress[handle] = progress.advanced(
            answers=answers, index=min(index + 1, len(form.fields) - 1)
        )
        if unread:
            return await self._form_unread(handle)
        return await self._form_review(handle) if last else await self._form_render(handle)

    async def _form_landing(self, payload: str) -> RenderedMessage:
        """Where abandoning a typed answer puts the owner: the field they were on."""
        handle, _, _position = payload.rpartition(":")
        return await self._form_render(handle)

    async def form_place(self, payload: str) -> str:
        """`question 2 of 3`: the field a typed answer is for, or nothing once it is gone."""
        handle, _, position = payload.rpartition(":")
        progress = self.form_progress.get(handle)
        if progress is None or not position.isdigit() or self.backend.sessions is None:
            return ""
        form = await self.backend.sessions.pending_form(SessionId.parse(progress.session_value))
        if form is None or form_exact(form) != form_exact(progress.form):
            return ""
        return f"question {int(position) + 1} of {len(form.fields)}"

    async def queue_place(self, handle: str) -> str:
        """`#7`: the session a replacement is for, or nothing once it is gone."""
        binding = self.ask_bindings.get(handle)
        record = None if binding is None else await self._record(binding.session_value)
        return "" if record is None else f"#{record.display.sequence}"

    async def _form_page(self, handle: str, delta: int) -> RenderedMessage:
        """Turn one page of a field's options, without touching the field or an answer."""
        progress = self.form_progress.get(handle)
        if progress is None:
            return await self._stale_reply()
        self.form_progress[handle] = progress.advanced(page=max(0, progress.page + delta))
        return await self._form_render(handle)

    async def _form_step(self, handle: str, delta: int) -> RenderedMessage:
        progress = self.form_progress.get(handle)
        if progress is None:
            return await self._stale_reply()
        self.form_progress[handle] = progress.advanced(index=max(0, progress.index + delta), page=0)
        return await self._form_render(handle)

    async def _form_review(self, handle: str) -> RenderedMessage:
        """Show every answer before anything is sent. A review, not a submission."""
        progress = self.form_progress.get(handle)
        if progress is None:
            return await self._stale_reply()
        form = await self._form_now(handle, progress)
        if isinstance(form, RenderedMessage):
            return form
        if form is None:
            return await self._form_unread(handle)
        missing = [field for field in form.fields if field.key not in progress.answers]
        if missing:
            self.form_progress[handle] = progress.advanced(index=form.fields.index(missing[0]))
            return await self._form_render(handle)
        return await self._form_screen(
            progress.session_value,
            _review_text(form, progress.answers),
            (
                (
                    button(
                        "session.form.submit",
                        "Submit answers",
                        self._callback("session.form.submit", handle, mutation=True),
                    ),
                ),
                # Back from the review returns to the last field, not one before it: the
                # review is a step of its own, and stepping back from it must land where the
                # owner can change what they just answered.
                (
                    button(
                        "back",
                        f"Question {len(form.fields)}",
                        self._callback("session.form.reviewback", handle),
                    ),
                ),
                (self._dismiss_button(handle),),
            ),
        )

    def _dismiss_button(self, handle: str) -> Button:
        return button(
            "session.form.dismiss",
            "Dismiss question",
            self._callback("session.form.dismiss", handle),
        )

    async def _form_screen(
        self, session_value: str, text: str, rows: tuple[tuple[Button, ...], ...]
    ) -> RenderedMessage:
        """One page of the question flow, over the way back to its session's card."""
        record = await self._record(session_value)
        if record is None:
            return await self._ended_reply()
        return self._message(
            text,
            rows,
            back=self._callback("session.detail", session_value),
            back_label=back_label(session_label(record)),
        )

    async def _not_answered(self, session_value: str, why: str) -> RenderedMessage:
        return await self._outcome_reply(session_value, "Not answered", why, worked=False)

    async def _answered(self, session_value: str, verb: str | None) -> RenderedMessage:
        """An answer the agent took, in `verb`; None is one it did not confirm."""
        if verb is not None:
            return await self._outcome_reply(session_value, verb)
        return await self._outcome_reply(
            session_value,
            "Not confirmed",
            ANSWER_UNCONFIRMED,
            worked=False,
        )

    async def _dismissed(self, session_value: str, cancelled: bool) -> RenderedMessage:
        if cancelled:
            return await self._outcome_reply(session_value, "Dismissed the question")
        return await self._outcome_reply(
            session_value,
            "Not confirmed",
            "Dismissal was not confirmed. Check the pane.",
            worked=False,
        )

    async def _form_submit(self, handle: str) -> RenderedMessage:
        """Send every answer at once, if the form is still the one that was reviewed."""
        progress = self.form_progress.get(handle)
        if progress is None:
            return await self._stale_reply()
        if progress.owner_user_id != self.owner_user_id:
            return self._message("That answer is not yours.")
        form = await self._form_now(handle, progress)
        if isinstance(form, RenderedMessage):
            return form
        if form is None:
            return await self._form_unread(handle)
        if self.form_progress.pop(handle, None) is None:
            return await self._stale_reply()  # another press took it while this one read
        if any(field.key not in progress.answers for field in form.fields):
            return await self._not_answered(
                progress.session_value, "Some fields were left unanswered. Nothing was sent."
            )
        outcome = await self._form_settle(handle, progress, form, dict(progress.answers))
        if isinstance(outcome, RenderedMessage):
            return outcome
        answered = outcome is AskOutcome.ANSWERED
        return await self._answered(progress.session_value, "Answered" if answered else None)

    async def _form_settle(
        self,
        handle: str,
        progress: FormProgress,
        form: PendingForm,
        answer: dict[str, str] | None,
    ) -> AskOutcome | RenderedMessage:
        """Send the one answer, or the page that says why nothing was sent. What was answered is
        kept where the one try was not spent."""
        outcome = await self.backend.sessions.settle_form(
            SessionId.parse(progress.session_value), form, answer
        )
        if outcome is AskOutcome.UNREACHABLE:
            self.form_progress[handle] = progress
            return await self._form_unread(handle)
        why = {
            AskOutcome.GONE: QUESTION_GONE,
            AskOutcome.REPEATED: NOT_ANSWERED[AskOutcome.REPEATED],
            AskOutcome.NOT_SENT: NOT_ANSWERED[AskOutcome.NOT_SENT],
        }.get(outcome)
        return outcome if why is None else await self._not_answered(progress.session_value, why)

    async def _form_dismiss(self, handle: str) -> RenderedMessage:
        progress = self.form_progress.get(handle)
        if progress is None:
            return await self._stale_reply()
        if progress.owner_user_id != self.owner_user_id:
            return self._message("That answer is not yours.")
        form = await self._form_now(handle, progress)
        if isinstance(form, RenderedMessage):
            return form
        if form is None:
            return await self._form_unread(handle)
        if self.form_progress.pop(handle, None) is None:
            return await self._stale_reply()  # another press took it while this one read
        outcome = await self._form_settle(handle, progress, form, None)
        if isinstance(outcome, RenderedMessage):
            return outcome
        return await self._dismissed(progress.session_value, outcome is AskOutcome.ANSWERED)

    async def _answer_form(self, handle: str, action: str) -> RenderedMessage:
        """Settle the form bound to this handle, if it is still the one that was shown."""
        if action == "session.form.open":
            return await self._form_open(handle)
        if action.startswith("session.form.pick."):
            return await self._form_pick(handle, int(action.rsplit(".", 1)[-1]))
        if action == "session.form.next":
            return await self._form_step(handle, 1)
        if action == "session.form.back":
            return await self._form_step(handle, -1)
        if action == "session.form.review":
            return await self._form_review(handle)
        if action == "session.form.reviewback":
            return await self._form_render(handle)
        if action == "session.form.page.next":
            return await self._form_page(handle, 1)
        if action == "session.form.page.back":
            return await self._form_page(handle, -1)
        if action == "session.form.submit":
            return await self._form_submit(handle)
        if action == "session.form.dismiss":
            return await self._form_dismiss(handle)
        # The single-field path, and its dismiss, still carry an answer binding.
        return await self._answer_form_inline(handle)

    async def _answer_form_inline(self, handle: str) -> RenderedMessage:
        """The single-field path: one option, one answer, settled immediately."""
        binding = self.ask_bindings.pop(handle, None)
        if binding is None:
            return await self._stale_reply()
        if binding.owner_user_id != self.owner_user_id:
            return self._message("That answer is not yours.")
        try:
            session_id = SessionId.parse(binding.session_value)
        except ValueError:
            return await self._stale_reply()
        pending = await self.backend.sessions.pending_form(session_id)
        if pending is None or form_exact(pending) != binding.exact:
            return await self._not_answered(binding.session_value, not_the_one_shown(pending))
        if binding.kind == "form-cancel":
            cancelled = await self.backend.sessions.cancel_form(
                session_id, pending.form_id, expected=pending
            )
            return await self._dismissed(binding.session_value, cancelled)
        index, value = binding.chosen
        if pending.field_key is None or index >= len(pending.options):
            return await self._not_answered(binding.session_value, FORM_IN_ITS_PANE)
        if pending.options[index][0] != value:
            return await self._not_answered(
                binding.session_value,
                "The options changed since this was shown. Nothing was sent. Refresh the session.",
            )
        answered = await self.backend.sessions.answer_form(
            session_id, pending.form_id, {pending.field_key: value}, expected=pending
        )
        return await self._answered(
            binding.session_value, f"Answered: {pending.options[index][1]}" if answered else None
        )

    async def _answer_ask(self, handle: str, action: str) -> RenderedMessage:
        """Answer the permission request bound to this handle, once, if it still holds."""
        binding = self.ask_bindings.pop(handle, None)
        if binding is None:
            return await self._stale_reply()
        if binding.owner_user_id != self.owner_user_id:
            return self._message("That answer is not yours.")
        try:
            session_id = SessionId.parse(binding.session_value)
        except ValueError:
            return await self._stale_reply()
        reading = await self.backend.sessions.waiting_ask(session_id, shown=binding.exact[0])
        if not reading.readable:
            return await self._not_answered(
                binding.session_value, NOT_ANSWERED[AskOutcome.UNREACHABLE]
            )
        pending = reading.pending
        if pending is None:
            return await self._not_answered(binding.session_value, PERMISSION_GONE)
        if pending.request_id != binding.request_id or (pending,) != binding.exact:
            # The request on the server is not the one whose text this handle showed. That is
            # the whole failure this binding exists for: sending the decision anyway would
            # approve the replacement, which nobody read.
            return await self._not_answered(binding.session_value, PERMISSION_CHANGED)
        if action == "session.ask.always" and whole_request(pending.save, ASK_TEXT_LIMIT) is None:
            return await self._not_answered(binding.session_value, PERMISSION_GRANT_UNSHOWN)
        answer = ASK_CALLBACKS[action]
        outcome = await self.backend.sessions.answer_ask(session_id, pending, answer)
        refused = NOT_ANSWERED.get(outcome)
        verb = f"Answered: {ASK_LABELS[action.rsplit('.', 1)[-1]]}"
        said = refused or f"{verb}."
        if outcome is not AskOutcome.UNREACHABLE:
            self.ask_told(binding.session_value, pending, said, outcome is AskOutcome.ANSWERED)
        if refused is not None:
            return await self._not_answered(binding.session_value, refused)
        return await self._outcome_reply(binding.session_value, verb)

    async def _turn(self, record: SessionRecord) -> tuple[bool, object | None]:
        """Whether work is known to run, and when the turn an interrupt would end started.

        The start time is that turn's identity: a control that showed turn A must not stop turn B.
        An agent with no interrupt, a failed read and an ended turn all give nothing to aim at,
        so no interrupt is offered.
        """
        if record.state is not SessionState.RUNNING:
            return False, None
        sessions = self.backend.sessions
        running, started = False, None
        try:
            running = await sessions.working(record.session_id) is True
            started = await sessions.running_turn(record.session_id)
        except Exception:
            _LOG.debug("whether the session has a running turn could not be read", exc_info=True)
        return running or started is not None, started

    async def _family_at_work(self, record: SessionRecord) -> tuple[str, ...] | None:
        """The working conversations of the session's family, for Interrupt all."""
        if record.state is not SessionState.RUNNING:
            return None
        try:
            return await self.backend.sessions.family_at_work(record.session_id)
        except Exception:
            _LOG.debug("whether the session's family works could not be read", exc_info=True)
            return None

    async def _interrupt_reply(self, handle: str) -> RenderedMessage:
        """Interrupt the turn that is running now, and report the provider's own answer.

        One call. The session is left as it is: nothing is stopped, and an unsent draft stays
        where the owner left it (DEC-191). Which agents take a key for it is not known here.
        """
        binding = self.ask_bindings.pop(handle, None)
        if binding is None or binding.kind != "interrupt":
            return await self._stale_reply()
        session_value = binding.session_value
        try:
            session_id = SessionId.parse(session_value)
        except ValueError:
            return await self._stale_reply()
        try:
            started = datetime.fromisoformat(binding.exact[0])
        except (ValueError, TypeError):
            return await self._stale_reply()
        try:
            outcome = await self.backend.sessions.interrupt(session_id, expected_started_at=started)
        except Exception:
            _LOG.exception("interrupting the turn on %s failed", session_id)
            outcome = InterruptOutcome.UNKNOWN
        verb = {
            InterruptOutcome.INTERRUPTED: "Interrupted",
            InterruptOutcome.UNAVAILABLE: "Not confirmed",
        }.get(outcome, "Not interrupted")
        return await self._outcome_reply(
            session_value,
            verb,
            interrupt_sentence(outcome),
            worked=outcome is InterruptOutcome.INTERRUPTED,
        )

    async def _interrupt_all_reply(self, handle: str) -> RenderedMessage:
        """End the session's turn and its subagents, and report the count the control gave."""
        binding = self.ask_bindings.pop(handle, None)
        if binding is None or binding.kind != "interrupt_all":
            return await self._stale_reply()
        session_value = binding.session_value
        try:
            session_id = SessionId.parse(session_value)
        except ValueError:
            return await self._stale_reply()
        try:
            expected = binding.exact[0] if binding.exact else None
            count = await self.backend.sessions.interrupt_all(session_id, expected=expected)
        except Exception:
            _LOG.exception("interrupting the family of %s failed", session_id)
            count = None
        return await self._outcome_reply(
            session_value,
            "Interrupted" if count else "Not interrupted",
            interrupt_all_sentence(count),
            worked=bool(count),
        )

    async def _reconnect_reply(self, session_value: str) -> RenderedMessage:
        """Reopen the stuck pane. The use case checks again before it closes anything."""
        try:
            outcome = await self.backend.pane_reconnect.reconnect(SessionId.parse(session_value))
        except Exception:
            _LOG.exception("reconnecting the pane of %s failed", session_value)
            outcome = ReconnectOutcome.UNKNOWN
        worked = outcome is ReconnectOutcome.RECONNECTED
        return await self._outcome_reply(
            session_value,
            "Reconnected" if worked else "Not reconnected",
            reconnect_sentence(outcome),
            worked=worked,
        )

    async def _compact_reply(self, session_value: str) -> RenderedMessage:
        """Ask the agent once to compact, and say what came of it."""
        try:
            came = await self.backend.sessions.compact(SessionId.parse(session_value))
        except Exception:
            _LOG.exception("compacting %s failed", session_value)
            came = CompactResult(CompactOutcome.UNCONFIRMED)
        outcome = None if came is None else came.outcome
        verb = {
            CompactOutcome.STARTED: "Compacting",
            CompactOutcome.UNCONFIRMED: "Not confirmed",
        }.get(outcome, "Not compacted")
        return await self._outcome_reply(
            session_value, verb, compact_sentence(came), worked=outcome is CompactOutcome.STARTED
        )

    async def _queue_cancel_reply(self, handle: str) -> RenderedMessage:
        """Cancel the provider item this button showed, if it is still that item.

        The binding carries the item's id, delivery and whole text; the use case re-reads the
        inbox and deletes only when all three still match, so a message the agent delivered at
        the end of its turn is reported as gone rather than cancelled.
        """
        binding = self.ask_bindings.pop(handle, None)
        if binding is None or binding.kind != "queue":
            return await self._stale_reply()
        if binding.owner_user_id != self.owner_user_id:
            return self._message("That answer is not yours.")
        try:
            session_id = SessionId.parse(binding.session_value)
        except ValueError:
            return await self._stale_reply()
        entry = QueueEntry(
            item_id=binding.request_id,
            delivery=binding.exact[0],
            text=binding.exact[1],
        )
        receipt = await self.backend.sessions.cancel_queued(session_id, entry)
        return await self._queue_outcome(binding.session_value, receipt)

    async def _queue_replace_text(self, handle: str, text: str) -> RenderedMessage:
        """Remove the shown item, then hold the typed replacement once.

        A partial result is reported as both halves, and the owner's replacement text is put
        back into the answer as a code line: the sentence says it was not sent, and the text
        they wrote stays in the chat to be sent deliberately rather than retyped from memory.
        """
        binding = self.ask_bindings.pop(handle, None)
        if binding is None or binding.kind != "queue":
            return await self._stale_reply()
        if binding.owner_user_id != self.owner_user_id:
            return self._message("That answer is not yours.")
        try:
            session_id = SessionId.parse(binding.session_value)
        except ValueError:
            return await self._stale_reply()
        entry = QueueEntry(
            item_id=binding.request_id,
            delivery=binding.exact[0],
            text=binding.exact[1],
        )
        receipt = await self.backend.sessions.replace_queued(session_id, entry, text)
        also = ""
        if receipt.mutation in {
            QueueMutation.UNCERTAIN,
            QueueMutation.REMOVED_NOT_REPLACED,
        }:
            also = f"\n\nYour replacement:\n<code>{escape(text)}</code>"
        return await self._queue_outcome(binding.session_value, receipt, also=also)

    async def _queue_outcome(
        self, session_value: str, receipt: QueueReceipt, *, also: str = ""
    ) -> RenderedMessage:
        verb = {
            QueueMutation.CANCELLED: "Cancelled",
            QueueMutation.REPLACED: "Replaced",
            QueueMutation.UNCERTAIN: "Not confirmed",
            QueueMutation.REMOVED_NOT_REPLACED: "Removed, not replaced",
        }.get(receipt.mutation, "Not changed")
        return await self._outcome_reply(
            session_value,
            verb,
            queue_sentence(receipt),
            worked=receipt.mutation in {QueueMutation.CANCELLED, QueueMutation.REPLACED},
            also=also,
        )

    async def _queue_landing(self, handle: str) -> RenderedMessage:
        """Where abandoning a typed replacement puts the owner: the session they were on."""
        binding = self.ask_bindings.get(handle)
        if binding is None or binding.kind != "queue":
            return await self._stale_reply()
        return await self._detail_reply(binding.session_value)

    async def _unqueue_reply(self, session_value: str) -> RenderedMessage:
        session_id = SessionId.parse(session_value)
        # Read before cancelling: a claimed message is being typed right now, and removing its
        # row cannot take back keys already sent. Saying "cancelled" there would be the one
        # answer the owner could not trust.
        waiting = self._waiting_message(session_id)
        cancelled = self.message_relay is not None and self.message_relay.cancel(session_id)
        if not cancelled:
            verb = "Nothing was waiting"
            text = "The message had already been sent or dropped."
        elif (
            waiting is not None
            and waiting.claimed_at is not None
            # An abandoned claim is nobody typing: the store re-claims it after this long, so
            # "it was already being sent" would describe a process that died (BL-107).
            and datetime.now(UTC) - waiting.claimed_at < CLAIM_ABANDONED_AFTER_FOR_MESSAGES
        ):
            verb = "Cancelled"
            text = "It was already being sent, so it may still arrive. You'll be told if it does."
        else:
            verb, text = "Queued message cancelled", ""
        return await self._outcome_reply(session_value, verb, text, worked=cancelled)

    async def _limit_block(self) -> str:
        """The account closest to its limit, as one monospace line under the rows.

        Last on the screen and separated by a blank line, because it is a statement about the
        account rather than about any row — the placement that stops a window reading as the
        spend of whichever session it happens to sit beside. The line is the one `limits_block`
        lays out for that account; `/limits` has them all.
        """
        line = limits_line(await self._account_rows())
        return f"\n\n{line}" if line else ""

    async def _account_rows(self) -> tuple[LimitRow, ...]:
        if self.backend.account_limits is None:
            return ()
        accounts = self.backend.limit_accounts
        try:
            return limit_rows(await self.backend.account_limits(), accounts.values())
        except Exception:
            logging.getLogger(__name__).debug("account limits read failed", exc_info=True)
            return limit_rows(
                tuple(
                    AccountLimits(account, absence=LimitsAbsence.UNREADABLE) for account in accounts
                ),
                accounts.values(),
            )

    async def limits_reply(self, page: int = 1) -> RenderedMessage:
        rows = await self._account_rows()
        # Taken as the read lands, so the stamp is the read's and not the render's.
        read = read_time().astimezone().strftime("%H:%M")
        pages = limits_pages(rows, icons=self.icons)
        page = min(max(1, page), len(pages))
        self.mark_screen("limits")
        buttons = paging_row(
            self._callback("limits.page", str(page - 1)) if page > 1 else None,
            self._callback("limits.page", str(page + 1)) if page < len(pages) else None,
        ) + ((button("refresh", "Refresh", self._callback("limits.page", str(page))),),)
        count = f" · page {page}/{len(pages)}" if len(pages) > 1 else ""
        heading = f"{marked('limits', f'<b>{TITLE}</b>')} · read {read}{count}"
        return self._message(f"{heading}\n\n{pages[page - 1]}", buttons)

    async def _usage(self, record: SessionRecord) -> tuple[bool, AgentUsage | None]:
        """Ask the provider what this session has spent, and never let the answer cost a screen.

        `(read, usage)`: `read` is False when there is no reader or the read failed. A host that
        wired no reader renders no usage line at all — the same absence-is-an-answer
        arrangement `capture` and `activity_feed` have. The broad `except` is the trade
        `ProfileUsageReaders` already makes one layer down, made again at the seam that
        matters: the usage lines are a decoration on a screen whose real content is a session's
        state and its stop actions.
        """
        if self.backend.usage is None:
            return False, None
        try:
            return True, await self.backend.usage(record.session_id)
        except Exception:
            logging.getLogger(__name__).debug("usage read failed", exc_info=True)
            return False, None

    async def _agent_said(self, records: Sequence[SessionRecord]) -> dict[str, str]:
        """The `agent said:` line of each record that has one, from one read for them all.

        `_usage`'s trade made again: the line is a decoration, and a feed that cannot be
        read costs the line, never the screen."""
        try:
            return await agent_said(
                self.backend.last_words, [str(record.session_id) for record in records]
            )
        except Exception:
            logging.getLogger(__name__).debug("the agent's last words failed", exc_info=True)
            return {}

    async def _git_read(self, record: SessionRecord) -> SessionGit | None:
        """One session's git summary, or nothing -- never a screen lost to a git read.

        `_usage`'s trade made again: the line is a decoration on a screen whose real
        content is the session's state and its stop actions. The read is bounded at the root
        (two seconds) and answers None itself on any failure; this `except` is the seam's own
        guarantee, so a reader that broke its promise still costs only the line."""
        if self.backend.git_summary is None:
            return None
        try:
            return await self.backend.git_summary(record.session_id)
        except Exception:
            logging.getLogger(__name__).debug("git summary read failed", exc_info=True)
            return None

    def _shared_server(self, record: SessionRecord) -> bool | None:
        """Whether the session is on a shared agent server; a failed read costs only the fact."""
        if self.backend.shared_server is None:
            return None
        try:
            return self.backend.shared_server(record)
        except Exception:
            logging.getLogger(__name__).debug("the agent server read failed", exc_info=True)
            return None

    async def _attach_reply(self, session_value: str) -> RenderedMessage:
        record = await self._record(session_value)
        if record is None:
            return await self._ended_reply()
        # One question, asked once. This used to check `_can_copy_attach` and *then* call
        # `copy_attach`, so it inspected the same pane twice to reach one answer — and the
        # first of those two asked a rule the adapter had restated for itself. `copy_attach`
        # applies `pane_is_attachable` and returns nothing when it does not hold, which is the
        # same refusal by the same rule, so the extra round trip bought exactly nothing.
        command = await self._attach_command(record)
        if command is None:
            return await self._outcome_reply(
                session_value,
                "Nothing to attach to",
                "This session has no pane on this host any more.",
                worked=False,
            )
        return self._message(
            f"{marked('session.attach', '<b>Copy attach command</b>')} · "
            f"{escape(session_label(record))}\n<code>{escape(command)}</code>",
            back=self._callback("session.detail", session_value),
            back_label=back_label(session_label(record)),
        )

    async def _attach_command(self, record: SessionRecord | None) -> str | None:
        """The copyable command for this pane, or `None` when the owner may not be given one.

        `sessions is None` is a host with no session use case, which cannot answer at all; it
        is the arm the removed predicate opened with, kept because the answer is still "no
        command" rather than an attribute error mid-render.

        `SessionNotFoundError` is caught for the same reason and is **not** belt-and-braces:
        the removed `_can_copy_attach` reached only `inspect`, which answers `None` for a
        session that has gone, so a row drawn just before the record ended used to earn the
        refusal sentence below. `copy_attach` opens with `_require_session` instead, and
        `session.attach` has no `_PENDING_NOTICES` entry, so an uncaught raise here reaches
        `callback`'s `if pending is None: raise` and costs the owner the screen rather than a
        sentence. The window is narrow — between `_record`'s list read and this call — but it
        is the one behavioural difference this task would otherwise have made, and the task
        forbids one.
        """
        if record is None or self.backend.sessions is None:
            return None
        try:
            return await self.backend.sessions.copy_attach(record.session_id)
        except SessionNotFoundError:
            return None

    async def _attach_row_is_offered(self, record: SessionRecord) -> bool:
        """Whether the detail draws a Copy attach row at all — this surface's own choice.

        **Named for the question it answers rather than for the rule it applies**, because the
        two are genuinely different and Task 2.3 wrote the difference down: the local surface
        renders this row unconditionally and explains when it is chosen, so *row presence* is
        the bot's alone (axis 3 of the four the detail's read-only head diverges on). What is
        no longer the bot's is the rule inside it — `pane_is_attachable` is the one DEC-021
        requires identical on both surfaces, and it is now asked rather than restated.

        Still one `inspect` and no store read, which is what the removed `_can_copy_attach`
        cost. Asking `copy_attach` here instead would have been the shorter diff and the wrong
        one: it re-reads the record and builds a command string a row-presence test then
        throws away, turning every detail render into two pane inspections. It would also move
        a question from action time to render time, which `tests/support/backends.py` records
        as a real distinction rather than an incidental one.
        """
        if self.backend.sessions is None:
            return False
        observation = await self.backend.sessions.inspect(InspectQuery(record.session_id))
        return pane_is_attachable(observation, record)

    def _claim_press(self, action: str, token: str, message_id: int) -> bool:
        """Claim one press of a session act, once.

        An opener an older bot drew (`_OLD_OPENERS`) was stored as a plain button, so
        `claim_mutation` refuses it and the owner's press would do nothing; it is claimed by
        `claim_opener`, once, and acts like the card's one press (DEC-169). Every other
        action still needs a token minted as one-shot.
        """
        if self.callbacks.claim_mutation(
            token, owner_id=self.owner_user_id, chat_id=self.owner_chat_id, message_id=message_id
        ):
            return True
        return action in _OLD_OPENERS and self.callbacks.claim_opener(
            token, owner_id=self.owner_user_id, chat_id=self.owner_chat_id
        )

    async def _remote_control_press(
        self, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        """Read the pane, then flip it the one direction that reading implies, on the press.

        One press acts (DEC-169, amending DEC-084). The button carries no direction -- it
        cannot, because the state it would have to name is only knowable by looking -- so the
        reading is taken here, once, at the press, and `remote_control_target` turns it into
        the explicit ACTIVE or INACTIVE that `RemoteControlCommand` wants. A pane that prints
        nothing falls back to the state saved at the last toggle; with neither, it is only
        ever turned on. The result says which of those the press went on, and the direction.

        Availability is re-asked through `remote_control_available` rather than by re-testing
        the profile alone, so a session that left RUNNING since the card was drawn is refused
        (DEC-007). The one-shot token is claimed after that re-read and before anything acts,
        so a second tap acts once.
        """
        session_value, separator, direction_value = entity_id.partition("|")
        if not separator or direction_value != RemoteControlDirection.TOGGLE.value:
            return _reply_arguments(await self._stale_reply())
        if self.backend.sessions is None:
            return _reply_arguments(self._message("Remote Control is unavailable on this machine."))
        record = await self._record(session_value)
        if record is None:
            return _reply_arguments(await self._ended_reply())
        if not remote_control_available(record):
            return _reply_arguments(
                await self._outcome_reply(
                    session_value,
                    "Not changed",
                    "Remote Control is unavailable for this session.",
                    worked=False,
                )
            )
        if not self._claim_press("remote.control", token, message_id):
            return _reply_arguments(await self._stale_reply(session_value))
        live = await self.backend.sessions.remote_control_state(record.session_id)
        reading = remote_control_reading(live, record.remote_control_state)
        try:
            result = await self.backend.sessions.set_remote_control(
                RemoteControlCommand(record.session_id, remote_control_target(reading), token)
            )
        except RemoteControlRefused as refused:
            return _reply_arguments(
                await self._outcome_reply(
                    session_value, "Not changed", remote_control_refusal(refused), worked=False
                )
            )
        return _reply_arguments(
            await self._outcome_reply(
                session_value,
                f"Remote Control {_REMOTE_CONTROL_WORDS.get(result, 'unknown')}",
                remote_control_result(live, record.remote_control_state, result),
            )
        )

    async def _remote_control_reply(
        self, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        if self.backend.sessions is None:
            return _reply_arguments(self._message("Remote Control is unavailable on this machine."))
        session_value, separator, state_value = entity_id.partition("|")
        # The membership test moved down from the confirm screen, which no longer receives a
        # direction to check: its own entity now reads `<session>|toggle`, and this one is
        # the only place a direction still arrives from a button. Without it a malformed
        # entity reaches `RemoteControlState(state_value)` and raises rather than answering.
        if not separator or state_value not in {
            RemoteControlState.ACTIVE.value,
            RemoteControlState.INACTIVE.value,
        }:
            return _reply_arguments(await self._stale_reply())
        # Re-read before the claim, for the reason `_launch_reply` gives: the session this
        # button names may have ended since the screen was drawn, and spending the one-shot
        # on it would answer the retry with "already run".
        if await self._record(session_value) is None:
            return _reply_arguments(await self._ended_reply())
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(await self._stale_reply(session_value))
        state = RemoteControlState(state_value)
        try:
            result = await self.backend.sessions.set_remote_control(
                RemoteControlCommand(SessionId.parse(session_value), state, token)
            )
        except RemoteControlRefused as refused:
            return _reply_arguments(
                await self._outcome_reply(
                    session_value, "Not changed", remote_control_refusal(refused), worked=False
                )
            )
        # A refusal is answered above with its reason; what remains is a reading.
        # Just the resulting state. Distinguishing "was already active" from "is now active"
        # is not knowable here: `remote_control` returns the desired state both when it had
        # to send keys and when it found the pane already there, so a message claiming the
        # difference would be asserting something this layer cannot see. The port would have
        # to say whether it acted, which is a wider change than this screen's wording.
        return _reply_arguments(
            await self._outcome_reply(
                session_value,
                f"Remote Control {_REMOTE_CONTROL_WORDS.get(result, 'unknown')}",
                f"Remote Control: {result.value}.",
            )
        )

    async def _awaiting_trust(self, record: SessionRecord) -> bool:
        """Whether to offer the trust row: `untrusted`, and the pane still asking.

        **Two gates, and neither is sufficient alone.** The record says whether this is a
        session the lifecycle believes is blocked on the question; the pane says whether the
        dialog is still on screen this instant. A row offered on the record alone would
        outlive an answer given at the keyboard; a row offered on the pane alone is the defect
        below.

        **The state gate was removed once, deliberately, and is back for a reason that did
        not exist then.** It gated on FAILED and STARTING, on the reasoning that a
        trust-blocked launch never becomes ready — and that hid the button on the first real
        session to hit the bug, because `claude-remote` prints its readiness banner *before*
        the dialog renders, so the launch loop can report RUNNING over an agent stuck on a
        question. The conclusion drawn was that state says nothing and the pane is the only
        authority.

        What has changed is how the race is handled. The launch settle is sized from
        measurement so that the launch itself catches a late dialog (codex: 0.75 s against a
        worst gap of 0.46 s over 60 launches, `docs/acceptance-2026-10-09-codex-trust-settle.md`)
        and records `untrusted`, and the button follows the record. A dialog that outruns the
        settle anyway gets no row; it is answered at the keyboard (DEC-047), which is the cost
        DEC-081 accepted.

        **What the pane-only version cost, which is why that trade is worth taking.** The
        classifier decides "this pane is asking" by matching text, and text is not proof that
        a dialog is drawn — an agent displaying a file that *contains* the dialog matches it
        exactly, and this repository's own trust fixtures are such a file. So a healthy
        RUNNING session showed a live *Trust this project* button, and pressing it sent
        movement keys and an Enter into a working agent. No marker count closes that (a
        verbatim copy satisfies any number of them); asking the lifecycle does. DEC-080.

        **What the sibling actually shares, corrected.** This used to end by saying the
        notifier "has always filtered this way", so that the state gate was "the detail screen
        agreeing with its sibling rather than a new rule". That is true of **one** of the two
        gates and was read as both. `trust_notifications.py` shares the *state* filter — its
        pass skips any record that is not `UNTRUSTED` — and does **not** share the pane read:
        it offers Trust on `answerable(profile_id, ...)` alone. Its one pane read, for a dialog
        only the owner may answer (BL-146), can only withhold the answers, never offer one.

        **That asymmetry is correct and deliberate, not a gap to close.** This screen is
        re-rendered on demand, so a capture taken as it draws describes the pane the owner is
        looking at. A notification is sent once and then outlives its own read by any amount of
        time, so a pane gate there would pin a button to an observation that was already stale
        when it was minted — ceremony, not safety. What actually protects that press is one
        layer down and unconditional: `TmuxRuntime.answer_trust` re-reads the pane before
        sending anything, and since BL-053's second finding it reports honestly when it refused
        rather than returning the same value as success (`ports.terminal.TrustAnswer`). So the
        notification's button cannot fire a keypress into a session that is no longer asking,
        and a press that read nothing now says so instead of claiming the folder was trusted.

        **What DEC-081 changed, implemented 2026-10-09.** A pane may **clear** `untrusted` and
        may no longer **set** it: the reconciler and the list-open re-read return no event for
        a pane showing the dialog, and the state machine has no TRUST_REQUIRED edge from
        anything but STARTING. So the state half of this gate can no longer be conjured by an
        agent *displaying* the dialog's words mid-session -- only a launch or resume settle
        puts a record where this gate looks. One residual is left: a *resume* redraws its old
        conversation during its settle, and one about this repo can carry the words, so that
        resume is recorded UNTRUSTED (DEC-081).
        """
        if record.state is not SessionState.UNTRUSTED:
            return False
        if self.backend.sessions is None or not trust_available(
            record, TrustState.AWAITING, self.trust_dialogs
        ):
            # Asked with AWAITING as a hypothetical: if the answer is False even then, the
            # record alone rules the row out (wrong profile) and the pane never has to be
            # read. Only a session that *could* be answered costs a capture.
            return False
        state = await self.backend.sessions.trust_state(record.session_id)
        return trust_available(record, state, self.trust_dialogs)

    async def _trust_reply(self, entity_id: str, token: str, message_id: int) -> dict[str, object]:
        if self.backend.sessions is None:
            return _reply_arguments(
                self._message("Answering the trust question is unavailable on this machine.")
            )
        # Re-read before the claim, for the reason `_launch_reply` and `_remote_control_reply`
        # both give: this button outlives the screen that drew it. The profile is re-checked
        # here too, and claiming first meant a refused press still burned the one-shot, so the
        # retry answered "already run" for a button that had never worked once.
        #
        # **This check is now the only one of its kind on this route, and that is deliberate.**
        # `SessionService.answer_trust` used to raise on a profile it could not answer, against
        # a hand-written list; it does not any more, because the authority moved to the
        # terminal's injected declarations — an agent with no dialog declared gets `UNKNOWN`
        # from `answer_trust` and no key is pressed. So this is a surface-side refusal with a
        # sentence for the owner, not the outer half of two agreeing guards: removing it would
        # not reopen a keypress, but it would replace "that agent does not ask this question"
        # with a silent no-op.
        record = await self._record(entity_id)
        if record is None:
            return _reply_arguments(await self._ended_reply())
        if not trust_answerable(record.profile_id, self.trust_dialogs):
            return _reply_arguments(
                await self._not_answered(
                    entity_id,
                    "That session's agent does not ask this question.",
                )
            )
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(await self._stale_reply(entity_id))
        try:
            result = await self.backend.sessions.answer_trust(
                AnswerTrustCommand(SessionId.parse(entity_id), token)
            )
        except CodexRemoteControlBusy:
            # Refused before any key went in (BL-037): the question is still on screen. A
            # fresh button, because this one's token is spent.
            return _reply_arguments(
                await self._outcome_reply(
                    entity_id,
                    "Not answered",
                    "Codex Remote Control is changing on this machine, so nothing was sent. "
                    "Press Trust again in a moment.",
                    worked=False,
                    keyboard=(
                        (
                            button(
                                "session.trust",
                                "Trust this project",
                                self._callback("session.trust", entity_id, mutation=True),
                            ),
                        ),
                    ),
                )
            )
        except ValueError:
            # **The refusal DEC-080 added, given a sentence.** The service refuses a press for
            # a record that is no longer `untrusted`, which is exactly the stale button this
            # screen cannot help minting: the owner answers at the keyboard, the record moves
            # on, and an older copy of the question is still in the chat. Uncaught, that
            # reached the dispatcher's re-raise — `session.trust` had no pending notice then;
            # it has one now, added by this same change — and
            # the owner got a cleared spinner and no words at all, which reads as the button
            # being broken rather than as the question being over. Its sibling `_decline_reply`
            # has caught the equivalent from the start; this is the trust half catching up.
            return _reply_arguments(
                await self._not_answered(
                    entity_id,
                    "That question has already been answered, so the session is no longer "
                    "waiting. Nothing was sent to it.",
                )
            )
        # **`pressed` first, because it is the only branch that is not about the pane.**
        # Every refusal to type -- no dialog declared, the question already over, or a layout
        # `plan_trust_keys` would not count rows on -- used to arrive here as the same
        # `TrustState.UNKNOWN` the *success* path returns, since answering clears the dialog
        # and the capture taken afterwards stops matching. So this method reported **Trusted.
        # The agent can continue** for a pane nothing had been sent to, after the one-shot
        # token was already spent -- and the retry that sentence invites answers "That action
        # has already run." Failing closed is right; saying it worked is not (BL-053).
        if not result.pressed:
            # **Split on what the pane actually said, because the three refusals are not one
            # story.** A single sentence here claimed the session was "still waiting" for all
            # of them, which is true of exactly one: `plan_trust_keys` failing closed on a
            # layout it will not count rows on. The other two -- the pane not live or no dialog
            # declared, and the question already resolved between this button being drawn and
            # pressed -- are cases where "still waiting" is the same kind of false statement
            # about pane state that BL-053 is about. `observed` is carried precisely so they can
            # be told apart; throwing it away here would reintroduce the defect one notch
            # milder. Found by the Tier-1 review of this task.
            if result.observed is TrustState.AWAITING:
                # On screen, and this project will not type into a layout it cannot read. No
                # "try again": the token is claimed above and will refuse a second press, so
                # inviting one is the same dishonesty one layer along. The keyboard is the
                # route that still works, and DEC-047 is why it is the one named.
                return _reply_arguments(
                    await self._not_answered(
                        entity_id,
                        "No answer was confirmed: the dialog could not be read, or was not yet "
                        "taking keys, so no Enter went to it. The session is still waiting — "
                        "answer it at the keyboard, or close it from its screen.",
                    )
                )
            return _reply_arguments(
                await self._not_answered(
                    entity_id,
                    "Nothing was sent — the question cannot be read on its pane. It may already "
                    "have been answered, the pane may be too small to show it, or the session "
                    "may no longer be live. Open the session to see where it stands.",
                )
            )
        # Past here a key was sent, so the pane state is an outcome. UNKNOWN is the expected
        # one and not a failure: answering clears the dialog.
        if result.observed is TrustState.AWAITING:
            # The keys went in and the question is still up. **Not "Try again"** -- that was
            # the same spent-token invitation the refusal branch above refuses to make, left
            # standing here because it predates it. The detail screen re-renders and mints a
            # fresh token, so it is the route that actually works.
            return _reply_arguments(
                await self._not_answered(
                    entity_id,
                    "The keys were sent, but the question is still on screen. Open the session "
                    "and answer it from there.",
                )
            )
        return _reply_arguments(
            await self._outcome_reply(
                entity_id, "Trusted", "The agent can continue; relaunch if it already gave up."
            )
        )

    async def _decline_reply(
        self, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        """Answer the folder-trust question with *no*, which ends the session (DEC-078).

        Not the only button here that ends a session unconfirmed — Stop and close and Clean up
        both do, per DEC-018. What is particular to this one is that it is the only ending
        offered from a state whose stop policy otherwise carries force alone, which is why it
        needed a decision. The ordering below is the same one `_trust_reply` uses for the same
        reason: everything
        re-derivable is re-derived *before* the one-shot is claimed, so a press against a
        session that has since gone does not burn the token and leave the owner a button that
        answers "already run" for something that never ran.

        The refusal the service can raise is not an error to report as a failure -- it is the
        stale-record case, where the dialog was answered elsewhere while this message sat on
        the owner's phone. They are told what happened rather than that something broke.
        """
        if self.backend.sessions is None:
            return _reply_arguments(
                self._message("Answering the trust question is unavailable on this machine.")
            )
        record = await self._record(entity_id)
        if record is None:
            return _reply_arguments(await self._ended_reply())
        if not decline_trust_available(record):
            return _reply_arguments(
                await self._not_answered(entity_id, "That session is not waiting to be trusted.")
            )
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(await self._stale_reply(entity_id))
        try:
            await self.backend.sessions.decline_trust(
                DeclineTrustCommand(SessionId.parse(entity_id), token)
            )
        except StopNotPermittedError:
            return _reply_arguments(
                await self._not_answered(
                    entity_id,
                    "Nothing was ended — the question cannot be read on its pane. It has "
                    "already been answered, or the pane is too small to show it. Stop the "
                    "session from its own screen if you meant to end it.",
                )
            )
        lead = result_line("Closed without trusting", subject(self.icons, record))
        return _reply_arguments(await self._sessions_reply(notice=lead))

    async def _inspect_reply(self, session_value: str) -> RenderedMessage:
        """Render captured output over a way back to the session that produced it.

        Inspecting used to replace the detail view with the capture and a lone Home button,
        so reading a pane cost the owner every action they had just been offered for it.
        That is the wrong trade in general and the wrong one in particular: a graceful stop
        discards the pane's output, so reading before stopping is the only order that works,
        and it was the most expensive path in the bot.
        """
        record = await self._record(session_value)
        if record is None:
            return await self._ended_reply()
        inspected = await self._inspection_result(session_value)
        return self._message(
            "Inspection is unavailable on this machine."
            if inspected is None
            else inspection_text(session_label(record), inspected),
            back=self._callback("session.detail", session_value),
            back_label=back_label(session_label(record)),
        )

    async def _stop_reply(self, action: str, token: str, message_id: int) -> dict[str, object]:
        if action == FORCE:
            return _reply_arguments(await self._force_confirm_reply(token, message_id))
        request = self.stops.claim(token, self.owner_user_id, self.owner_chat_id, message_id)
        if request is None or self.backend.sessions is None:
            # DEC-008 drops the repeat rather than servicing it; where the *answer* is drawn
            # is a separate question, and it lands on the list like every other stop outcome
            # rather than on the one Home-only screen a stop button could still reach.
            return _reply_arguments(await self._stale_reply())
        # `profile_id` is passed rather than omitted, and that is DEC-006 rather than a
        # detail: `execute_stop` takes it optionally, because the local surface acts on the
        # record under its cursor and has nothing separate to compare. This surface *does* —
        # the token carries the profile the action was offered against — so omitting it here
        # would skip the fail-closed check silently instead of failing. Pinned by
        # `test_a_press_whose_record_changed_profile_never_reaches_the_service`, which drives
        # this press rather than the shared function, because nothing that calls the shared
        # function directly can see whether this call site supplies the argument.
        outcome = await execute_stop(
            request.action,
            request.session_id,
            sessions=self.backend.sessions,
            read_record=lambda: self._record(str(request.session_id)),
            profile_id=request.profile_id,
            rollovers=self.backend.rollovers,
        )
        if not outcome.dispatched:
            # Lands on the list like every other outcome. Covers all three halves of the
            # guard: the session moved on between the offer and the press, its record is gone
            # entirely, or the profile behind the press is no longer the one in the store.
            # The bot collapses them into one notice deliberately — the local surface words
            # them apart, which is why `execute_stop` reports *which* refusal it was rather
            # than a bare false. The second sentence this used to carry — "Open the list again
            # to see where it is now." — was an instruction to navigate somewhere the owner
            # now already is, so the refusal keeps only the half that says what happened.
            return _reply_arguments(
                await self._sessions_reply(
                    notice=result_line(
                        "Nothing was done",
                        worked=False,
                        why="That session moved on before this could run.",
                    )
                )
            )
        # `request.action` rather than the pressed one: a confirmed force arrives under an
        # adapter-internal action name, and the outcome is reported in the domain's terms.
        # The record is the one `execute_stop` re-read, not a second read of the store.
        return _reply_arguments(
            await self._stop_outcome_landing(
                request.action,
                outcome.record,
                outcome.failure,
                also=ROLLOVER_CANCELLED if outcome.rollover_cancelled else "",
            )
        )

    async def _force_confirm_reply(self, token: str, message_id: int) -> RenderedMessage:
        """Name the session and the cost before offering the only irreversible button.

        The rule is that the destructive button must not be where the thumb already rests. The
        last row is Back on every screen, the one row the owner builds muscle memory for, so
        `Force stop` stands above it and the way out keeps its place.

        The confirming button is a **new** token carrying a different action, not the one the
        owner just pressed. Re-offering the pressed token cannot work when the screen is
        redrawn in place: the render that draws this screen prunes what the previous keyboard
        left on the message, and the re-offered token is part of exactly that set.
        """
        # A re-read, not a re-resolve: `callback` resolved this token for this message before
        # it dispatched here, and `_release_attachment` and `_abandon_entry` have awaited since.
        # A notification delivered in that gap rebinds the token, and re-asking the message
        # question would refuse the confirmation screen for a force stop that is still legal.
        # The same defect as `StopController.claim`, one window narrower.
        pressed = self.callbacks.reread(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
        )
        if pressed is None:
            return await self._stale_reply()
        session_value, _, profile_value = pressed.entity_id.partition(":")
        record = await self._record(session_value)
        if record is None:
            return await self._ended_reply()
        confirmed = self.stops.offer_confirmed_force(
            record.session_id,
            ProfileId(profile_value),
            record.state,
            record.orphan_provenance,
            self.owner_user_id,
            self.owner_chat_id,
        )
        if confirmed is None:
            return await self._stale_reply(session_value)
        # The state sentence is carried onto the confirmation wherever the card draws it, not only
        # onto the card.
        # Its twin `ForceStopConfirmModal` on the local surface has always rendered it, and
        # after DEC-020 it is what tells the owner they are about to kill a pane this app
        # adopted rather than launched — which is exactly the sentence the one screen that
        # authorises a kill should not be the one screen to omit. The parity contract compares
        # rendered *action sets*, so this divergence was invisible to it.
        named = session_label(record)
        state = (
            ""
            if record.state is SessionState.RUNNING
            else f"\n{escape(explain_state(record.state, record.orphan_provenance))}"
        )
        return self._message(
            f"{marked(FORCE, f'<b>Force stop {escape(named)}?</b>')}\n"
            f"Kills the agent now. Unsaved work is lost, and this cannot be undone.{state}",
            ((button(FORCE, ACTION_LABELS[FORCE], confirmed),),),
            back=self._callback("session.detail", session_value),
            back_label=back_label(named),
        )

    async def _stop_outcome_landing(
        self,
        action: str,
        record: SessionRecord,
        failure: StopFailure | None = None,
        *,
        also: str = "",
    ) -> RenderedMessage:
        """Report what the session actually did, named, as the lead line of the session list.

        The outcome used to be a screen of its own whose only exits were `Back` and `Home`,
        which left the owner one dead end away from the list they almost always wanted next.
        It is now the notice on that list: the same words, over the rows they describe.
        `grammar.result` escapes them, which is also what keeps `failure`'s words intact.

        A graceful stop that times out leaves the session RUNNING and removes nothing, so
        "completed" would have been false for the one outcome the owner most needs to act
        on. The record is re-read instead of assumed: `_records()` omits ended sessions, so
        a session that has left the list is one that ended.

        **`failure` is why that re-read is not enough on its own, and it is BL-008.** Finding
        the session still listed says a stop did not take effect; it cannot say which of two
        unrelated things went wrong, because they leave identical evidence. This branch used
        to assert "It did not exit in time" for both — true for `graceful_timeout`, and flatly
        false for `unknown_session`, where no exit sequence was ever sent and the fault is a
        profile this host cannot resolve (DEC-006). Being told the wrong cause is worse than
        being told none: the owner waits for an agent that was never asked to stop.

        The words come from `application.session_actions`, which is where the local surface
        takes them from too — DEC-007 wants the two surfaces to agree about what a stop did,
        and being handed the same sentence is the cheapest form of agreeing. They are escaped
        despite being ours because `stop_failure`'s
        fallback interpolates the raw `detail` the terminal adapter reported, which this
        module does not author.
        """
        about = subject(self.icons, record)
        session_value = str(record.session_id)
        current = await self._record(session_value)
        if current is not None:
            # The `else` is **unreachable today and worded as if it were not**, which is the
            # honest shape for it. `failure` is non-None for graceful and, since force gained
            # the same vocabulary, for a
            # force that found no pane — and `cleanup` and `force_stop` both walk the record to
            # ENDED on every non-raising path (`application/services.py`), so a session still
            # listed after one of those is a state no current code produces. The wording is
            # deliberately neutral
            # about *why* rather than repeating the graceful-stop advice it used to carry:
            # reached at all, this branch is a session that outlived a command that claimed to
            # end it, and telling that operator to wait for a graceful exit would be a guess.
            said = (
                f"{failure.summary} {failure.remedy}"
                if failure is not None
                else "Nothing was removed. Open the session to see where it is now."
            )
            # The session is still listed, so the row the owner needs is on the screen they
            # are about to land on. That is what replaced the "Open session" button this
            # branch used to carry: a list they can act from beats a screen about one session
            # they then have to leave.
            return await self._sessions_reply(
                notice=result_line("Not stopped", about, worked=False, why=_lines(said, also))
            )
        if failure is not None:
            # The session has left the list and the stop still had something to report. Two
            # producers reach here and the wording has to be true of both, which is why it says
            # what is *observable* — the session is gone from the list — rather than what was
            # done to it.
            #
            # Originally the narrow one: a graceful stop that did not take effect, over a record
            # the other writer DEC-005 permits had ended in the window between the two. The
            # point of threading `failure` here was to stop inferring the outcome from the
            # record, and "Stopped X" over an observation that says nothing was stopped is the
            # reading DEC-006 forbids. Found by the Stage 2 gate's evaluator and its second pass
            # independently.
            #
            # Since force started reporting its own observation, the common one: a force stop
            # that found no managed pane. It killed
            # nothing, the service recorded `VERIFIED_FORCE_STOP` anyway and the record reached
            # ENDED (DEC-017, deliberately — a row the owner cannot clear is the worse failure),
            # so the session really has gone from the list. This branch is reused rather than
            # given its own sentence because DEC-007's shared vocabulary is the safeguard that
            # makes a second surface safe, and a cause worded once per surface is how it stops
            # being shared. The `endings` table below keeps "Force stopped X" for the case where
            # a pane was actually found and killed, which is the only case that may claim it.
            return await self._sessions_reply(
                notice=result_line(
                    "No longer listed",
                    about,
                    worked=False,
                    why=_lines(f"{failure.summary} {failure.remedy}", also),
                )
            )
        endings = {"graceful": "Stopped", "cleanup": "Cleaned up", "force": "Force stopped"}
        return await self._sessions_reply(notice=result_line(endings[action], about, why=also))

    async def reply_for(
        self, action: str, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        if action == "remote.confirm":
            return await self._remote_control_reply(entity_id, token, message_id)

        if action in {"graceful", "cleanup", "force", CONFIRMED_FORCE}:
            return await self._stop_reply(action, token, message_id)

        if action == "sessions.open":
            return _reply_arguments(await self._sessions_reply())

        if action == "sessions.page":
            return _reply_arguments(await self._sessions_reply(_page_number(entity_id)))

        if action == "session.detail":
            return _reply_arguments(await self._detail_reply(entity_id, message_id))

        if action == "session.more":
            return _reply_arguments(await self._detail_reply(entity_id, message_id, more=True))

        if action == "session.attach":
            return _reply_arguments(await self._attach_reply(entity_id))

        if action == "remote.control":
            return await self._remote_control_press(entity_id, token, message_id)

        if action in {"session.hooks.trust", "session.hooks.decline"}:
            return await self._hook_reply(
                entity_id, token, message_id, trust=action == "session.hooks.trust"
            )

        if action == "session.trust":
            return await self._trust_reply(entity_id, token, message_id)

        if action == "session.decline":
            return await self._decline_reply(entity_id, token, message_id)

        if action == "session.inspect":
            return _reply_arguments(await self._inspect_reply(entity_id))

        if action == "session.unqueue":
            return _reply_arguments(await self._unqueue_reply(entity_id))

        if action in ASK_CALLBACKS:
            return _reply_arguments(await self._answer_ask(entity_id, action))

        if action == "session.form" or action.startswith("session.form."):
            return _reply_arguments(await self._answer_form(entity_id, action))

        if action == "session.interrupt":
            return _reply_arguments(await self._interrupt_reply(entity_id))

        if action == "session.interrupt_all":
            return _reply_arguments(await self._interrupt_all_reply(entity_id))

        if action == "session.compact":
            if not self._claim_press(action, token, message_id):
                return _reply_arguments(await self._stale_reply(entity_id))
            return _reply_arguments(await self._compact_reply(entity_id))

        if action in {"session.reconnect", "session.reconnect.confirm"}:
            # "session.reconnect.confirm" is the button an older bot drew under its question.
            if not self._claim_press(action, token, message_id):
                return _reply_arguments(await self._stale_reply(entity_id))
            return _reply_arguments(await self._reconnect_reply(entity_id))

        if action == "session.queue.cancel":
            return _reply_arguments(await self._queue_cancel_reply(entity_id))

        if action == "session.queue.replace":
            # Never reached: the action is a guided text entry, opened before dispatch. Kept
            # out of the chain deliberately so a replayed token cannot skip the typed step.
            return _reply_arguments(self._message("Send a replacement for that message."))

        if action == "session.permissions":
            return _reply_arguments(await self._live_permissions_question(entity_id))

        if action == "session.permissions.set":
            return await self._live_permissions_reply(entity_id, token, message_id)

        if action in _ROLLOVER_OF_CALLBACK:
            return await self._rollover_reply(
                _ROLLOVER_OF_CALLBACK[action], entity_id, token, message_id
            )

        return _reply_arguments(await self._stale_reply())
