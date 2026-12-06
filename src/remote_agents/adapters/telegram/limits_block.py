"""The `Limits` block of the sessions list and the `/limits` screen, laid out for a phone.

The sessions block is one `<code>` line per agent, the same line as the terminal's compact
pane (the shared `summary_window` says which window it shows):

    Limits
    claude   wk █████░░░ 61% ↻ 3d  ▲8
    codex    wk ██████░░ 71% ↻ 3d  ▲14
    cursor…  mo █████░░░ 62% ↻ 12d ▲2
    openco…  no reading yet

`/limits` is the detail, one section per agent: a name line, a `<code>` gauge line per
published window, then banked resets as ordinary text a phone wraps as prose:

    claude · via status-line cache
    5h ███░░░░░  34%  ↻ 2h
    wk █████░░░  61%  ↻ 3d  ▲ 8 over
    No banked resets

The facts the terminal's limits pane draws, minus three things left out for want of room or of
a medium: the `┃` pace tick, the `expected` figure, and colour. The parity contract
(`tests/frontend_contract/test_limits_parity.py`) hands one `limit_rows` result to this
renderer and to the terminal's and asks each for every fact in it.

**A function of the rows and nothing else.** Which agents have a row, what a percent rounds to
and when a reading is dated are `limit_rows`' decisions (DEC-043). What is here is the phone's
half: the layout and the words.

**Telegram has no colour**, so a threshold is carried by the bar and the number alone
(DEC-010: colour is only ever a second signal).

**Escaping happens here, at the boundary that decides the markup (DEC-014).** `limit_rows`
returns parts and takes no view on either surface's markup.
"""

from __future__ import annotations

from collections.abc import Sequence
from html import escape

from remote_agents.application.session_views import (
    BankedView,
    LimitRow,
    LimitWindow,
    countdown,
    is_pooled,
    pace_cell,
    percent_gauge,
    summary_window,
)
from remote_agents.ports.terminal_text import encodable_text

TITLE = "Limits"

#: How many monospace characters a phone shows on one line of this block before it wraps.
#: Every `<code>` line, in the sessions block and on `/limits`, keeps to it.
WIDTH = 34

#: A paced kind as a phone line writes it, in two characters: the pace words need the room.
_WINDOW_LABELS = {"week": "wk", "day": "1d"}

#: The cells of every bar this surface draws (no doubled week bar: the tick is not drawn).
_CELLS = 8

#: The sessions block's window label for a pooled row's cell: Cursor's `mo`nth.
_POOLED_LABEL = "mo"

_RESET_GLYPH = "↻ "

#: The longest agent name a summary line keeps, and the shortest it is squeezed to.
_NAME_MAX = 8
_NAME_FLOOR = 6


def _label(kind: str) -> str:
    return _WINDOW_LABELS.get(kind, kind)


def _cell_label(window: LimitWindow) -> str:
    """A pool's own name where `limit_rows` placed one (`Cursor`, `other`), else the kind's."""
    return window.name if window.name else _label(window.label)


def _percent(window: LimitWindow) -> str:
    """The figure, four cells at most: a spent window says `full` rather than `100%`."""
    return "full" if window.percent >= 100 else f"{window.percent}%"


def _pace_words(delta: int) -> str:
    """`on pace`, `▲ 8 over` or `▼ 3 under`: this surface's words for `pace_delta` (DEC-043)."""
    if delta == 0:
        return "on pace"
    return f"▲ {delta} over" if delta > 0 else f"▼ {-delta} under"


def _cut(text: str, width: int) -> str:
    """A line too wide for the phone ends in an ellipsis rather than wrapping."""
    return text if len(text) <= width else text[: width - 1] + "…"


# --- the sessions block: one line per agent ------------------------------------------------
def _summary_mark(row: LimitRow, shown: LimitWindow) -> str:
    """`■` for a spent window, else the short pace (`▲8`) of the window on the line, if any.

    Pace is said only about the window the line shows (`pace_cell`), and never for a stale
    reading, whose pace `limit_rows` has already dropped.
    """
    if row.stale_for is not None:
        return ""
    if shown.percent >= 100:
        return "■"
    paced = pace_cell(row)
    if paced is None or paced is not shown or paced.pace_delta is None:
        return ""
    delta = paced.pace_delta
    return "=" if delta == 0 else f"▲{delta}" if delta > 0 else f"▼{-delta}"


def _summary_lines(rows: Sequence[LimitRow]) -> list[str]:
    """One line per agent, in row order, each at most `WIDTH` characters.

    A live reading is a bar; a stale one or a silence is words, because a bar is a picture of
    the present. To fit, the layout sheds its countdown column first and its window label
    second, for every line at once.
    """
    shown = {
        index: window
        for index, row in enumerate(rows)
        if (window := summary_window(row)) is not None
    }
    live = [index for index, row in enumerate(rows) if index in shown and row.stale_for is None]
    marks = {index: _summary_mark(rows[index], shown[index]) for index in live}
    resets = {index: countdown(rows[index], shown[index]) or "" for index in live}
    mark_w = max([0, *(len(mark) for mark in marks.values())])
    reset_w = max([0, *(len(text) for text in resets.values())])
    pct_w = max([0, *(len(_percent(shown[index])) for index in live)])
    longest = max([0, *(len(row.profile) for row in rows)])
    name_w = min(_NAME_MAX, longest)
    with_reset = 1 + len(_RESET_GLYPH) + reset_w if reset_w else 0

    def fixed() -> int:
        return 2 + 3 + _CELLS + 1 + pct_w + (1 + mark_w if mark_w else 0)

    show_reset = bool(reset_w)
    show_label = True
    if name_w + fixed() + with_reset > WIDTH:
        name_w = max(_NAME_FLOOR, min(name_w, WIDTH - fixed() - with_reset))
    if name_w + fixed() + with_reset > WIDTH:
        show_reset = False
        name_w = max(_NAME_FLOOR, min(_NAME_MAX, WIDTH - fixed(), longest))
    if name_w + fixed() > WIDTH:
        show_label = False
    lines = []
    for index, row in enumerate(rows):
        name = row.profile if len(row.profile) <= name_w else row.profile[: name_w - 1] + "…"
        name = name.ljust(name_w) + "  "
        window = shown.get(index)
        if window is None:
            lines.append(_cut(name + (row.absence or ""), WIDTH).rstrip())
            continue
        label = _POOLED_LABEL if is_pooled(row) else _label(window.label)
        if row.stale_for is not None:
            line = f"{name}{label} {_percent(window)} as of {row.stale_for}"
            lines.append(_cut(line, WIDTH).rstrip())
            continue
        line = name
        if show_label:
            line += label.ljust(2) + " "
        line += f"{percent_gauge(window.percent, _CELLS)} {_percent(window).rjust(pct_w)}"
        left, mark = resets[index], marks[index]
        if show_reset and (left or mark):
            body = _RESET_GLYPH + left.ljust(reset_w) if left else " " * (2 + reset_w)
            line += " " + (body if mark else body.rstrip())
        if mark:
            line += " " + mark
        lines.append(_cut(line, WIDTH).rstrip())
    return lines


def limits_block(rows: Sequence[LimitRow]) -> str:
    """The heading, then one `<code>` line per agent; nothing at all for no rows.

    The heading is part of the block, so it goes when the block does: a bare `Limits` over
    nothing promises a block and delivers none.
    """
    if not rows:
        return ""
    lines = [f"<b>{TITLE}</b>"]
    lines.extend(f"<code>{escape(line)}</code>" for line in _summary_lines(rows))
    return "\n".join(lines)


# --- /limits: one section per agent --------------------------------------------------------
#: One line of a section: the markup before the text, the text (escaped when drawn, so it may
#: be clipped by characters), and the markup after it.
_Entry = tuple[str, str, str]


def _gauge_line(row: LimitRow, window: LimitWindow, label_width: int) -> str:
    """`5h ███░░░░░  34%  ↻ 2h  ▲ 8 over`: two-space gaps, closed to one where `WIDTH` needs it."""
    parts = [
        _cell_label(window).ljust(label_width),
        percent_gauge(window.percent, _CELLS),
        _percent(window).rjust(4),
    ]
    tail = []
    # A pooled row's cells share one reset, said once on its name line.
    left = None if is_pooled(row) else countdown(row, window)
    if left is not None:
        tail.append(f"{_RESET_GLYPH}{left}")
    if window.pace_delta is not None and row.stale_for is None:
        tail.append(_pace_words(window.pace_delta))
    line = " ".join(parts) + "".join("  " + part for part in tail)
    if len(line) > WIDTH:
        line = " ".join([*parts, *tail])
    return _cut(line, WIDTH)


def _banked_entries(banked: BankedView) -> list[_Entry]:
    if banked.unavailable:
        return [("", "Banked resets unavailable", "")]
    if banked.total == 0:
        return [("", "No banked resets", "")]
    if banked.total is None:
        head = "Banked resets · total unknown"
    else:
        head = f"{banked.total} banked reset{'' if banked.total == 1 else 's'}"
    if banked.grants and banked.next_in:
        head += f" · next expires {banked.grants[0].when} ({banked.next_in})"
    entries: list[_Entry] = [("", head, "")]
    for grant in banked.grants:
        item = f"{grant.when} — {grant.kind}"
        if grant.quantity > 1:
            item += f" × {grant.quantity}"
        if grant.unusable:
            item += (
                ", unusable now"
                if grant.unusable == grant.quantity
                else f", {grant.unusable} unusable now"
            )
        entries.append(("• ", item, ""))
    if banked.total is not None and banked.total > banked.detailed:
        entries.append(("• ", f"{banked.total - banked.detailed} more, no details", ""))
    return entries


def _section(row: LimitRow) -> list[_Entry]:
    """The name line, a `<code>` line per published window, then the banked resets as text."""
    notes = []
    if row.borrowed:
        notes.append(f"via {row.borrowed}")
    if row.stale_for:
        notes.append(f"as of {row.stale_for}")
    if not row.windows:
        notes.append(row.absence or "")
    if is_pooled(row) and countdown(row, row.windows[0]) is not None:
        notes.append(f"resets in {row.windows[0].resets_in}")
    text = " · ".join(notes)
    name = f"<b>{escape(row.profile)}</b>"
    entries: list[_Entry] = [(name + (" · " if text else ""), text, "")]
    label_width = max((len(_cell_label(window)) for window in row.windows), default=0)
    for window in row.windows:
        entries.append(("<code>", _gauge_line(row, window, label_width), "</code>"))
    if row.banked is not None:
        entries.extend(_banked_entries(row.banked))
    return entries


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _drawn(entry: _Entry, room: int) -> str:
    """The entry as HTML, its text escaped and clipped to `room` UTF-16 units."""
    before, text, after = entry
    encoded = []
    used = 0
    for char in encodable_text(text):
        token = escape(char)
        units = _units(token)
        if used + units > room:
            if used == room:
                encoded.pop()
            encoded.append("…")
            break
        encoded.append(token)
        used += units
    return f"{before}{''.join(encoded)}{after}"


def limits_pages(rows: Sequence[LimitRow], *, budget: int = 3950) -> tuple[str, ...]:
    """Each agent's section, a blank line between; a page break inside one repeats its name.

    Leaves space for the screen title and page number. Every line is kept intact: one that
    would not fit a page by itself is clipped to a complete, escaped line.
    """
    pages: list[str] = []
    lines: list[str] = []
    for row in rows:
        repeat = f"<b>{escape(row.profile)}</b>"
        section = _section(row)
        drawn = []
        for position, entry in enumerate(section):
            # Bound the HTML itself, including entities and astral characters.
            overhead = _units(entry[0] + entry[2]) + (_units(repeat) + 1 if position else 0)
            room = budget - overhead
            if room < 1:
                raise ValueError("page budget cannot hold the provider heading")
            drawn.append(_drawn(entry, room))
        # The name line travels with the line after it: a name alone at a page's foot is a
        # heading over nothing.
        first = drawn[:2]
        separator = [""] if lines else []
        if lines and _units("\n".join([*lines, *separator, *first])) > budget:
            pages.append("\n".join(lines))
            lines = list(first)
        else:
            lines.extend([*separator, *first])
        for line in drawn[2:]:
            if _units("\n".join([*lines, line])) > budget:
                pages.append("\n".join(lines))
                lines = [repeat, line]
            else:
                lines.append(line)
    if lines:
        pages.append("\n".join(lines))
    return tuple(pages) or ("No account limits available.",)
