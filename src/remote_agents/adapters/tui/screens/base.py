"""The body every choice screen renders, and the one fill path all of them share.

This is where `RemoteAgentsTui._fill` moved. Keeping a single choke point is not tidiness:
`show_choices` deduplicates row keys, and the Sub-plan 1 handoff records why that guard has
to live on the shared path rather than at the one call site that needs it today — a screen
fed by an external source must not be able to reintroduce the crash by forgetting a guard.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import AsyncIterator, Sequence
from typing import TYPE_CHECKING, ClassVar, Literal, cast

from textual.app import ComposeResult, ScreenStackError
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.content import Content
from textual.css.query import NoMatches
from textual.notifications import SeverityLevel
from textual.screen import Screen
from textual.validation import ValidationResult, Validator
from textual.widget import Widget
from textual.widgets import Footer, Header, Input, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from remote_agents.adapters.tui.keys import BAR_KEYS, name_refresh_key
from remote_agents.adapters.tui.model import _BACK, _EMPTY
from remote_agents.adapters.tui.screens.confirm import ForceConfirmModal
from remote_agents.application.session_actions import (
    ACTION_LABELS,
    FORCE,
    available_actions,
    explain_state,
)

if TYPE_CHECKING:
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext

    # Imported for the annotation only. `RowStopAction` lives in `screens/sessions.py`, which
    # imports this module, so a runtime import would be a cycle. Textual dispatches a message to
    # `on_<snake_case_class_name>` off the message class itself, never off the annotation, so
    # the handler below works with the name unresolved at runtime.
    from remote_agents.adapters.tui.screens.sessions import RowStopAction

_LOG = logging.getLogger(__name__)

#: The three app bindings that leave the current flow entirely — each unwinds the stack to the
#: resting position, which is what makes them able to discard a half-typed value.
_FLOW_JUMPS = frozenset({"add_project", "sessions", "resume"})

#: The set withheld while the position holds work the owner has not finished. The three jumps,
#: plus Settings.
#:
#: **Settings is in this set for a different reason from the three, and the difference is worth
#: stating rather than letting the shared name imply it.** A jump unwinds the stack, so pressing
#: one mid-commitment *discards* the work -- that is the harm the rule below exists to prevent.
#: Settings does not: it pushes a detour and escape comes back with the typed value intact, so
#: nothing would be lost. It is withheld anyway because a commitment screen is a position the
#: surface has asked the owner to finish, and offering a way off it is the same class of
#: surprise one step quieter -- the rule DEC-052/DEC-062 already apply to the keys that may
#: carry an unconfirmed stop. `None` rather than `False` for both, so the key stays drawn and
#: greyed rather than vanishing as the owner types.
_WITHHELD_WHILE_COMMITTED = _FLOW_JUMPS | {"settings"}

#: The four list-movement actions `ChoiceScreen.BINDINGS` declares, by name.
_LIST_KEY_ACTIONS = frozenset({"list_down", "list_up", "list_first", "list_last"})

#: What a screen declares as its `empty_state` when it cannot legitimately be empty — its rows
#: are fixed by construction, so "no rows" would be a bug rather than a state to describe.
#:
#: A sentinel rather than `None`, because the two answers have to be distinguishable: `None`
#: means *this screen has not been asked yet*, which is what `test_empty_states.py` fails a
#: newly added screen on. Left as a plain `None` default, a sixteenth screen would inherit
#: silence and the exhaustiveness check would pass over it.
NEVER_EMPTY = "\x00never-empty"
#: What the key of a row that is a heading starts with. It is drawn disabled, so the cursor steps
#: over it and a press on it is no press.
HEADING = "\x00heading:"

#: How often a pane re-renders the ages it drew, from what it last read. An age under a minute
#: reads in seconds (BL-149), and the panes re-read their sources once a minute (the feed every
#: ten seconds), so an age rendered only at the read stood still on screen while it grew wrong:
#: `read 8s ago` for a whole minute. The tick reads nothing, and a pane redraws on it only when an
#: age's words changed.
AGE_TICK_SECONDS = 1.0


def held_option_id(pane: OptionList) -> str | None:
    """Which row the cursor is on right now, or None if it is on nothing.

    Three call sites had this same five-line expression -- `SessionsScreen._draw_listing`,
    `DashboardScreen._reload_sessions_pane` and `FeedRegion._draw_feed` -- each with its own
    bounds check spelled a slightly different way, and each docstring citing the others'
    reasoning by name rather than sharing their code. That is the shape BL-031 records and
    that `test_no_adapter_redefines_the_row_or_the_area_predicate` sweeps for: copies that
    agree on the day they are written with nothing keeping them agreeing.

    The bounds check is the part worth having once. `highlighted` can outlive the row it
    names -- a background reload shortens the list under a cursor that was near the end --
    so reading `get_option_at_index` without it raises on exactly the tick the restore exists
    to survive.
    """
    held = pane.highlighted
    if held is None or held >= pane.option_count:
        return None
    return pane.get_option_at_index(held).id


def restore_highlight_by_id(
    pane: OptionList,
    held_id: str | None,
    keys: Sequence[str],
    *,
    when_gone: Literal["first", "none"] = "first",
    was_populated: bool = True,
) -> None:
    """Put the cursor back on the row it was on, and answer for the row that has gone.

    By key and never by index, because **rows are inserted and removed** and the index the
    owner was on therefore names a different thing after any reload. That is the whole of the
    justification. An earlier version of this said "these lists put the newest row first and
    grow at the head", which is true of the feed and false of the sessions list — that one is
    insertion-ordered and grows at the tail (`SessionStore.list`, `ORDER BY rowid`). A reason
    that holds for one caller and not the other is worse than none: it invites the next reader
    to conclude the helper does not apply to their list.

    `when_gone` is what the two callers actually disagree about, and it is a parameter rather
    than a policy because both answers are correct for their own position.

    - `"first"` — the feed. A row ages out of a notification list on its own schedule and the
      pane binds nothing destructive, so a cursor that must always rest somewhere
      non-mutating (DEC-007) is satisfied by row 0.
    - `"none"` — both sessions positions. Row 0 of a list that just lost a row is a *different
      session*, silently, on a ten-second timer nobody pressed. DEC-052 named that as its
      central hazard and DEC-062 closed it for the pane, where `s` and `c` end a session with
      no confirmation. The dashboard binds no stop keys — its blast radius is `d` opening the
      wrong detail — and takes the same answer anyway, so that the one code path publishing
      the console-wide selection cannot disagree with itself about where the cursor is.

      That last clause is the actual justification, and it is stated because an earlier version
      of this docstring borrowed DEC-062's rejected alternative 3 ("both positions, never one")
      instead. That alternative reasons from `SessionsScreen` and `SessionsPaneScreen` carrying
      *the same keys from the same list*; the dashboard's pane is a third position carrying
      neither, so the argument does not transfer and citing it made the extension look already
      decided when it is a new decision.

    DEC-007 is honoured by `"none"` rather than traded away. Its rule is that a *resting*
    cursor is never on something that mutates, and no cursor at all satisfies that strictly:
    every row key returns early on a `None` highlight, and one arrow press brings the cursor
    back — the owner choosing a row again being exactly the deliberate act the vanished one
    can no longer stand in for.

    `was_populated` is the question `held_id` alone cannot answer, and getting it wrong is a
    measured defect rather than a hypothetical: a pane being filled for the **first** time has
    no held row either, and reading that as "the row has gone" left the dashboard's sessions
    pane with no cursor at all from mount — caught by five committed snapshots. Nothing was
    lost there, because nothing had been chosen yet, and a pane advertising "enter opens" with
    no highlighted row makes its keys silent no-ops until an arrow press.

    It is also what makes `"none"` survive the next tick. Once a vanished row has cleared the
    cursor, the following reload reads `held_id` as `None` again — so without this flag the
    mitigation would undo itself ten seconds later, on the very timer it exists to defend
    against. A populated pane with no held row is a cursor deliberately resting on nothing;
    an unpopulated one is a screen that has not drawn yet.

    **What "populated" must not be measured as, and why the caller decides it.** An empty
    listing draws a *disabled placeholder* row, so `option_count > 0` calls an empty pane
    populated — and the owner's first real session then arrives with the placeholder's
    departure read as their own row vanishing, leaving no cursor at all. The caller therefore
    counts **enabled** rows (`dashboard.py`), because only the caller knows which of its rows
    are real.

    **The two sessions positions genuinely differ here, and this is the place to say so.** The
    dashboard pane rests the owner's first session on row 0; `SessionsScreen` reaches
    `show_choices`'s own empty-state substitution and comes out resting on nothing. Measured,
    on this tree. That divergence is pre-existing on the `SessionsScreen` side and is not this
    helper's to reconcile — it errs safe there, since that position is the one where `s` and
    `c` end a session with no confirmation. Pinned from the dashboard side by
    `test_the_first_real_session_on_an_empty_pane_gets_a_cursor`.
    """
    if not keys:
        return
    if held_id in keys:
        target = keys.index(held_id)
    elif when_gone == "none" and was_populated:
        pane.highlighted = None
        return
    else:
        target = 0
    # Never onto a disabled row. Textual's own guards do not cover this path: `validate_
    # highlighted` only clamps to bounds, and `watch_highlighted` merely skips the scroll and
    # the `OptionHighlighted` post for a disabled index -- neither refuses to *set* it. So a
    # direct assignment can park the cursor on a row that cannot be selected, cannot be
    # scrolled to, and fires no highlight event: stranded, and invisible to a snapshot.
    #
    # Not currently reachable -- an expanded feed's continuation ids cannot collide with a row
    # key -- but that safety is an emergent property of three modules' constraints agreeing
    # (session ids forbid colons, the kind vocabulary is a closed enum, timestamps contain no
    # "detail"), asserted nowhere. This function's own contract is that the cursor rests
    # somewhere non-mutating, so it is enforced here rather than left to those three.
    if _is_disabled(pane, target):
        target = next(
            (index for index in range(len(keys)) if not _is_disabled(pane, index)), target
        )
    pane.highlighted = target


def _is_disabled(pane: OptionList, index: int) -> bool:
    return index < pane.option_count and pane.get_option_at_index(index).disabled


def _is_from_a_replaced_fill(event: OptionList.OptionSelected) -> bool:
    """Whether this selection names a row the list is no longer showing.

    Identity, not equality, and not the key alone. `show_choices` clears and refills, building
    fresh `Option` objects every time, so a row that is "still there" after a re-render is a
    *different object* with the same id. Comparing ids would therefore accept a selection
    queued against the previous fill; comparing objects is what distinguishes "this row" from
    "a row that looks like it".

    Answers `False` when the list cannot be consulted at all, which is the permissive
    direction on purpose: this guard exists to drop a stale selection, and a screen whose list
    has gone has bigger problems than an extra dispatch — every caller downstream re-checks
    what it acts on anyway (DEC-007).
    """
    from textual.widgets.option_list import OptionDoesNotExist

    key = event.option_id
    if key is None:
        return False
    try:
        return event.option_list.get_option(key) is not event.option
    except OptionDoesNotExist:
        # The row is gone outright — the clearest case of a fill that has been replaced.
        return True


#: Every function key the tmux bar draws, F11 included; the hint row leaves these to the bar.
_FUNCTION_KEYS = frozenset(entry.key for entry in BAR_KEYS)


def status_classes(status: str) -> str:
    """The status region's classes at compose time: hidden while it has nothing to say."""
    return "" if status else "-empty"


def row_width(listing: Widget) -> int:
    """The cells a row may use in *listing*: its content width, less its options' own padding.

    A framed console pane moves the list's padding onto each option, so the cursor row's
    highlight runs border to border with its text still one cell in (the handoff's
    `margin 0 -1`). Rows laid out to the bare content width would then overrun by that padding.
    """
    padding = listing.get_component_styles("option-list--option").padding
    return max(listing.scrollable_content_region.width - padding.width, 0)


def footer_key_words(screen: Screen[object]) -> str:
    """The keys a Textual Footer would draw on *screen*, less the function keys, as one line.

    Read from `active_bindings` exactly as `Footer.compose` reads it: a refused action is
    absent, a shown binding is listed once per action, and the command palette entry is added
    though its binding is not shown. The function keys are the tmux bar's (DEC-105).
    """
    app = screen.app
    active = screen.active_bindings
    seen: set[str] = set()
    words: list[str] = []
    for _node, binding, _enabled, _tooltip in active.values():
        if not binding.show or binding.key in _FUNCTION_KEYS or binding.action in seen:
            continue
        seen.add(binding.action)
        words.append(f"{app.get_key_display(binding)} {binding.description}")
    palette = active.get(app.COMMAND_PALETTE_BINDING) if app.ENABLE_COMMAND_PALETTE else None
    if palette is not None and palette.binding.action not in seen:
        words.append(f"{app.get_key_display(palette.binding)} {palette.binding.description}")
    return " · ".join(words)


class PagedRows(OptionList):
    """A list in which a row taller than the list is read to its end before it is left.

    `OptionList` moves from row to row, so the lines between the first and the last screen of a
    long question were passed over. Here Down shows the next page of such a row until its end is
    on screen, and only then moves on; Up does the same backwards. A row that fits is left with
    one press, as before. j and k come through these same actions, and the page keys turn the
    pages of a tall row too.
    """

    def _turn(self, direction: Literal[-1, 1]) -> bool:
        """Show the next page of the highlighted row that way, or False if it has none."""
        place = self._tall_row()
        if place is None:
            return False
        first, last = place
        at = self.scroll_offset.y
        if at >= last if direction > 0 else at <= first:
            return False
        # One line of the page before stays, so the reader keeps the place.
        step = max(1, self.scrollable_content_region.height - 1)
        self._show_line(min(max(at + direction * step, first), last))
        return True

    def _tall_row(self) -> tuple[int, int] | None:
        """The scroll offsets of the highlighted row's first and last page, if it has several."""
        row, view = self.highlighted, self.scrollable_content_region.height
        if row is None or view <= 0:
            return None
        self._update_lines()
        if row not in self._index_to_line or self._heights[row] <= view:
            return None
        first = self._index_to_line[row]
        return first, first + self._heights[row] - view

    @property
    def lines_read(self) -> int:
        """How far into a tall row the list is scrolled, in lines; 0 for a row that fits."""
        place = self._tall_row()
        return 0 if place is None else max(0, self.scroll_offset.y - place[0])

    def read_on(self, key: str, lines: int) -> None:
        """Return to *lines* into the row *key* after a refill, if the cursor is still on it."""
        if held_option_id(self) == key and (place := self._tall_row()) is not None:
            self._show_line(min(place[0] + lines, place[1]))

    def _show_line(self, line: int) -> None:
        self.scroll_to(y=line, animate=False, force=True, immediate=True)

    def action_cursor_down(self) -> None:
        if self._turn(1):
            return
        super().action_cursor_down()
        if (place := self._tall_row()) is not None:
            self._show_line(place[0])

    def action_cursor_up(self) -> None:
        if self._turn(-1):
            return
        super().action_cursor_up()
        if (place := self._tall_row()) is not None:
            self._show_line(place[1])

    def action_page_down(self) -> None:
        if not self._turn(1):
            super().action_page_down()

    def action_page_up(self) -> None:
        if not self._turn(-1):
            super().action_page_up()


class ChoiceScreen(Screen[None]):
    """A status line, an optional filter, a list of choices, and an output pane.

    Every position in the surface renders this same body, which is what lets the committed
    snapshot baselines survive the extraction: the widget tree a screen composes here is the
    tree the app used to compose once and repaint in place.

    Deliberately **not** re-exported from `screens/__init__`. That namespace is swept for
    `Screen` subclasses missing from `ALL_SCREENS` — by the sub-plan's Stage 2 gate, and on
    every run by `test_screen_back_paths.py`'s exhaustiveness check — and this base is not a
    position the owner can navigate to, so exporting it would fail a check that is asking a
    fair question.
    """

    #: Shown in the status line until the screen replaces it. One line, checked at class
    #: creation by `__init_subclass__` for the reason given there.
    status = ""
    #: When set, the filter input is visible and carries this placeholder.
    filter_placeholder: str | None = None
    #: The name this position is committed under in the snapshot baselines. Declared on the
    #: screen rather than mapped in the test so that adding a screen and forgetting its
    #: baseline is a missing name here, not a silently uncovered position there.
    position = ""
    #: How a failed read tells the owner where to go from here. Declared per screen because
    #: it names a *key* and a *position*, and both depend on where this screen is sitting: a
    #: pushed flow can escape back, while a screen that is its own process's resting position
    #: cannot — `go_back` refuses on the last screen, so the sentence would name an inert key
    #: and a place that does not exist in that process. Overridden by the console's panes.
    read_failure_route = "Press escape to return to the project list."
    #: Whether this position has anything to re-read, i.e. whether Refresh means something
    #: here. Declared beside `refresh_contents` rather than inferred from whether the hook is
    #: overridden, because Task 1.2 has to ask this question from `check_action` — before any
    #: refresh runs, to decide whether the footer advertises the key at all — and "did this
    #: class replace a method" is not a question a binding check should be asking.
    can_refresh = False
    #: Whether text typed into this screen's entry is a *value being gathered* rather than a
    #: filter narrowing a list. Set on the screens that commit it with `submit`, and pinned
    #: against that by a test — the same two-declarations-of-one-fact hazard `can_refresh` has.
    #:
    #: The distinction is what the owner loses. A label or a project name is the payload of the
    #: step they are on and cannot be recovered; a filter is one keystroke to retype and sits
    #: on the resting position, where leaving for another flow is the ordinary thing to do.
    entry_is_a_commitment = False
    #: The one line this position shows when it has no rows — "No sessions are running", not a
    #: blank rectangle. `NEVER_EMPTY` for a position whose rows are fixed by construction.
    #:
    #: `None` is not a valid answer, it is the *absence* of one, and `test_empty_states.py`
    #: fails any screen still carrying it. That is what makes the check exhaustive rather than
    #: a list of the four screens someone thought of: adding a screen forces the question.
    empty_state: str | None = None
    #: The widget its rows are drawn in.
    choices_list: type[OptionList] = PagedRows
    #: The widget its text is typed into.
    entry_input: type[Input] = Input
    #: What this position is called in the header's breadcrumb. A screen whose name depends on
    #: what it was opened with overrides this as a property — the session detail is called
    #: after its session, not after its class.
    #:
    #: Empty means "leave me out of the trail", which is the honest answer for a position that
    #: adds nothing to it. Declared per screen rather than derived from the class name so that
    #: renaming a class does not silently rewrite what the owner reads.
    crumb = ""

    #: The list keys of vim, less and k9s, over whichever `OptionList` holds the keyboard.
    #: Hidden from the footer -- arrows do the same and the bar is shared with every inherited
    #: binding -- and not priority, so inside an `Input` each stays the letter it is.
    #: Declared on this base so that every position has them by construction rather than the
    #: ones someone remembered; `check_action` below refuses them where an `Input` is focused.
    BINDINGS = [
        Binding("j", "list_down", "down", show=False),
        Binding("k", "list_up", "up", show=False),
        Binding("g", "list_first", "top", show=False),
        Binding("G", "list_last", "bottom", show=False),
    ]

    def __init_subclass__(cls, **kwargs: object) -> None:
        """Keep `status` a single line at the point a screen declares one.

        The class-level `status` is the same sink `set_status` writes to, and it reaches it
        without passing through that method's guard: `compose` constructs the widget with it
        directly — `Static(self.status, id="status", …)` — before `on_mount` and its
        `set_status` call ever run. So the guard has to exist twice or it does not exist:
        once at the call, once here. This one fires at import, which is where a two-line
        default belongs to be caught.

        (An earlier version of this paragraph named `on_mount` as the bypass. It is not one —
        it goes through `set_status` like any other caller — and the correction is worth
        keeping because a reader sent to the wrong method would find the guard working there
        and conclude this check was redundant.)
        """
        super().__init_subclass__(**kwargs)
        # `isinstance` first, and not defensively. `crumb` two attributes above documents
        # overriding as a property as the supported idiom, and six screens do it — so the first
        # screen wanting a dynamic `status` used to get `TypeError: argument of type 'property'
        # is not a container` at import, naming neither the attribute nor the rule. Refused
        # explicitly instead: the value is read by `compose` before any instance exists, so a
        # property genuinely cannot work here, and saying so is the whole job of this check.
        if not isinstance(cls.status, str):
            raise TypeError(
                f"{cls.__name__}.status must be a plain string — `compose` reads it before "
                "there is an instance to compute one from. Set it in `populate` instead."
            )
        if "\n" in cls.status:
            raise ValueError(
                f"{cls.__name__}.status must be one line; the status region is one line high"
            )

    def __init__(self) -> None:
        super().__init__()
        # Bumped by every fill; a deferred cursor placement carries the value it was
        # scheduled with and stands down if a later fill has superseded it.
        self._resting_generation = 0
        #: The last validation failure announced from this screen's entry, so the same one is
        #: not repeated on every subsequent keystroke that keeps breaking the same rule.
        self._last_rejection: str | None = None

    def compose(self) -> ComposeResult:
        if self.draws_textual_chrome:
            yield Header()
        with Vertical(id="body"):
            # `markup=False` for the reason given at `#choices` below: `#status` is handed the
            # conversation description (`_resolve_resume_conversation`) and
            # `record.display.rendered`, which interpolates the owner's custom label, and an
            # unbalanced bracket in either raised `MarkupError` — text this app echoes from
            # another program could take down the screen showing it.
            yield Static(
                self.status, id="status", classes=status_classes(self.status), markup=False
            )
            # The hint row: what the keys do here, muted, under the facts. Hidden by the
            # `-empty` class until a screen gives it words (`set_hint`).
            yield Static("", id="hint", classes="-empty", markup=False)
            yield self.entry_input(placeholder=self.filter_placeholder or "", id="filter")
            # `markup=False` because row text is displayed, never interpreted. Three sources
            # reach the rows that console markup would otherwise consume or act on: the
            # project list's `[Registered]` tag, which vanished outright; the owner's own
            # session label; and the conversation description, which is echoed from the
            # agent's own output — where `[link=…]` is a live hyperlink directive and an
            # unbalanced bracket raises `MarkupError`, taking the screen down rather than
            # mangling it. Set once here rather than escaped at each call site so a fourth
            # source cannot arrive unescaped, which is how all three of these went unnoticed.
            #
            # It has to be *here* and not on the rows: `OptionList` renders each `Option`
            # with `visualize(self, option.prompt, markup=self._markup)`, so the flag lives
            # on the widget and `Option` has no `markup` argument at all. Passing it to
            # `Option` would be a `TypeError`; forgetting it here is silent.
            yield self.choices_list(id="choices", markup=False)
            with VerticalScroll(id="output-pane"):
                # A read-only `TextArea` rather than the `Static` this used to be. The pane
                # carries up to `_INSPECT_MAX_LINES` (2000) lines of captured agent output,
                # and a `Static` offers no way to select inside it, search it, or jump to its
                # end — the three things an owner reading 2000 lines actually does.
                #
                # It is **not** given `markup=False`, because there is no such flag and none
                # is needed: `TextArea` never parses console markup. It renders each line
                # through `TextArea.get_line`, which builds `rich.text.Text(line_string)` —
                # the plain constructor, not `Text.from_markup` — so the `MarkupError` that
                # the old `Static` needed the flag to avoid cannot arise here at all. That is
                # pinned by `test_row_markup.py`, not assumed: the untrusted string this sink
                # receives is the session's raw pane output, which `sanitize_terminal_text`
                # filters for control sequences and NUL but never for brackets.
                #
                # `highlight_cursor_line=False` because the highlight is drawn whenever the
                # widget has a usable cursor, focused or not (`_has_cursor` is true for a
                # read-only area that still shows its cursor), which would put a `$boost`
                # band across the first line of every capture the owner has not touched.
                yield TextArea(
                    "", id="output", read_only=True, soft_wrap=True, highlight_cursor_line=False
                )
        if self.draws_textual_chrome:
            yield Footer()

    #: Whether this position, as a console pane, draws its whole body inside one round border
    #: carrying its title (the console facelift: status, filter, rows and footer line sit
    #: inside the box, as the mock draws them). Only the four console panes set it.
    frames_body_on_console: ClassVar[bool] = False
    #: The list whose title the frame carries.
    framed_list: ClassVar[str] = "#choices"

    @property
    def framed(self) -> bool:
        """Whether this screen draws its body as one titled frame: a console pane, hosted."""
        return self.frames_body_on_console and self.services.console_hosted

    def set_pane_title(self, widget: Widget, title: str | Content) -> None:
        """Title *widget*, and the frame too when this screen draws one."""
        widget.border_title = title
        if self.framed:
            self.query_one("#body").border_title = title

    def set_pane_subtitle(self, widget: Widget, subtitle: str | Content) -> None:
        """The bottom-border line of *widget*, and of the frame when this screen draws one."""
        widget.border_subtitle = subtitle
        if self.framed:
            self.query_one("#body").border_subtitle = subtitle

    @property
    def draws_textual_chrome(self) -> bool:
        """Whether this screen composes a Textual Header and Footer (DEC-105, R9).

        Not under console hosting: tmux draws the function keys once, on the console window's
        status line, and each pane's border carries its title. A bare `remote-agents tui` has
        no tmux bar, so it keeps both.
        """
        return not self.services.console_hosted

    async def on_mount(self) -> None:
        """Set the chrome this screen asked for, then let it fill itself.

        A template method rather than an overridable `on_mount`, so a screen cannot forget
        the chrome by defining its own handler.

        The output pane used to be hidden here, imperatively, on every screen. It is now
        hidden by the app's CSS and revealed by a class — so the default is declared once in
        the stylesheet instead of being re-established by whichever method happened to run,
        and a screen that never calls `show_output` needs no line of code to stay on the list.
        """
        self.show_breadcrumb()
        if not self.draws_textual_chrome:
            # The keys the Footer would have drawn follow the bindings the way the Footer did:
            # a focused filter, a refused action and a greyed one all change them.
            self.bindings_updated_signal.subscribe(self, lambda _screen: self._draw_hint())
            self._draw_hint()
        entry = self.query_one("#filter", Input)
        entry.display = self.filter_placeholder is not None
        if self.framed:
            # The title says what the idle status said, so a framed pane starts without one;
            # a failure still writes to it. Set directly: a resting pane is not yet `showing`.
            self.add_class("-framed")
            status = self.query_one("#status", Static)
            status.update("")
            status.add_class("-empty")
            listing = self.query(self.framed_list)
            if listing:
                self.query_one("#body").border_title = listing.first().border_title
        elif self.status:
            self.set_status(self.status)
        await self.populate()

    async def populate(self) -> None:
        """Render this screen's rows. Overridden by every concrete screen."""

    def on_screen_resume(self) -> None:
        """A commitment screen at the front means the owner is typing: the console bar dims
        the keys this screen refuses and says `esc cancels` (DEC-105)."""
        if self.entry_is_a_commitment:
            self.tui.publish_typing(True)

    def on_screen_suspend(self) -> None:
        """Leaving the front -- popped by escape or submit, or covered -- ends the typing."""
        if self.entry_is_a_commitment:
            self.tui.publish_typing(False)

    async def on_reveal(self) -> None:
        """Re-render whatever this screen shows, because it just became active again.

        Called by `RemoteAgentsTui.go_back` after the screen above this one is popped, so a
        position whose content can go stale while the owner is elsewhere gets a fresh read on
        the way back — which is what the hand-rolled chain did by re-running the whole
        `_show_*` on every back path.

        An explicit hook rather than Textual's `ScreenResume`, because `go_back` can *await*
        this one. A resume handler runs on the pump after the pop returns, which would put
        the re-read outside the busy guard a stop is still holding — the window in which a
        keypress acts on a screen the owner is no longer looking at. Screens with nothing to
        re-read leave it as this no-op.
        """

    async def refresh_contents(self) -> str | None:
        """Re-read whatever this screen shows, because the owner asked for it directly.

        What Ctrl+R does. A per-screen capability rather than an app-level action, because
        the app-level one re-read the *project catalogue* and then unwound to the project list
        unconditionally — so the key the footer calls Refresh, pressed on the sessions list,
        abandoned the one position in this surface whose answer goes stale on its own: a
        second process writes the same store, and that list is where the owner would notice.

        Separate from `on_reveal` despite both meaning "re-read", and the catalogue is the
        distinction. `on_reveal` fires on every back path, where re-reading the development
        root would put a disk scan on the way out of every flow; this fires only when the
        owner asked for it, which is when that cost is the whole point. A screen wanting the
        same work for both says so by calling one from the other.

        Answers what to say of it, or None for "Refresh finished.": a screen that reads in a
        worker has only begun.

        A screen with nothing to re-read leaves this as the no-op it is, and leaves
        `can_refresh` false alongside it.
        """

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Whether an app-level binding applies here — `False` hides it from the footer.

        **Every rule below mirrors an early return that already exists in the action it
        governs.** That is the whole design, and it is what keeps this from becoming a second
        opinion that can drift from the first: the footer stops advertising keys that already
        did nothing, rather than a separate list of what is legal where. If an action grows a
        new early return, the honest change is to mirror it here — and if a rule here has no
        counterpart in the action, one of the two is lying.

        `False` rather than `None` throughout, and the two are easy to swap: `DOMNode.check_action`
        documents `False` as **disabled and hidden** and `None` as **disabled but still drawn,
        greyed** — and `Screen.active_bindings` implements exactly that, dropping the entry only
        on `is False`. This sub-plan's own research summary states the opposite, which is how the
        first version of this method hid nothing at all while every test that asked the framework
        said so. A key the owner can see and cannot use is the same complaint as a key that does
        nothing, one step quieter, so hiding is what these want.

        Quit and the two flow jumps that always work are deliberately absent from the checks:
        an unconditional `True` for them would read as a rule and is not one.

        **`_busy` is the one early return deliberately not mirrored, and the claim above is
        false without saying so.** It gates all five of these actions, so while a command is in
        flight every key here is advertised and does nothing — which is the same complaint,
        during a window measured in the length of a store read. It is left alone because the
        honest fix is not a hidden key: a footer whose entries vanish and reappear as the
        surface works would be worse than one that is briefly optimistic.

        **The one rule here that mirrors no early return is the work-in-flight one, and it is
        deliberate.** The three flow jumps unwind the stack, so pressing one while a name is
        half-typed — or while the add-project review holds one already committed — discards it
        with no warning and no way back. The action has no early return for that
        because the action never knew. This is the rule that had to be invented rather than
        mirrored, and it is the only one answering `None`: the key stays drawn and greyed rather
        than vanishing, because a footer entry that disappears as the owner types would be a
        second surprise on top of the first.

        **Quit is deliberately not in that set, and saying so is the point.** `ctrl+q` discards
        in-flight work exactly as the three jumps do, and a stage review reproduced it on the launch
        wizard's label entry, since removed: type a name, press it, the app is gone and the name
        with it. The same is reproducible today on the project-name entry. It is left enabled
        because the two keys mean different things to the person pressing them. The jumps mean
        "go somewhere else in this app", and losing the work is a side effect nobody asked for;
        quit means
        "leave", and an app that refuses to close until an entry is cleared is a worse answer
        than the one it replaces.

        **It now warns instead**, which is the shape that argument always pointed at:
        `RemoteAgentsTui.action_quit` announces what is about to be lost and arms, and the
        second press leaves regardless. So quit stays out of this set on purpose — greying it
        would be the refusal — and the protection lives on the action rather than in the
        footer. `work_at_risk` is the companion to `work_in_flight` that lets the warning name
        what it is warning about.
        """
        if action in _LIST_KEY_ACTIONS:
            # A bare letter is text wherever an `Input` holds the keyboard, and there is no
            # list to move where none is shown.
            return False if isinstance(self.app.focused, Input) or self._list() is None else True
        if action == "back":
            # `go_back` refuses to pop the last screen, so at the resting position escape is
            # inert by construction — see `RemoteAgentsTui.go_back`.
            return False if len(self.app.screen_stack) <= 1 else True
        if action == "refresh":
            # Mirrors `action_refresh`, which now delegates to `refresh_contents`.
            return True if self.can_refresh else False
        if action == "resume" and self.services.backend.conversations is None:
            # Mirrors `action_resume`'s early return on the same read: a host that wired
            # no conversation service has no resume flow to open, and the
            # binding has been advertised on those hosts all along. Checked before the
            # in-flight rule below so a host without the capability hides the key outright
            # rather than greying it, which would imply it were available later.
            return False
        if action in _WITHHELD_WHILE_COMMITTED and self.work_in_flight:
            return None
        return True

    def _list(self) -> OptionList | None:
        """The list the vim keys move: the focused `OptionList`, else `#choices` if it is shown.

        The console's limits pane focuses a list of its own and hides `#choices`, which is
        why the focused widget is asked first; `None` where nothing is shown, so the keys are
        refused rather than moving a cursor the owner cannot see.
        """
        focused = self.app.focused
        if isinstance(focused, OptionList) and focused.display:
            return focused
        try:
            choices = self.query_one("#choices", OptionList)
        except NoMatches:
            return None
        return choices if choices.display else None

    def action_list_down(self) -> None:
        if (pane := self._list()) is not None:
            pane.action_cursor_down()

    def action_list_up(self) -> None:
        if (pane := self._list()) is not None:
            pane.action_cursor_up()

    def action_list_first(self) -> None:
        if (pane := self._list()) is not None:
            pane.action_first()

    def action_list_last(self) -> None:
        if (pane := self._list()) is not None:
            pane.action_last()

    @property
    def work_in_flight(self) -> bool:
        """Whether leaving this position would discard something the owner built.

        Not "is there text in the box" — that was the first version of this, and a stage review
        found what it missed. A project name is protected while it is being typed and then
        *committed*, at which point the box is empty and the same three keys throw away the
        gathered result from the review step one screen later. The thing worth protecting was
        never the widget's contents; it is work the owner cannot get back by pressing escape.

        **The launch wizard used to be the example, and it has stopped being one entirely.**
        Its label step illustrated this better than anything that replaced it, and when that
        step went, the review left behind held two list selections re-pickable in two
        keystrokes — so it protected nothing and stopped overriding this. That review has since
        been removed too, and what inherited the launch, the agent list, holds no gathered work
        at all: the project sits one screen below it, still drawn. The whole flow is now on the
        default's side of this question, and `ProjectReviewScreen` is the one screen left
        overriding it — a typed project name that `NameScreen.populate` clears is still work
        escape cannot give back.

        So a screen that holds gathered state says so by overriding this, and the default
        answers for the ordinary case: an entry that is shown, non-empty, and a commitment. The
        entry has to be *shown* as well as non-empty because `hide_entry` leaves the widget in
        the tree with a stale value, so reading the value alone reports work in flight on
        positions that have no entry at all.
        """
        if not self.entry_is_a_commitment:
            return False
        # `query_one` raises `NoMatches` before the screen has composed, and this runs from
        # `check_action` — the same path `App.check_action` already guards its own dereference
        # on. No driven sequence reaches it (a gate evaluator tried, across a full keyed walk
        # and twenty unawaited-push bursts), because every real consumer runs from the pump
        # after mount. Guarded anyway: an exception out of a footer redraw is the class that
        # has already cost this app once, and "unreachable today" is what that was too.
        return self._live_entry() is not None

    def _live_entry(self) -> Input | None:
        """The entry, but only when it is shown and holds something — else `None`.

        The one guarded dereference `work_in_flight` and `work_at_risk` both read, so the two
        cannot answer from different premises. They were written with a near-verbatim copy of
        this each, differing only in what they returned once the entry was found live, and a
        Tier-1 review pointed out that widening what counts as "shown" would then have to be
        done twice to stay correct.

        The entry has to be *shown* as well as non-empty because `hide_entry` leaves the
        widget in the tree with a stale value, so reading the value alone reports work in
        flight on positions that have no entry at all.

        `query_one` raises `NoMatches` before the screen has composed, and this runs from
        `check_action` and from a global binding — the same path `App.check_action` already
        guards its own dereference on. No driven sequence reaches it (a gate evaluator tried,
        across a full keyed walk and twenty unawaited-push bursts), because every real consumer
        runs from the pump after mount. Guarded anyway: an exception out of a footer redraw is
        the class that has already cost this app once, and "unreachable today" is what that
        was too.
        """
        entry = self.query("#filter").first(Input) if self.query("#filter") else None
        return entry if entry is not None and entry.display and entry.value else None

    @property
    def work_at_risk(self) -> str:
        """What leaving would discard, named so a warning can quote it back.

        `work_in_flight` answers *whether* there is something to lose; this answers *what*, and
        the two are separate because a warning that cannot name what is at risk is not much of
        a warning — "you have unsaved work" is the message every owner has learned to dismiss.

        The default is the entry's own text, which is the thing the owner just typed. A screen
        that overrides `work_in_flight` because it holds gathered state rather than a typed
        entry should override this too; the empty string is the honest answer for a screen
        that cannot name its work, and the quit warning falls back to a general sentence
        rather than quoting nothing.

        Reads `_live_entry` rather than repeating its guard, so this and `work_in_flight`
        cannot disagree about whether there is an entry to speak of.
        """
        entry = self._live_entry()
        return entry.value if entry is not None else ""

    # Rendering -----------------------------------------------------------------

    @property
    def tui(self) -> RemoteAgentsTui:
        """The app, typed. Screens reach the services and shared selection through it."""
        return cast("RemoteAgentsTui", self.app)

    @property
    def services(self) -> TuiContext:
        return self.tui.services

    @property
    def showing(self) -> bool:
        """Whether this screen is still the one the owner is looking at.

        Every render below is guarded by this, and the guard is the *class* fix for a defect
        that has now been found twice in this surface: a coroutine awaits a store read, the
        owner presses Escape, the screen is popped, and the coroutine resumes and writes to
        widgets that are gone. Textual raises `NoMatches` there, and an exception out of a
        message handler takes the whole app down — from the very code paths that exist to
        report trouble *without* losing the app.

        `is_mounted` cannot answer this and must not be used for it: it stays `True` after a
        pop while the screen's widgets are already unmounted, so a `query_one` still raises.
        Identity against `app.screen` flips synchronously with the pop, which is what makes it
        usable from inside a coroutine that awaited across one.

        **`App.screen` itself raises on an empty stack**, and this now answers `False` there
        rather than propagating — the same guard `RemoteAgentsTui.check_action` carries, for
        the same reason, and it belongs here rather than at each caller. `awaiting`'s `finally`
        reaches this during teardown, and at `ProjectReviewScreen.choose` that `finally` is the
        outermost context with no `except` around it, so the exception would leave a message
        handler. "Nothing on the stack" and "this screen is not what the owner is looking at"
        are the same answer anyway. Found by the Stage 2 gate's second review pass.

        Guarding here rather than at each call site is deliberate. A sweep of this package
        found eleven methods that await and then render or push; adding a caller-side guard to
        each is precisely the arrangement that let two of them be missed when their four
        siblings got one.
        """
        try:
            return self.app.screen is self
        except ScreenStackError:
            return False

    @contextlib.asynccontextmanager
    async def holding_the_guard(self) -> AsyncIterator[None]:
        """Hold the surface's busy guard for the duration of a store read.

        Extracted because the same six-line `set_busy(True)` / `try` / `finally` body was
        copy-pasted across six methods and *omitted* from two more, which is how the
        Escape-mid-read defect survived its first repair. One helper is one thing to reach
        for; eight near-identical bodies are eight chances to forget — and all eight go
        through this now, not just the two the review happened to name.

        This prevents the situation — `action_back` refuses to pop while it is held — where
        `showing` merely makes the aftermath harmless. Both are kept: the guard is the narrow
        fix for the paths that can afford to block, `showing` is the one that covers every
        path including the ones that cannot.
        """
        self.tui.set_busy(True)
        try:
            yield
        finally:
            self.tui.set_busy(False)

    @contextlib.asynccontextmanager
    async def awaiting(self, doing: str) -> AsyncIterator[None]:
        """Cover the rows and say what is happening, while a command is in flight.

        Deliberately **not** the same window as `holding_the_guard`, and the two are easy to
        conflate because four of the five flows hold both. The guard means "no other action
        may start", which includes the whole time a confirmation modal is open — the owner may
        deliberate for as long as they like — and a surface that spins while it waits for a
        person to answer a question is lying about what it is doing. This covers only the part
        where something outside this process has been asked and has not replied.

        `#choices` rather than the screen, because the rows are the thing that must not be
        acted on and the status line is the thing that has to keep saying something true.
        Textual's `set_loading` *covers* the widget rather than replacing it, so a re-render
        arriving while this is held still writes to the real `OptionList` and is revealed
        intact — and `Widget._check_disabled` already reads `self.loading`, so the covered rows
        stop accepting input from Textual's own dispatch and not only from the busy guard.

        **`doing` is required rather than optional, and that is the whole of the second
        half.** The first version covered the rows and left the status line alone, on the
        argument that it stayed readable underneath. A review pointed out what it was left
        saying: the launch commit position's own line — "Label: none. Launch, or go back." at
        the time, and a sentence about the terminal handover now, on the agent list that has
        since inherited both the act and the sentence — is an instruction about a row that is at
        that moment covered and refusing input. A
        line that was true a moment ago and is false now is worse than the spinner alone,
        because the owner has no reason to doubt it. So the flow names what it is doing, and
        the previous line is put back on the way out, before the caller writes its own result
        over it. Every one of the five happens to re-render afterwards, so the restore is
        belt and braces — but relying on all five continuing to is how the next one leaves
        "Stopping…" on screen after the stop has landed.

        Both edges are guarded by `showing`, not just the first. A screen popped mid-command —
        which is the whole reason `showing` exists in this file — leaves an unmounted widget
        behind, and `query_one` raises `NoMatches` on it. **No driven sequence reaches the
        asymmetric case**: every route that changes `app.screen` is refused while the busy
        guard is held, and all five flows hold it across the whole of this window. Guarded
        anyway, on the same grounds as `work_in_flight`'s own guard — an exception out of a
        `finally` is the class that has already cost this app once, and clearing a position
        that was never covered is a no-op (`_uncover` returns early on `_cover_widget is
        None`), so the guard costs nothing to keep honest.
        """
        previous = self._status_text()
        self._set_working(True, doing)
        try:
            yield
        finally:
            # Restored **only if nothing wrote a new line meanwhile**. Without that condition
            # this is a clobber waiting for its first caller: anything that redraws from inside
            # the cover — a refusal calling `refuse`, a screen re-rendering from a fresh read —
            # sets the status the owner should be left with, and an unconditional restore would
            # replace it with the instruction from before the command ran. Comparing against
            # `doing` rather than tracking a flag keeps that true for a redraw this class never
            # sees, which is the only kind there will be.
            self._set_working(False, previous if self._status_text() == doing else None)

    def _set_working(self, working: bool, text: str | None) -> None:
        if not self.showing:
            return
        self.query_one("#choices", OptionList).loading = working
        if text is not None:
            self.set_status(text)

    def _status_text(self) -> str:
        """What the status line currently reads, so `awaiting` can put it back.

        `str(...)` rather than `.plain`. An earlier version of this paragraph explained the
        cast by claiming `Static.content` is a `str` under `markup=False` and a `Content`
        otherwise; that is not what the widget does — `content` returns whatever was last handed
        to the constructor or `update()`, and knows nothing about markup. The cast is right for
        a duller reason: `set_status` is the only writer and only ever passes `str`, so this is
        an identity today and insurance against the day something passes a `Content`. Corrected
        rather than deleted, because a reader who believed the old reason would conclude the
        cast becomes removable the moment `#status` gains markup, which is backwards.
        """
        return str(self.query_one("#status", Static).content) if self.showing else ""

    async def advance_to(self, screen: Screen[None]) -> None:
        """Push `screen`, unless this one has been left while a read was in flight.

        The other half of `showing`. A push from a screen that is no longer on top lands on
        whatever replaced it — which is how an output pane ends up sitting above a position
        that is not showing the session whose output it captured.

        The example used to be the force confirmation, which was pushed through here. It is a
        `ModalScreen` awaited through `ask_to_confirm` now and does not come this way at all,
        so the hazard is the same and the illustration had to change with the call sites: the
        inspect screen is what still travels through this.

        **The navigation guard narrows this window; it does not close it, and the callers'
        comments should not be read as saying otherwise.** Holding the guard across a fetch
        stops *this app's* bindings from leaving mid-read, because they consult `busy` — but
        Textual installs the command palette's `ctrl+p` with `priority=True`, so it is checked
        on the App's own pump, which a suspended screen handler does not hold, and
        `check_action` here lets it through. Opening the palette during a guarded fetch
        therefore still reaches this early return. Measured against Textual 8.2.8; the palette
        binding is added in `App.__init__` when `ENABLE_COMMAND_PALETTE` is set.

        That return says nothing at all, so the owner sees their selection do nothing. It is not
        a regression and nothing unsafe happens (the palette's own entries all gate on `busy`),
        but giving it a voice is a UX call with a real argument on both sides: a screen the
        owner has already left is a questionable place to put a message. Recorded rather than
        decided here.
        """
        if not self.showing:
            return
        await self.app.push_screen(screen)

    # The three sinks -------------------------------------------------------------
    #
    # One region per kind of thing the surface has to say, because they were sharing one and
    # the sharing is the defect. `#status` was `height: auto`, so an instruction one line long
    # and a failure four lines long were the same widget at two different sizes, and the rows
    # below it moved every time one replaced the other. Which one an owner is reading was also
    # left to them to work out: "Choose a project", "Project not created: …" and
    # "3 managed session(s)" are an instruction, a failure and a result, and they arrived in
    # the same place in the same voice.
    #
    #   breadcrumb  — where the owner is. Header sub-title, set on mount and whenever the
    #                 thing this position is *about* is read again.
    #   status      — what to do here. Exactly one line, so the body below it never moves,
    #                 and it belongs to the position rather than to any one action.
    #   announce    — what an action just did or failed to do. A toast, because it is about
    #                 the action and the position outlives it.

    @property
    def breadcrumb(self) -> str:
        """The trail of positions the owner walked to get here.

        Built from the stack rather than declared per screen, which is the only form that
        cannot go stale: a screen names itself with `crumb` and knows nothing about what it
        was pushed from, so the same detail reached from the sessions list and from a launch
        reads correctly both times without either flow maintaining a path.

        `self` is appended when it is not on the stack yet, because this is called from
        `on_mount` and a pushed screen is mounted before `App.push_screen` appends it —
        without that the screen the owner is being shown is the one missing from its own
        trail. Identity rather than `in`: `DOMNode` inherits `object.__eq__`, so this is the
        same comparison either way today, and spelling it out keeps it that way if a screen
        ever gains a value-based one.
        """
        trail = [screen for screen in self.app.screen_stack if isinstance(screen, ChoiceScreen)]
        if not any(screen is self for screen in trail):
            trail.append(self)
        return " › ".join(screen.crumb for screen in trail if screen.crumb)

    def show_breadcrumb(self) -> None:
        """Put the trail in the header. Called again by a screen whose own crumb has moved.

        **The one render in this class deliberately not guarded by `showing`**, which is worth
        saying because every other one is and the omission would otherwise read as an
        oversight. Two reasons, and both are needed:

        * It runs from `on_mount`, where `app.screen` is not yet this screen — the same
          ordering `breadcrumb` compensates for — so a `showing` guard would skip the
          breadcrumb on the very call that establishes it.
        * The failure it would be guarding against does not exist here. `sub_title` is a
          reactive on the screen itself and each screen composes its own `Header`, so writing
          to a popped screen's sub-title repaints a header nobody is looking at. That is
          unlike `query_one("#status")`, which raises `NoMatches` once the widgets are gone —
          which is the thing `showing` exists for.
        """
        self.sub_title = self.breadcrumb

    def set_status(
        self,
        text: str | Content,
        *,
        severity: SeverityLevel = "information",
        hint: str | None = None,
    ) -> None:
        """Say, in one line, what to do here or what just happened.

        `text` may be a `Content` since the redesign, so a status can colour a glyph through a
        theme variable (`● 2 running`, the dot in `$success`) -- the words stay the signal and
        the colour the second one. It is never parsed as markup either way: a string reaches the
        `markup=False` widget as itself, and a `Content` is already literal.

        `hint` writes the muted row beneath (`set_hint`); left `None`, that row is untouched, so
        a status that changes often -- `awaiting`'s "Reading…" and its restore -- does not blink
        the keymap under it.

        One line is a *contract*, not a suggestion the CSS enforces: `#status` is one line
        high, so a second line is not clipped visibly, it is invisible. The first line is
        rendered and the whole value is logged, which turns a silent loss into one that can be
        found — and the log is not the fallback nobody reads, because a static check over this
        package's own call sites (`test_status_region.py`) fails on a literal that contains a
        newline. The runtime guard is what catches the values a static check cannot see: an
        exception's `str()` carries newlines from the library that raised it, and every
        failure path in this surface interpolates one.

        `severity` colours the region from the design system — `$error`, `$warning` — rather
        than from a literal, so it resolves per theme instead of assuming a dark one.

        **Colour is the second signal here and never the only one, and that bounds which
        callers may pass a severity at all.** A terminal under `NO_COLOR`, a monochrome
        profile, and a colour-blind reader all get the same characters and different
        palettes, so a status whose severity lived in its colour would say nothing to any of
        them.

        The rule that follows is sharper than "add colour to the failure paths", and it was
        learned by breaking it: this method was first wired into every path that *followed* a
        failure, which painted `Press escape to return to the project list.` red. That
        sentence reports nothing. Driven under `NO_COLOR` and under the ANSI theme, the whole
        surface then said only where to go next, in three renderings that looked identical —
        severity by colour alone, which is precisely what this region must not do.

        So: pass a severity only when **this string** names the condition. The region split
        sub-plan 3 built means most failure paths deliberately put the *why* in a toast and
        the *what next* here, and those keep the neutral colour they have always had.
        """
        if not self.showing:
            return
        plain = text if isinstance(text, str) else text.plain
        if "\n" in plain:
            _LOG.warning("a multi-line status was truncated to its first line: %r", plain)
            text = plain.split("\n", 1)[0]
        if isinstance(text, str):
            text = name_refresh_key(text)
        region = self.query_one("#status", Static)
        region.set_class(not (text if isinstance(text, str) else text.plain), "-empty")
        region.set_class(severity == "error", "-error")
        region.set_class(severity == "warning", "-warning")
        region.update(text)
        if hint is not None:
            self.set_hint(hint)

    def set_hint(self, text: str | Content) -> None:
        """Put the keymap -- or nothing -- on the muted row beneath the status.

        One line, like the status, and for the same reason: the row is fixed-height so the list
        beneath never moves. An empty hint hides the row rather than leaving a blank one, so a
        screen with nothing to hint gives the rows the line back.

        `Content` as well as `str`, because a hint can now carry **two** emphases on one line:
        the pane's own keys, and the console-wide session keys greyed further when there is no
        selection for it to act on. The region is composed `markup=False`, so a marked-up
        *string* would be drawn literally -- a `Content` object carries its spans instead of
        asking this row to start parsing text it is given.
        """
        if not self.showing:
            return
        if isinstance(text, str) and "\n" in text:
            _LOG.warning("a multi-line hint was truncated to its first line: %r", text)
            text = text.split("\n", 1)[0]
        self._own_hint = text
        self._draw_hint()

    #: The screen's own words for the hint row, as `set_hint` last gave them.
    _own_hint: str | Content = ""

    def _draw_hint(self) -> None:
        """The screen's own hint, then -- under console hosting -- the Footer's keys.

        With no Footer on a console screen (R9), a key the Footer drew that is not a function
        key would be drawn nowhere: `/ Find` and `^end End` on the output, `esc back` on every
        pushed screen, `^p palette` everywhere. So they follow the screen's own hint on its row.
        """
        if not self.showing:
            return
        text = self._own_hint
        if not self.draws_textual_chrome and not self.framed:
            keys = footer_key_words(self)
            if keys:
                text = Content.assemble(text, " · ", keys) if text else keys
        region = self.query_one("#hint", Static)
        region.set_class(not text, "-empty")
        region.update(text)

    #: Set on the position the owner is being taken *away from* by an excursion — an F-key that
    #: opens a session screen about a row in another pane — and cleared by the first
    #: `consume_excursion` after it. One-shot, because it describes one departure.
    _left_by_excursion: bool = False

    def mark_excursion(self) -> None:
        """Record that what is leaving this position is not the owner choosing to leave it."""
        self._left_by_excursion = True

    def consume_excursion(self) -> bool:
        """Whether the return being drawn is from an excursion, clearing the mark either way.

        Read-and-clear rather than read, so a mark set by an F-key that went nowhere cannot
        outlive the redraw it was meant for and change the *next* return's answer.
        """
        was, self._left_by_excursion = self._left_by_excursion, False
        return was

    async def refuse(
        self, message: str | None = None, *, severity: SeverityLevel = "warning"
    ) -> None:
        """Say an action will not happen, then redraw from the read that established it.

        The redraw is the part that is easy to leave out and the part that matters. Every
        caller reaches here having just re-read the record and found it disagrees with what
        the rows were built from — the session is gone, or has moved to a state the policy no
        longer offers this action for. Reporting and returning leaves those rows on screen,
        still offering a stop for a session that ended while the owner was reading.

        `message` is optional because the two refusals differ in exactly one way. A session
        that has *vanished* needs nothing said here: `render_detail` writes "That session is no
        longer available." as part of the redraw, and announcing it as well would show the same
        sentence twice for one event, in two places, which `test_confirm_modals` already pins
        against. A session that has *moved on* needs the toast, because the redraw will show
        its new state without ever saying that something was attempted and refused.

        `warning` by default rather than `error`: the session moving under a rendered row is
        the race DEC-007's re-read exists to catch, not a fault. Extracted after a gate review
        found this written out by hand at eight sites across two files — six of them
        character-identical, which is how the two that were subtly different went unnoticed.
        """
        if message is not None:
            self.announce(message, severity=severity)
        await self.on_reveal()

    def announce(self, message: str, *, severity: SeverityLevel = "error") -> None:
        """Say what an action did, over the position rather than instead of it.

        A toast, for the reason the region split exists: a failed stop is about the stop, and
        the detail underneath it is still the answer to "what am I looking at". Rendering the
        failure into the status line meant the position lost its own description for as long
        as the message stayed — which was until something else overwrote it, since nothing
        ever cleared it.

        Named for what it does rather than for the common case: `error` is the default because
        most of what an action has to report here is a failure, but a creation that succeeded
        and a refusal that is nobody's fault both come through here too, and a method called
        `report_failure` carrying an `information` severity would be a lie at its own call
        site.

        Delegated to the app rather than calling `Widget.notify` directly so `markup=False` is
        decided once. `Toast` renders console markup by default, and every message that
        reaches here interpolates something this app does not author: an exception's text, an
        agent's own output, the owner's label. An unbalanced `[` in any of them raises
        `MarkupError` out of the notification path — which is the same defect, in the same
        surface, that `markup=False` on `#status` was added for — and on `#output` too, until
        that pane became a `TextArea` that cannot parse markup at all. Escaping at each call
        site is what let those go unnoticed for three sources at once.
        """
        self.tui.announce(message, severity=severity)

    @staticmethod
    def _unique_by_key(
        entries: tuple[tuple[str, str | Content], ...],
    ) -> tuple[tuple[str, str | Content], ...]:
        """Drop a repeated key, keeping the first, so a duplicate cannot take the screen down.

        `OptionList.add_options` raises `DuplicateID` when two options in one batch share an
        `id` (`_option_list.py:379-382`), and it raises *within* a single call rather than only
        against options already added. The widget this replaced tolerated a repeated key
        silently — it was a plain attribute with no uniqueness rule — so the migration turned
        "renders an ambiguous list" into "raises uncaught inside the fill".

        That matters at exactly one call site today and it is the one fed by data this app does
        not own: a project's history keys its rows on `ConversationReference`s built by
        the agent adapters from on-disk provider state. Its `try/except` covers the catalogue
        await, not the fill below it, so a provider reporting one conversation twice on a
        page would crash the screen. Every other caller keys on ids this app controls.

        Deduplicating here rather than at that one site because this is the single choke
        point every row set passes through, so a future screen fed by another external source
        cannot reintroduce the crash by forgetting a guard. Keeping the first occurrence
        preserves the old behaviour's outcome: under the previous widget both rows rendered and
        selecting either dispatched the same key, so one row and the same key is the closer
        match to what the owner used to get — and strictly better than an exception.

        The drop is logged rather than silent: a page that lost a row is a provider bug worth
        being able to find, and a silent dedup would hide it exactly as the crash would.
        """
        seen: set[str] = set()
        unique: list[tuple[str, str | Content]] = []
        for key, text in entries:
            if key in seen:
                _LOG.warning("dropped a repeated row key from the surface: %r", key)
                continue
            seen.add(key)
            unique.append((key, text))
        return tuple(unique)

    def show_choices(
        self,
        entries: tuple[tuple[str, str | Content], ...],
        *,
        focus: bool = True,
        highlight: int | None = 0,
        trailing: tuple[tuple[str, str | Content], ...] = (),
    ) -> None:
        """Render the choices, and take the keyboard only when the list is the next decision.

        Refilling while the owner is typing a filter must leave the keyboard where it is, or
        every character after the first lands on the list instead of the query.

        `entries` are the position's *data* rows and `trailing` are its fixed navigation rows
        — Back, Previous page, Next page. The split exists for one reason: emptiness is a fact
        about the data, and a list holding nothing but a Back button is empty in every sense
        the owner cares about while being a non-empty tuple. Passing the Back row through
        `entries` is how a screen silently opts out of its own empty state.

        `highlight=None` means **rest the cursor on nothing** — draw no selection and leave the
        next arrow press to choose. It composes with `focus` rather than overriding it: the
        keyboard still goes where `focus` says, and only the cursor is withheld.

        **Three callers ask for it, and they share a predicate rather than a screen.** The rule
        is *a repeated keypress must not commit what the owner did not choose*, so a position
        rests on nothing exactly where the cursor would otherwise sit on something the next
        enter would act on: `SessionsScreen._draw_listing` when the row the cursor held has left
        the list, `SessionsScreen.redraw_after_failure` when a stop raised and the row it failed
        on is still there, and `ProfilesScreen.render_profiles(resting=False)` after a launch
        that failed, where the agent row the owner pressed is still under the cursor and
        `_busy` has already been cleared. An earlier version of this paragraph said "exactly one
        caller … and the sessions positions are the only ones where it would be correct"; the
        second and third callers arrived in the same plan that wrote it.

        Every other position keeps `0`, because a list advertising "enter opens" with nothing
        highlighted makes its own keys silent no-ops for no benefit.
        """
        if not self.showing:
            return
        if not entries and self.empty_state not in (None, NEVER_EMPTY):
            entries = ((_EMPTY, str(self.empty_state)),)
            # Rest on the first row that does something. The substituted row is disabled, so a
            # cursor left on it would answer enter with nothing at all — and where there *is*
            # a Back row, that is the one action still available here.
            #
            # Overrides a `None` too, and must: "rest on nothing" is a statement about a list
            # whose rows the owner was choosing between, and this branch has replaced them all
            # with a placeholder. The one caller that passes `None` cannot reach here anyway —
            # `_draw_listing` returns on an empty listing before its keep-cursor path — so this
            # is the assignment agreeing with that rather than a second policy.
            highlight = 1 if trailing else 0
        entries = entries + trailing
        # Restoring here rather than in each exit route: the inspect screen swaps the list
        # for a scrollable output pane, and every other screen renders through this, so
        # this is the one place that cannot be forgotten by a new navigation path.
        self.hide_output()
        self._resting_generation += 1
        choices = self.query_one("#choices", OptionList)
        choices.clear_options()
        entries = self._unique_by_key(entries)
        # The key is the `Option`'s own `id`, which is what the selection message carries
        # back as `option_id`. It replaces the attribute this used to bolt onto each mounted
        # row: `OptionList` mounts no widget per row, so there is nothing to attach to, and
        # row identity is first-class rather than monkey-patched.
        choices.add_options(
            Option(text, id=key, disabled=key == _EMPTY or key.startswith(HEADING))
            for key, text in entries
        )
        if entries and highlight is None:
            # Resting on nothing, and **cleared whether or not this fill takes the keyboard**.
            # The `focus` flag says where the *keyboard* goes; the cursor is a different
            # question, and on a list carrying unconfirmed stop keys it is the safety-relevant
            # one.
            #
            # **Belt-and-braces, not load-bearing — and this comment used to claim the
            # opposite.** It said "`clear_options` does not reset `highlighted`". Measured on
            # the pinned Textual 8.2.8, `clear_options` ends with `self.highlighted = None`,
            # and neither `add_options` nor `_update_lines` puts a cursor back — so by the time
            # this branch runs the highlight is already `None`. The sibling comment nineteen
            # lines below says the reverse and is the correct one; one function asserting both
            # left whoever read it next to guess, on a safety-relevant assignment.
            #
            # The assignment stays, unconditional and ungated on `focus`, because the property
            # it states — this list rests on nothing — is what makes `s` and `c` legal at all
            # (DEC-052, DEC-062), and that should not rest on a framework detail surviving an
            # upgrade. What is no longer claimed is that it is the only thing holding it.
            #
            # The focus call keeps its guard, because that half really is about the keyboard:
            # taking it from a filter the owner is typing into is the defect `focus` exists for.
            # Where this fill does take it, focus is what makes the arrow press that brings the
            # cursor back possible at all.
            #
            # No `_rest_cursor` callback is scheduled: it exists to re-run
            # `scroll_to_highlight` once the widget has a laid-out region, and there is nothing
            # to scroll to. The generation counter was already bumped above, so any callback
            # still in flight from an earlier fill is refused rather than putting a cursor back.
            choices.highlighted = None
            if focus:
                choices.focus()
        elif entries:
            resting = min(highlight, len(entries) - 1)
            # Set twice, deliberately. Here, so the cursor is correct the instant this
            # returns — a keypress arriving before the next refresh must still land on the
            # resting row, which is what keeps a stray enter harmless. Unlike the mounted
            # rows this replaced, `add_options` populates the option list synchronously, so
            # this assignment alone already both decides the enter and draws the cursor:
            # `render_line` compares `self.highlighted` against the row it is painting.
            #
            # **Set whether or not this fill takes the keyboard**, for the reason the `None`
            # branch above gives: `clear_options` resets `highlighted`, so a refill asked to
            # keep the cursor on row *n* while the keyboard was elsewhere used to lose the
            # cursor outright -- reached the moment a resize redraw landed before the first
            # fill's `focus()` had taken effect, which left the list with no cursor and every
            # row key inert until an arrow press. The `focus` flag decides the keyboard only.
            choices.highlighted = resting
            if focus:
                choices.focus()
            # And again after the refresh, for what this assignment cannot do yet: the widget
            # may still have no `scrollable_content_region` (it is un-hidden a few lines above,
            # and a fresh screen has not laid out), so `watch_highlighted`'s
            # `scroll_to_highlight` finds no line for the index and returns without scrolling.
            # A resting row below the fold would therefore be highlighted but off screen.
            self.call_after_refresh(
                self._rest_cursor,
                choices,
                resting,
                self._resting_generation,
                entries[resting][0],
            )

    def _rest_cursor(self, choices: OptionList, index: int, generation: int, key: str) -> None:
        """Re-assert the cursor on `index` once the list has a laid-out region to scroll in.

        `generation` is what makes this safe to defer. The index was computed against the
        entries of one particular fill, and `OptionList.validate_highlighted` *clamps* rather
        than rejects, so a callback that outlived its screen would silently rest the cursor on
        some unrelated row of whatever list is showing now — on a destructive confirm, that
        is the DEC-007 mitigation this method exists to restore, quietly undone.

        The counter is per screen now rather than per app, which is strictly tighter: a
        deferred placement can only ever be answered by a later fill of the *same* screen,
        and a screen that has been popped cannot be repainted by one at all.

        The highlight is cleared first because the fill has usually already assigned this exact
        value, and a reactive assigned its current value notifies nothing — so without the
        clear `watch_highlighted` would not run a second time and the deferred pass would
        achieve nothing at all. What that second run is *for*: the drawn cursor does not
        depend on it (`render_line` reads `highlighted` directly, so the value already set is
        on screen), but `scroll_to_highlight` does, and that is the part the first pass is too
        early to complete.

        `watch_highlighted` returns immediately on `None`, so the clear posts nothing —
        subscribers see one `OptionHighlighted` per fill, not a None-then-real pair.

        `key` is the second half of the guard, and it answers what `generation` structurally
        cannot. The generation rejects a placement whose fill was *superseded by another fill*;
        it says nothing about the owner, because moving the cursor is not a fill and takes no
        new generation. So between this callback being scheduled and it running, an arrow press
        delivered on the OptionList's own pump moves the cursor, the generation still matches,
        and the placement writes the fill's index back over it — mechanism A of the
        wrong-highlight defect. Passing the *row* the placement was resting on, rather than
        trusting its index, lets it ask whether the cursor is still there: if the cursor now
        names a different row, or no row at all, the owner (or a rest-on-nothing branch) put it
        there deliberately and this callback has nothing left to do.

        Standing down loses nothing this method exists for. Its job is the second
        `scroll_to_highlight`, and a cursor that moved has already had one from
        `watch_highlighted` — the arrow's own — against a widget that by then has a laid-out
        region. There is no case where the deferred pass is the only thing that would scroll.

        The row rather than the index, because `validate_highlighted` clamps: after a fill that
        shortened the list, index `n` still resolves, to whatever row now sits there. Comparing
        indices would call that a match and write over it. This is the same reasoning DEC-069
        applies to a queued selection — identity, not position.

        DEC-052/DEC-062 are why this is worth the parameter: on the sessions positions `s` and
        `c` end a session with no confirmation, against the row under the cursor. A placement
        that silently returns the cursor to the fill's choice is a stop against the wrong agent,
        with nothing on screen to say so.
        """
        if generation != self._resting_generation or not choices.options:
            return
        resting_on = choices.highlighted
        if resting_on is None or not 0 <= resting_on < len(choices.options):
            return
        if choices.options[resting_on].id != key:
            return
        choices.highlighted = None
        choices.highlighted = index

    def draw_failure_rows(self, entries: tuple[tuple[str, str | Content], ...]) -> None:
        """Fill this position after a read it asked for failed.

        A hook rather than `report_store_failure` calling `show_choices` on the screen directly,
        and the difference is not tidiness. Filling a position from another module means every
        rule that position enforces about its own fills — chiefly, on the sessions positions,
        that a fill publishes the cursor it produced — is bypassed by construction. That is
        exactly how the fifth cursor-changing path came to exist: the funnel was built, and this
        call was outside it.

        The base answer is the ordinary one, `highlight=0`: the only row this ever draws is Back
        or nothing, and where there is a Back it is the one action left.
        """
        self.show_choices(entries, highlight=0)

    @property
    def shows_the_acted_session(self) -> bool:
        """Whether a stop issued from here changes something this position is displaying.

        **The question every callback below turns on, and it did not exist before the Alt
        layer.** `tui.stop`'s callers used to be the two sessions positions and the detail, so
        "re-read yourself afterwards" was unconditionally right and the seams said exactly that.
        An F-key makes the receiving screen the projects, limits or feed pane, or a wizard step
        pushed on top of one — positions whose rows have nothing to do with the session that
        just stopped, and for which re-reading is not a refresh but destruction: the projects
        pane's `on_reveal` calls `render_projects()`, which clears the filter `Input` and moves
        focus off it. The owner's originating ask was that the left pane keep typed text; a stop
        key that wiped the filter would defeat it on the success path.

        Derived from the two flags rather than listed, so a position added later gets the right
        answer by declaring what it is instead of by being remembered here. Both flags are
        pinned against real behaviour by architecture tests.
        """
        return self.owns_session_cursor or self.about_one_session

    async def after_stop(self) -> None:
        """Re-read this position after a stop it can see the result of, and nothing otherwise."""
        if self.shows_the_acted_session:
            await self.after_command()

    async def redraw_after_stop_failure(self) -> None:
        """Redraw after a stop that raised — only where there are rows describing that session.

        `redraw_after_failure`'s base implementation collapses the list to a lone `Back`, which
        is right for a screen describing one record and destructive anywhere else: on the
        projects pane it would replace the whole catalogue with one row reading "Go back and
        open the session again to see its current state", from a position that has no session
        and nothing to go back to. `stop` announces the failure as a toast regardless, so a
        position that shows nothing about the session still says what happened.
        """
        if self.shows_the_acted_session:
            await self.redraw_after_failure()

    def report_stop_result(self, text: str) -> None:
        """Write a stop's outcome into the status line, where the status line is about it.

        The fourth callback on this seam, and the one whose absence is *permanent*: `after_stop`
        is a no-op on a position that shows no sessions, so nothing re-renders afterwards to put
        the line back. A projects pane would keep "Graceful stop did not take effect. ..." where
        "Choose a project -- 6 available" belongs, and a wizard step would lose the instruction
        telling the owner what to type.

        `stop` announces the same failure as a toast regardless, and that toast carries the
        summary *and* the remedy -- so a position with no business showing this still reports it,
        in the sink that is not the position's own description of itself.
        """
        if self.shows_the_acted_session:
            self.set_status(text)

    async def refuse_stop(self, message: str | None = None) -> None:
        """Report a stop the policy will not allow, onto whichever position asked for it.

        A position showing the session redraws and lets the redraw speak — that is `refuse`, and
        for the vanished case it is why `message` is optional there: the re-read writes "That
        session is no longer available." itself, and announcing it too would show one event
        twice. A position showing nothing about the session has no such redraw, so it must say
        it in words or the key would do nothing and say nothing.
        """
        if self.shows_the_acted_session:
            await self.refuse(message)
            return
        self.announce(message or "That session is no longer available.", severity="warning")

    async def on_row_stop_action(self, message: RowStopAction) -> None:
        """The screen handler `RowStopAction` is delivered to. DEC-025's required shape.

        **On `ChoiceScreen` rather than on the sessions positions, since the Alt layer.** The
        F-key posts this message to whichever screen the owner is looking at — the projects,
        limits or feed pane, or a wizard step pushed on top of one — so the handler has to exist
        wherever an F-key can be pressed. Defined here, every position that can receive one can
        answer it, and the answer is the same code the row key has always run.

        Before that it lived on `SessionsScreen`, and a stop key pressed anywhere else
        resolved a session, posted, and had the message bubble to the App, find no handler, and
        be dropped in silence. `tests/unit/adapters/tui/test_tui_bindings.py` pinned exactly
        that intermediate so it could not be mistaken for the working state.

        Guarded again here rather than trusting the check the key already made: a posted
        message is delivered later, and `dispatch_opening` on the detail states the same rule
        for the same reason — the two entry paths agree instead of relying on the pump staying
        serialized forever.

        `FORCE` is separated by name rather than by branch order, exactly as
        `SessionDetailScreen.choose` does and for the same reason: FORCE is a member of
        `ACTION_LABELS`, so without this the next branch would reach `tui.stop` with no modal
        in between and one keypress would force-stop a session. DEC-018 permits an unconfirmed
        `s` and `c` and says nothing of the kind about force.
        """
        if not self.showing or self.tui.busy:
            return
        if message.action == FORCE:
            try:
                await self.confirm_force(message.session_value)
            finally:
                await self.tui.dismiss_force_overlay()
            return
        await self.tui.stop(message.action, message.session_value, self)

    async def confirm_force(self, session_value: str) -> None:
        """Re-read the record, ask the modal over this list, and issue only on a `True`.

        **The same chain `SessionDetailScreen.confirm_force` runs, entered from the list**, and
        the shape is copied deliberately rather than shared: read under the guard, re-check the
        policy before asking, ask, refresh on an abort without letting go, and take the guard
        off only for the call that takes it itself. What differs is *whether* the refusals and
        the refresh land anywhere at all — `refuse_stop` and `after_stop` both turn on
        `shows_the_acted_session`, so a session that moved under a rendered row is reported onto
        the list the owner is looking at, and the same event on a pane that shows no sessions is
        said in a toast and changes nothing on screen.

        **Defined on `ChoiceScreen`, and emphatically not on a plain mixin**, which is a
        requirement rather than a preference. `tests/architecture/
        test_confirmations_are_asked_from_screen_handlers.py` asserts that every direct caller
        of `ask_to_confirm` is a method on a class whose name ends in `Screen` — because
        DEC-025's whole protection is that the caller runs on the *screen's* message pump, so a
        suspension there holds back the events that would pop the modal out from under it. The
        plan for this task said "a mixin every `ChoiceScreen` carries"; a mixin is not a screen
        and would fail that sweep, so the base screen class *is* the mixin. Every position
        inherits it, and the sessions positions keep the exact behaviour they had.

        **What differs per position is `shows_the_acted_session`, and that is the point of
        putting this here rather than parameterising it.** A position that shows the session
        re-reads itself and reports refusals onto its own rows; a position that does not — the
        projects, limits and feed panes, and every wizard step — neither refreshes nor redraws,
        because re-reading a list that has nothing to do with the stopped session is not a
        refresh but destruction (the projects pane's `on_reveal` clears the filter the owner
        typed). So an abort on the sessions pane re-reads the listing and an abort on the feed
        pane does nothing at all, with no branch here asking which screen it is on.

        The guard is held across the read *and* the whole modal for the reasons the detail's
        twin gives at length: `action_back` runs on the app's pump while this runs on the
        screen's, so without it an escape landing inside the read pops this screen and the
        modal is pushed onto whatever the pop revealed. It is released before the stop, because
        `tui.stop` takes it itself and refuses outright when it is already held.
        """
        async with self.holding_the_guard():
            try:
                record = await self.tui.current_record(session_value)
            except Exception as error:
                # The detail's twin lets this raise, because `render_detail` has already
                # reported a failed read by the time it runs. Nothing has reported one here:
                # this is the first read on this path, and an exception escaping a binding
                # action exits the app.
                self.tui.report_store_failure(error, self)
                return
            if record is None:
                await self.refuse_stop()
                return
            if FORCE not in available_actions(record.state, record.orphan_provenance):
                # Asked before the question rather than only after the answer. `stop`
                # re-checks regardless — that is DEC-007's fourth mitigation and it is what
                # makes this safe rather than necessary — but a surface that opens a kill
                # confirmation it already knows it will refuse is asking the owner to
                # authorise nothing.
                await self.refuse_stop(
                    f"{ACTION_LABELS[FORCE]} is no longer available for this session. "
                    f"{explain_state(record.state, record.orphan_provenance)}"
                )
                return
            if not self.showing:
                return
            try:
                confirmed = await self.tui.ask_to_confirm(ForceConfirmModal.for_record(record))
            except Exception as error:
                _LOG.exception("the force confirmation could not be shown")
                self.announce(f"The confirmation could not be shown: {error} Nothing was stopped.")
                return
            if not confirmed:
                # Abort re-reads, for the reason the detail's twin gives: the owner may have
                # opened it only to look, and the session can have moved on while it was open.
                # Through `after_stop`, so an abort on a pane that shows no sessions leaves that
                # pane exactly as the owner left it — Escape must cost them nothing.
                await self.after_stop()
                return
        await self.tui.stop(FORCE, session_value, self)

    #: Whether this screen draws a sessions list with a cursor of its own.
    #:
    #: What it decides is where `RemoteAgentsTui.selected_session` looks: a position that owns
    #: a cursor answers from it, and every other position answers from the console's published
    #: selection. Getting that backwards is an F-key acting on a row the owner is not looking
    #: at, so a screen that draws sessions must say so rather than be recognised by its type --
    #: `tests/architecture/test_sessions_redraws_keep_the_cursor.py` pins the two together, so
    #: a position cannot gain `highlighted_session` and forget this.
    owns_session_cursor: ClassVar[bool] = False

    #: Whether this screen binds the bare row keys `a i r s f c m` on that cursor.
    #:
    #: **Not the same question as the flag above, and the difference is DEC-062's whole
    #: position.** That entry makes an unconfirmed `s`/`c` legal on `SessionsScreen` and
    #: `SessionsPaneScreen`, tied to `_draw_listing` resting a vanished row on nothing. It names
    #: no third position, and `DashboardScreen` is one: it owns a sessions cursor and
    #: deliberately binds none of those letters.
    #:
    #: So the session keys are offered by *this* flag rather than by `owns_session_cursor`. Where
    #: the bare letter is already legal, its F-key adds no hazard — it is the same act on
    #: the same cursor. Where it is not, the F-key may not smuggle an unconfirmed stop onto a
    #: cursor whose position was never argued for, and which on the dashboard is not even the
    #: focused widget.
    #:
    #: Pinned against the real bindings by `tests/architecture/
    #: test_the_function_keys_are_one_table.py`, so a screen cannot gain the row keys and forget
    #: this, or declare it and bind nothing.
    carries_row_keys: ClassVar[bool] = False

    def highlighted_session(self) -> str | None:
        """The session under this screen's cursor, or `None` where it has no sessions list.

        Declared here so the pairing above is a statement every screen makes rather than one
        two screens happen to make. It is **not** reached by `selected_session`, which calls
        the resolver only where `_position_kind` answers `ROWS` or `CURSOR`, and a screen
        carrying the row keys owns a cursor (`keys_without_cursor` in
        `test_the_function_keys_are_one_table.py`) — so only where
        `owns_session_cursor` is true. An earlier version of this
        docstring said it was, and justified itself with an `AttributeError` that cannot
        happen. Left in place because a base that declares the flag and not the method invites
        the next reader to conclude the two are independent, which is the drift the paired
        architecture check exists to stop.
        """
        return None

    #: Whether this screen is about **one particular session** rather than about a list.
    #:
    #: The third answer `owns_session_cursor` cannot give, and the one that keeps F9 on
    #: session A's detail from acting on session B. A detail, a rename and an inspect each own
    #: no cursor, so without this they resolve to whatever the sessions pane in another pane
    #: happens to highlight -- an F-key acting on a session the owner is not looking at, which is
    #: the same defect the flag above exists to prevent, one position along.
    #:
    #: Declared as "what this screen is about", not as "what it holds", and the difference is
    #: load-bearing: `InspectScreen` is about one session and carries only its captured output,
    #: so it declares this and answers `subject_session` with `None`. That combination is a
    #: **refusal** -- the resolver stops there rather than falling through to the published
    #: selection, which is exactly what a screen that cannot name its subject must do.
    about_one_session: ClassVar[bool] = False

    def subject_session(self) -> str | None:
        """The one session this screen is about, or `None` where it cannot name it.

        Only consulted where `about_one_session` is set; the pairing is the same shape as
        `owns_session_cursor` / `highlighted_session` above, and declared here for the same
        reason -- so it is a statement every screen makes rather than one three screens happen
        to make.
        """
        return None

    def text_entry(
        self,
        placeholder: str,
        *,
        validators: Sequence[Validator] = (),
        valid_empty: bool = True,
    ) -> None:
        """Hand the keyboard to the input, which only the text screens ever use.

        `validators` are Textual's, run on every change, and both of this surface's are
        wrappers that call the one function already holding the rule (`screens/validation.py`).
        Passing none leaves the entry unvalidated, which is right for the project filter: a
        query that matches nothing is a legitimate thing to have typed, not an error.

        `valid_empty` defaults to true because the entry it is most often shown for is the
        *optional* label, where empty means "skip" — the screen that requires a value says so.
        """
        if not self.showing:
            return
        self.show_choices(())
        entry = self.query_one("#filter", Input)
        entry.display = True
        entry.placeholder = placeholder
        # **Both of these are set before the value is cleared, and the order is load-bearing.**
        # `Input.value` is a reactive whose watcher validates the new value and posts `Changed`,
        # so assigning the value first would run whatever validators the entry was last given
        # under whatever `valid_empty` it was last given. Today that happens to be harmless —
        # the value is already `""` so the watcher does not fire, and Textual's own default for
        # `valid_empty` is `False`, which is what `NameScreen` wants anyway — but both of those
        # are coincidences of the current defaults rather than anything this code arranges. A
        # review found the whole "no rejection toast when the name entry opens" property
        # resting on them. Setting the contract first makes it arranged.
        entry.validators = list(validators)
        entry.valid_empty = valid_empty
        entry.value = ""
        # An entry the owner has not typed into yet is neither valid nor invalid, and it must
        # not open wearing the red border a previous screen's rejection left on the class list.
        entry.remove_class("-invalid", "-valid")
        self._last_rejection = None
        entry.focus()

    def announce_rejection(self, result: ValidationResult | None) -> None:
        """Say why the entry is refusing this value, once per distinct reason.

        Called from a screen's `on_input_changed`, so the owner is told at the keystroke that
        broke the rule rather than at the enter that submits it. The message is whatever the
        shared rule raised, so what is said while typing is word-for-word what used to be said
        on submit.

        **Deduplicated, and the dedup is the difference between telling and nagging.** Typing
        five characters past the label bound breaks the same rule five times; five identical
        toasts would bury the instruction the owner is still following under a stack of copies
        of one sentence. A new message is always announced, and the same one again is not —
        so correcting the value and breaking a *different* rule still speaks up.
        """
        if result is None or result.is_valid:
            self._last_rejection = None
            return
        message = "; ".join(result.failure_descriptions)
        if message == self._last_rejection:
            return
        self._last_rejection = message
        self.announce(message, severity="warning")

    def hide_entry(self) -> None:
        if not self.showing:
            return
        entry = self.query_one("#filter", Input)
        entry.value = ""
        entry.display = False

    def show_output(self, text: str) -> None:
        if not self.showing:
            return
        # One class, two rules. The pane appearing and the list disappearing are the same
        # fact — this screen is showing output — and asserting it twice imperatively is how
        # they could ever have disagreed.
        self.add_class("-showing-output")
        # `load_text` rather than the `text` setter only to say plainly that this replaces the
        # document and clears the edit history; the setter is documented as an alias for it.
        output = self.query_one("#output", TextArea)
        output.load_text(text)
        # **Hand the pane the keyboard, or the widget swap buys nothing.** A screen reaches
        # here through `show_choices(())`, which takes no focus because it has no rows, after
        # `hide_entry` has left the keyboard on an `Input` it just set `display = False` on. So
        # the focused widget was an invisible one, and `end`, `pagedown` and the arrows — the
        # whole reason this pane is a `TextArea` and not a `Static` — went nowhere. Measured
        # before the fix: `scroll y before/after keys: 0 0` on a 400-line capture.
        #
        # Focused here, in the shared path, rather than in `InspectScreen`: today that screen
        # is the pane's only caller, but the thing that must not be forgotten is the pairing —
        # revealing the pane and handing it the keyboard — and a second caller that forgot it
        # would reintroduce exactly this defect with nothing to catch it.
        #
        # Safe against the Back path: `TextArea._on_key` returns early on `read_only` *before*
        # the branch that consumes `escape` to move focus, so escape still reaches the app.
        output.focus()

    def hide_output(self) -> None:
        if not self.showing:
            return
        self.remove_class("-showing-output")

    # Interaction ---------------------------------------------------------------

    async def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Route a chosen row to this screen, and to nothing above it.

        `event.stop()` is **defensive, not load-bearing today** — stated precisely because an
        earlier draft of this docstring claimed the opposite. This diff removed the app-level
        `on_option_list_option_selected`, and neither `App` nor `Screen` defines one, so there
        is no second handler in the ancestor chain for the message to reach and stopping it
        changes nothing observable right now.

        It is kept because the window where that stops being true is *this stage*: Task 2.4
        deletes the remaining dispatch chain, and an app-level handler reappearing during that
        work — even briefly — would otherwise see every row selection a second time, after the
        screen had already acted on it. On a destructive confirm that is a second dispatch of
        a keypress the owner pressed once.
        """
        event.stop()
        # Every row `show_choices` builds carries its key as the option's id, so a `None`
        # here means a row this app did not construct — refuse it rather than dispatch on it.
        key = event.option_id
        if key is None or self.tui.busy:
            return
        if self.tui.screen is not self:
            # The second Enter of one read, on the row that left this screen: acting on it would
            # leave the screen beneath as well.
            return
        if _is_from_a_replaced_fill(event):
            # **A selection built against a fill this list no longer holds is not acted on**
            # (DEC-069). One terminal read can carry several Enters — autorepeat, a double tap,
            # buffered stdin over a laggy link — and the driver turns *all* of them into
            # selections before the first is handled. Each carries the `Option` it was built
            # from, so by the time the second arrives the first has usually re-rendered the
            # position and that object is gone from the list.
            #
            # What that was worth, measured: a resume whose session came back FAILED issued
            # **two** resumes, and two panes writing to one provider conversation is worse than
            # the two launches its sibling defect caused (BL-036). The launch half needed a
            # cursor guard on `ProfilesScreen`; this half could not reuse it, because a failed
            # resume leaves its cursor on a row (`New session` now), never `None`. Two guards
            # for one defect is what moved the fix here, where every selection is dispatched.
            #
            # Deliberately **not** a `busy` check: `busy` means "a command is in flight", and by
            # the time these arrive none is — `issue_resume` and `launch` both clear it in a
            # `finally` that runs before their FAILED branches. The true statement is about the
            # rows, so that is what is checked.
            _LOG.debug("a selection of %r was dropped: its row is not the one on screen now", key)
            return
        if key == _BACK:
            # **Handled here, once, because the failure paths render this row onto screens
            # that never asked for it.** `report_store_failure` and a failed read draw a
            # lone `_BACK` row onto whichever position's read failed — which can be any of
            # them — and a screen whose `choose` did not know about the key treated it as
            # data: the sessions list asked the store for a session called `\x00back`, the
            # project list answered "That project is no longer available. Refresh and try
            # again." Dead ends, on the path that runs when something is already broken, each
            # reporting a cause that is not the cause. Six screens had grown the same
            # three-line branch and three had not; BL-020 records the shape and says decide
            # once, which is what this is.
            #
            # The per-screen `_BACK` branches stay rather than being deleted as dead code,
            # and not out of caution: `choose` is called directly, by tests and by
            # `after_command`, without passing through this handler at all. Removing them
            # would make this the *only* route to Back, which is a narrower guarantee than
            # the one being added.
            #
            # Only `_BACK`. `_CANCEL` is left with the screens that render it, and the reason
            # is now weaker than it was: it used to have a genuine exception — the resume
            # confirmation meant "go back one step" by it where every other screen means
            # "unwind to the project list" — and that screen has since been removed, so the
            # surviving `_CANCEL` rows do agree. Hoisting it is therefore *possible* and is
            # deliberately not done here: it would be a second behaviour change riding along
            # with a removal, and the screens that render it are still the ones that know what
            # they mean by it.
            await self.tui.go_back()
            return
        await self.choose(key)

    async def redraw_after_failure(self) -> None:
        """Redraw this position after a command raised, moving the cursor off what failed.

        **A hook rather than a literal, because the right redraw depends on what the rows
        are.** Every failure path in `app.py` used to write `show_choices(((_BACK, "Back"),))`
        directly, and that is correct for a screen describing *one* record: it takes the
        cursor off the button that just failed, so a second enter cannot re-issue the command
        as a blind retry, and the one thing left to do really is go back.

        It is wrong for a screen whose rows are a **listing**. `show_choices` clears and
        redraws rather than appending, so the same call on the managed-sessions list replaces
        every row with a lone `Back` — hiding N-1 sessions that are working fine because one
        stop raised. That is the defect ask 6 was filed about, one level up and with a larger
        blast radius, and it became reachable the moment a listing started calling `tui.stop`.
        Found by the Stage 2 Tier-1 review.

        The default is the old literal, so every screen that was right stays byte-identical;
        `SessionsScreen` overrides it. Async because a listing has to re-read to redraw, and a
        hook that could not await would force the override back into the caller.

        **The status sentence moved in here with the redraw, and for the same reason.** It was
        written beside the caller as "Go back and open the session again to see its current
        state." — true on a detail, where the redraw has left a lone `Back` row and there is
        nothing else to do. On the *list* it tells the owner to go somewhere they already are,
        about a session whose current state the re-read has just put back on screen. Telling
        someone to navigate away from the position they are standing on is the defect ask 6 was
        reported for, and it survived the gate because the tests assert the toast rather than
        the status line. Found by the master close-out evaluator, driving both surfaces.
        """
        self.show_choices(((_BACK, "Back"),))
        self.set_status("Go back and open the session again to see its current state.")

    async def after_command(self) -> None:
        """What this screen does once a command it asked for has landed.

        Re-read in place, which is right for every screen that issues a command: the owner
        stays where they are and the rows are redrawn from the store.

        **Two screens reach this now, not one.** It was written when the session detail was
        the only caller of `tui.stop`, and its own wording said so; the sessions list became a
        second caller when `s`, `c` and `f` moved onto it. Nothing had to change — the
        implementation is `self.on_reveal()`, which each screen already defines as "read what
        I show again" — but a comment naming one caller is how the next reader concludes the
        other path does not come through here.

        **Nothing overrides this today, and the docstring here used to say something did.**
        The override was the two confirmations, which left themselves after issuing so the
        detail beneath came back refreshed. Both are `ModalScreen`s now, dismissed by the
        answer before the command is issued at all, so the only caller of this is the detail
        and the only implementation is this one.

        Kept rather than inlined because the question it asks — "am I a position the owner
        should stay on after this?" — is still the screen's own, and an earlier version that
        guessed it from stack depth popped the detail out from under a graceful stop. A seam
        with one implementation is cheap; re-deriving it from the stack is what was expensive.
        Worth revisiting in the presentation sub-plan if no second implementation appears.
        """
        await self.on_reveal()

    async def choose(self, key: str) -> None:
        """Act on the row the owner selected. Overridden by every concrete screen."""


class GatheredSelectionScreen(ChoiceScreen):
    """A review position whose work is a gathered selection rather than a typed entry.

    The last screen of such a flow holds everything the owner chose across the screens behind
    it, and holds none of it in a widget. Its entry was committed a screen ago and hidden, so
    the inherited `work_in_flight` would answer "nothing in flight" while a whole flow's worth
    of choices sat one keystroke from being discarded with no way back to them.

    **It has one subclass, `ProjectReviewScreen`, and that is the whole of the story rather
    than an erosion of it.** This was extracted when *two* screens answered identically — the
    project review and the launch review — with the same two properties and the same
    twelve-line argument copy-pasted between them. The launch review has since been removed
    outright: DEC-033 took the label step that gave it something to protect, and what was left
    held two list selections that escape gives back in two keystrokes. So the class is down to
    one subclass, which is one more than none, and it stays because the screen that needs it
    needs it. `ProjectReviewScreen` holds a *typed* project name that `NameScreen.populate`
    clears, so its work is still work escape cannot give back — which is the test of whether
    this class is a principled distinction or a convenient one.

    Two near-identical bodies are two chances for a later edit to fix one and
    miss the other, and the pair has to move together: `work_at_risk` is only correct for
    these screens *because* `work_in_flight` is unconditionally true, and a screen that
    changed one without the other would either warn about nothing or fail to warn at all.

    `work_at_risk` is deliberately the empty string rather than a summary of the selection.
    The quit warning has a sentence for work it cannot name, and inventing one here would mean
    keeping a rendering of the gathered state in step with the screens that gather it — a
    second place to drift, to say something the owner can already see on the screen they are
    looking at.
    """

    @property
    def work_in_flight(self) -> bool:
        return True

    @property
    def work_at_risk(self) -> str:
        return ""
