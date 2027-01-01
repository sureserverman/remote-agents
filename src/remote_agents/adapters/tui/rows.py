"""How the local surface draws a row: a glyph, aligned columns, colour through theme variables.

Every list on this surface -- sessions, projects, limits, the feed -- is an `OptionList`
whose rows are `Content`. `Content` rather than a string because a row is coloured per field
(the state word in its group's colour, the age muted, the gauge's fill in `$primary`), and rather
than `rich.text.Text` because a Rich style names a concrete colour while a Content style may
name a **theme variable**, which is the only way a row can follow the theme without this module
knowing which one is in force.

**Nothing here parses markup.** Every piece of text arrives through `Content(text)` or a
`(text, style)` pair in `Content.assemble`, so an owner's label or an agent's words containing
`[bold]` are drawn as those five characters -- the property `markup=False` on the widgets already
holds, kept here for the same reason (`tests/unit/adapters/tui/test_row_markup.py`).

**Columns are laid out to a measured width, not to CSS.** An `OptionList` row is one line of
content with no grid inside it, so a right-aligned age column exists only if the row is padded to
the pane's width. `columns` does that: one flexible cell takes what the fixed ones leave and is
ellipsised, the rest are padded to the widest member of their column. A pane that has not been
laid out yet reports width 0, and the row is then joined without padding -- the same fallback the
feed's continuation rows already make.

The decisions -- which word, which group, whether a gauge is drawn -- are `application/
session_views.py`'s. This module only places and colours what it is handed (DEC-043).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from textwrap import wrap

from rich.cells import cell_len
from textual.content import Content

from remote_agents.application.project_sessions import HistoryRow
from remote_agents.application.session_views import (
    FIXED_LIMIT_WINDOWS,
    SUMMARY_MONTH_LABEL,
    SUMMARY_SHORTEST_NAME,
    LimitAmount,
    LimitRow,
    LimitWindow,
    SessionRowParts,
    StateGroup,
    countdown,
    group_counts,
    is_pooled,
    long_windows,
    pace_cell,
    percent_gauge,
    row_cells,
    stacked_label,
    summary_fit,
    summary_label,
    summary_mark,
    summary_window,
)
from remote_agents.domain.models import SessionRecord
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.ports.limit_account import RowLayout

MUTED = "$text-muted"
TEXT = "$foreground"
"""Default text, stated: a disabled option line is drawn `$text-muted`, so a segment the spec
draws in the default colour on such a line has to name it. The theme's foreground, not `$text`,
which Textual resolves to a contrast white or black."""
DIM = "$text-dim"

GROUP_STYLE: dict[StateGroup, str] = {
    StateGroup.ACTIVE: "$success",
    StateGroup.IN_TRANSITION: "$warning",
    StateGroup.NEEDS_ATTENTION: "$error",
    StateGroup.PRESERVED: MUTED,
}
"""The colour of a bucket's glyph and state word. Colour is the second signal; the glyph and
the word are the first, and they survive `NO_COLOR` unchanged (DEC-010)."""

GROUP_GLYPH: dict[StateGroup, str] = {
    StateGroup.ACTIVE: "●",
    StateGroup.IN_TRANSITION: "●",
    StateGroup.NEEDS_ATTENTION: "●",
    StateGroup.PRESERVED: "○",
}
"""A filled dot for anything that is or was live and an open one for a pane kept only for
reading -- the one distinction a monochrome terminal can still make between the four."""

GROUP_STATUS_WORD: dict[StateGroup, str] = {
    StateGroup.ACTIVE: "running",
    StateGroup.IN_TRANSITION: "starting",
    StateGroup.NEEDS_ATTENTION: "attention",
    StateGroup.PRESERVED: "preserved",
}
"""How the status line's count names each bucket: `● 2 running · ● 1 starting · …`."""

KIND_GLYPH: dict[ActivityKind, str] = {
    ActivityKind.NEEDS_ANSWER: "?",
    ActivityKind.COMPLETED: "✓",
    ActivityKind.PAUSED: "‖",
    ActivityKind.INTERRUPTED: "⊘",
    ActivityKind.LIMIT_REACHED: "!",
    ActivityKind.OUTPUT_LIMIT: "!",
    ActivityKind.MODEL_CHANGED: "⇄",
}

KIND_STYLE: dict[ActivityKind, str] = {
    ActivityKind.NEEDS_ANSWER: "$accent",
    ActivityKind.COMPLETED: "$success",
    ActivityKind.PAUSED: "$primary",
    ActivityKind.INTERRUPTED: "$warning",
    ActivityKind.LIMIT_REACHED: "$warning",
    ActivityKind.OUTPUT_LIMIT: "$warning",
    ActivityKind.MODEL_CHANGED: "$warning",
}

#: A feed row older than this is drawn entirely muted: it is history, and the eye should land
#: on what is recent.
FEED_HISTORY_AGE = timedelta(hours=24)

#: How many cells the identity-and-detail cell must be left before the kind *word* is worth its
#: column. Below it the glyph stands alone for the kind, so project, agent and sequence stay on
#: screen at the dashboard's narrow feed region.
FEED_NARROW_ROOM = 24

#: The gauge column's floor. `████████ 100%` is thirteen cells and an understated Claude ceiling
#: renders wider still (the percent is deliberately unclamped), so this is a floor and the
#: column grows to its widest member.
GAUGE_COLUMN = 12

#: The widest share a context gauge prints at or under its ceiling, `100%`.
SHARE_CELLS = 4

NO_GAUGE = "—"

#: Cursor marker for session lists. Reserve its column so arrow keys never shift the rows.
#: The session shown in the console's left pane has its own persistent label.
ACTIVE_MARKER = "▸"

#: The colour of the active row's marker and identity. `$warning` is the surface's yellow, read
#: through the theme like every other colour here rather than written as a literal.
ACTIVE_STYLE = "$warning"

_GUTTER = 1


def text(value: str, style: str | None = None) -> Content:
    """One piece of literal text, optionally styled. Never parsed as markup."""
    return Content.assemble((value, style)) if style else Content(value)


def columns(
    cells: Sequence[tuple[Content, int | None]], width: int | None, *, flexible: int
) -> Content:
    """Lay cells out on one line: fixed cells padded to their width, one cell taking the rest.

    `cells` are `(content, column_width)` pairs; a `None` width is the cell's own length. The
    cell at index `flexible` is padded or ellipsised to whatever `width` leaves after the others
    and their gutters. With no usable width the cells are simply joined, which is what a pane
    reports before its first layout.
    """
    room = flexible_room(cells, width, flexible=flexible)
    if room is None:
        return _join(cell for cell, _width in cells)
    placed: list[Content] = []
    for index, (cell, column) in enumerate(cells):
        if index == flexible:
            placed.append(cell.truncate(room, ellipsis=True, pad=True))
            continue
        target = cell.cell_length if column is None else column
        placed.append(cell.truncate(target, ellipsis=True, pad=True))
    return _join(placed)


def flexible_room(
    cells: Sequence[tuple[Content, int | None]], width: int | None, *, flexible: int
) -> int | None:
    """How many cells `columns` gives its flexible cell, or None when it lays nothing out to a
    width -- no usable width yet, or too little room to be worth truncating into."""
    if width is None or width <= 0:
        return None
    fixed = sum(
        (cell.cell_length if column is None else column)
        for index, (cell, column) in enumerate(cells)
        if index != flexible
    )
    room = width - fixed - _GUTTER * (len(cells) - 1)
    return None if room < 4 else room


def _join(cells) -> Content:
    joined = Content("")
    gutter = Content(" " * _GUTTER)
    for index, cell in enumerate(cells):
        if index:
            joined = joined + gutter
        joined = joined + cell
    return joined


# --- sessions -----------------------------------------------------------------------------


def session_glyph(group: StateGroup) -> Content:
    return text(GROUP_GLYPH[group], GROUP_STYLE[group])


def gauge_content(gauge: str | None) -> Content:
    """The bar with its fill in `$primary` and its track in `$secondary`, then the share; the
    count alone, uncoloured, where no window is known; or an
    em dash, dim, where `session_row_parts` has no reading to draw."""
    if gauge is None:
        return text(NO_GAUGE, DIM)
    bar, _space, share = gauge.partition(" ")
    if not share:  # a bare count: no window is known, so nothing here is a bar
        return text(f"{gauge} ")
    filled = bar.rstrip("░")
    empty = bar[len(filled) :]
    # Right-aligned, as the limits pane's percents are: a column of figures is compared down
    # its right edge (BL-047).
    tail = f" {share:>{SHARE_CELLS}}"
    return Content.assemble((filled, "$primary"), (empty, "$secondary"), (tail, None))


def session_content(
    parts: SessionRowParts,
    *,
    width: int | None,
    state_width: int,
    age_width: int,
    gauge_width: int,
    active: bool | None = None,
    displayed: bool = False,
) -> Content:
    """One session row: `glyph identity #n  state  age  gauge`, the identity taking the slack.

    A preserved row's identity is muted whole, not just its glyph -- the row is there to be
    found, not to be scanned past what is live. The sequence is always muted: it is the handle
    the row keys act on, and the name is what the eye reads first.

    `active` has **three** values and the third is not a `False` in disguise. `None` means this
    listing marks no active session at all and the marker column is not drawn -- the dashboard's
    sessions region, which binds none of the row keys and so has nothing to mark. `True` and
    `False` both reserve the column, so a listing that marks one does not reflow by two cells
    the moment nothing is active.

    The active row's **identity** takes `ACTIVE_STYLE` rather than the whole row taking it: the
    state word keeps its group's colour, which is the row's other signal and the one a stop key
    is about to be checked against. It overrides the preserved mute deliberately -- a preserved
    row that is the target of `c` is not a row to be scanned past.
    """
    if active:
        identity_style: str | None = ACTIVE_STYLE
    elif parts.group is StateGroup.PRESERVED:
        identity_style = MUTED
    else:
        identity_style = None
    identity = Content.assemble((parts.identity, identity_style), (f" #{parts.sequence}", MUTED))
    if displayed:
        identity = Content("◀ open ").stylize("bold") + identity.stylize("bold")
    if parts.note:
        identity = identity + Content.assemble((f" · {parts.note}", MUTED))
    cells = [
        (session_glyph(parts.group), 1),
        (identity, None),
        (text(parts.state, GROUP_STYLE[parts.group]), state_width),
        (text(parts.age, MUTED), age_width),
        (gauge_content(parts.gauge), gauge_width),
    ]
    if active is not None:
        marker = text(ACTIVE_MARKER, ACTIVE_STYLE) if active else Content(" ")
        cells = [(marker, 1), *cells]
    flexible = 1 if active is None else 2
    if parts.git:
        # The git token goes after the identity and its note, and only whole: at the narrow
        # width it is dropped before a single cell of the name is (`with_token`'s rule).
        room = flexible_room(cells, width, flexible=flexible)
        token = f" · {parts.git}"
        unlaid = width is None or width <= 0
        if unlaid or (room is not None and cells[flexible][0].cell_length + len(token) <= room):
            cells[flexible] = (cells[flexible][0] + Content.assemble((token, MUTED)), None)
    return columns(cells, width, flexible=flexible)


def session_contents(
    rows: Sequence[SessionRowParts],
    width: int | None,
    active: int | None = None,
    *,
    marks_active: bool = False,
    displayed: int | None = None,
) -> list[Content]:
    """Every row of one listing, with the state, age and gauge columns aligned across them.

    `marks_active` is what reserves the marker column, and `active` is the index inside it --
    `None` for a listing that marks the column but has nothing active right now, which is what
    a sessions position looks like between a vanished target and the owner choosing a new one.
    A caller that marks nothing (the dashboard's region) leaves both alone and draws the row it
    always drew.
    """
    if not rows:
        return []
    state_width = max(len(parts.state) for parts in rows)
    age_width = max(len(parts.age) for parts in rows)
    gauge_width = max(GAUGE_COLUMN, *(gauge_content(parts.gauge).cell_length for parts in rows))
    return [
        session_content(
            parts,
            width=width,
            state_width=state_width,
            age_width=age_width,
            gauge_width=gauge_width,
            active=(index == active) if marks_active else None,
            displayed=index == displayed,
        )
        for index, parts in enumerate(rows)
    ]


def history_contents(rows: Sequence[HistoryRow], width: int | None) -> list[Content]:
    """A project's earlier conversations as `agent  age  description`, the first two columns
    aligned across the rows and the description cut to what is left. A row's warning goes under
    it, whole, on as many lines as the width takes."""
    if not rows:
        return []
    agent_width = max(len(row.agent) for row in rows)
    age_width = max(len(row.age) for row in rows)
    return [
        columns(
            [
                (text(row.agent), agent_width),
                (text(row.age, MUTED), age_width),
                (text(row.described, None if row.summary.description else MUTED), None),
            ],
            width,
            flexible=2,
        )
        + _warning_lines(row.warning, width)
        for row in rows
    ]


def _warning_lines(warning: str | None, width: int | None) -> Content:
    """`⚠ warning` on lines of its own, or nothing. Broken here: the list does not wrap."""
    if warning is None:
        return Content("")
    said = f"⚠ {warning}"
    room = width if width is not None and width > 0 else len(said) + 2
    lines = wrap(said, max(room, 12), initial_indent="  ", subsequent_indent="    ")
    return text("".join(f"\n{line}" for line in lines), ACTIVE_STYLE)


def session_counts_content(records: Sequence[SessionRecord]) -> Content:
    """`● 2 running · ● 1 starting · ● 2 attention · ○ 1 preserved`, empty buckets omitted.

    Counted from the same tuple the rows were drawn from (one read, never two). The glyph
    carries the group's colour; the count and word are plain, so the sentence survives
    `NO_COLOR` as `● 2 running` and still says which is which by the word.
    """
    pieces: list[Content] = []
    for group, count in group_counts(records).items():
        if not count:
            continue
        piece = Content.assemble(
            (GROUP_GLYPH[group], GROUP_STYLE[group]), (f" {count} {GROUP_STATUS_WORD[group]}", None)
        )
        pieces.append(piece)
    joined = Content("")
    for index, piece in enumerate(pieces):
        if index:
            joined = joined + Content(" · ")
        joined = joined + piece
    return joined


# --- projects -----------------------------------------------------------------------------


#: The registered column's width: `unregistered`, the longer of its two words.
PROJECT_REGISTRATION_WIDTH = 12


def project_row_content(
    name: str,
    registered: bool,
    last_used: datetime | None,
    width: int | None,
    *,
    marked: bool = False,
) -> Content:
    """`▸ name` taking the slack, `registered`/`unregistered` in a 12-cell column, then its
    last-launch age, muted, against the right edge; an em dash, dim, for a project never
    launched. The catalogue entry already carries the registration, as its group.

    `marked` draws the cursor's `▸` in the sessions list's marker style; every other row keeps
    the two cells blank, so the names stay in one column as the cursor moves."""
    from remote_agents.application.relative_time import age

    registration = text("registered", MUTED) if registered else text("unregistered", DIM)
    used = text(age(last_used), MUTED) if last_used is not None else text(NO_GAUGE, DIM)
    marker = text(ACTIVE_MARKER, ACTIVE_STYLE) if marked else Content(" ")
    named = Content.assemble(marker, " ", Content(name))
    return columns(
        [(named, None), (registration, PROJECT_REGISTRATION_WIDTH), (used, None)],
        width,
        flexible=0,
    )


# --- limits -------------------------------------------------------------------------------
#
# The limits pane, in three layouts (SPEC R6, R13, R14): **wide**, one line per account, where the
# table fits the pane with its eight-cell week bar; **stacked**, a line for the account and one per
# window, where it does not; and **compact**, one line per account, for the dashboard's region when
# it is too short for the stacked rows. Which of the first two is decided once per render, from
# the fixed columns and the width, so no reading can flip it as it ages.
#
# The rows arrive in the order they are drawn in (`limit_rows`): the fixed grid, then the rows of
# named cells. No layout moves one, and each says in a row only what is about its figures: a
# note, the banked resets and the source are in the opened row (Enter).
#
# Every line is first built as `(text, style)` segments, because three things have to be done to
# a line as a whole -- cut with an ellipsis, wrapped under a hanging indent, trimmed of trailing
# blanks -- and each is a statement about cells, which a `Content` would have to be taken apart
# to answer. The segments become a `Content` at the end (`_content`).

_Segments = list[tuple[str, str | None]]

#: How many cells `percent_gauge` draws, asked of it rather than written down again. The
#: number is `session_views._GAUGE_CELLS`' to own (DEC-043), and a second copy here would be a
#: lockstep site that nothing checks: the gauge would change width and this pane would keep
#: reserving the old one.
_GAUGE_WIDTH = len(percent_gauge(0))

#: From how wide a pane the week gauge widens, and to how many cells (DEC-106). A pace tick
#: at 8 cells moves in 12.5% steps -- nearly a day of a week -- so where there is room the week
#: bar doubles. Only the week: a 5h window has no pace, and a wider bar would say nothing more.
#: Not where doubling would ellipsise a name the eight-cell table has room for (`_limit_columns`).
_WIDE_PANE = 70
_WIDE_WEEK_GAUGE = 16

#: The pace tick: where an even spend would stand today, drawn inside the bar it measures.
PACE_TICK = "┃"

#: What F1 says about the marks the pane draws without naming them. It lived on the pane's
#: bottom border until the redesign moved it to help (R5), so the border can carry the read time.
LIMITS_LEGEND = (
    f"{PACE_TICK} where an even spend would be today · ↻ time until the window resets"
    f" · {SUMMARY_MONTH_LABEL} the month"
)

#: The widest short pace, `▲100`. Room is asked for all of it, whatever today's figure is, so a
#: reading does not move the pace from the windows' lines to the account's.
_MARK_CELLS = 4

#: What a slot says of a spent window.
_AT_LIMIT = ("■ at limit", "$error")

#: A figure that is not drawn: an unpublished window's track, so that no data is not zero (R8).
_NO_DATA = "·"

#: The slot after the bars is headed `vs pace` whenever any row fills it.
_PACE_HEADING = "vs pace"

# The narrowest the profile column is squeezed to *to keep the wide layout* is the one-line
# summary's floor, `SUMMARY_SHORTEST_NAME`: six cells, `claude`'s length, which leaves `curso…`
# and `openc…` told apart. Above the stacked floor on purpose -- there the alternative to a
# short name is three lines per agent where there was one.

#: The gap between the profile and its first window, and between one window and the next. Two
#: rather than `_GUTTER`'s one, deliberately: it marks a group boundary against the single
#: spaces inside a window cell.
_GROUP_GUTTER = 2

#: What a fixed window's percent column is: `100%` and `full` are both four cells.
_PERCENT_CELLS = 4

#: A row opened with Enter indents its facts by this much, and its banked resets' column.
_FACT_INDENT = 10

#: The width a layout is built to when the pane has not been laid out yet: nothing is cut,
#: wrapped or shed, and the real width redraws it after the first refresh.
_UNBOUNDED = 10_000


def _percent_style(percent: int) -> str:
    if percent < 50:
        return "$success"
    if percent <= 85:
        return "$warning"
    return "$error"


def pace_text(delta: int) -> str:
    """`on pace`, `▲ 14 over` or `▼ 7 under`: the surface's words for `pace_delta` (DEC-043).

    The arrow and the word carry the direction, so the colour `pace_style` adds is a second
    signal and never the only one (DEC-010).
    """
    if delta == 0:
        return "on pace"
    return f"▲ {delta} over" if delta > 0 else f"▼ {-delta} under"


def pace_style(delta: int) -> str:
    """On or under pace `$success`; over by up to 25 points `$warning`; further `$error`."""
    if delta <= 0:
        return "$success"
    if delta <= 25:
        return "$warning"
    return "$error"


# --- segments: cutting, wrapping, trimming ------------------------------------------------


def _width(line: _Segments) -> int:
    return sum(cell_len(text) for text, _style in line)


def _merged(cells: Iterable[tuple[str, str | None]]) -> _Segments:
    out: _Segments = []
    for char, style in cells:
        if out and out[-1][1] == style:
            out[-1] = (out[-1][0] + char, style)
        else:
            out.append((char, style))
    return out


def _trim(line: _Segments) -> _Segments:
    """The line without its trailing blanks, which align nothing and only inflate its length."""
    out = list(line)
    while out:
        text, style = out[-1]
        stripped = text.rstrip()
        if stripped:
            out[-1] = (stripped, style)
            break
        out.pop()
    return out


def _cut(line: _Segments, width: int) -> _Segments:
    """A line too wide for its pane ends in an ellipsis, as the widget would end it."""
    if _width(line) <= width:
        return line
    out: _Segments = []
    room = width - 1
    for text, style in line:
        head = ""
        for char in text:
            step = cell_len(char)
            if step > room:
                room = 0
                break
            head += char
            room -= step
        if head:
            out.append((head, style))
        if room <= 0:
            break
    return [*out, ("…", out[-1][1] if out else None)]


def _wrap(line: _Segments, width: int, indent: int) -> list[_Segments]:
    """Break a line at spaces to fit `width`, continuing under a hanging indent."""
    if _width(line) <= width:
        return [line]
    indent = min(indent, width // 2)
    cells = [(char, style) for text, style in line for char in text]
    rows: list[list[tuple[str, str | None]]] = []
    while sum(cell_len(char) for char, _style in cells) > width:
        fit, used = 0, 0
        for char, _style in cells:
            if used + cell_len(char) > width:
                break
            used += cell_len(char)
            fit += 1
        at = next((i for i in range(fit, indent, -1) if cells[i][0] == " "), fit)
        head, cells = cells[:at], cells[at:]
        while cells and cells[0][0] == " ":
            cells = cells[1:]
        rows.append(head)
        cells = [(" ", None)] * indent + cells
    rows.append(cells)
    return [_merged(row) for row in rows]


def _content(line: _Segments) -> Content:
    return Content.assemble(*_trim(line))


# --- one window's pieces ------------------------------------------------------------------


def _gauge(percent: int, cells: int, expected: int | None, fill: str | None = None) -> _Segments:
    """A window's bar as segments, with the pace tick in it when `expected` is given.

    The tick sits at `round(expected/100 * cells)`, clamped to the last cell so a spent window
    still draws it inside. It replaces the cell it lands on rather than widening the bar, and it
    is `$text`; the fill keeps its threshold colour on both sides of it and the track stays
    `$secondary`, so the glyph alone marks where an even spend would be (DEC-010).
    """
    bar = percent_gauge(percent, cells)
    filled = len(bar.rstrip("░"))
    colour = fill or _percent_style(percent)
    tick = None if expected is None else min(cells - 1, max(0, round(expected / 100 * cells)))
    return _merged(
        (PACE_TICK, "$text")
        if index == tick
        else (char, colour if index < filled else "$secondary")
        for index, char in enumerate(bar)
    )


def limit_gauge_content(
    percent: int, cells: int, expected: int | None, *, fill: str | None = None
) -> Content:
    """`_gauge` as a `Content`. `fill` overrides the threshold colour (a stale reading's)."""
    return Content.assemble(*_gauge(percent, cells, expected, fill))


def _percent_text(window: LimitWindow) -> str:
    """R8: a spent window says `full`, four cells like `100%`."""
    return "full" if window.percent >= 100 else f"{window.percent}%"


def _reset(row: LimitRow, window: LimitWindow) -> str:
    """`session_views.countdown`: none when the provider published none or the reading is stale.

    A countdown on a stale number is a claim about the present made from the past, which is why
    a stale row draws none and dates itself in its slot (`_slot`).
    """
    return countdown(row, window) or ""


def _window_gauge(
    row: LimitRow, window: LimitWindow, cells: int, *, tick: bool = True
) -> _Segments:
    """A window's bar. A stale reading's is muted and has no tick: it is a picture of the past."""
    if row.stale_for is not None:
        return _gauge(window.percent, cells, None, MUTED)
    return _gauge(window.percent, cells, window.expected_percent if tick else None)


def _slot(row: LimitRow) -> _Segments:
    """R9: the one slot after a row's bars, in words. A stale date, else a hit limit, else the
    row's pace.

    Words and a glyph in every case, so each state is told in monochrome (DEC-010). A row
    with no figure has nothing to say here: its absence phrase is its line. It speaks for the
    windows in the row's columns alone: a window no column holds has a line and a slot of its
    own (`_window_slot`), dated by the row's.
    """
    if row.silent:
        return []
    if row.stale_for is not None:
        return [(f"as of {row.stale_for}", MUTED)]
    if any(isinstance(cell, LimitWindow) and cell.percent >= 100 for cell in row_cells(row)):
        return [_AT_LIMIT]
    paced = pace_cell(row)
    return [] if paced is None else [(pace_text(paced.pace_delta), pace_style(paced.pace_delta))]


def _window_slot(row: LimitRow, window: LimitWindow) -> _Segments:
    """The slot of a line one window has to itself: at its limit, else its own pace."""
    if row.stale_for is not None:
        return []
    if window.percent >= 100:
        return [_AT_LIMIT]
    delta = window.pace_delta
    return [] if delta is None else [(pace_text(delta), pace_style(delta))]


def _window_label(window: LimitWindow) -> str:
    """The word a stacked line starts with: a pool's own name, else its column's (`wk`)."""
    return window.name or stacked_label(window.label)


def _name(row: LimitRow, room: int) -> str:
    """The agent's name, ellipsised into `room` cells when the name is what does not fit."""
    if cell_len(row.shown) <= room:
        return row.shown
    return row.shown[: max(room - 1, 0)] + "…"


def openable(row: LimitRow) -> bool:
    """Whether Enter has anything to open on this row: a reading or an inventory (R12), or the
    switch that would give it one."""
    return not row.silent or row.banked is not None or row.switch is not None


# --- the column set -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _LimitColumns:
    """The column widths of one wide render, measured across every row in it.

    Measured across the **set**, never from the first row, for the reason `session_contents`
    already takes its maxima across the whole listing: the widths are a property of the table,
    and one derived from `rows[0]` is correct exactly until an agent drops out of the read and
    the order changes. `test_the_columns_are_a_property_of_the_set_not_of_the_first_row` is
    that failure written down.
    """

    profile: int
    reset: int
    """The countdown column: the widest countdown in the render, three cells at least."""
    week_gauge: int = _GAUGE_WIDTH
    """How many cells the week column's bar is drawn in: `_WIDE_WEEK_GAUGE` where the table fits."""
    slot: int = 0
    """The slot after the bars: the widest of `vs pace` and what each line says there, or 0."""

    def cells(self, column: int) -> int:
        """A column's bar: the week's may be doubled, and a row of named cells borrows both."""
        return self.week_gauge if FIXED_LIMIT_WINDOWS[column] == "week" else _GAUGE_WIDTH

    def cell(self, column: int) -> int:
        """One window's cell: bar, one space, the percent, two spaces, the countdown."""
        return self.cells(column) + 1 + _PERCENT_CELLS + 2 + self.reset

    def long_cells(self) -> int:
        """The bar of a window no column holds: from where the first column's bar starts to where
        the last one's ends, so what follows it stands in the last column's own cells."""
        last = len(FIXED_LIMIT_WINDOWS) - 1
        return sum(self.cell(at) + _GROUP_GUTTER for at in range(last)) + self.cells(last)


def _table_width(columns: _LimitColumns) -> int:
    """How wide the table is: the profile and both columns, at their widths, and the slot."""
    windows = sum(_GROUP_GUTTER + columns.cell(at) for at in range(len(FIXED_LIMIT_WINDOWS)))
    return columns.profile + windows + ((_GROUP_GUTTER + columns.slot) if columns.slot else 0)


def _limit_columns(rows: Sequence[LimitRow], width: int | None = None) -> _LimitColumns:
    """The column widths, measured across every line, and the profile narrowed to fit."""
    reset = max(
        [
            3,
            *(len(_reset(row, window)) for row in rows for window in row.windows),
        ]
    )
    profile = max((len(row.shown) for row in rows), default=0)
    slots = [_slot(row) for row in rows]
    slots += [_window_slot(row, window) for row in rows for window in long_windows(row)]
    slot = max(map(_width, slots), default=0)
    columns = _LimitColumns(
        profile=0, reset=reset, slot=max(slot, len(_PACE_HEADING)) if slot else 0
    )
    # **The doubled bar never costs a name its room.** Where the table fits at eight cells with
    # every name whole but not at sixteen, doubling only ellipsised the names: `cursor-agent`
    # read `cursor-…` at 70 cells and whole at 69 and 74 (the owner's ask, 2026-10-17).
    # Nor a long name its cells (BL-139, closed 2026-11-19): where neither table fits every name
    # whole, the plain bar leaves the name column eight cells more, so the bar doubles there only
    # when the plain table would stack anyway.
    if width is not None and width >= _WIDE_PANE:
        wide = replace(columns, week_gauge=_WIDE_WEEK_GAUGE)
        fits_wide = profile + _table_width(wide) <= width
        plain_stacks = SUMMARY_SHORTEST_NAME + _table_width(columns) > width
        if fits_wide or plain_stacks:
            columns = wide
    # **A long name gives way before the table stacks.** The profile column is the widest name,
    # and `cursor-agent`, drawn until 0.88.1, was twice `claude`: its six extra cells took a
    # 76-cell pane from one line per agent to three. So where the table would fit with a
    # narrower name column, the column narrows to what fits, never below
    # `SUMMARY_SHORTEST_NAME`, and a longer name is ellipsised into it. From the names and the
    # width alone, never from which rows have a reading, so the layout cannot flip as a reading
    # ages.
    rest = _table_width(columns)
    if width is not None and SUMMARY_SHORTEST_NAME + rest <= width < profile + rest:
        profile = width - rest
    return replace(columns, profile=profile)


def _fits_wide(rows: Sequence[LimitRow], columns: _LimitColumns, width: int) -> bool:
    """Whether the wide table fits `width`: from the columns and the names, not from a reading.

    A silent row is a name and a phrase, and a phrase too long for the pane stacks it too
    (`sign in to` and a long name is the one that did at 70).
    """
    if all(row.silent for row in rows):
        return False
    silent = max(
        (
            columns.profile + _GROUP_GUTTER + cell_len(row.absence or "")
            for row in rows
            if row.silent
        ),
        default=0,
    )
    return max(_table_width(columns), silent) <= width


# --- the opened row (R12) -----------------------------------------------------------------


def _opened(row: LimitRow, width: int) -> list[_Segments]:
    """The opened row (R12): every window, and the facts the resting pane does not say.

    A window is its share used, its pace in full where it has one, and its reset. A month has the
    day of its reset too, and the even daily share of what is left of it. After them,
    the switch that would fill a silent row, the reading's age and source, and the banked
    resets.

    Every line wraps at a space under a hanging indent: ten cells for a fact, more where a label
    of the row is longer, and the kind's own column for a banked reset. Labels are muted; pace
    words and `unusable now` keep their own colours.
    """
    lines: list[tuple[_Segments, int]] = []
    labels = [window.label for window in row.windows if window.counted]
    labels += [amount.label for amount in row.amounts]
    label_w = max(_FACT_INDENT - 4, *map(cell_len, labels), 0)

    def fact(label: str, *segments: tuple[str, str | None]) -> None:
        lines.append(([(f"  {label:<{label_w}}  ", MUTED), *segments], label_w + 4))

    pooled = is_pooled(row)
    for window in row.windows:
        said: _Segments = [(window.counted or f"{_percent_text(window)} used", None)]
        delta = window.pace_delta
        if delta is not None and row.stale_for is None:
            span = "month" if pooled else window.label
            words = (
                "on pace with an even spend"
                if delta == 0
                else f"{abs(delta)} points {'over' if delta > 0 else 'under'} an even spend"
            )
            said += [
                (f" · {window.expected_percent}% of the {span} gone · ", None),
                (words, pace_style(delta)),
            ]
        left = _reset(row, window)
        if left:
            on = f", on {window.resets_on}" if window.resets_on else ""
            said.append((f" · resets in {left}{on}", None))
        fact(window.name or window.label, *said)
        if left and window.spare_a_day is not None:
            even = f"{100 - window.percent}% for {left} · {window.spare_a_day:.1f}% a day"
            fact("left", (f"{even} spends it evenly", None))
    for amount in row.amounts:
        fact(amount.label, (amount.full, None))
    if row.switch is not None:
        fact("switch", (f"{row.switch.title}, in Settings, can be:", None))
        for label in row.switch.others:
            fact("", (label, None))
    if row.read or row.borrowed or row.key:
        said = " · ".join(
            part
            for part in (
                f"{row.read} ago" if row.read else None,
                f"via {row.borrowed}" if row.borrowed else None,
                row.key,
            )
            if part
        )
        fact("read", (said, None))
    banked = row.banked
    if banked is not None:
        if banked.unavailable:
            fact("banked", ("unavailable", MUTED))
        elif banked.total == 0:
            fact("banked", ("none", None))
        else:
            head = (
                "total unknown"
                if banked.total is None
                else f"{banked.total} reset{'' if banked.total == 1 else 's'}"
            )
            segments: list[tuple[str, str | None]] = [(head, None)]
            if banked.unusable:
                segments.append((f" · {banked.unusable} unusable now", "$warning"))
            origin = ", ".join(
                part
                for part in (
                    f"via {banked.source}" if banked.source else None,
                    f"read {banked.age} ago" if banked.age else None,
                )
                if part
            )
            if origin:
                segments.append((f" · {origin}", MUTED))
            fact("banked", *segments)
            when_w = max((cell_len(grant.when) for grant in banked.grants), default=0)
            hang = min(12 + when_w, max(_FACT_INDENT, width // 2))
            for grant in banked.grants:
                line: _Segments = [
                    (" " * _FACT_INDENT + grant.when.rjust(when_w) + "  ", MUTED),
                    (grant.kind + (f" × {grant.quantity}" if grant.quantity > 1 else ""), None),
                ]
                if grant.unusable:
                    line.append(
                        (
                            "   "
                            + (
                                "unusable now"
                                if grant.unusable == grant.quantity
                                else f"{grant.unusable} unusable now"
                            ),
                            "$warning",
                        )
                    )
                lines.append((line, hang))
            if banked.total is not None and banked.total > banked.detailed:
                more = f"{banked.total - banked.detailed} more without details"
                lines.append(([(" " * hang + more, MUTED)], hang))
    return [part for line, indent in lines for part in _wrap(line, width, indent)]


# --- the three layouts --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LimitLine:
    """One drawn line of the limits pane, and what Enter on it opens.

    `account` is set on an account's first line when there is something to open (R12). `block` is
    set on every line of an opened row's block, naming the row it belongs to: those lines are
    reachable so a long inventory can be scrolled to in a pane tmux cannot grow, and Enter on
    one closes the row. Every other line is None in both, and drawn disabled.
    """

    content: Content
    account: str | None = None
    block: str | None = None


class _Sheet:
    """Lines under construction, each with the account Enter on it would open, if any."""

    def __init__(self) -> None:
        self.lines: list[tuple[_Segments, str | None, str | None]] = []

    def add(self, line: _Segments, row: LimitRow | None = None) -> None:
        key = row.account if row is not None and openable(row) else None
        self.lines.append((line, key, None))

    def extend(self, lines: Iterable[_Segments], block: str | None = None) -> None:
        self.lines.extend((line, None, block) for line in lines)

    def lines_of(self) -> list[LimitLine]:
        return [LimitLine(_content(line), key, block) for line, key, block in self.lines]


def _cell_titles(row: LimitRow) -> tuple[str, ...]:
    """What a row of named cells calls each column: its pools, else its windows' own labels."""
    return tuple(
        ""
        if cell is None
        else f"{cell.name} pool"
        if isinstance(cell, LimitWindow) and cell.name
        else cell.label
        for cell in row_cells(row)
    )


def _amount(
    row: LimitRow, amount: LimitAmount, columns: _LimitColumns, at: int, *, slot: bool
) -> tuple[str, str | None]:
    """Dollars in a column's cell. They may run on under the slot where the row has nothing there,
    and leave the total out where they still do not fit, so an amount never widens the table."""
    cell = columns.cell(at)
    room = cell if slot or not columns.slot else cell + _GROUP_GUTTER + columns.slot
    text = amount.text if cell_len(amount.text) <= room else amount.short
    return text.ljust(cell), MUTED if row.stale_for is not None else None


def _long_line(row: LimitRow, window: LimitWindow, columns: _LimitColumns) -> _Segments:
    """`  month  ████████┃██░░░  71%  12d  ▲ 10 over`: a window no column holds, under its row.

    One bar over both columns; its figure, its countdown and its slot stand in the cells the
    last column's stand in, so every edge of the table is where it is without this line.
    """
    label = window.name or window.label
    label = " " * max(0, min(_GROUP_GUTTER, columns.profile - cell_len(label))) + label
    if cell_len(label) > columns.profile:
        label = label[: columns.profile - 1] + "…"
    left = "" if is_pooled(row) else _reset(row, window)
    line: _Segments = [
        (label.ljust(columns.profile + _GROUP_GUTTER), MUTED),
        *_window_gauge(row, window, columns.long_cells()),
        (
            " " + _percent_text(window).rjust(_PERCENT_CELLS),
            MUTED if row.stale_for is not None else TEXT,
        ),
        (" " * _GROUP_GUTTER + left.rjust(columns.reset), MUTED),
    ]
    slot = _window_slot(row, window)
    return [*line, (" " * _GROUP_GUTTER, None), *slot] if slot else line


def _wide(
    rows: Sequence[LimitRow], columns: _LimitColumns, width: int, expanded: str | None
) -> _Sheet:
    """R6-R8: the table. Name, then the two columns, then the slot; and under a row, a line for
    each window no column holds (`_long_line`).

    One header names the fixed grid, and it is drawn once: every such row comes first. A row of
    named cells borrows the columns under a small header that names what it put in them.
    """
    sheet = _Sheet()
    name_w = columns.profile

    def header(row: LimitRow | None) -> _Segments:
        """The fixed grid's header, or for a row its own cells'."""
        titles = FIXED_LIMIT_WINDOWS if row is None else _cell_titles(row)
        line: _Segments = [(" " * (name_w + _GROUP_GUTTER), None)]
        for at, title in enumerate(titles):
            if at:
                line.append((" " * _GROUP_GUTTER, None))
            # The `↻` is drawn once, over the countdown column; a pooled row's one countdown is
            # in its second cell only, so the header marks only that one.
            # An amount has no countdown at all.
            words = row is not None and isinstance(row_cells(row)[at], LimitAmount)
            marked = title and not words and (row is None or not is_pooled(row) or at == 1)
            mark = "↻" if marked else ""
            room = columns.cell(at) - columns.reset
            line.append((title[: room - 1].ljust(room) + mark.rjust(columns.reset), MUTED))
        if columns.slot and row is None:
            line.append((" " * _GROUP_GUTTER + _PACE_HEADING, MUTED))
        return line

    # The fixed header goes above every row, silent ones included: a silent agent that happens
    # to be first (Claude's cache aged out) must not leave the columns to be named under it.
    headed: tuple[str, ...] | None = None
    if any(row.windows and row.layout is RowLayout.WINDOWS for row in rows):
        headed = FIXED_LIMIT_WINDOWS
        sheet.add(header(None))
    for row in rows:
        if row.silent:  # R8: a phrase, not two empty bars
            name = _name(row, name_w).ljust(name_w + _GROUP_GUTTER)
            sheet.add([(name, MUTED), (row.absence or "", MUTED)], row)
            if expanded == row.account:
                sheet.extend(_opened(row, width), row.account)
            continue
        fixed = row.layout is RowLayout.WINDOWS
        titles = FIXED_LIMIT_WINDOWS if fixed else _cell_titles(row)
        if headed != titles:  # R7: a header whenever the columns change meaning
            headed = titles
            sheet.add(header(None if fixed else row))
        pooled = is_pooled(row)
        stale = row.stale_for is not None
        line: _Segments = [(_name(row, name_w).ljust(name_w + _GROUP_GUTTER), None)]
        slot = _slot(row)
        for at, window in enumerate(row_cells(row)):
            if at:
                line.append((" " * _GROUP_GUTTER, None))
            cells = columns.cells(at)
            if isinstance(window, LimitAmount):
                line.append(_amount(row, window, columns, at, slot=bool(slot)))
                continue
            if window is None:  # R8: no data is not zero, and a cell nobody named is blank
                line += [
                    ((_NO_DATA if fixed else " ") * cells, DIM),
                    (" " * (1 + _PERCENT_CELLS + 2 + columns.reset), None),
                ]
                continue
            line += _window_gauge(row, window, cells)
            line.append(
                (" " + _percent_text(window).rjust(_PERCENT_CELLS), MUTED if stale else None)
            )
            left = "" if pooled and at != 1 else _reset(row, window)
            line.append((" " * _GROUP_GUTTER + left.rjust(columns.reset), MUTED))
        if slot:
            line += [(" " * _GROUP_GUTTER, None), *slot]
        sheet.add(line, row)
        sheet.extend(_long_line(row, window, columns) for window in long_windows(row))
        if expanded == row.account:
            sheet.extend(_opened(row, width), row.account)
    return sheet


def _stacked(rows: Sequence[LimitRow], width: int, expanded: str | None) -> _Sheet:
    """R13: a line for the account, its slot right-aligned, and a line per published window and
    for the amount its row draws.

    An account with a window no column holds has two paces to say, so each stands at the end of
    its own window's line. Where that does not fit, the account's line says the worse of them.
    """
    sheet = _Sheet()
    for row in rows:
        labels = [_window_label(window) for window in row.windows]
        amounts = row.amounts[:1]
        named = [*labels, *(amount.label for amount in amounts)]
        label_w = max(map(cell_len, named), default=0)  # within the agent
        pooled = is_pooled(row)
        stale = row.stale_for is not None
        lines: list[_Segments] = []
        for index, (label, window) in enumerate(zip(labels, row.windows, strict=True)):
            line: _Segments = [
                ("  " + label.ljust(label_w) + " ", MUTED),
                *_window_gauge(row, window, _GAUGE_WIDTH),
                (" " + _percent_text(window).rjust(_PERCENT_CELLS), MUTED if stale else TEXT),
            ]
            left = _reset(row, window) if (not pooled or index == len(labels) - 1) else ""
            if left:  # a pooled row's one reset ends its last pool line
                room = width - _width(line) - len(left)
                gap = next((gap for gap in ("  ↻ ", " ↻ ") if len(gap) <= room), " ")
                line.append((gap + left, MUTED))
                if room < 1:  # beside a scroll bar at 80 columns: the indent gives its cells
                    line[0] = (line[0][0][min(2, 1 - room) :], MUTED)
            lines.append(line)
        slot = [(row.absence or "", MUTED)] if row.silent else _slot(row)
        if not stale and not pooled and long_windows(row):
            marks = [_short_pace(row, window) for window in row.windows]
            if all(_width(line) + _GROUP_GUTTER + _MARK_CELLS <= width for line in lines):
                slot = []
                for line, mark in zip(lines, marks, strict=True):
                    if mark is not None:
                        gap = width - _width(line) - cell_len(mark[0])
                        line += [(" " * gap, None), mark]
            else:
                slot = _worst_slot(row)
        style = MUTED if row.silent else None
        name = row.shown
        if cell_len(name) + 1 + _width(slot) <= width:
            gap = width - cell_len(name) - _width(slot)
            sheet.add([(name, style), (" " * gap, None), *slot], row)
        elif not row.silent:  # a long name gives way to the slot, never the other way round
            sheet.add([*_cut([(name, style)], width - 1 - _width(slot)), (" ", None), *slot], row)
        else:  # a phrase too long to sit beside the name takes the next line
            sheet.add(_cut([(name, style)], width), row)
            sheet.extend(_wrap([("  ", None), *slot], width, 2))
        sheet.extend(lines)
        for amount in amounts:
            label = "  " + amount.label.ljust(label_w) + " "
            fits = cell_len(label + amount.text) <= width
            said = amount.text if fits else amount.short
            sheet.extend([[(label, MUTED), (said, MUTED if stale else TEXT)]])
        if expanded == row.account:
            sheet.extend(_opened(row, width), row.account)
    return sheet


def _worst_slot(row: LimitRow) -> _Segments:
    """The one slot of an account with two paces, where only its own line has room: a spent
    window's, else the pace furthest over. It names a window no column holds (`mo ▲ 10 over`)."""
    long = long_windows(row)
    said = [window for window in row.windows if _window_slot(row, window)]
    if not said:
        return []
    worst = max(said, key=lambda window: (window.percent >= 100, window.pace_delta or 0))
    slot = _window_slot(row, worst)
    return [(_window_label(worst) + " ", MUTED), *slot] if worst in long else slot


def _short_pace(row: LimitRow, shown: LimitWindow) -> tuple[str, str] | None:
    """A window's pace in a few cells (`summary_mark`, shared with the bot), in this surface's
    colour."""
    mark = summary_mark(row, shown)
    if mark is None:
        return None
    return mark, "$error" if mark == "■" else pace_style(shown.pace_delta or 0)


def _compact(rows: Sequence[LimitRow], width: int, expanded: str | None) -> _Sheet:
    """R14: one line per account. A live reading is a bar; a stale one or a silence is words,
    because a bar is a picture of the present. To fit, a render sheds its countdown column
    first and its window label second, for every line at once."""
    sheet = _Sheet()
    live = [row for row in rows if row.windows and row.stale_for is None]
    shown = {
        row.account: window
        for row in rows
        if row.windows and (window := summary_window(row)) is not None
    }
    marks = {row.account: _short_pace(row, shown[row.account]) for row in live}
    resets = {row.account: _reset(row, shown[row.account]) for row in live}
    mark_w = max([0, *(len(mark[0]) for mark in marks.values() if mark)])
    reset_w = max([0, *(len(text) for text in resets.values())])
    pct_w = max([0, *(len(_percent_text(shown[row.account])) for row in live)])
    label_w = max([2, *(len(summary_label(row, shown[row.account])) for row in live)])
    longest = max([0, *(len(row.shown) for row in rows)])
    fit = summary_fit(
        longest=longest,
        fixed=2 + _GAUGE_WIDTH + 1 + pct_w + (1 + mark_w if mark_w else 0),
        label=label_w + 1,
        reset=1 + reset_w if reset_w else 0,
        width=width,
    )
    name_w, show_reset, show_label = fit.name_width, fit.show_reset, fit.show_label
    for row in rows:
        name = row.shown if len(row.shown) <= name_w else row.shown[: name_w - 1] + "…"
        name = name.ljust(name_w) + "  "
        if row.silent:
            sheet.add(_cut([(name + row.absence_beside_name, MUTED)], width), row)
        elif row.account not in shown:  # dollars and no bar
            dated = f" as of {row.stale_for}" if row.stale_for else ""
            style = MUTED if dated else None
            sheet.add(_cut([(name + row.amounts[0].short + dated, style)], width), row)
        else:
            window = shown[row.account]
            label = summary_label(row, window)
            if row.stale_for is not None:
                figure = f"{label} {_percent_text(window)}".lstrip()
                said = f"{name}{figure} as of {row.stale_for}"
                sheet.add(_cut([(said, MUTED)], width), row)
            else:
                line: _Segments = [(name, None)]
                if show_label:
                    line.append((label.ljust(label_w) + " ", MUTED))
                line += [
                    *_window_gauge(row, window, _GAUGE_WIDTH),
                    (" " + _percent_text(window).rjust(pct_w), None),
                ]
                left, mark = resets[row.account], marks[row.account]
                if show_reset and (left or mark):
                    body = left.ljust(reset_w)
                    line.append((" " + (body if mark else body.rstrip()), MUTED))
                if mark:
                    line.append((" " + mark[0], mark[1]))
                sheet.add(line, row)
        if expanded == row.account:
            sheet.extend(_opened(row, width), row.account)
    return sheet


def limit_rows_lines(
    rows: Sequence[LimitRow],
    width: int | None = None,
    *,
    expanded: str | None = None,
    compact: bool = False,
) -> list[LimitLine]:
    """Every agent's limits as drawn lines: wide where the table fits, stacked where it does
    not, compact when the caller says its region is too short for the stacked rows (R14).

    `expanded` is the account whose row is open (R12). **Decided once, for the whole render**:
    asking each row whether it fits produced a band of widths where a short row stayed on one
    line while a longer one stacked, so the layout is a property of the table and not of a row.
    Made from the columns and the width alone (`_fits_wide`), so no row's data can flip it.
    A `width` of None is a pane not laid out yet: the wide table, nothing cut or wrapped.
    """
    if not rows:
        return []
    room = width if width is not None and width > 0 else None
    if compact:
        return _compact(rows, room or _UNBOUNDED, expanded).lines_of()
    columns = _limit_columns(rows, room)
    if room is None:
        return _wide(rows, columns, _UNBOUNDED, expanded).lines_of()
    if _fits_wide(rows, columns, room):
        return _wide(rows, columns, room, expanded).lines_of()
    return _stacked(rows, room, expanded).lines_of()


def layout_height(rows: Sequence[LimitRow], width: int) -> int:
    """How many lines the layout `width` selects needs for `rows`, with every row closed.

    What the dashboard's region compares its height against to decide on the compact layout
    (R14): the wide table where it fits the width, else the stacked rows. A region with fewer
    rows than this cannot show that layout without scrolling. Compared with the stacked rows
    alone, a wide and short region went compact though the table fit it (BL-149).
    """
    return len(limit_rows_lines(rows, width)) if rows else 0


def limit_rows_content(
    rows: Sequence[LimitRow],
    width: int | None = None,
    *,
    expanded: str | None = None,
    compact: bool = False,
) -> list[Content]:
    """`limit_rows_lines`' contents alone, for a caller that needs only what is drawn."""
    return [
        line.content for line in limit_rows_lines(rows, width, expanded=expanded, compact=compact)
    ]


# --- feed ---------------------------------------------------------------------------------


def feed_row_content(
    kind: ActivityKind,
    kind_word: str,
    identity: str,
    sequence: int | None,
    detail: str | None,
    observed_at: datetime,
    age_text: str,
    *,
    width: int | None,
    kind_width: int,
    age_width: int,
    ask_words: str | None = None,
    inferred: bool = False,
) -> Content:
    """`glyph~ kind  identity #n — detail  age`, the identity and detail taking the slack.

    **The cell after the glyph is the hedge**: `~` when the observation was inferred rather than
    reported -- a title-guessed ask (DEC-063) or a screen-read limit stop (DEC-107) -- and a
    space otherwise, so every row's columns line up. A character, not a style, so it survives
    `NO_COLOR` (DEC-010); the feed's border title says what it means.

    A row older than `FEED_HISTORY_AGE` is muted whole. The detail is an agent's own words and
    arrives as literal text: `Content(detail)`, never markup.

    **`ask_words` is not a detail and is not drawn like one.** It is this surface's phrase for
    the class of thing an agent is waiting on -- words this service chose, not words an agent
    wrote -- so it is parenthesised and dimmer, where a detail follows an em dash at the row's
    ordinary muted weight. They shared one slot and one style until the Stage 3 gate evaluator
    pointed out that the bot keeps the two kinds of string structurally apart and the pane did
    not, which is DEC-067's conflation argument reappearing at a presentation slot rather than
    at a port field.

    **A row carries either, never both** -- an agent that said something is quoted, and the
    class is what there is to say when it did not.

    **That rule went and came back, and the round trip is the useful part.** DEC-098 made a
    Codex ask carry the real command, and on 2026-09-19 this drew both on the reading that the
    class says what KIND of answer is wanted while the detail says what it is about. Shown the
    result, the owner called it redundant, and they are right: with the command on the row, the
    line read `needs answer … (about a shell command) — $ rm -rf build/` -- the same fact three
    times, in a cell that has to share its width with the session identity.

    The class earns its place only when nothing else says what the wait is about, which is
    exactly the `elif` below. The Telegram headline is unaffected and still carries the clause,
    because there it is a sentence with a collapsed quotation underneath rather than a
    parenthetical competing for one line.
    """
    history = datetime.now(UTC) - observed_at > FEED_HISTORY_AGE
    kind_style = MUTED if history else KIND_STYLE[kind]
    body_style = MUTED if history else None
    body = Content.assemble((identity, body_style))
    if sequence is not None:
        body = body + Content.assemble((f" #{sequence}", MUTED))
    if detail:
        body = body + Content.assemble((" — ", MUTED), (detail, MUTED))
    elif ask_words:
        body = body + Content.assemble((f" ({ask_words})", body_style or DIM))
    cells: list[tuple[Content, int | None]] = [
        (text(KIND_GLYPH[kind] + ("~" if inferred else " "), kind_style), 2),
        (text(kind_word, kind_style), kind_width),
        (body, None),
        # Right-aligned: the column is wider than most ages, and an age is read at the edge.
        (text(age_text.rjust(age_width), MUTED), age_width),
    ]
    if width is not None and width - (2 + kind_width + age_width + 3) < FEED_NARROW_ROOM:
        # The glyph alone carries the kind where the word would take the identity's room --
        # the dashboard's feed region is a third of a column, and the row exists to say which
        # session an event belongs to before it says anything else.
        del cells[1]
    return columns(cells, width, flexible=len(cells) - 2)
