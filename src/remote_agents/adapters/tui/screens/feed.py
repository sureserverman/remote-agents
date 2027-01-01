"""The notifications feed: what an agent was last observed doing, newest first, inert.

The feed has lived as a region inside the combined dashboard since the durable table
landed. Under the console it is also a surface of its own, in a process of its
own — so what it renders is *shared* between the two rather than written twice: `FeedRegion`
holds the render and the news detector, and both screens mix it in.

A reader of `agent_activity` through the composition's `activity_feed` capability and
nothing else. It never drains the spool, because consuming spool files would starve the
phone's notifications. Text an agent produced reaches a `markup=False` `OptionList`, so it
is displayed and never interpreted (DEC-014's spirit, DEC-037's carriage of the agent's words).
"""

from __future__ import annotations

import logging
import re
import textwrap
from functools import partial

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.content import Content
from textual.style import Style
from textual.widgets import Input, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from remote_agents.adapters.tui.context import FEED_LIMIT
from remote_agents.adapters.tui.rows import MUTED, feed_row_content
from remote_agents.adapters.tui.screens.base import (
    AGE_TICK_SECONDS,
    ChoiceScreen,
    held_option_id,
    restore_highlight_by_id,
    row_width,
    status_classes,
)
from remote_agents.application.relative_time import age_short
from remote_agents.application.session_views import paused_line, session_identity
from remote_agents.domain.models import SessionId, SessionRecord
from remote_agents.ports.agent_activity import (
    MAXIMUM_DETAIL_CHARACTERS,
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    AskClass,
    ask_class,
)

_LOG = logging.getLogger(__name__)

#: The feed's one line when nothing has been observed — its DEC-009 answer.
NO_NOTIFICATIONS = "No notifications yet."

#: A glance, not an archive — the number itself is shared with the reader's LIMIT.
_FEED_LIMIT = FEED_LIMIT

#: One line of owner-facing words per observation kind. Local to this surface on purpose:
#: the bot's sentences live in its own adapter and carry chat conventions (grouping,
#: standing messages) a glanceable feed line has no use for.
ASK_WORDS = {
    AskClass.SHELL: "about a shell command",
    AskClass.EDIT: "about editing a file",
    AskClass.ACCESS: "about wider permissions",
    AskClass.QUESTION: "to a question",
}
"""**This surface's** words for an ask class, and deliberately its own copy (DEC-043).

The bot has a map of the same shape in its own adapter, and the two agreeing today is not a
reason to share one: the class is the shared decision, the sentence is not, and a row that must
fit beside an identity in a 73-column pane is not sized like a chat message. A shared renderer
is how one surface's wording quietly becomes the other's.

`AskClass.UNKNOWN` is absent on purpose. An unrecognised ask contributes no words, so the row
reads exactly as it did before rather than gaining "about something" -- which would cost the
identity room and tell the owner nothing.
"""


def _ask_words(activity: AgentActivity) -> str | None:
    """What this row says about the class of thing being waited on, if anything.

    Takes the whole observation rather than its token so the confidence guard lives here, at
    the boundary that renders, rather than resting on the watcher not setting one -- the
    correction `_detail_of` already had to make for `detail` on 2026-08-30.
    """
    if activity.confidence is ActivityConfidence.INFERRED or not activity.ask:
        return None
    return ASK_WORDS.get(ask_class(activity.ask))


KIND_WORDS = {
    ActivityKind.COMPLETED: "finished",
    ActivityKind.PAUSED: "paused",
    ActivityKind.INTERRUPTED: "interrupted",
    ActivityKind.LIMIT_REACHED: "usage limit",
    ActivityKind.OUTPUT_LIMIT: "output limit",
    ActivityKind.NEEDS_ANSWER: "needs answer",
    ActivityKind.MODEL_CHANGED: "new model",
}
"""Two words a kind, in a column of their own, after a glyph that says the same thing.

These read "finished its work", "waiting for an answer" and so on until the redesign put the
kind in its own aligned column, where a phrase that long pushed the identity -- the thing the row
is *for* -- off a pane a third of a column wide. The glyph (`rows.KIND_GLYPH`) carries the kind
at a glance and the word confirms it; the two together are what survive `NO_COLOR`. The console
flash reads the same word, so what the status bar says and what the row says stay one vocabulary.
"""

FEED_KIND_WIDTH = max(len(KIND_WORDS.get(kind, kind.value)) for kind in ActivityKind)
"""The kind column's width: the longest word any kind can draw, whatever the rows on screen.

A constant since 0.46.0. Measured from the shown rows, one `needs answer` arriving among
`finished` rows shifted every row sideways, and moved the narrow threshold that decides whether
the word is drawn at all (`rows.feed_row_content`).
"""

_LIMIT_WINDOW_WORDS = {
    "5h": "5h",
    "week": "week",
    "month": "month",
    "day": "day",
    "opus week": "Opus",
    "sonnet week": "Sonnet",
    "fable week": "Fable",
}
"""**This surface's** name for a limit stop's window label (`LimitHit.window`, DEC-107).

Nouns rather than the bot's "weekly" and "monthly", because the kind column is twelve cells and
"monthly limit" is thirteen. The model weeks read as Claude's own sentence does ("You've hit
your Opus limit"). A span label Codex derives (`2h`, `3d`) is drawn as itself.
"""

_SPAN_LABEL = re.compile(r"[1-9][0-9]*[mhdw]")


def kind_words(activity: AgentActivity) -> str:
    """The row's kind word: `5h limit`, `week limit`, `month limit`, or the kind's own words.

    A limit stop whose window this surface cannot name -- none recorded, a label it does not
    know, or one too long for the column -- keeps `usage limit`, so the column never widens and
    no window is invented. The status flash reads this too, so the two stay one vocabulary.
    """
    if activity.kind is ActivityKind.LIMIT_REACHED and activity.limit is not None:
        window = activity.limit.window
        named = _LIMIT_WINDOW_WORDS.get(window) if window else None
        if named is None and window and _SPAN_LABEL.fullmatch(window):
            named = window
        if named is not None and len(words := f"{named} limit") <= FEED_KIND_WIDTH:
            return words
    return KIND_WORDS.get(activity.kind, activity.kind.value)


def flash_words(activity: AgentActivity) -> str:
    """The status flash for a new observation: its kind words, hedged with `~` as its row is."""
    words = kind_words(activity)
    return f"~ {words}" if activity.confidence is ActivityConfidence.INFERRED else words


FEED_AGE_WIDTH = 3
"""The age column's width: `age_short`'s widest ordinary output (`59m`, `23h`, `99d`).

A constant for the same reason as `FEED_KIND_WIDTH`: one row ageing `9m` -> `10m` moved every
row. An age of 100 days or more (`100d`) is cut to fit; the feed shows the newest twenty
observations, so that takes a host quiet for over three months.
"""


#: The row id for the pane's declared empty state. Disabled, so the cursor never rests on a
#: sentence it can press Enter on.
_EMPTY_FEED_ROW = "notification:none"

#: What every observation row's id starts with. `ChoiceScreen.on_option_list_option_selected`
#: routes an `OptionList` selection to its screen's `choose` by the option's id, so the prefix
#: is the whole of the dispatch -- the same seam the dashboard already tests `session:` on. No
#: new handler, and specifically no app-level one (`screens/base.py:952` says why).
NOTIFICATION_PREFIX = "notification:"

FEED_TITLE = "Feed[$text-muted] · ~ guessed · newest first · enter expands[/]"
"""The pane's border title: the name, and the one key that means something here, muted.

Markup, deliberately, on the one string in this module that carries no agent's words -- the
title is this surface's own two fixed phrases, and `border_title` is where Textual reads markup.
Every row stays literal `Content`.
"""


def _glance_identity(record: SessionRecord) -> tuple[str, int]:
    """How the feed names a session: the compact identity and its sequence, apart.

    `session_views.session_identity` -- project, agent and the owner's label, without the mode --
    is the same name the two-line session row uses, so the feed and the list call a session one
    thing (DEC-043: the decision is shared, and this surface only places it). The sequence is
    returned beside it because the row draws it muted after the name.
    """
    return session_identity(record), record.display.sequence


def feed_key(activity: AgentActivity) -> str:
    """A row id naming the observation, not its position.

    Composite of session, kind and `observed_at` rather than the index, because the feed is
    newest-first and grows at the *head*: an index-keyed row means the row under the owner's
    cursor silently becomes a different notification every time any agent reports. The same
    argument `_draw_listing` makes for restoring the sessions list by key.
    """
    stamp = activity.observed_at.isoformat()
    return f"{NOTIFICATION_PREFIX}{activity.session_id}:{activity.kind.value}:{stamp}"


#: How much of an agent's line a row carries before it is cut. The pane is a third of one
#: column, so a row is a glance: enough to recognise the question, never the whole answer.
#: The rest is one keypress away (Stage 3) rather than gone -- DEC-037 keeps the words, and
#: this bounds only what is *drawn*, never what is stored.
DETAIL_WIDTH = 72

#: How far an expanded row's continuation lines are inset, so they read as belonging to the
#: row above rather than as further observations.
_CONTINUATION_INDENT = 2

#: The narrowest an expanded line is ever wrapped to, whatever the pane reports.
_MINIMUM_CONTINUATION_ROOM = 20

#: How many rows one expanded detail may ever draw.
#:
#: **Derived from the port's own cap rather than guessed, and imported rather than assumed.**
#: `bounded_detail_line` truncates a detail to `MAXIMUM_DETAIL_CHARACTERS`, so at the narrowest
#: wrap this module will use, one detail cannot exceed this many lines. The `+ 1` is slack for
#: a wrap that breaks early on a word boundary.
#:
#: The bound is enforced *here* and not merely inherited, because `adapters/sqlite/
#: activity_store` reconstructs an `AgentActivity` straight from the database -- a row written
#: by an older or foreign writer never passes through `bounded_detail_line` at all. Without a
#: cap of its own, one such row would emit hundreds of disabled options into the pane on every
#: redraw, from inside a `Timer` callback. Naming the import is what makes the coupling
#: visible: change the port's cap and this follows, rather than silently disagreeing with it.
MAXIMUM_CONTINUATION_ROWS = -(-MAXIMUM_DETAIL_CHARACTERS // _MINIMUM_CONTINUATION_ROOM) + 1


def _elide(text: str, width: int | None = DETAIL_WIDTH) -> str:
    """One line, cut at `width`, with an ellipsis when it was cut.

    Cut rather than wrapped, and that is the change. A wrapped detail is what the `Static`
    did: one 400-character answer became six lines and pushed every other observation out of
    a pane that holds twenty. One observation is one row.
    """
    collapsed = " ".join(text.split())
    if width is None or len(collapsed) <= width:
        return collapsed
    return f"{collapsed[: max(1, width - 1)]}…"


def _feed_detail(activity: AgentActivity) -> str | None:
    """What a row says after the session's name: the agent's words, behind a pause's own line."""
    if activity.kind is not ActivityKind.PAUSED:
        return activity.detail
    line = paused_line(activity.background)
    return f"{line} — {activity.detail}" if activity.detail else line


def feed_rows(
    activities: tuple[AgentActivity, ...],
    names: dict[str, tuple[str, int]] | None = None,
    *,
    limit: int = _FEED_LIMIT,
    opened: str | None = None,
    width: int | None = None,
    opens_sessions: bool = False,
) -> list[tuple[str, Content, bool]]:
    """One `(key, row, disabled)` per observation, newest first, bounded.

    `glyph  kind  identity #n — detail  age`: the glyph and kind word in the kind's colour, the
    identity and detail taking the slack and ellipsised, the age against the right edge, muted.
    A row older than a day is muted whole (`rows.FEED_HISTORY_AGE`). The identity is the
    session's compact name when `names` knows it and the bare session id when it does not.

    **The identity leads the flexible cell, and that is a correction rather than a preference.**
    It led with the age until the Stage 2 gate evaluator measured the dashboard: that region is
    `2fr` of a `3fr/2fr` split, so at this project's own 100-column baseline it has about 36
    usable columns, and eleven of them went to a timestamp, cutting the row before the sequence
    and the kind. The age now sits in its own short column at the end, where it is the thing
    that shrinks; the identity is what the row is *for*.

    **The fallback is a feature, not a guard.** A notification outlives the session it is
    about -- that is what a durable feed is for -- so a row whose session has since been
    reconciled away must still say which one it was. Rendering an empty identity there would
    turn "needs answer" back into the thing this row exists to stop being: a line about nobody.

    `width` is the pane's own, measured at draw time, and lays the columns out; `None` -- a
    pane not yet laid out -- joins them without padding, which is the same fallback the
    continuation rows make.
    """
    names = names or {}
    rows: list[tuple[str, Content, bool]] = []
    shown = activities[:limit]
    ages = [age_short(activity.observed_at) for activity in shown]
    #: How many rows already carry each composite key. `feed_key` is
    #: session + kind + observed_at, and nothing in the store makes that unique: the only
    #: unique column on `agent_activity` is `activity_id`, which `activity_store` discards
    #: before an `AgentActivity` is built. Two hooks firing in the same microsecond for one
    #: session is a collision this project already treats as real -- `activity_spool` carries
    #: `_MAXIMUM_NAME_ATTEMPTS` for exactly it -- and `OptionList.add_options` answers a
    #: repeated id with `DuplicateID`, from inside a `Timer` callback, which exits the app.
    #:
    #: The ordinal is appended in iteration order, so it is stable across reloads for as long
    #: as the feed's own order is (observed_at desc, activity_id desc) -- which is what keeps
    #: the cursor on its row. A uniquifier that reshuffled would have traded a crash for the
    #: defect Task 2.1's composite key exists to prevent.
    seen: dict[str, int] = {}
    for activity, age_text in zip(shown, ages, strict=True):
        words = kind_words(activity)
        named = names.get(str(activity.session_id))
        identity, sequence = named if named is not None else (str(activity.session_id), None)
        # `_elide` caps the *detail* so one verbose agent cannot crowd out the identity that
        # makes the row readable at all. Cutting the line to the *pane* is done by `columns`
        # at the measured width and, when there is none yet, by `text-wrap: nowrap;
        # text-overflow: ellipsis` in both surfaces' DEFAULT_CSS -- which is what survives a
        # resize between two draws.
        # The agent's own words, and -- separately -- the class of thing it is waiting on.
        # Two arguments rather than one slot: the row draws them differently, because one is a
        # sentence an agent wrote and the other is a phrase this surface chose (DEC-067's
        # conflation argument, at a presentation slot instead of a port field).
        #
        # `_ask_words` is keyed on `AskClass` and drops an `INFERRED` observation's ask
        # entirely, so neither a token nobody has measured nor a guess the watcher never read
        # can reach the owner's pane.
        said = _feed_detail(activity)
        detail = _elide(said) if said else None
        # The class only when the words are absent. This briefly read `_ask_words(activity)`
        # unconditionally (2026-09-19, with DEC-098), on the argument that the class and the
        # command say different things. They do -- but not differently enough to spend a line
        # on both: the owner read the result as redundant, and the row already carries `needs
        # answer` in its own column. `feed_row_content` states the rule.
        ask_words = _ask_words(activity) if not said else None
        key = feed_key(activity)
        occurrence = seen.get(key, 0)
        seen[key] = occurrence + 1
        if occurrence:
            key = f"{key}:{occurrence}"
        draw = partial(
            feed_row_content,
            activity.kind,
            words,
            identity,
            sequence,
            detail,
            activity.observed_at,
            age_text,
            width=max(1, width - 2) if width and opens_sessions else width,
            kind_width=FEED_KIND_WIDTH,
            age_width=FEED_AGE_WIDTH,
            inferred=activity.confidence is ActivityConfidence.INFERRED,
        )
        row = draw(ask_words=ask_words)
        # What the agent waits for is the news of such a row, and nothing else on it says it. Where
        # the pane is too narrow for it beside the session, it goes on a line of its own (BL-232).
        wrapped = f"{words} {ask_words}" if ask_words and ask_words not in row.plain else None
        if wrapped:
            row = draw()
        if opens_sessions:
            disclosure = Content("  ")
            if activity.detail:
                disclosure = Content("▾ " if opened == key else "▸ ").stylize(
                    Style.from_meta({"expand_notification": key})
                )
            row = disclosure + row
        rows.append((key, row, False))
        if wrapped:
            rows.extend(_continuation_rows(key, wrapped, width))
        if opened == key and said and activity.detail:
            rows.extend(_continuation_rows(key, said, width))
    return rows


def _continuation_rows(key: str, detail: str, width: int | None) -> list[tuple[str, Content, bool]]:
    """The open row's full detail, wrapped, as rows the cursor cannot land on.

    **Wrapped here in Python rather than by the widget**, because the pane declares
    `text-wrap: nowrap` -- which is what makes one observation one row, and is not something
    to switch off for a subset of rows in a list that has one style. So the wrapping the
    collapsed row must never do is done explicitly for the rows that exist to show everything.

    Every row is `disabled`: they render and scroll, and `OptionList.action_select` refuses to
    post `OptionSelected` for a disabled option, so the cursor cannot come to rest on a
    fragment of a sentence and answer Enter with nothing (DEC-007's resting-cursor rule).

    Indented by two, so a continuation reads as belonging to the row above it rather than as
    another observation. `width` is the pane's own, measured at draw time; a pane that has not
    been laid out falls back to `DETAIL_WIDTH`, which is the collapsed row's bound and so is
    never narrower than what the owner was already reading.
    """
    room = max(_MINIMUM_CONTINUATION_ROOM, (width or DETAIL_WIDTH) - _CONTINUATION_INDENT)
    lines = textwrap.wrap(" ".join(detail.split()), room) or [""]
    if len(lines) > MAXIMUM_CONTINUATION_ROWS:
        # Cut, and *said* to be cut. A detail this long is already outside what the port
        # promises, so the honest render is the part that fits plus a mark that there was
        # more -- not a silent truncation, and not a pane full of one observation.
        lines = [*lines[: MAXIMUM_CONTINUATION_ROWS - 1], "…"]
    return [
        (
            f"{key}:detail:{index}",
            Content.assemble((f"{' ' * _CONTINUATION_INDENT}{line}", MUTED)),
            True,
        )
        for index, line in enumerate(lines)
    ]


class FeedNews:
    """Whether the head of a read is news the owner has not been told, or history.

    The first read is history whatever it holds — it renders (or primes an empty pane)
    without flashing. Everything after a primed read that moves the head is news, including
    the first row a fresh database ever gains.
    """

    def __init__(self) -> None:
        self._head: tuple[str, str, object] | None = None
        self._primed = False

    def is_news(self, activities: tuple[AgentActivity, ...]) -> bool:
        """Whether `arrived` would call this read news, without priming or moving the head.

        Asked before the pane is drawn, because news changes the draw: the open row collapses
        and the cursor goes to the new one. `arrived` still records it, after a successful draw.
        """
        if not activities or not self._primed:
            return False
        newest = activities[0]
        return (newest.session_id, newest.kind.value, newest.observed_at) != self._head

    def arrived(self, activities: tuple[AgentActivity, ...]) -> AgentActivity | None:
        """The newest observation if it is news, else None; priming either way."""
        if not activities:
            self._primed = True
            return None
        newest = activities[0]
        head = (newest.session_id, newest.kind.value, newest.observed_at)
        arrived = self._primed and head != self._head
        self._head = head
        self._primed = True
        return newest if arrived else None


def _same_prompt(drawn: object, line: Content) -> bool:
    """Whether a drawn prompt already reads `line`, styles included.

    `Content.__eq__` compares the text alone, so a row that only changed colour -- one ageing
    past `rows.FEED_HISTORY_AGE` and turning muted -- would compare equal and never repaint.
    """
    return (
        isinstance(drawn, Content)
        and drawn.plain == line.plain
        and list(drawn.spans) == list(line.spans)
    )


class SessionFeedList(OptionList):
    """Enter or click opens the session. Space or the disclosure expands its notification."""

    BINDINGS = [Binding("space", "expand", "Expand notification", show=False)]
    _pressed_key: str | None = None

    class Expand(OptionList.OptionMessage):
        pass

    def action_expand(self) -> None:
        if self.highlighted is not None:
            option = self.get_option_at_index(self.highlighted)
            if not option.disabled:
                self.post_message(self.Expand(self, option, self.highlighted))

    def on_mouse_down(self, event: events.MouseDown) -> None:
        index = event.style.meta.get("option")
        self._pressed_key = (
            self.get_option_at_index(index).id
            if index is not None and index < self.option_count
            else None
        )

    async def _on_click(self, event: events.Click) -> None:
        event.prevent_default()
        index = event.style.meta.get("option")
        if event.button != 1 or index is None or index >= self.option_count:
            return
        option = self.get_option_at_index(index)
        if option.disabled or self._pressed_key != option.id:
            return
        self.highlighted = index
        if event.style.meta.get("expand_notification") == option.id:
            self.action_expand()
        else:
            self.action_select()


class FeedRegion:
    """Renders the durable feed into this screen's `#feed-pane`, and flashes only on news.

    A mixin rather than a base class because its two users differ in what else they are: the
    dashboard is the projects position with regions bolted on, and the feed pane is nothing
    but this. What they must not differ in is the rendering, which is why it lives here.
    """

    #: Per instance, created on first use so neither user has to remember an `__init__` call.
    _feed_news: FeedNews | None = None

    #: Which notification is open, or None. **At most one**, and the pane's size is the whole
    #: argument: the dashboard's feed region is a third of one column, so two rows open at once
    #: leaves nothing left to scan -- the opposite of what a glanceable feed is for.
    #:
    #: A class attribute *assigned* on the instance, exactly like `_feed_news` above and for
    #: the same reason: neither user has to remember an `__init__` call, and the assignment is
    #: what keeps it per instance. Mutating a shared default in place would make the console's
    #: feed pane and the dashboard's region share an open row across two processes' worth of
    #: state, which is the trap that comment already exists to have avoided once.
    opened_notification: str | None = None

    #: The last successful read and the names it was drawn with, so a resize can lay the
    #: columns out again without a read. Assigned on the instance for the reason the two
    #: attributes above are.
    _feed_drawn: tuple[tuple[AgentActivity, ...], dict[str, tuple[str, int]]] | None = None

    def feed_list(self) -> OptionList:
        interactive = (
            self.services.open_in_console is not None
            and self.services.console_focus_session is not None
        )
        widget = SessionFeedList if interactive else OptionList
        pane = widget(
            Option(NO_NOTIFICATIONS, id=_EMPTY_FEED_ROW, disabled=True),
            id="feed-pane",
            markup=False,
        )
        pane.border_title = (
            "Feed[$text-muted] · enter opens · space expands · ~ guessed[/]"
            if interactive
            else FEED_TITLE
        )
        return pane

    def redraw_feed(self) -> None:
        """Lay the last-read rows out again at the pane's current width; nothing is re-read."""
        if self._feed_drawn is None:
            return
        found = self.query("#feed-pane")
        if not found:
            return
        pane = found.first(OptionList)
        activities, names = self._feed_drawn
        measured = row_width(pane)
        try:
            self._draw_feed(
                pane,
                feed_rows(
                    activities,
                    names,
                    opened=self.opened_notification,
                    width=measured if measured > 0 else None,
                    opens_sessions=isinstance(pane, SessionFeedList),
                ),
            )
        except Exception:
            _LOG.exception("the notifications feed could not be redrawn")

    async def _session_names(self) -> dict[str, tuple[str, int]]:
        """`{session_id: (identity, sequence)}` for every session the store still holds.

        Three deliberate choices, each of which the obvious alternative gets wrong.

        **`list_sessions()` raw, not `listed_sessions()`.** The latter pairs the read with a
        readiness refresh *and* filters to what a list should show, which is exactly ENDED
        removed (DEC-017). A notification outlives its session by design -- that is what a
        durable feed is for -- so the record needed to name a row is routinely one the
        sessions list has correctly stopped showing. Filtering here would break naming on the
        observations most worth reading: the ones about work that finished.

        **No `refresh_readiness`.** It rescans every record and runs a tmux capture per FAILED
        or UNTRUSTED session. This pane repaints every ten seconds on two surfaces, so naming
        rows through the readiness pass would put a periodic tmux workload behind a pane whose
        whole job is to be glanced at. The feed reads; it does not probe.

        **A failure returns an empty index rather than propagating.** The rows then render
        their session-id fallback, which is the same contract the activity read above already
        has: what is drawn is stale, not wrong, and a background read having a bad moment must
        never break the position or empty the pane.
        """
        try:
            records = await self.tui.raw_sessions()
        except Exception:
            # Guarded whole, not merely at the read: an index this could not build is a row
            # that renders its session-id fallback, which is a worse row and a working pane.
            _LOG.exception("the feed could not read sessions to name its rows")
            return {}
        return {str(record.session_id): _glance_identity(record) for record in records}

    async def choose(self, key: str) -> None:
        if not key.startswith(NOTIFICATION_PREFIX):
            await super().choose(key)
            return
        opener = self.services.open_in_console
        focus = self.services.console_focus_session
        if opener is None or focus is None:
            self._toggle_detail(key)
            return
        value = key.removeprefix(NOTIFICATION_PREFIX).partition(":")[0]
        try:
            session = SessionId.parse(value)
            if await self.tui.current_record(value) is None:
                self.opened_notification = key
                self.redraw_feed()
                self.announce(
                    "This session has ended or is no longer available.", severity="warning"
                )
                return
            refused = await opener(value)
            if refused:
                self.announce(refused, severity="warning")
            elif not await focus(session):
                self.announce("The displayed session changed before it could be focused.")
        except Exception as error:
            self.announce(f"Could not open this session: {error}")

    def on_session_feed_list_expand(self, event: SessionFeedList.Expand) -> None:
        key = event.option_id
        if key and not self.tui.busy and event.option in event.option_list.options:
            self._toggle_detail(key)

    def _toggle_detail(self, key: str) -> None:
        self.opened_notification = None if self.opened_notification == key else key
        self.redraw_feed()

    @staticmethod
    def _draw_feed(pane: OptionList, rows: list[tuple[str, Content, bool]]) -> None:
        """Refill the pane, leaving the cursor on the observation it was on.

        By *key*, never by index. This pane repaints on a 10-second interval and the feed
        grows at the head, so every row the owner was reading shifts down whenever any agent
        reports -- restoring by index would hand them a different notification each tick,
        which is the same defect `SessionsScreen._draw_listing` restores by key to avoid.

        In the console, a browsed row that disappears clears the cursor. Enter can open a
        session, so moving it to another observation requires a deliberate choice.

        **Nothing new, nothing touched** (0.46.0). `clear_options()` zeroes the scroll, and this
        ran on a ten-second timer and on every store change, so a pane the owner had scrolled
        jumped back to the cursor each tick. When the rows are the same rows in the same order,
        only a prompt whose text changed (an age ticking over) is replaced, in place -- the same
        `Option` objects stay (DEC-069), and with them the scroll and the cursor. A real change
        rebuilds and puts the scroll back where it was.
        """
        keys = [key for key, _line, _disabled in rows]
        drawn = pane.options
        if [option.id for option in drawn] == keys and all(
            option.disabled == disabled for option, (_key, _line, disabled) in zip(drawn, rows)
        ):
            for index, (option, (_key, line, _disabled)) in enumerate(zip(drawn, rows)):
                if not _same_prompt(option.prompt, line):
                    pane.replace_option_prompt_at_index(index, line)
            return
        held_id = held_option_id(pane)
        populated = any(not option.disabled for option in drawn)
        scrolled = pane.scroll_y
        # Built before the pane is cleared, so a failure here leaves the drawn rows standing.
        # `clear_options()` first would have emptied the pane and *then* raised, which is a
        # blank pane rather than a stale one -- and `_reload_feed`'s docstring promises the
        # latter. The gate evaluator caught the gap: the test pinning that promise
        # monkeypatches `feed_rows`, which raises before this method is entered, so it never
        # exercised the window between the clear and the refill.
        options = [Option(line, id=key, disabled=disabled) for key, line, disabled in rows]
        pane.clear_options()
        pane.add_options(options)
        restore_highlight_by_id(
            pane,
            held_id,
            keys,
            when_gone="none" if isinstance(pane, SessionFeedList) else "first",
            was_populated=populated,
        )
        pane.scroll_to(y=scrolled, animate=False, immediate=True)

    async def _reload_feed(self) -> None:
        """Render the newest observations, or the placeholder — never an exception.

        A failed read leaves what is drawn alone: the rows already on screen are stale, not
        wrong, and a background read having a bad moment must never break the position.
        """
        if self._feed_news is None:
            self._feed_news = FeedNews()
        reader = self.services.backend.activity_feed
        pane = self.query_one("#feed-pane", OptionList)
        if reader is None:
            return
        try:
            activities = await reader()
        except Exception:
            _LOG.exception("the notifications feed could not be read")
            return
        if not activities:
            self._feed_drawn = None
            pane.clear_options()
            # Nothing left to have open. Cleared for symmetry with the aged-out case, which
            # drops an expansion whose row has gone: leaving it set is a state that describes
            # a row the pane is no longer drawing, and it would reopen on its own if that key
            # ever came back.
            self.opened_notification = None
            # DEC-009's answer, as a row rather than a paragraph -- and disabled, so the
            # cursor cannot come to rest on a sentence and answer Enter with nothing.
            pane.add_option(Option(NO_NOTIFICATIONS, id=_EMPTY_FEED_ROW, disabled=True))
            self._feed_news.arrived(activities)
            return
        # Follow new arrivals except while the owner is choosing a session in the Feed.
        news = self._feed_news.is_news(activities)
        try:
            # The pane's own width, for wrapping an expanded detail. Reported as 0 before the
            # first layout, which `_continuation_rows` falls back on -- and an expansion only
            # ever happens on a keypress, by which time the pane has certainly been laid out.
            measured = row_width(pane)
            names = await self._session_names()
            if news and isinstance(pane, SessionFeedList) and pane.has_focus:
                # Each console pane runs its own Textual app. Local widget focus alone
                # cannot tell whether tmux is currently sending keys to this pane.
                focused = self.services.console_pane_focused
                try:
                    news = focused is not None and not await focused()
                except Exception:
                    news = False
            opened = None if news else self.opened_notification
            rows = feed_rows(
                activities,
                names,
                opened=opened,
                width=measured if measured > 0 else None,
                opens_sessions=isinstance(pane, SessionFeedList),
            )
            if opened not in {key for key, _line, _disabled in rows}:
                # Its row has left the window. Leaving the key set would describe a row the
                # pane is not drawing, and it would reopen by itself if that key came back.
                opened = None
            self._draw_feed(pane, rows)
            self.opened_notification = opened
            if news:
                pane.highlighted = 0
                pane.scroll_to(y=0, animate=False, immediate=True)
            self._feed_drawn = (activities, names)
        except Exception:
            # The docstring above promises "never an exception" for the *method*, and only
            # the read was guarded -- so the naming join and the option rebuild could both
            # propagate out of a `Timer` callback, where `App._handle_exception` exits the
            # app. Same failure class `SessionsScreen._draw_listing` records having been
            # fixed once already, in a path written after it.
            _LOG.exception("the notifications feed could not be drawn")
            return

        newest = self._feed_news.arrived(activities)
        flash = self.services.console_flash
        if newest is not None and flash is not None:
            try:
                await flash(flash_words(newest))
            except Exception:
                _LOG.exception("the status flash failed; the feed row is the record")


class FeedScreen(FeedRegion, ChoiceScreen):
    """The console's right-bottom pane: the feed and nothing else.

    A `ChoiceScreen` because that is what carries this surface's chrome — the status region,
    the never-empty stack guarantee, `check_action`, the breadcrumb. Its choice list is
    composed and hidden: the machinery in `ChoiceScreen` queries `#filter`, `#choices` and
    `#output` by id and must find exactly what it expects, and a feed is not a list of
    choices.
    """

    #: This pane can be empty, and says so in its own words rather than through the choice
    #: list it does not use (DEC-009).
    empty_state = NO_NOTIFICATIONS

    position = "FEED"
    can_refresh = True
    crumb = "Notifications"
    status = "What the agents on this host were last observed doing."
    read_failure_route = "Ctrl+R re-reads this screen."

    #: The same cadence the sessions pane keeps: one glance-level surface, one interval.
    _FEED_AUTO_REFRESH = 10.0

    frames_body_on_console = True
    framed_list = "#feed-pane"

    DEFAULT_CSS = """
    FeedScreen #filter { display: none; }
    FeedScreen #choices { display: none; }
    /* A round `$secondary` border, like the other three console panes (the facelift). It
       used to inherit `OptionList`'s own tall border by leaving this unset. `text-wrap` and
       `text-overflow` are load-bearing: they are the whole of one-observation-one-row. */
    FeedScreen #feed-pane {
        height: 1fr; border: round $secondary; text-wrap: nowrap; text-overflow: ellipsis;
        scrollbar-gutter: stable;
    }
    """

    def __init__(self) -> None:
        super().__init__()
        self._timer = None

    def compose(self) -> ComposeResult:
        """The base body with the feed in place of the list; same ids, no app chrome.

        **No `Header` and no `Footer`, which every other position composes.** Both are
        `ChoiceScreen`'s, inherited with the machinery this screen subclasses it for, and on a
        pane that never navigates they draw two fixed lines: the header renders `crumb`, a
        class constant here, over a title the pane beside it also shows -- and the list's own
        border already says "Notifications — enter expands". The footer advertised `ctrl+q`
        and `ctrl+r`; both still work, because they are the app's bindings and nothing here
        unbinds them, and the one that matters is the one the status line already names when a
        read fails.

        Two rows of a pane that holds one observation per row, which is what they cost.
        """
        with Vertical(id="body"):
            yield Static(
                self.status, id="status", classes=status_classes(self.status), markup=False
            )
            yield Static("", id="hint", classes="-empty", markup=False)
            yield Input(placeholder="", id="filter")
            yield OptionList(id="choices", markup=False)
            # Seeded with its empty state at compose time, not left blank. `_reload_feed`
            # returns early when the capability is absent or the read raises, and a
            # `Static` used to carry this sentence as its initial content -- so an
            # unseeded list would answer both of those with an empty box instead of the
            # sentence DEC-009 requires this pane to declare.
            yield self.feed_list()
            with VerticalScroll(id="output-pane"):
                yield TextArea(
                    "", id="output", read_only=True, soft_wrap=True, highlight_cursor_line=False
                )

    def on_resize(self) -> None:
        self.redraw_feed()

    async def populate(self) -> None:
        self.hide_entry()
        await self._reload_feed()
        # The keys are for the list, so the list takes them. `hide_entry` hides `#filter` and
        # `#choices` -- both composed only because `ChoiceScreen`'s machinery queries them by
        # id -- but hiding a widget does not move the focus off it, so the keyboard sat on a
        # `display: none` Input and Down did nothing until the owner pressed Tab. On a pane
        # whose entire content is one scrollable list, that is the scrolling this stage added
        # being one undiscoverable keystroke away.
        #
        # Here and not in `FeedRegion`: the dashboard shares the render and must *not* share
        # this, because there the filter legitimately owns the keyboard for typing a project
        # filter and the feed is three Tabs away by design. Both halves are pinned by tests.
        self.query_one("#feed-pane", OptionList).focus()
        if self._timer is None:
            self._timer = self.set_interval(self._FEED_AUTO_REFRESH, self._auto_reload)
            # The ages keep time between reads; `redraw_feed` replaces only a changed prompt.
            self.set_interval(AGE_TICK_SECONDS, self._tick_ages)

    async def on_reveal(self) -> None:
        await self._reload_feed()

    async def refresh_contents(self) -> None:
        """Ctrl+R re-reads the table, which is the whole of what this position shows."""
        await self._reload_feed()

    def on_screen_suspend(self) -> None:
        if self._timer is not None:
            self._timer.pause()

    def on_screen_resume(self) -> None:
        if self._timer is not None:
            self._timer.resume()

    def _tick_ages(self) -> None:
        if self.showing:
            self.redraw_feed()

    async def _auto_reload(self) -> None:
        if not self.showing or self.tui.busy:
            return
        await self._reload_feed()
