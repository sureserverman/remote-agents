"""Telegram session list, details and session-specific actions."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from html import escape
from math import ceil
from pathlib import Path

from remote_agents.adapters.telegram.ask_notice import (
    NOT_ANSWERED,
    request_markup,
    unanswerable_markup,
)
from remote_agents.adapters.telegram.inspection import InspectionResult
from remote_agents.adapters.telegram.labels import MARKS, AgentIcons, action_button_label
from remote_agents.adapters.telegram.limits_block import TITLE, limits_block, limits_pages
from remote_agents.adapters.telegram.navigation import _button_rows, _page_number, notice_line
from remote_agents.adapters.telegram.presenters import (
    UNIFORM_ROW_WIDTH,
    Button,
    RenderedMessage,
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
    MAX_ANSWER_CHARS,
    answerable_form,
    form_exact,
    not_the_one_shown,
    settles_inline,
)
from remote_agents.application.session_queue import QueueEntry, QueueMutation, queue_sentence
from remote_agents.application.session_views import (
    LimitRow,
    RolloverMark,
    SessionGit,
    StateGroup,
    agent_said,
    context_mark,
    git_line,
    group_counts,
    group_emoji,
    limit_rows,
    message_line,
    owner_dialog,
    rollover_marks,
    server_line,
    session_lines,
    session_row_parts,
    state_emoji,
    steered_sentence,
    usage_lines,
    waiting_sessions,
    with_token,
)
from remote_agents.application.stops import ROLLOVER_CANCELLED, execute_stop
from remote_agents.domain.models import (
    OrphanProvenance,
    ProfileId,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import RemoteControlState
from remote_agents.domain.trust import TrustState
from remote_agents.domain.trust import answerable as trust_answerable
from remote_agents.ports.agent_control import PendingPermission, PermissionAnswer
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
    exact: tuple
    answers: dict[str, str]
    index: int
    page: int = 0
    revision: int = 0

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
    StateGroup.ACTIVE: "ACTIVE",
    StateGroup.IN_TRANSITION: "IN TRANSITION",
    StateGroup.NEEDS_ATTENTION: "NEEDS ATTENTION",
    StateGroup.PRESERVED: "PRESERVED",
}
"""What each bucket is headed on the sessions list. The bucket is the shared decision
(`session_views.StateGroup`); the heading is this surface's sentence (DEC-043)."""

_BACK_TO_SESSIONS = "\u2039 Back to sessions"  # ‹ Back to sessions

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


def _state_explanation(state: SessionState, orphan_provenance: OrphanProvenance | None) -> str:
    """Defer to the shared mapping so both surfaces describe a state identically."""
    return explain_state(state, orphan_provenance)


def git_facts(read: SessionGit | None) -> tuple[tuple[str, str], ...]:
    """The detail's `git` fact, or none: the shared `git_line`, labelled at `_FACT_LABEL_WIDTH`
    like every other fact (DEC-091). No summary -- no reader, a folder outside git, a read that
    failed or ran out of time -- draws no line rather than one saying so."""
    if read is None:
        return ()
    return (("git", git_line(read.summary, shared=read.shared)),)


def session_state_line(
    record: SessionRecord,
    context: ContextWindow | None,
    rollover: RolloverMark | None,
    token: str,
    *,
    mark_at: int | None = None,
    waiting: bool = False,
    unreported: bool = False,
) -> str:
    """A row's monospace second line, `state · age[ · gauge][ · note]`, with the git token after
    it when the whole fits `UNIFORM_ROW_WIDTH`. The identity has a line of its own above, so
    the token can never push it out; at the narrow width the token goes first, whole."""
    _first, second = session_lines(
        record, context, rollover, mark_at=mark_at, waiting=waiting, unreported=unreported
    )
    return with_token(second, token, UNIFORM_ROW_WIDTH)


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


@dataclass(kw_only=True)
class SessionScreens(ScreenActions):
    list_state: SessionListState
    mark_screen: Callable[[str], None]
    _host_remote_block: Callable[[], Awaitable[str]]
    _claude_default_block: Callable[[], Awaitable[str]]
    _inspection_result: Callable[[str], Awaitable[InspectionResult | None]]
    _listed_records: Callable[[], Awaitable[tuple[SessionRecord, ...]]]
    _record: Callable[[str], Awaitable[SessionRecord | None]]
    _named: Callable[[tuple[SessionRecord, ...]], Awaitable[tuple[SessionRecord, ...]]]
    _session_name: Callable[[str], Awaitable[str]]
    icons: AgentIcons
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
    ) -> RenderedMessage:
        """Render one page of managed sessions: grouped, two lines a row, a picker per row.

        This list is unbounded in a way the project list is not — every launch adds a row
        and only reconciliation takes one away — so it pages for the same reason: a keyboard
        tall enough to push the message off the screen is unusable on a phone, and Telegram
        caps the buttons one keyboard may carry.

        **The rows live in the message text, not on the buttons.** A keyboard button cannot
        hold a newline, and the two-line row is the redesign's whole answer to a list nobody
        could scan: the identity in bold on one line, the state, age and gauge in monospace
        on the next. The buttons become short pickers -- `🟢 <mark> #7 remote-agents`, the
        mark being the agent's (`glyphs`), absent for a profile that declares none -- in the same
        order as the text, two to a row.

        **Grouped by `StateGroup`, in its fixed order, and a bucket with nothing in it is not
        drawn.** The grouping is the shared decision (`session_views.state_group`); the
        headings are this surface's words. The header's emoji legend is the count: `Sessions
        · 6  🟢 2 · 🟡 1 · 🔴 2 · ⚪ 1`, counted from the *whole* listing rather than the page,
        and never from a second read -- two reads can disagree, because a session can end
        between them. A bucket at zero is left out of the legend for the same reason it is
        left out of the body.

        `notice` is the lead line an action that *ended somewhere else* leaves here — the
        outcome of a stop, which lands on this list rather than on a screen of its own.
        It is escaped because it carries wording derived from a `StopFailure`, and it is
        rendered above the heading rather than below it so the owner reads what happened
        before they read the list it happened to. It reaches the empty branch too.

        **Budget.** A page of eight two-line rows over the limits block of four accounts at their
        widest measures about 1,050 UTF-16 units against `MAX_TELEGRAM_TEXT_UNITS`, so the page
        size stays at eight.
        Every string here passes `escape()` and then `presenters._message` (DEC-014).
        """
        # Handed in by the store-driven redraw, which has already read them to decide whether
        # this page is worth drawing at all. Every other caller reads them here as before.
        records = await self._listed_records() if records is None else records
        counts = group_counts(records)
        legend = " · ".join(
            f"{group_emoji(group)} {count}" for group, count in counts.items() if count
        )
        heading_counts = f" · {len(records)}" + (f"  {legend}" if legend else "")
        # Read once, above the branch, because both branches render it. The empty branch needs
        # it for the reason `notice` already reaches there: stopping the last session is exactly
        # when this list is empty, and an agent's week window does not stop existing because
        # nothing is running against it right now.
        spent = await self._limit_block()
        # Read beside the limits and for the same reasons: both branches render it, and the
        # empty one needs it most -- a machine's enrollment does not stop being a fact because
        # nothing is running against it right now.
        host = await self._host_remote_block()
        # Read beside the host's, not under it: the two subjects are independent settings, so
        # a composition that wired one and not the other must still get the one it wired.
        claude = await self._claude_default_block()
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
        if not records:
            self.list_state.page = 1
            self.list_state.waiting = frozenset()
            # No way on in the body: the keyboard carries Projects.
            return self._message(
                f"{notice_line(notice)}<b>Sessions</b>{heading_counts}\n"
                f"Nothing is running.{spent}{host}{claude}",
                self._schedules_entry(),
            )
        page_count = max(1, ceil(len(records) / self.session_page_size))
        index = min(max(page, 1), page_count)
        # After the clamp, not before: `_sessions_page` is read as the page to *return* to, so
        # it has to be a page that exists. A request past the end renders the last one, and
        # remembering the request rather than the render would send Back somewhere emptier.
        self.list_state.page = index
        shown = self.on_page(records, index)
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
        gits = await self._git_reads(shown)
        if waiting is None:
            waiting = await waiting_sessions(self.backend.waiting_reason, shown)
        self.list_state.waiting = frozenset(waiting)
        said = await self._agent_said(shown)
        for group in StateGroup:
            members = [record for record in shown if session_row_parts(record).group is group]
            if not members:
                continue
            lines = [f"{group_emoji(group)} <b>{_GROUP_TITLES[group]}</b>"]
            for record in members:
                context = await self._context_for(record)
                rolled = rollovers.get(str(record.session_id))
                read = gits.get(str(record.session_id))
                mark_at = self.backend.mark_at.get(str(record.profile_id))
                asks = str(record.session_id) in waiting
                unreported = self.backend.activity_unreported
                parts = session_row_parts(
                    record, context, rolled, read and read.summary, mark_at=mark_at
                )
                second = session_state_line(
                    record,
                    context,
                    rolled,
                    parts.git,
                    mark_at=mark_at,
                    waiting=asks,
                    unreported=unreported is not None and unreported(record.profile_id),
                )
                # The sequence sits *outside* the bold, so the eye lands on the name and
                # finds the number beside it, and the state line is monospace so the gauges
                # of neighbouring rows line up.
                words = said.get(str(record.session_id))
                lines.append(
                    f"<b>{escape(parts.identity)}</b> #{parts.sequence}\n"
                    f"<code>{escape(second)}</code>"
                    # The agent's claim under the row's measured line, never inside it, and cut
                    # to the row's width: eight rows of the drain's 240-character bound, escaped,
                    # would pass a message's 4096 units and cost the whole list. The detail
                    # carries the line whole.
                    + (
                        ""
                        if words is None
                        else f"\n{escape(bounded_text(words, limit=UNIFORM_ROW_WIDTH))}"
                    )
                )
                # The agent's mark between the state and the sequence: the state group is
                # what the eye scans first, and the mark answers "which of these two is
                # which" once it has landed on the group. A profile with no mark -- any
                # composition wired without the registry, and a fifth provider until it
                # declares one -- collapses to exactly the label drawn before this existed,
                # separator and all, rather than to one carrying a hole where a mark goes.
                glyph = self.icons.glyphs.get(str(record.profile_id), "")
                mark = f"{glyph} " if glyph else ""
                pickers.append(
                    Button(
                        f"{state_emoji(record.state)} {mark}#{parts.sequence} "
                        f"{record.display.project_slug}",
                        self._callback("session.detail", str(record.session_id)),
                    )
                )
            sections.append("\n".join(lines))
        buttons = list(_button_rows(tuple(pickers), 2))
        navigation = []
        if index > 1:
            navigation.append(Button("Previous", self._callback("sessions.page", str(index - 1))))
        if index < page_count:
            navigation.append(Button("Next", self._callback("sessions.page", str(index + 1))))
        if navigation:
            buttons.append(tuple(navigation))
        title = "Sessions" if page_count == 1 else f"Sessions {index}/{page_count}"
        body = "\n\n".join(sections)
        return self._message(
            f"{notice_line(notice)}<b>{title}</b>{heading_counts}\n\n{body}{spent}{host}{claude}",
            tuple(buttons) + self._schedules_entry(),
        )

    def on_page(self, records: tuple[SessionRecord, ...], page: int) -> tuple[SessionRecord, ...]:
        """The records one page of the list shows; a page past the end is the last one."""
        last = max(1, ceil(len(records) / self.session_page_size))
        start = (min(max(page, 1), last) - 1) * self.session_page_size
        return records[start : start + self.session_page_size]

    def _schedules_entry(self) -> tuple[tuple[Button, ...], ...]:
        """The sessions page's way to the schedules, where this host manages any."""
        if self.backend.schedules is None:
            return ()
        return ((Button("⏰ Schedules", self._callback("schedules.open", "schedules")),),)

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
        self, session_value: str, message_id: int = 0, *, require_present: bool = False
    ) -> RenderedMessage:
        record = await self._record(session_value)
        if record is None:
            if require_present:
                raise ValueError("The replacement card is unavailable.")
            # Reached by opening a row that ended under the owner, so the list they came
            # from is exactly where they need to go — not Home, and not its first page.
            return self._message(
                "That session is no longer available.",
                back=self._sessions_back(),
                back_label=_BACK_TO_SESSIONS,
            )
        # **These read-only rows are the surfaces' one deliberate divergence, and the four
        # axes are written down here so nobody has to re-derive them from a diff again.**
        # Against `adapters/tui/screens/sessions.py: detail_entries`:
        #
        #   1. order — here Inspect, Rename, [Copy attach], Remote Control; there [Copy
        #      attach], [Inspect], Rename, Remote Control;
        #   2. Inspect is unconditional here and gated on `backend.capture is not None`
        #      there;
        #   3. Copy attach is gated on `_attach_row_is_offered` here and unconditional
        #      there, which is the row's *presence* and is a separate question from DEC-021's
        #      ownership predicate — that rule is now `pane_is_attachable`, shared, and the
        #      gate applies it rather than restating it (Task 3.4);
        #   4. the label — "Inspect" here, "Inspect output" there.
        #
        # Everything *below* these rows is already shared: the trust row reads
        # `trust_available`, the remote-control rows `remote_control_directions`, the stops
        # `available_actions` + `ACTION_LABELS`, and the parity contract pins the last two on
        # both surfaces. So the detail action set is not a duplicate awaiting a merge — it is
        # three shared groups and one divergent head, and unifying any row of the table above
        # is a functionality change. Owner's decision, 2026-08-22, recorded in the
        # shared-use-cases sub-plan under Task 2.3; a later stage that wants one assembler has
        # to parameterize exactly these four axes.
        #
        # **Shape, since the redesign: read-only actions pair up, stops keep their own row.**
        # Inspect and Rename share the first row; Copy attach and the Remote Control direction
        # share the second, each present only where its gate says so. The marks in front of
        # the labels are this surface's (`_ACTION_EMOJI` and friends); the words stay shared.
        reads: list[Button] = [
            Button(
                f"{MARKS['session.inspect'].glyph} Inspect",
                self._callback("session.inspect", session_value),
            ),
            # Renaming changes what the session is called and nothing about what it is doing,
            # so it sits with the reads.
            Button(
                f"{MARKS['session.rename'].glyph} Rename",
                self._callback("session.rename", session_value),
            ),
        ]
        buttons: list[tuple[Button, ...]] = [tuple(reads)]
        attachable = await self._attach_row_is_offered(record)
        second: list[Button] = []
        if attachable:
            second.append(
                Button(
                    f"{MARKS['session.attach'].glyph} Copy attach",
                    self._callback("session.attach", session_value),
                )
            )
        # One button per direction the policy still offers -- which is one once this
        # session's state has been observed, and both only while it is unknown. Half of the
        # old pair was always a no-op, on the deepest screen the bot has.
        for direction in remote_control_directions(record, record.remote_control_state):
            second.append(
                Button(
                    f"{MARKS['remote.control'].glyph} {REMOTE_CONTROL_LABELS[direction]}",
                    self._callback(
                        "remote.control", f"{session_value}|{direction.value}", mutation=True
                    ),
                )
            )
        if second:
            buttons.append(tuple(second))
        # The relay's row (DEC-099): Send message where the relay can type into this agent,
        # and Cancel beside it while a message waits. Above the trust and stop rows, and
        # never in them: typing into a session is not answering its question or ending it.
        waiting = self._waiting_message(record.session_id)
        relay_row: list[Button] = []
        if self.message_relay is not None and message_available(
            record.state, record.profile_id, self.relayable
        ):
            relay_row.append(
                Button(
                    f"{MARKS['session.message'].glyph} Send message",
                    self._callback("session.message", session_value),
                )
            )
        if waiting is not None:
            # Not a mutation token, unlike trust and decline: a second press of a cancel finds
            # nothing waiting and says so, which is harmless where a replayed keypress is not.
            relay_row.append(
                Button("Cancel queued message", self._callback("session.unqueue", session_value))
            )
        if relay_row:
            buttons.append(tuple(relay_row))
        # The agent's own queue (measured inbox), listed separately from the local one and
        # labelled with the provider's delivery word: these are items the agent holds, and
        # cancelling one goes through its server rather than through this project's store.
        queued = await self.backend.sessions.queued(record.session_id)
        # A replacement removes before it enqueues, and a removal while a turn runs cannot be
        # told from a delivery -- so the row is offered only when no turn is running, which is
        # the one condition under which the removal can only have been our cancel.
        # Read once for the whole page: a look may start a program and wait on a daemon, and the
        # bot answers nobody meanwhile. An interrupt re-checks the turn when it is pressed.
        turn_running, turn_started = await self._turn(record)
        family_running = await self._family_at_work(record)
        idle = not turn_running
        queue_block = ""
        if queued:
            lines = ["", "", "<b>Waiting in the agent's queue</b>"]
            queue_row: list[Button] = []
            replace_row: list[Button] = []
            for entry in queued:
                preview = _queue_preview(entry.text)
                lines.append(f"• {escape(preview)} <i>({escape(entry.delivery)})</i>")
                binding = AskBinding(
                    owner_user_id=self.owner_user_id,
                    session_value=session_value,
                    kind="queue",
                    request_id=entry.item_id,
                    exact=(entry.delivery, entry.text),
                )
                handle = self._bind(binding)
                queue_row.append(
                    Button(
                        f"✕ {preview}",
                        self._callback("session.queue.cancel", handle, mutation=True),
                    )
                )
                if entry.replaceable and idle and not replace_row:
                    replace_row.append(
                        Button(
                            "✎ Replace it",
                            self._callback("session.queue.replace", handle),
                        )
                    )
            if queue_row:
                buttons.append(tuple(queue_row))
            if replace_row:
                buttons.append(tuple(replace_row))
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
                    lines.append(f"Always allow would permit: <code>{escape(grants)}</code>")
                ask_block = "\n".join(lines)
                binding = AskBinding(
                    owner_user_id=self.owner_user_id,
                    session_value=session_value,
                    kind="permission",
                    request_id=pending_permission.request_id,
                    exact=(pending_permission,),
                )
                handle = self._bind(binding)
                buttons[:0] = [
                    tuple(
                        Button(
                            ASK_LABELS[choice],
                            self._callback(f"session.ask.{choice}", handle, mutation=True),
                        )
                        for choice in ("once", "always", "reject")
                        if choice != "always" or grants is not None
                    )
                ]
        elif pending_form is not None:
            # **A form is answered as a whole.** One field that a button can settle keeps its
            # inline row; anything else opens the paged flow, because a field the owner never
            # saw must not be settled by the first one.
            if pending_form.question is not None:
                ask_block = f"\n\n<b>Question</b>\n{escape(pending_form.question)}"
            # Four is what fits the inline row legibly; a fifth option would be hidden there
            # with no sign it exists, so a wider field opens the paged flow instead.
            single = (
                len(pending_form.fields) == 1
                and settles_inline(pending_form.fields[0])
                and len(pending_form.fields[0].options) <= 4
            )
            if single:
                field = pending_form.fields[0]
                exact = form_exact(pending_form)
                buttons[:0] = [
                    tuple(
                        Button(
                            option.label,
                            self._bind_callback(
                                "session.form",
                                AskBinding(
                                    owner_user_id=self.owner_user_id,
                                    session_value=session_value,
                                    kind="form",
                                    request_id=pending_form.form_id,
                                    exact=exact,
                                    chosen=(index, option.value),
                                ),
                            ),
                        )
                        for index, option in enumerate(field.options[:4])
                    )
                ]
            else:
                buttons[:0] = [
                    (
                        Button(
                            "Answer question",
                            self._callback("session.form.open", session_value),
                        ),
                    )
                ]
            cancel = AskBinding(
                owner_user_id=self.owner_user_id,
                session_value=session_value,
                kind="form-cancel",
                request_id=pending_form.form_id,
                exact=form_exact(pending_form),
            )
            buttons[:0] = [
                (
                    Button(
                        "Dismiss question",
                        self._callback("session.form.cancel", self._bind(cancel), mutation=True),
                    ),
                )
            ]
        # Rollover now / Rollover with a note / Cancel rollover (DEC-046, DEC-115, BL-119):
        # exactly what the shared policy
        # offers over the switch and this session's open rollover, read through
        # `Backend.rollovers`. A row of its own, never the stop row's: asking for a rollover
        # writes one row and stops nothing. Both asks are mutation tokens, claimed once,
        # because the request it writes is what later launches and stops sessions unattended;
        # a cancel is not, for `session.unqueue`'s reason -- a second press finds nothing.
        rollover_row = tuple(
            Button(
                f"{MARKS['session.rollover'].glyph} {ROLLOVER_ACTION_LABELS[action]}",
                self._callback(
                    _ROLLOVER_CALLBACKS[action],
                    session_value,
                    mutation=action in _ROLLOVER_MUTATIONS,
                ),
            )
            for action in await self._rollover_offer(record)
        )
        if rollover_row:
            buttons.append(rollover_row)
        # A row of its own too: it stops nothing, and what it drops is gone for good. Claimed once.
        if compact_offered(record.state, self.backend.sessions.compacts(record.profile_id)):
            buttons.append(
                (
                    Button(
                        f"{MARKS['session.compact'].glyph} {COMPACT_LABEL}",
                        self._callback("session.compact", session_value, mutation=True),
                    ),
                )
            )
        # Permissions (DEC-033): one action, then one pick, as on the console. Offered where a
        # change could be asked for at all; the use case refuses the rest by name.
        if self._live_permissions_offered(record):
            buttons.append(
                (
                    Button(
                        "🛡 Permissions",
                        self._callback("session.permissions", session_value),
                    ),
                )
            )
        # **The two answers share one row, and the row is still the trust row's own.** The
        # owner asked for the pair to sit side by side on 2026-09-11, which supersedes
        # DEC-032's clause that gave each answer a row of its own; what that clause was
        # protecting survives as the separation below. The stop row comes next, it is two-wide
        # when the state offers two stops, and on a surface with no separators the row is the
        # only grouping there is -- so answering the question and ending the session must
        # never land in the same row. `test_the_trust_row_never_touches_the_stop_row` pins it.
        answers: list[Button] = []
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
        if review:
            entity = f"{session_value}|{review.identity}"
            buttons[:0] = [
                (Button(label, self._callback(action, entity, mutation=True)),)
                for label, action in (
                    ("Trust all and continue", "session.hooks.trust"),
                    ("Continue without trusting", "session.hooks.decline"),
                )
            ]
        if waits is None and await self._awaiting_trust(record):
            answers.append(
                Button(
                    "Trust this project",
                    # A mutation token: this button sends a keypress into a live pane, so
                    # it is claimed once and never replayed, exactly like the confirmed
                    # stop and resume buttons.
                    self._callback("session.trust", session_value, mutation=True),
                )
            )
        # Neither answer over a dialog only the owner may answer: a decline reads no folder
        # question there and presses nothing, so its button could never act (Stage 3 gate).
        if waits is None and decline_trust_available(record):
            # **Offered on a different condition from the button beside it, so the row is
            # two-wide only when both hold.** Saying yes means typing into the agent's
            # dialog, so it is confined to the profiles this project can read and costs a
            # pane capture to decide. Saying no does not: it ends a session that never
            # started, which is reachable for codex and cursor-agent too and needs only the
            # record. So a session whose dialog nobody parses gets exactly one of these two
            # buttons -- alone in the row, one wide -- rather than a Trust that would refuse
            # itself when pressed.
            #
            # This is the fallback rather than the primary route -- the notification is --
            # and it exists because DEC-049 abandons a message after three refusals, which
            # would otherwise leave that session with no way to be answered at all.
            answers.append(
                Button(
                    "Don't trust — close it",
                    self._callback("session.decline", session_value, mutation=True),
                )
            )
        if answers:
            buttons.append(tuple(answers))
        # The stops share one row of their own. Telegram has no separator, so shape and the
        # mark are the only signals available, and the actions that end a session should not
        # look like the ones that read it — a graceful stop is one tap from discarding the
        # pane's output. No state offers more than two stops, so the row stays legible; force
        # is last because `available_actions` puts it last.
        stops: list[Button] = []
        # Interrupt first, and only while a turn is verified running *and its start time is
        # known*: that time is what the press is bound to, so a stale control cannot stop a
        # turn that began after the one it showed.
        if interrupt_offered(record.state, turn_running, turn_started):
            binding = AskBinding(
                owner_user_id=self.owner_user_id,
                session_value=session_value,
                kind="interrupt",
                request_id="interrupt",
                exact=(str(turn_started),),
            )
            stops.append(
                Button(
                    INTERRUPT_LABEL,
                    self._callback("session.interrupt", self._bind(binding), mutation=True),
                )
            )
        if interrupt_all_offered(record.state, family_running):
            binding = AskBinding(
                owner_user_id=self.owner_user_id,
                session_value=session_value,
                kind="interrupt_all",
                request_id="interrupt_all",
                exact=(family_running,),
            )
            stops.append(
                Button(
                    INTERRUPT_ALL_LABEL,
                    self._callback("session.interrupt_all", self._bind(binding), mutation=True),
                )
            )
        for action in available_actions(record.state, record.orphan_provenance):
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
                stops.append(Button(action_button_label(action), token))
        if stops:
            buttons.append(tuple(stops))
        # The status line replaces `State: running`: the same mark the list uses, the shared
        # state word, the short age. Then the explanation, unchanged. Then the fact block --
        # `<code>` lines with the label padded to eight so the values align, and a line is
        # drawn only where it has something to say. Escaped like every other line here even
        # where the value is digits and fixed words — the escape is a property of this
        # boundary (DEC-014), not a judgement about each string's provenance.
        asks = bool(await waiting_sessions(self.backend.waiting_reason, (record,)))
        parts = session_row_parts(record, waiting=asks)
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
                    buttons.append(
                        (
                            Button(
                                "Finish replacement",
                                self._callback(
                                    "session.fresh.finish", session_value, mutation=True
                                ),
                            ),
                        )
                    )
                else:
                    facts.append(
                        ("original", "Kept open. Reopen this card when the replacement is ready.")
                    )
            elif record.state is SessionState.RUNNING and waits is None:
                buttons.append(
                    (
                        Button(
                            "Fresh session",
                            self._callback("session.fresh", session_value, mutation=True),
                        ),
                    )
                )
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
        marked = (
            context_mark(usage.context, self.backend.mark_at.get(str(record.profile_id)))
            if usage is not None and record.state is SessionState.RUNNING
            else None
        )
        if marked is not None:
            facts.append(("context", marked))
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
                    "Remote Control "
                    + _REMOTE_CONTROL_WORDS.get(record.remote_control_state, "unknown"),
                )
            )
        if attachable:
            facts.append(("pane", "attachable"))
        if waiting is not None:
            facts.append(("queued", _first_line(waiting.text)))
        fact_lines = "".join(
            f"\n<code>{label.ljust(_FACT_LABEL_WIDTH)} {escape(value)}</code>"
            for label, value in facts
        )
        # The agent's own words after the measured facts, outside their `<code>` block and
        # under their own label: a claim, not a fact (BL-122). Escaped like every line here.
        said = (await self._agent_said((record,))).get(str(record.session_id))
        said_line = "" if said is None else f"\n{escape(said)}"
        detail = (
            f"<b>{escape(parts.identity)}</b> #{parts.sequence}\n"
            f"<code>{state_emoji(record.state)} {escape(parts.state)} · {parts.age}</code>\n"
            f"{explain_state(record.state, record.orphan_provenance, waiting=asks)}"
            f"{fact_lines}{said_line}{queue_block}"
        )
        if (
            pending_permission is None
            and pending_form is None
            and await reconnect_offered(self.backend.pane_reconnect, record)
        ):
            ask_block = f"\n\n<b>Pane stuck</b>\n{escape(STUCK_PANE)}\n{escape(RECONNECT_WARNING)}"
            # One press acts (DEC-169): the button is the reconnect, claimed once.
            buttons.insert(
                0,
                (
                    Button(
                        RECONNECT_LABEL,
                        self._callback("session.reconnect", session_value, mutation=True),
                    ),
                ),
            )
        if ask_block and bounded_text(detail + ask_block) != detail + ask_block:
            return self._message(
                "Open the pane to review the complete request.",
                back=self._sessions_back(),
                back_label=_BACK_TO_SESSIONS,
            )
        return self._message(
            detail + ask_block,
            tuple(buttons),
            back=self._sessions_back(),
            back_label=_BACK_TO_SESSIONS,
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
                            f"Original {escape(source.display.rendered)} already closed. "
                            f"Replacement: {escape(successor.display.rendered)}.\n\n{detail.text}",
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
                    said = escape(fresh_sentence(named.display, target, origin.permissions))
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
            names = [record.display.rendered for record in pair]
            details = " · ".join(escape(name) for name in names)
            await publish(
                self._message(
                    (f"{said}\n" if said else "")
                    + f"Fresh could not finish. {details}\n{escape(str(error))}\n"
                    "Open Sessions to inspect the pair.",
                    back=self._sessions_back(),
                    back_label=_BACK_TO_SESSIONS,
                )
            )
            return
        detail = await self._detail_reply(str(successor.session_id), message_id)
        (source,) = await self._named((source,))
        try:
            await publish(
                RenderedMessage(
                    (f"{said}\n" if said else "")
                    + f"Original {escape(source.display.rendered)} closed.\n\n{detail.text}",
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
            return _reply_arguments(
                self._message("That review is no longer available. Open Sessions.")
            )
        if not self.callbacks.claim_mutation(
            token, owner_id=self.owner_user_id, chat_id=self.owner_chat_id, message_id=message_id
        ):
            return _reply_arguments(
                self._message(
                    "That answer was already handled.",
                    back=self._callback("session.detail", session_value),
                )
            )
        command = AnswerHookReviewCommand(record.session_id, identity, trust, token)
        try:
            result = await self.backend.sessions.answer_hook_review(command)
        except Exception:
            _LOG.exception("hook answer for %s could not be verified", record.session_id)
            result = HookAnswer.UNCERTAIN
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
        if result in continued:
            text = continued[result]
            try:
                bound = await self.backend.sessions.verified_thread_binding(record)
            except Exception:
                bound = None
            text += (
                " The session's thread binding is verified."
                if bound is True
                else " The thread binding is unverified. Bound operations may still be waiting."
            )
        elif result is HookAnswer.CHANGED:
            text = "The review changed or could not be verified. Inspect the session again."
        else:
            text = "Could not verify the result. Inspect the session before answering again."
        detail = await self._detail_reply(session_value, message_id)
        return _reply_arguments(RenderedMessage(f"{text}\n\n{detail.text}", detail.keyboard))

    async def _relay_reply(self, session_value: str, result: RelayResult) -> RenderedMessage:
        """Say what became of the owner's message, and offer the way back to its session.

        A queued reply carries its own Cancel, because the owner has just been told a message
        will be sent later and the moment to change their mind is now, not after finding
        the session again.
        """
        name = await self._session_name(session_value)
        why = _RELAY_REASON_WORDS.get(result.reason, "") if result.reason else ""
        buttons: tuple[tuple[Button, ...], ...] = ()
        if result.outcome is RelayOutcome.SENT:
            text = f"Sent to {name}."
        elif result.outcome is RelayOutcome.STEERED:
            text = steered_sentence(name)
        elif result.outcome is RelayOutcome.QUEUED:
            text = f"Queued — {why}. It will be sent when {name} next finishes."
            buttons = (
                (
                    Button(
                        "Cancel queued message",
                        self._callback("session.unqueue", session_value),
                    ),
                ),
            )
        elif result.reason is PromptReason.NOT_CONFIRMED:
            # Nobody typed it, so the input says nothing about it: sent again from an empty input,
            # it could run twice.
            text = (
                f"Handed to {name}, but not confirmed — {why}. It may have arrived; check the "
                "session before sending it again."
            )
        elif result.outcome is RelayOutcome.UNCONFIRMED:
            # Not "Sent": `Enter` may never have been pressed, and the text may be sitting in
            # the agent's input, where the next `Enter` at the desk would submit it.
            text = (
                f"Typed into {name}, but not confirmed — {why}. The text may still be in the "
                "agent's input; check the session before sending it again."
            )
        else:
            text = f"Not sent — {why}."
        if result.replaced:
            text += " It replaced the message that was waiting."
        return self._message(
            text,
            buttons,
            back=self._callback("session.detail", session_value),
            back_label="Back to session",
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
            return _reply_arguments(
                self._message(
                    "That session is no longer available.",
                    back=self._sessions_back(),
                    back_label=_BACK_TO_SESSIONS,
                )
            )
        if action in _ROLLOVER_MUTATIONS and not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(self._message("That action has already run."))
        try:
            said = await book.press(action, record, self.backend.auto_rollover)
        except Exception:
            _LOG.exception("the rollover press %s for %s failed", action, session_value)
            said = "The rollover could not be recorded; nothing was changed."
        return _reply_arguments(
            self._message(
                escape(said),
                back=self._callback("session.detail", session_value),
                back_label="Back to session",
            )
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
        back = self._callback("session.detail", session_value)
        record = await self._record(session_value)
        if record is None or not self._live_permissions_offered(record):
            return self._message(
                "That session's permissions cannot be changed now.",
                back=back,
                back_label="Back to session",
            )
        try:
            refusal = await self.backend.sessions.permission_change_refusal(record.session_id)
        except Exception:
            # Offered as before: a pick is still refused by the use case if it must be.
            _LOG.exception("whether %s's permissions can change could not be read", session_value)
            refusal = None
        if refusal is not None:
            # Said before any mode is offered, not after a pick (close-out demo, DEC-091).
            return self._message(
                escape(permission_refusal_sentence(refusal)),
                back=back,
                back_label="Back to session",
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
                Button(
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
            "<b>Permissions</b>\nChange this session's mode now. Its continuations keep it; "
            "the Settings default stays unchanged.",
            choices,
            back=back,
            back_label="Back to session",
        )

    async def _live_permissions_reply(
        self, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        """A pick: claimed once, so a redelivered press changes nothing (DEC-011), then the
        shared outcome sentence (DEC-091)."""
        value, _, session_value = entity_id.partition(":")
        back = self._callback("session.detail", session_value)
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
            return _reply_arguments(self._message("That permission selection is invalid."))
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(self._message("That action has already run."))
        try:
            said = permission_change_sentence(
                await self.backend.change_session_permissions(
                    SessionId.parse(session_value), preset
                )
            )
        except Exception:
            _LOG.exception("the permission change for %s failed", session_value)
            said = "not changed: the change could not be recorded"
        return _reply_arguments(
            self._message(escape(said), back=back, back_label="Back to session")
        )

    # -- a form, field by field -----------------------------------------------------------

    async def _form_open(self, session_value: str) -> RenderedMessage:
        """Start answering this session's form, or say why this surface cannot."""
        back = self._callback("session.detail", session_value)
        try:
            session_id = SessionId.parse(session_value)
        except ValueError:
            return self._message(
                "That action is no longer available.", back=back, back_label="Back"
            )
        form = await self.backend.sessions.pending_form(session_id)
        if form is None:
            return self._message(
                "Nothing is waiting for an answer on that session any more.",
                back=back,
                back_label="Back",
            )
        if not answerable_form(form):
            # A multi-select field has no single keyed answer, and a field with neither
            # options nor a typed route has nothing this surface knows how to fill. Both are
            # answered in the pane rather than guessed at here.
            return self._message(
                "This question needs typing or several values, so answer it in the pane.",
                back=back,
                back_label="Back",
            )
        if len(self.form_progress) >= _ASK_BINDINGS_MAX:
            self.form_progress.pop(next(iter(self.form_progress)), None)
        handle = secrets.token_urlsafe(16)
        self.form_progress[handle] = FormProgress(
            owner_user_id=self.owner_user_id,
            session_value=session_value,
            form_id=form.form_id,
            exact=form_exact(form),
            answers={},
            index=0,
        )
        return await self._form_render(handle)

    async def _form_render(self, handle: str) -> RenderedMessage:
        """Draw the field the owner is on, with its options and the way onward."""
        progress = self.form_progress.get(handle)
        if progress is None:
            return self._message("That question is no longer open. Refresh the session.")
        try:
            session_id = SessionId.parse(progress.session_value)
        except ValueError:
            return self._message("That action is no longer available.")
        form = await self.backend.sessions.pending_form(session_id)
        if form is None or form_exact(form) != progress.exact:
            self.form_progress.pop(handle, None)
            return self._message(not_the_one_shown(form))
        index = max(0, min(progress.index, len(form.fields) - 1))
        field = form.fields[index]
        lines = [
            f"<b>Question {index + 1} of {len(form.fields)}</b>",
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
                # And whole in the message: a phone cuts a long button. One with no room there
                # is not offered, since only what is shown whole is answered.
                meant = f"<b>{escape(option.label)}</b>: {escape(option.description)}"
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
        if pages > 1:
            pager: list[Button] = []
            if page > 0:
                pager.append(
                    Button("‹ Previous page", self._callback("session.form.page.back", handle))
                )
            if page + 1 < pages:
                pager.append(
                    Button("Next page ›", self._callback("session.form.page.next", handle))
                )
            if pager:
                rows.append(tuple(pager))
        if field.custom:
            # The provider offered a typed answer for this field, so the surface offers the
            # route to it. What is typed is bound to *this* field: the text step carries the
            # handle and the field index, and the answer is re-checked against the form that
            # is still pending when it arrives.
            rows.append(
                (
                    Button(
                        "Type your own answer",
                        self._callback("session.form.type", f"{handle}:{index}"),
                    ),
                )
            )
        navigation: list[Button] = []
        if index > 0:
            navigation.append(Button("‹ Back", self._callback("session.form.back", handle)))
        if index + 1 < len(form.fields):
            navigation.append(Button("Next ›", self._callback("session.form.next", handle)))
        else:
            navigation.append(Button("Review", self._callback("session.form.review", handle)))
        rows.append(tuple(navigation))
        rows.append((Button("Dismiss question", self._callback("session.form.dismiss", handle)),))
        return self._message(
            "\n".join(lines),
            tuple(rows),
            back=self._callback("session.detail", progress.session_value),
            back_label="‹ Back to session",
        )

    async def _form_pick(self, handle: str, position: int) -> RenderedMessage:
        """Record one choice for the field on screen, after re-checking the whole form."""
        progress = self.form_progress.get(handle)
        if progress is None:
            return self._message("That question is no longer open. Refresh the session.")
        try:
            session_id = SessionId.parse(progress.session_value)
        except ValueError:
            return self._message("That action is no longer available.")
        form = await self.backend.sessions.pending_form(session_id)
        if form is None or form_exact(form) != progress.exact:
            self.form_progress.pop(handle, None)
            return self._message(not_the_one_shown(form))
        field = form.fields[progress.index]
        if position >= len(field.options):
            return await self._form_render(handle)
        answers = dict(progress.answers)
        answers[field.key] = field.options[position].value
        last = progress.index + 1 == len(form.fields)
        self.form_progress[handle] = progress.advanced(
            answers=answers, index=min(progress.index + 1, len(form.fields) - 1), page=0
        )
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
            return self._message("That question is no longer open. Refresh the session.")
        try:
            index = int(position)
        except ValueError:
            return self._message("That action is no longer available.")
        try:
            session_id = SessionId.parse(progress.session_value)
        except ValueError:
            return self._message("That action is no longer available.")
        form = await self.backend.sessions.pending_form(session_id)
        if form is None or form_exact(form) != progress.exact:
            self.form_progress.pop(handle, None)
            return self._message(not_the_one_shown(form))
        if index != progress.index or index >= len(form.fields):
            return self._message("That field is no longer the one on screen. Nothing was sent.")
        field = form.fields[index]
        if not field.custom:
            return self._message("That field does not take a typed answer. Nothing was sent.")
        answer = value.strip()
        if not answer:
            return self._message("An empty answer was not sent.")
        if len(answer) > MAX_ANSWER_CHARS:
            return self._message(
                f"Use an answer of up to {MAX_ANSWER_CHARS} characters. Nothing was sent."
            )
        answers = dict(progress.answers)
        answers[field.key] = answer
        last = index + 1 == len(form.fields)
        self.form_progress[handle] = progress.advanced(
            answers=answers, index=min(index + 1, len(form.fields) - 1)
        )
        return await self._form_review(handle) if last else await self._form_render(handle)

    async def _form_landing(self, payload: str) -> RenderedMessage:
        """Where abandoning a typed answer puts the owner: the field they were on."""
        handle, _, _position = payload.rpartition(":")
        return await self._form_render(handle)

    async def _form_page(self, handle: str, delta: int) -> RenderedMessage:
        """Turn one page of a field's options, without touching the field or an answer."""
        progress = self.form_progress.get(handle)
        if progress is None:
            return self._message("That question is no longer open. Refresh the session.")
        self.form_progress[handle] = progress.advanced(page=max(0, progress.page + delta))
        return await self._form_render(handle)

    async def _form_step(self, handle: str, delta: int) -> RenderedMessage:
        progress = self.form_progress.get(handle)
        if progress is None:
            return self._message("That question is no longer open. Refresh the session.")
        self.form_progress[handle] = progress.advanced(index=max(0, progress.index + delta), page=0)
        return await self._form_render(handle)

    async def _form_review(self, handle: str) -> RenderedMessage:
        """Show every answer before anything is sent. A review, not a submission."""
        progress = self.form_progress.get(handle)
        if progress is None:
            return self._message("That question is no longer open. Refresh the session.")
        try:
            session_id = SessionId.parse(progress.session_value)
        except ValueError:
            return self._message("That action is no longer available.")
        form = await self.backend.sessions.pending_form(session_id)
        if form is None or form_exact(form) != progress.exact:
            self.form_progress.pop(handle, None)
            return self._message(not_the_one_shown(form))
        missing = [field for field in form.fields if field.key not in progress.answers]
        if missing:
            self.form_progress[handle] = progress.advanced(index=form.fields.index(missing[0]))
            return await self._form_render(handle)
        lines = ["<b>Review your answers</b>"]
        for field in form.fields:
            value = progress.answers[field.key]
            label = next((option.label for option in field.options if option.value == value), value)
            lines.append(f"{escape(field.title or field.key)}: <b>{escape(label)}</b>")
        return self._message(
            "\n".join(lines),
            (
                (
                    Button(
                        "Submit answers",
                        self._callback("session.form.submit", handle, mutation=True),
                    ),
                ),
                # Back from the review returns to the last field, not one before it: the
                # review is a step of its own, and stepping back from it must land where the
                # owner can change what they just answered.
                (Button("‹ Back", self._callback("session.form.reviewback", handle)),),
                (Button("Dismiss question", self._callback("session.form.dismiss", handle)),),
            ),
            back=self._callback("session.detail", progress.session_value),
            back_label="‹ Back to session",
        )

    async def _form_submit(self, handle: str) -> RenderedMessage:
        """Send every answer at once, if the form is still the one that was reviewed."""
        progress = self.form_progress.pop(handle, None)
        if progress is None:
            return self._message("That question is no longer open. Refresh the session.")
        back = self._callback("session.detail", progress.session_value)
        if progress.owner_user_id != self.owner_user_id:
            return self._message("That answer is not yours.", back=back, back_label="Back")
        try:
            session_id = SessionId.parse(progress.session_value)
        except ValueError:
            return self._message(
                "That action is no longer available.", back=back, back_label="Back"
            )
        form = await self.backend.sessions.pending_form(session_id)
        if form is None or form_exact(form) != progress.exact:
            return self._message(
                not_the_one_shown(form),
                back=back,
                back_label="Back",
            )
        if any(field.key not in progress.answers for field in form.fields):
            return self._message(
                "Some fields were left unanswered. Nothing was sent.", back=back, back_label="Back"
            )
        answered = await self.backend.sessions.answer_form(
            session_id, form.form_id, dict(progress.answers), expected=form
        )
        said = (
            "Answered."
            if answered
            else "The answer was not confirmed. Check the pane before acting again."
        )
        return self._message(escape(said), back=back, back_label="Back")

    async def _form_dismiss(self, handle: str) -> RenderedMessage:
        progress = self.form_progress.pop(handle, None)
        if progress is None:
            return self._message("That question is no longer open. Refresh the session.")
        back = self._callback("session.detail", progress.session_value)
        try:
            session_id = SessionId.parse(progress.session_value)
        except ValueError:
            return self._message(
                "That action is no longer available.", back=back, back_label="Back"
            )
        if progress.owner_user_id != self.owner_user_id:
            return self._message("That answer is not yours.", back=back, back_label="Back")
        form = await self.backend.sessions.pending_form(session_id)
        if form is None or form_exact(form) != progress.exact:
            return self._message(not_the_one_shown(form), back=back, back_label="Back")
        cancelled = await self.backend.sessions.cancel_form(
            session_id, progress.form_id, expected=form
        )
        said = (
            "Dismissed the question."
            if cancelled
            else "Dismissal was not confirmed. Check the pane."
        )
        return self._message(escape(said), back=back, back_label="Back")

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
            return self._message("That answer is no longer available. Refresh the session.")
        back = self._callback("session.detail", binding.session_value)
        if binding.owner_user_id != self.owner_user_id:
            return self._message("That answer is not yours.", back=back, back_label="Back")
        try:
            session_id = SessionId.parse(binding.session_value)
        except ValueError:
            return self._message(
                "That action is no longer available.", back=back, back_label="Back"
            )
        pending = await self.backend.sessions.pending_form(session_id)
        if pending is None or form_exact(pending) != binding.exact:
            return self._message(
                not_the_one_shown(pending),
                back=back,
                back_label="Back",
            )
        if binding.kind == "form-cancel":
            cancelled = await self.backend.sessions.cancel_form(
                session_id, pending.form_id, expected=pending
            )
            said = (
                "Dismissed the question."
                if cancelled
                else "Dismissal was not confirmed. Check the pane."
            )
            return self._message(escape(said), back=back, back_label="Back")
        index, value = binding.chosen
        if pending.field_key is None or index >= len(pending.options):
            return self._message(
                "That question can only be answered in its pane.", back=back, back_label="Back"
            )
        if pending.options[index][0] != value:
            return self._message(
                "The options changed since this was shown. Nothing was sent. Refresh the session.",
                back=back,
                back_label="Back",
            )
        answered = await self.backend.sessions.answer_form(
            session_id, pending.form_id, {pending.field_key: value}, expected=pending
        )
        said = (
            f"Answered: {escape(pending.options[index][1])}."
            if answered
            else "The answer was not confirmed. Check the pane before acting again."
        )
        return self._message(said, back=back, back_label="Back")

    async def _answer_ask(self, handle: str, action: str) -> RenderedMessage:
        """Answer the permission request bound to this handle, once, if it still holds."""
        binding = self.ask_bindings.pop(handle, None)
        if binding is None:
            return self._message("That answer is no longer available. Refresh the session.")
        back = self._callback("session.detail", binding.session_value)
        if binding.owner_user_id != self.owner_user_id:
            return self._message("That answer is not yours.", back=back, back_label="Back")
        try:
            session_id = SessionId.parse(binding.session_value)
        except ValueError:
            return self._message(
                "That action is no longer available.", back=back, back_label="Back"
            )
        reading = await self.backend.sessions.waiting_ask(session_id)
        if not reading.readable:
            return self._message(NOT_ANSWERED[AskOutcome.UNREACHABLE], back=back, back_label="Back")
        pending = reading.pending
        if pending is None:
            return self._message(PERMISSION_GONE, back=back, back_label="Back")
        if pending.request_id != binding.request_id or (pending,) != binding.exact:
            # The request on the server is not the one whose text this handle showed. That is
            # the whole failure this binding exists for: sending the decision anyway would
            # approve the replacement, which nobody read.
            return self._message(
                PERMISSION_CHANGED,
                back=back,
                back_label="Back",
            )
        if action == "session.ask.always" and whole_request(pending.save, ASK_TEXT_LIMIT) is None:
            return self._message(PERMISSION_GRANT_UNSHOWN, back=back)
        answer = ASK_CALLBACKS[action]
        outcome = await self.backend.sessions.answer_ask(session_id, pending, answer)
        said = NOT_ANSWERED.get(outcome) or f"Answered: {ASK_LABELS[action.rsplit('.', 1)[-1]]}."
        if outcome is not AskOutcome.UNREACHABLE:
            self.ask_told(binding.session_value, pending, said, outcome is AskOutcome.ANSWERED)
        return self._message(escape(said), back=back, back_label="Back")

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
            return self._message("That interrupt is no longer available.")
        session_value = binding.session_value
        back = self._callback("session.detail", session_value)
        try:
            session_id = SessionId.parse(session_value)
        except ValueError:
            return self._message(
                "That action is no longer available.", back=back, back_label="Back"
            )
        try:
            started = datetime.fromisoformat(binding.exact[0])
        except (ValueError, TypeError):
            return self._message(
                "That interrupt is no longer available.", back=back, back_label="Back"
            )
        try:
            outcome = await self.backend.sessions.interrupt(session_id, expected_started_at=started)
        except Exception:
            _LOG.exception("interrupting the turn on %s failed", session_id)
            outcome = InterruptOutcome.UNKNOWN
        return self._message(
            escape(interrupt_sentence(outcome)),
            back=back,
            back_label="Back to session",
        )

    async def _interrupt_all_reply(self, handle: str) -> RenderedMessage:
        """End the session's turn and its subagents, and report the count the control gave."""
        binding = self.ask_bindings.pop(handle, None)
        if binding is None or binding.kind != "interrupt_all":
            return self._message("That interrupt is no longer available.")
        session_value = binding.session_value
        back = self._callback("session.detail", session_value)
        try:
            session_id = SessionId.parse(session_value)
        except ValueError:
            return self._message(
                "That action is no longer available.", back=back, back_label="Back"
            )
        try:
            expected = binding.exact[0] if binding.exact else None
            count = await self.backend.sessions.interrupt_all(session_id, expected=expected)
        except Exception:
            _LOG.exception("interrupting the family of %s failed", session_id)
            count = None
        return self._message(
            escape(interrupt_all_sentence(count)),
            back=back,
            back_label="Back to session",
        )

    async def _reconnect_reply(self, session_value: str) -> RenderedMessage:
        """Reopen the stuck pane. The use case checks again before it closes anything."""
        try:
            outcome = await self.backend.pane_reconnect.reconnect(SessionId.parse(session_value))
        except Exception:
            _LOG.exception("reconnecting the pane of %s failed", session_value)
            outcome = ReconnectOutcome.UNKNOWN
        return self._message(
            escape(reconnect_sentence(outcome)),
            back=self._callback("session.detail", session_value),
            back_label="Back to session",
        )

    async def _compact_reply(self, session_value: str) -> RenderedMessage:
        """Ask the agent once to compact, and say what came of it."""
        back = self._callback("session.detail", session_value)
        try:
            result = await self.backend.sessions.compact(SessionId.parse(session_value))
        except Exception:
            _LOG.exception("compacting %s failed", session_value)
            result = CompactResult(CompactOutcome.UNCONFIRMED)
        return self._message(
            escape(compact_sentence(result)), back=back, back_label="Back to session"
        )

    async def _queue_cancel_reply(self, handle: str) -> RenderedMessage:
        """Cancel the provider item this button showed, if it is still that item.

        The binding carries the item's id, delivery and whole text; the use case re-reads the
        inbox and deletes only when all three still match, so a message the agent delivered at
        the end of its turn is reported as gone rather than cancelled.
        """
        binding = self.ask_bindings.pop(handle, None)
        if binding is None or binding.kind != "queue":
            return self._message("That queued message is no longer available.")
        back = self._callback("session.detail", binding.session_value)
        if binding.owner_user_id != self.owner_user_id:
            return self._message("That answer is not yours.", back=back, back_label="Back")
        try:
            session_id = SessionId.parse(binding.session_value)
        except ValueError:
            return self._message(
                "That action is no longer available.", back=back, back_label="Back"
            )
        entry = QueueEntry(
            item_id=binding.request_id,
            delivery=binding.exact[0],
            text=binding.exact[1],
        )
        receipt = await self.backend.sessions.cancel_queued(session_id, entry)
        return self._message(
            escape(queue_sentence(receipt)), back=back, back_label="Back to session"
        )

    async def _queue_replace_text(self, handle: str, text: str) -> RenderedMessage:
        """Remove the shown item, then hold the typed replacement once.

        A partial result is reported as both halves, and the owner's replacement text is put
        back into the answer as a code line: the sentence says it was not sent, and the text
        they wrote stays in the chat to be sent deliberately rather than retyped from memory.
        """
        binding = self.ask_bindings.pop(handle, None)
        if binding is None or binding.kind != "queue":
            return self._message("That queued message is no longer available.")
        back = self._callback("session.detail", binding.session_value)
        if binding.owner_user_id != self.owner_user_id:
            return self._message("That answer is not yours.", back=back, back_label="Back")
        try:
            session_id = SessionId.parse(binding.session_value)
        except ValueError:
            return self._message(
                "That action is no longer available.", back=back, back_label="Back"
            )
        entry = QueueEntry(
            item_id=binding.request_id,
            delivery=binding.exact[0],
            text=binding.exact[1],
        )
        receipt = await self.backend.sessions.replace_queued(session_id, entry, text)
        said = escape(queue_sentence(receipt))
        if receipt.mutation in {
            QueueMutation.UNCERTAIN,
            QueueMutation.REMOVED_NOT_REPLACED,
        }:
            said += f"\n\nYour replacement:\n<code>{escape(text)}</code>"
        return self._message(said, back=back, back_label="Back to session")

    async def _queue_landing(self, handle: str) -> RenderedMessage:
        """Where abandoning a typed replacement puts the owner: the session they were on."""
        binding = self.ask_bindings.get(handle)
        if binding is None or binding.kind != "queue":
            return self._message("That queued message is no longer available.")
        return await self._detail_reply(binding.session_value)

    def _unqueue_reply(self, session_value: str) -> RenderedMessage:
        session_id = SessionId.parse(session_value)
        # Read before cancelling: a claimed message is being typed right now, and removing its
        # row cannot take back keys already sent. Saying "cancelled" there would be the one
        # answer the owner could not trust.
        waiting = self._waiting_message(session_id)
        cancelled = self.message_relay is not None and self.message_relay.cancel(session_id)
        if not cancelled:
            text = "Nothing was waiting — the message had already been sent or dropped."
        elif (
            waiting is not None
            and waiting.claimed_at is not None
            # An abandoned claim is nobody typing: the store re-claims it after this long, so
            # "it was already being sent" would describe a process that died (BL-107).
            and datetime.now(UTC) - waiting.claimed_at < CLAIM_ABANDONED_AFTER_FOR_MESSAGES
        ):
            text = (
                "Cancelled, but it was already being sent, so it may still arrive. "
                "You'll be told if it does."
            )
        else:
            text = "Queued message cancelled."
        return self._message(
            text,
            back=self._callback("session.detail", session_value),
            back_label="Back to session",
        )

    async def _limit_block(self) -> str:
        """Each account's fullest window, as a monospace block under the rows.

        Last on the screen and separated by a blank line, because it is a statement about the
        account rather than about any row — the placement that stops a window reading as the
        spend of whichever session it happens to sit beside, which is the report this block
        exists to answer. `limits_block` lays it out, and it has a line for every row the
        terminal's limits pane has (DEC-061).

        **The rows are the accounts'**, as they are on the terminal: an account that answered
        nothing keeps its row and says which silence it is, and one that is off has none.

        **A failed read shows every account as unreadable, never a vanished block.** A block that
        disappeared read as "no limits to report", which is a different answer. The broad
        `except` is `_usage`'s trade made again one screen up, and it matters more here:
        this block sits on the screen that is the only way to reach a session at all, so a
        provider that changed its file format under an upgrade must not be able to cost the
        owner the list.
        """
        block = limits_block(await self._account_rows())
        return f"\n\n{block}" if block else ""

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
        pages = limits_pages(rows)
        page = min(max(1, page), len(pages))
        self.mark_screen("limits")
        buttons = []
        if page > 1:
            buttons.append(Button("Previous", self._callback("limits.page", str(page - 1))))
        buttons.append(Button("Refresh", self._callback("limits.page", str(page))))
        if page < len(pages):
            buttons.append(Button("Next", self._callback("limits.page", str(page + 1))))
        count = f" · {page}/{len(pages)}" if len(pages) > 1 else ""
        heading = f"<b>{TITLE}</b> · read {read}{count}"
        return self._message(f"{heading}\n\n{pages[page - 1]}", (tuple(buttons),))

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

    async def _git_reads(self, records: Sequence[SessionRecord]) -> dict[str, SessionGit]:
        """Every shown row's git summary, read side by side: a page of eight sequential reads
        could cost eight budgets on a slow disk, side by side it costs one."""
        reads = await asyncio.gather(*(self._git_read(record) for record in records))
        return {
            str(record.session_id): read
            for record, read in zip(records, reads, strict=True)
            if read is not None
        }

    async def _attach_reply(self, session_value: str) -> RenderedMessage:
        record = await self._record(session_value)
        back = self._callback("session.detail", session_value)
        # One question, asked once. This used to check `_can_copy_attach` and *then* call
        # `copy_attach`, so it inspected the same pane twice to reach one answer — and the
        # first of those two asked a rule the adapter had restated for itself. `copy_attach`
        # applies `pane_is_attachable` and returns nothing when it does not hold, which is the
        # same refusal by the same rule, so the extra round trip bought exactly nothing.
        command = await self._attach_command(record)
        if command is None:
            return self._message(
                "Copy Attach is unavailable: this session has no pane on this host any more.",
                back=back,
            )
        return self._message(
            f"<b>Copy attach command</b>\n<code>{escape(command)}</code>", back=back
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
            return _reply_arguments(self._message("That Remote Control request is incomplete."))
        if self.backend.sessions is None:
            return _reply_arguments(self._message("Remote Control is unavailable."))
        record = await self._record(session_value)
        if record is None or not remote_control_available(record):
            return _reply_arguments(
                self._message("Remote Control is unavailable for this session.")
            )
        if not self._claim_press("remote.control", token, message_id):
            return _reply_arguments(self._message("That action has already run."))
        live = await self.backend.sessions.remote_control_state(record.session_id)
        reading = remote_control_reading(live, record.remote_control_state)
        try:
            result = await self.backend.sessions.set_remote_control(
                RemoteControlCommand(record.session_id, remote_control_target(reading), token)
            )
        except RemoteControlRefused as refused:
            return _reply_arguments(self._message(remote_control_refusal(refused)))
        return _reply_arguments(
            self._message(
                escape(remote_control_result(live, record.remote_control_state, result)),
                back=self._callback("session.detail", session_value),
                back_label="Back to session",
            )
        )

    async def _remote_control_reply(
        self, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        if self.backend.sessions is None:
            return _reply_arguments(self._message("Remote Control is unavailable."))
        session_value, separator, state_value = entity_id.partition("|")
        # The membership test moved down from the confirm screen, which no longer receives a
        # direction to check: its own entity now reads `<session>|toggle`, and this one is
        # the only place a direction still arrives from a button. Without it a malformed
        # entity reaches `RemoteControlState(state_value)` and raises rather than answering.
        if not separator or state_value not in {
            RemoteControlState.ACTIVE.value,
            RemoteControlState.INACTIVE.value,
        }:
            return _reply_arguments(self._message("That Remote Control request is incomplete."))
        # Re-read before the claim, for the reason `_launch_reply` gives: the session this
        # button names may have ended since the screen was drawn, and spending the one-shot
        # on it would answer the retry with "already run".
        if await self._record(session_value) is None:
            return _reply_arguments(self._message("That session is no longer available."))
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(self._message("That action has already run."))
        state = RemoteControlState(state_value)
        try:
            result = await self.backend.sessions.set_remote_control(
                RemoteControlCommand(SessionId.parse(session_value), state, token)
            )
        except RemoteControlRefused as refused:
            return _reply_arguments(self._message(remote_control_refusal(refused)))
        # A refusal is answered above with its reason; what remains is a reading.
        # Just the resulting state. Distinguishing "was already active" from "is now active"
        # is not knowable here: `remote_control` returns the desired state both when it had
        # to send keys and when it found the pane already there, so a message claiming the
        # difference would be asserting something this layer cannot see. The port would have
        # to say whether it acted, which is a wider change than this screen's wording.
        return _reply_arguments(self._message(f"Remote Control: {result.value}."))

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
            return _reply_arguments(self._message("Answering the trust question is unavailable."))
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
            return _reply_arguments(self._message("That session is no longer available."))
        if not trust_answerable(record.profile_id, self.trust_dialogs):
            return _reply_arguments(
                self._message("That session's agent does not ask this question.")
            )
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(self._message("That action has already run."))
        try:
            result = await self.backend.sessions.answer_trust(
                AnswerTrustCommand(SessionId.parse(entity_id), token)
            )
        except CodexRemoteControlBusy:
            # Refused before any key went in (BL-037): the question is still on screen. A
            # fresh button, because this one's token is spent.
            return _reply_arguments(
                self._message(
                    "Codex Remote Control is changing on this machine, so nothing was sent. "
                    "Press Trust again in a moment.",
                    (
                        (
                            Button(
                                "Trust",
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
                self._message(
                    "That question has already been answered, so the session is no longer "
                    "waiting. Nothing was sent to it."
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
                    self._message(
                        "No answer was confirmed: the dialog could not be read, or was not yet "
                        "taking keys, so no Enter went to it. The session is still waiting — "
                        "answer it at the keyboard, or close it from its screen."
                    )
                )
            return _reply_arguments(
                self._message(
                    "Nothing was sent — the question cannot be read on its pane. It may already "
                    "have been answered, the pane may be too small to show it, or the session "
                    "may no longer be live. Open the session to see where it stands."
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
                self._message(
                    "The keys were sent, but the question is still on screen. Open the session "
                    "and answer it from there."
                )
            )
        return _reply_arguments(
            self._message("Trusted. The agent can continue; relaunch if it already gave up.")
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
            return _reply_arguments(self._message("Answering the trust question is unavailable."))
        record = await self._record(entity_id)
        if record is None:
            return _reply_arguments(self._message("That session is no longer available."))
        if not decline_trust_available(record):
            return _reply_arguments(self._message("That session is not waiting to be trusted."))
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(self._message("That action has already run."))
        try:
            await self.backend.sessions.decline_trust(
                DeclineTrustCommand(SessionId.parse(entity_id), token)
            )
        except StopNotPermittedError:
            return _reply_arguments(
                self._message(
                    "Nothing was ended — the question cannot be read on its pane. It has "
                    "already been answered, or the pane is too small to show it. Stop the "
                    "session from its own screen if you meant to end it."
                )
            )
        return _reply_arguments(await self._sessions_reply(notice="Closed without trusting."))

    async def _inspect_reply(self, session_value: str) -> RenderedMessage:
        """Render captured output over a way back to the session that produced it.

        Inspecting used to replace the detail view with the capture and a lone Home button,
        so reading a pane cost the owner every action they had just been offered for it.
        That is the wrong trade in general and the wrong one in particular: a graceful stop
        discards the pane's output, so reading before stopping is the only order that works,
        and it was the most expensive path in the bot.
        """
        back = self._callback("session.detail", session_value)
        result = await self._inspection_result(session_value)
        if result is None:
            return self._message("Inspection is unavailable.", back=back)
        return self._message(f"<pre>{escape(result.text)}</pre>", back=back)

    async def _stop_reply(self, action: str, token: str, message_id: int) -> dict[str, object]:
        if action == FORCE:
            return _reply_arguments(await self._force_confirm_reply(token, message_id))
        request = self.stops.claim(token, self.owner_user_id, self.owner_chat_id, message_id)
        if request is None or self.backend.sessions is None:
            # DEC-008 drops the repeat rather than servicing it; where the *answer* is drawn
            # is a separate question, and it lands on the list like every other stop outcome
            # rather than on the one Home-only screen a stop button could still reach.
            return _reply_arguments(
                await self._sessions_reply(notice="That action has already run.")
            )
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
                    notice="That session moved on before this could run, so nothing was done."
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
                also=f"\n{ROLLOVER_CANCELLED}" if outcome.rollover_cancelled else "",
            )
        )

    async def _force_confirm_reply(self, token: str, message_id: int) -> RenderedMessage:
        """Name the session and the cost before offering the only irreversible button.

        The rule is that the destructive button must not be where the thumb already rests,
        and the **order that satisfies it changed** when the navigation bar arrived. Cancel
        used to come first, above `Force stop`, because the row below was a lone `Home`
        nobody pressed — so last-but-one was the safe distance. The bottom row is now the
        bar, the one row in the bot the owner builds muscle memory for, which made
        last-but-one the *worst* position on the screen rather than a safe one.

        So `Force stop` is offered first and Cancel sits between it and the bar: the button
        adjacent to the habitual tap target is the harmless one, and the irreversible one is
        two rows away from it. That also puts this screen in line with every other
        confirmation here — resume, Remote Control, create-project all offer the action
        first and the way out beneath it; force stop was the lone inversion, for a reason
        that has now expired.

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
        state = self.callbacks.reread(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
        )
        if state is None:
            return self._message("That action is no longer available.")
        session_value, _, profile_value = state.entity_id.partition(":")
        record = await self._record(session_value)
        if record is None:
            return self._message(
                "That session is no longer available.",
                back=self._callback("sessions.open", "sessions"),
            )
        confirmed = self.stops.offer_confirmed_force(
            record.session_id,
            ProfileId(profile_value),
            record.state,
            record.orphan_provenance,
            self.owner_user_id,
            self.owner_chat_id,
        )
        if confirmed is None:
            return self._message(
                "Force stop is no longer available for this session.",
                back=self._callback("session.detail", session_value),
            )
        # The state line is carried onto the confirmation, not only onto the detail screen.
        # Its twin `ForceStopConfirmModal` on the local surface has always rendered it, and
        # after DEC-020 it is what tells the owner they are about to kill a pane this app
        # adopted rather than launched — which is exactly the sentence the one screen that
        # authorises a kill should not be the one screen to omit. The parity contract compares
        # rendered *action sets*, so this divergence was invisible to it.
        return self._message(
            f"<b>Force stop {escape(record.display.rendered)}?</b>\n"
            "This kills the agent immediately and cannot be undone. Anything it has not "
            "saved is lost.\n"
            f"{escape(_state_explanation(record.state, record.orphan_provenance))}",
            (
                (Button(ACTION_LABELS[FORCE], confirmed),),
                (Button("Cancel", self._callback("session.detail", session_value)),),
            ),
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
        It is now the notice on that list: the same words, over the rows they describe. The
        wording is plain text rather than markup because `_sessions_reply` escapes the notice
        once — see `_notice_line` — and that is also what keeps `failure`'s words intact.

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
        despite being ours — now by the notice rather than here — because `stop_failure`'s
        fallback interpolates the raw `detail` the terminal adapter reported, which this
        module does not author.
        """
        subject = record.display.rendered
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
                else (
                    "Nothing was removed and it was left as it is.\n"
                    "Open it again to see where it is now."
                )
            )
            # The session is still listed, so the row the owner needs is on the screen they
            # are about to land on. That is what replaced the "Open session" button this
            # branch used to carry: a list they can act from beats a screen about one session
            # they then have to leave.
            return await self._sessions_reply(notice=f"{subject} is still running\n{said}{also}")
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
                notice=(f"{subject} is no longer listed\n{failure.summary} {failure.remedy}{also}")
            )
        endings = {
            "graceful": (
                f"Stopped {subject}\n"
                "The session has ended. Its pane is gone, so its output is no longer there "
                "to inspect."
            ),
            "cleanup": f"Cleaned up {subject}\nThe session has ended and its pane is gone.",
            "force": f"Force stopped {subject}\nThe session has ended.",
        }
        return await self._sessions_reply(notice=endings[action] + also)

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
            return _reply_arguments(self._unqueue_reply(entity_id))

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
                return _reply_arguments(self._message("That action has already run."))
            return _reply_arguments(await self._compact_reply(entity_id))

        if action in {"session.reconnect", "session.reconnect.confirm"}:
            # "session.reconnect.confirm" is the button an older bot drew under its question.
            if not self._claim_press(action, token, message_id):
                return _reply_arguments(self._message("That action has already run."))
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

        return _reply_arguments(self._message("That action is no longer available."))
