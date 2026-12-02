"""The limits pane's narrow fallback: one window per line, and never half a gauge.

The dashboard's right column is a `2fr` slice of a `3fr/2fr` split, which at this project's
100-column baseline leaves about 38 cells — and two windows with reset countdowns run to 46.
So `limit_row_content` has always had a second layout: where the one-line row does not fit,
each window takes a line of its own under the padded profile and the trailers take a line
after those.

The pane draws `nowrap`, so **what `limit_row_content` returns is literally what the owner
sees**. Nothing downstream will re-wrap a line that is too long; it is simply cut. That makes
two properties load-bearing rather than cosmetic:

* **A gauge is never split across two lines.** Half an eight-cell bar reads as a different
  figure, not as a truncated one, and the owner has no way to tell which.
* **The borrowed-source stamp and the staleness date are never the part that falls off.** They
  are what stops a stale number being read as current, so a layout that drops them under
  pressure is worse than one that drops a countdown.

**This file exists as its own module rather than as more cases in `test_limits_pane_grid.py`
because the two layouts are different contracts and mixing them lets a regression in either
hide behind the other.** The grid file asserts that rows agree on their columns, which is a
statement about a *set of rows on one line each*; this file asserts what happens when that
line cannot exist.

**The trailing-whitespace assertion is not tidiness.** The grid work of 2026-09-06 pads a
window's reset field so the window that follows it starts in a fixed column. On the narrow
layout nothing follows it — the next window is on the next line — so that padding becomes
trailing spaces, and trailing spaces are counted by `cell_length`. Left in, they inflate the
measurement that decides whether the trailer fits beside the last window, and the trailer gets
pushed onto a line of its own on the strength of spaces nobody can see.
"""

from __future__ import annotations

import re

import pytest
from backends import SessionUseCaseDouble, backend_for
from rich.cells import cell_len
from textual.widgets import OptionList

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.rows import limit_rows_content, limit_stamp_content
from remote_agents.adapters.tui.screens.dashboard import LimitsPaneScreen
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.remote_control_default import (
    REMOTE_CONTROL_DEFAULT_TITLE,
    remote_control_default_line,
)
from remote_agents.application.session_views import LimitRow, LimitWindow

#: Narrower than two windows with countdowns need, and close to the dashboard's own right
#: column. Measured rather than picked: `limit_row_content`'s docstring records that region as
#: 38 cells at the 100-column baseline, and that two windows with countdowns run to 46.
NARROW = 38

#: The gauge is eight cells, always (`session_views._GAUGE_CELLS`). A line carrying part of one
#: is the failure this file's first assertion is about.
GAUGE_CELLS = 8

_GAUGE_RUN = re.compile(r"[█░┃]+")


def _stale_row() -> LimitRow:
    """An agent whose reading is old and borrowed — the row with the most to say.

    Stale, so every countdown is suppressed and the trailer carries the date instead; two
    windows, so the narrow layout has something to break across lines.
    """
    return LimitRow(
        profile="claude",
        windows=(LimitWindow("5h", 34, "2h"), LimitWindow("week", 61, "3d")),
        borrowed="a-cache-file",
        stale_for="2h",
    )


def _fresh_row() -> LimitRow:
    return LimitRow(
        profile="codex",
        windows=(LimitWindow("5h", 3, "45m"), LimitWindow("day", 100, "6h")),
        borrowed=None,
        stale_for=None,
    )


def test_a_narrow_pane_gives_each_window_its_own_line() -> None:
    """Windows that cannot share a line are stacked, not truncated -- one line per column.

    `5h` and `wk` are drawn whatever the row published (0.46.0), and Codex's `day` follows.
    """
    lines = [content.plain for content in limit_rows_content((_fresh_row(),), NARROW)]
    assert len(lines) >= 2, f"expected the stacked layout at {NARROW} cells, got {lines}"

    carrying = [line for line in lines if _GAUGE_RUN.search(line)]
    assert len(carrying) == 3, f"one line per column, got {len(carrying)}: {lines}"


def test_no_narrow_line_ever_carries_part_of_a_gauge() -> None:
    """Every gauge on the page is a whole one.

    Swept over both rows and every line rather than checked on the one that happened to
    overflow: a bar cut to six cells reads as a different figure, and which line it lands on
    is a function of the profile id's length.
    """
    lines = [content.plain for content in limit_rows_content((_stale_row(), _fresh_row()), NARROW)]
    for line in lines:
        for run in _GAUGE_RUN.finditer(line):
            assert len(run.group()) == GAUGE_CELLS, (
                f"a gauge of {len(run.group())} cells, not {GAUGE_CELLS}, in: {line!r}"
            )


def test_the_staleness_stamp_survives_the_narrow_layout() -> None:
    """A stale reading still says it is stale, whatever the width.

    The countdown is the part a narrow pane may lose; the date is not. It is what stops a
    number read two hours ago being read as current.
    """
    lines = [content.plain for content in limit_stamp_content((_stale_row(),), NARROW)]
    assert any("as of 2h" in line for line in lines), lines
    for content in limit_stamp_content((_stale_row(), _fresh_row()), NARROW):
        assert cell_len(content.plain) <= NARROW, content.plain


def test_no_narrow_line_ends_in_the_padding_that_aligns_the_wide_one() -> None:
    """A stacked line carries no trailing spaces.

    The reset field is padded so that on the *wide* layout the next window starts in a fixed
    column. On this layout the next window is on the next line, so the padding aligns nothing
    and only inflates `cell_length` — which is the measurement deciding whether the trailer
    fits beside the last window. Left in, the trailer is pushed onto a line of its own by
    invisible spaces.
    """
    lines = [content.plain for content in limit_rows_content((_stale_row(), _fresh_row()), NARROW)]
    trailing = [line for line in lines if line != line.rstrip()]
    assert not trailing, f"lines ending in padding: {trailing!r}"


def test_the_wide_layout_is_still_one_line_per_agent() -> None:
    """The fallback is a fallback — given room, each agent is one row.

    Guards the repair direction: making the narrow case correct by always stacking would pass
    every assertion above and destroy the table the grid work just built.
    """
    header, *lines = limit_rows_content((_stale_row(), _fresh_row()), 120)
    assert header.plain.split()[0] == "5h", header.plain
    assert len(lines) == 2, [content.plain for content in lines]


def test_one_render_never_mixes_the_two_layouts() -> None:
    """Either every agent is a row, or every agent is a stack — never some of each.

    A gate-evaluator Material finding. The fit decision used to be taken per row against that
    row's own length, which left a band of widths — seven columns wide — where a short row
    stayed on one line while a longer one stacked. Inside a single render one agent's second
    window then sat at column 30 and another's at column 8, which is this stage's own goal
    failing on screen.

    The routine data hits it: Claude's borrowed reading goes stale behind a thirty-minute
    fence while Codex's does not, so one row carries countdowns and the other carries a date,
    and the two rows differ in length by more than the band is wide. The layout is a property
    of the table, so it is decided once from the widest row.
    """
    rows = (_stale_row(), _fresh_row())
    for width in range(40, 80):
        lines = [content.plain for content in limit_rows_content(rows, width)]
        carrying = [line for line in lines if _GAUGE_RUN.search(line)]
        gauges = [len(_GAUGE_RUN.findall(line)) for line in carrying]
        assert len(set(gauges)) == 1, (
            f"at width {width} the render mixes layouts — rows carry {gauges} windows each:\n"
            + "\n".join(lines)
        )


# --- the Claude row, which is not a grid row and truncates rather than stacking -------------
#
# The two Remote Control lines at the foot of the pane are sentences, not rows of the table
# above them: nothing about them is columned, so `limit_row_content`'s stacked fallback does
# not apply and cannot. What happens to them instead is the pane's own `text-wrap: nowrap;
# text-overflow: ellipsis`, and that is worth pinning here rather than in the grid file for the
# reason this module exists at all -- it is the file about what a line does when it does not
# fit.
#
# Driven through the real surface because the truncation is the widget's, not the renderer's.
# The width is stated the same way `NARROW` is: measured, from the pane the owner actually has.

#: The limits pane's own content width at an 80-column terminal, which is where
#: `_HOST_CONNECTION_WORDS` measured its vocabulary: 28 cells, 23 of them spent before the
#: Codex reading begins. The Claude line is the longer of the two titles, so it is the one that
#: runs out of pane first -- `Claude Remote Control · unavailable` is 35 cells.
PANE_CELLS = 28


class _Launcher(SessionUseCaseDouble):
    async def refresh_readiness(self) -> None:
        return None

    async def list_sessions(self) -> tuple[()]:
        return ()


def _narrow_context() -> TuiContext:
    """A host with no Claude provider, so the row renders its longest reading.

    `unavailable` rather than a wired `on`, deliberately: it is the widest of the four things
    this row can say, so a layout that survives it survives all of them.
    """
    return TuiContext(
        backend=backend_for(
            sessions=_Launcher(),  # type: ignore[arg-type]
            projects=object(),  # type: ignore[arg-type]
            refresh_catalogue=lambda: (_NARROW_PROJECT,),
            catalogue=(_NARROW_PROJECT,),
        ),
        profiles=(ProfileAvailability("claude", True),),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
    )


_NARROW_PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")


async def test_the_claude_row_truncates_with_an_ellipsis_and_never_wraps() -> None:
    """One line, cut with an ellipsis -- not two lines, and not a line the pane cannot show.

    Both halves matter and they fail differently. A *wrapped* row costs the pane a line it was
    not sized for, and `_fit_to_content` counts one row per option -- so the continuation is
    drawn outside the pane's height and is unreachable, because every option here is disabled
    and no key scrolls to it. A row cut *without* an ellipsis is worse in the other direction:
    `Claude Remote Control · una` reads as a state rather than as a sentence that was cut.
    """
    full = remote_control_default_line(None)
    assert len(full) > PANE_CELLS, f"{full!r} fits {PANE_CELLS} cells, so nothing is truncated"

    app = RemoteAgentsTui(_narrow_context())
    async with app.run_test(size=(PANE_CELLS, 24)) as pilot:
        await app.push_screen(LimitsPaneScreen())
        await pilot.pause()
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        painted = [pane.render_line(row).text for row in range(pane.size.height)]

        carrying = [line for line in painted if line.startswith(REMOTE_CONTROL_DEFAULT_TITLE)]
        assert len(carrying) == 1, f"the row wrapped instead of being cut: {painted}"

        (drawn,) = carrying
        drawn = drawn.rstrip()
        assert drawn.endswith("…"), f"cut without saying so: {drawn!r}"
        assert full.startswith(drawn[:-1]), f"{drawn!r} is not a prefix of {full!r}"
        assert cell_len(drawn) <= PANE_CELLS, f"{drawn!r} is {cell_len(drawn)} cells"

        drawn_rows = [line for line in painted if line.strip()]
        assert len(drawn_rows) == pane.option_count, (
            f"the pane paints {len(drawn_rows)} lines for {pane.option_count} rows, so one of "
            f"them wrapped: {painted}"
        )


# --- the stacked layout walks the fixed column set (0.46.0) ---------------------------------


def _labels_in(lines: list[str]) -> list[str]:
    """The window label in front of each gauge, in the order drawn."""
    return [
        line[: run.start()].rstrip().split()[-1]
        for line in lines
        for run in _GAUGE_RUN.finditer(line)
    ]


def test_stacked_mode_draws_every_column_in_order_for_every_row() -> None:
    """A row with one window and a row with none both stack `5h` then `wk`, bars whole."""
    rows = (
        LimitRow("claude", (LimitWindow("week", 61, "3d"),), None, None),
        LimitRow("codex", (), None, None, absence="no reading yet"),
    )
    lines = [content.plain for content in limit_rows_content(rows, NARROW)]
    codex_at = next(i for i, line in enumerate(lines) if line.startswith("codex"))
    assert _labels_in(lines[:codex_at]) == ["5h", "wk"], "\n".join(lines)
    assert _labels_in(lines[codex_at:]) == ["5h", "wk"], "\n".join(lines)
    for line in lines[codex_at:]:
        for run in _GAUGE_RUN.finditer(line):
            assert run.group() == "░" * GAUGE_CELLS, f"an unread row shows a fill: {line!r}"


def test_the_stack_decision_does_not_depend_on_which_windows_rows_publish() -> None:
    """Claude week-only beside Codex both stacks exactly when Claude both beside Codex both does."""
    codex = LimitRow(
        "codex", (LimitWindow("5h", 3, "4h"), LimitWindow("week", 40, "5d")), None, None
    )
    partial = (LimitRow("claude", (LimitWindow("week", 61, "3d"),), None, None), codex)
    full = (
        LimitRow(
            "claude", (LimitWindow("5h", 34, "2h"), LimitWindow("week", 61, "3d")), None, None
        ),
        codex,
    )
    # A stale week-only Claude and an unread one: what a row *says after* its bars must not
    # decide the layout either, or the pane flips between one-line and stacked as Claude's
    # borrowed reading ages past its fence.
    stale = (LimitRow("claude", (LimitWindow("week", 61, "3d"),), None, "2h"), codex)
    unread = (LimitRow("claude", (), None, None, absence="no reading yet"), codex)
    variants = (partial, full, stale, unread)
    for width in range(30, 131):
        stacked = [
            any(len(_GAUGE_RUN.findall(c.plain)) == 1 for c in limit_rows_content(rows, width))
            for rows in variants
        ]
        assert len(set(stacked)) == 1, f"at width {width}: stacked = {stacked}"


def test_each_absence_trails_empty_bars_in_both_layouts() -> None:
    """DEC-061: `no reading yet`, `unreadable` and a stale date stay distinct, after the bars."""
    cases = (
        (LimitRow("codex", (), None, None, absence="no reading yet"), "no reading yet"),
        (LimitRow("codex", (), None, None, absence="unreadable"), "unreadable"),
        (LimitRow("codex", (LimitWindow("5h", 3, "4h"),), None, "2h"), "as of 2h"),
    )
    for row, phrase in cases:
        for width in (120, PANE_CELLS):
            # The pane draws the rows, then the source stamp under them (R3).
            text = "\n".join(
                content.plain
                for content in (
                    *limit_rows_content((row,), width),
                    *limit_stamp_content((row,), width),
                )
            )
            # Stacked cells carry their labels; the one-line layout names them once, in its
            # header row (DEC-106), over each bar.
            if width == PANE_CELLS:
                labels = _labels_in(text.splitlines())
            else:
                header, *rows = text.splitlines()
                labels = [
                    header[run.start() :].split()[0]
                    for line in rows
                    for run in _GAUGE_RUN.finditer(line)
                ]
            assert labels == ["5h", ("wk" if width == PANE_CELLS else "week")], (
                f"at {width}:\n{text}"
            )
            assert phrase in text, f"at {width} {phrase!r} fell off:\n{text}"
            last_bar = max(
                m.end() + sum(len(above) + 1 for above in text.splitlines()[:i])
                for i, line in enumerate(text.splitlines())
                for m in _GAUGE_RUN.finditer(line)
            )
            assert text.index(phrase) > last_bar, f"at {width} {phrase!r} precedes a bar:\n{text}"


def test_no_line_outgrows_the_pane_where_the_week_gauge_widens() -> None:
    """The profile cap makes room for the widest window, which from 70 cells is the week's.

    Found at the Stage 1 gate (DEC-106): the cap still reserved an eight-cell bar, so a long
    profile at a 70-cell pane stacked into a 71-cell week line and the pane cut its figure off.
    """
    widest = LimitRow(
        "codex", (LimitWindow("5h", 100, "59m"), LimitWindow("week", 100, "6d")), None, None
    )
    for length in (40, 50, 60):
        rows = (
            LimitRow(
                "x" * length,
                (LimitWindow("5h", 3, "4h"), LimitWindow("week", 61, "3d")),
                None,
                None,
            ),
            widest,
        )
        for width in range(60, 90):
            for content in limit_rows_content(rows, width):
                assert cell_len(content.plain) <= width, f"{length} at {width}: {content.plain!r}"


# --- the stacked pace line (DEC-106) --------------------------------------------------------

#: The dashboard's right region at a 100-column terminal, per the handoff's cell budget.
DASHBOARD_RIGHT = 39


def _paced_rows() -> tuple[LimitRow, ...]:
    """The handoff README's two agents, with their week pace."""
    return (
        LimitRow(
            "claude",
            (
                LimitWindow("5h", 28, "1h"),
                LimitWindow("week", 7, "6d", expected_percent=14, pace_delta=-7),
            ),
            None,
            None,
        ),
        LimitRow(
            "codex",
            (
                LimitWindow("5h", 18, "1h"),
                LimitWindow("week", 71, "3d", expected_percent=57, pace_delta=14),
            ),
            None,
            None,
        ),
    )


def test_a_paced_week_line_is_followed_by_its_pace_line() -> None:
    """The week's reset moves under its bar, beside the expected share and the pace words."""
    lines = [c.plain for c in limit_rows_content(_paced_rows()[:1], DASHBOARD_RIGHT)]
    week = next(line for line in lines if " wk " in line)
    pace = lines[lines.index(week) + 1]
    assert "↻" not in week, week
    gauge_column = _GAUGE_RUN.search(week).start()
    assert pace == " " * gauge_column + "↻ 6d · exp 14%  ▼ 7 under", lines


def test_the_pace_line_is_muted_and_its_words_carry_the_pace_colour() -> None:
    contents = limit_rows_content(_paced_rows()[1:], DASHBOARD_RIGHT)
    (pace,) = [c for c in contents if "exp" in c.plain]
    styles = {pace.plain[s.start : s.end].strip(): str(s.style) for s in pace.spans}
    assert styles == {"↻ 3d · exp 57%": "$text-muted", "▲ 14 over": "$warning"}, styles


def test_a_row_without_week_pace_keeps_its_reset_and_has_no_pace_line() -> None:
    rows = (
        LimitRow("codex", (LimitWindow("5h", 3, "4h"), LimitWindow("week", 61, "3d")), None, None),
    )
    lines = [c.plain for c in limit_rows_content(rows, DASHBOARD_RIGHT)]
    assert len(lines) == 2, lines
    assert lines[1].endswith("↻ 3d"), lines
    assert not any("exp" in line for line in lines), lines


def test_no_gauge_line_exceeds_37_cells_in_the_dashboard_right_region() -> None:
    for content in limit_rows_content(_paced_rows(), DASHBOARD_RIGHT):
        if _GAUGE_RUN.search(content.plain):
            assert cell_len(content.plain) <= 37, content.plain


def test_a_stacked_pane_wide_enough_keeps_the_pace_words_beside_the_week_bar() -> None:
    """At 50 cells the table stacks, but `↻ 6d · exp 14%  ▼ 7 under` fits beside the bar, so
    the week takes one line rather than two (the owner's ask, 2026-10-17)."""
    lines = [c.plain for c in limit_rows_content(_paced_rows(), 50)]
    assert lines == [
        "claude  5h ███░░░░░ 28% ↻ 1h",
        "        wk █┃░░░░░░  7% ↻ 6d · exp 14%  ▼ 7 under",
        "codex   5h ██░░░░░░ 18% ↻ 1h",
        "        wk █████┃░░ 71% ↻ 3d · exp 57%  ▲ 14 over",
    ], lines


def test_the_pace_words_take_their_own_line_one_cell_short_of_fitting() -> None:
    joined = "        wk █┃░░░░░░  7% ↻ 6d · exp 14%  ▼ 7 under"
    fits = [c.plain for c in limit_rows_content(_paced_rows()[:1], cell_len(joined))]
    short = [c.plain for c in limit_rows_content(_paced_rows()[:1], cell_len(joined) - 1)]
    assert fits[1] == joined, fits
    assert short[1:] == ["        wk █┃░░░░░░  7%", "           ↻ 6d · exp 14%  ▼ 7 under"], short


def test_the_readme_stacked_example() -> None:
    """The handoff's stacked example as this pane draws it.

    As in the wide layout, the bars are `percent_gauge`'s own rounding-up at eight cells, and a
    label is followed by one space (the README's hand-typed example uses two and draws its week
    bars nine and ten cells wide).
    """
    lines = [c.plain for c in limit_rows_content(_paced_rows(), DASHBOARD_RIGHT)]
    assert lines == [
        "claude  5h ███░░░░░ 28% ↻ 1h",
        "        wk █┃░░░░░░  7%",
        "           ↻ 6d · exp 14%  ▼ 7 under",
        "codex   5h ██░░░░░░ 18% ↻ 1h",
        "        wk █████┃░░ 71%",
        "           ↻ 3d · exp 57%  ▲ 14 over",
    ]


# --- Cursor's pools, stacked (the owner's layout, 2026-10-01) -----------------------------

#: The console's limits pane on the owner's host, measured 2026-09-30: a 76-cell tmux pane.
CONSOLE = 72

#: The dashboard's right region at an 80x24 terminal (`PANE_CELLS`), where nothing but a bar
#: and a short word fits beside a name.
SMALLEST = PANE_CELLS


def _cursor_row(*, resets_in: str | None = "4d", cursor: int = 62, other: int = 18) -> LimitRow:
    windows = (
        LimitWindow("5h", cursor, resets_in, name="Cursor"),
        LimitWindow("week", other, resets_in, name="other"),
    )
    return LimitRow("cursor-agent", windows, "Cursor API", None)


def _with_cursor() -> tuple[LimitRow, ...]:
    return (*_paced_rows(), _cursor_row())


def _cursor_lines(rows: tuple[LimitRow, ...], width: int) -> list[str]:
    lines = [content.plain for content in limit_rows_content(rows, width)]
    return lines[next(i for i, line in enumerate(lines) if line.startswith("cu")) :]


def test_a_stacked_cursor_row_labels_each_line_by_its_pool() -> None:
    """`Cursor` and `other`, never `5h` and `wk`: a monthly pool is not a five-hour figure."""
    lines = [content.plain for content in limit_rows_content(_with_cursor(), DASHBOARD_RIGHT)]
    assert "vs pace" not in lines[0], "the fixture no longer stacks at the dashboard's width"
    first, second = _cursor_lines(_with_cursor(), DASHBOARD_RIGHT)
    assert first.split()[1:] == ["Cursor", "█████░░░", "62%", "↻", "4d"], first
    assert second.split() == ["other", "██░░░░░░", "18%", "↻", "4d"], second


def test_every_stacked_gauge_starts_in_one_column_beside_a_cursor_row() -> None:
    """The label column widens to `Cursor` for every row, so the bars still line up."""
    lines = [content.plain for content in limit_rows_content(_with_cursor(), DASHBOARD_RIGHT)]
    starts = {_GAUGE_RUN.search(line).start() for line in lines if _GAUGE_RUN.search(line)}
    assert len(starts) == 1, "\n".join(lines)


def test_the_label_column_keeps_its_width_on_a_pane_with_no_pools() -> None:
    lines = [content.plain for content in limit_rows_content(_paced_rows(), DASHBOARD_RIGHT)]
    assert lines[0].startswith("claude  5h █"), lines[0]


@pytest.mark.parametrize("width", [SMALLEST, NARROW, DASHBOARD_RIGHT, 60, CONSOLE])
def test_a_cursor_row_never_cuts_a_gauge_or_leaves_padding_behind(width: int) -> None:
    for line in _cursor_lines(_with_cursor(), width):
        assert line == line.rstrip(), repr(line)
        for run in _GAUGE_RUN.finditer(line):
            # Eight cells; sixteen only for the week column from 70 cells wide (DEC-106).
            allowed = (GAUGE_CELLS, 2 * GAUGE_CELLS) if width >= 70 else (GAUGE_CELLS,)
            assert len(run.group()) in allowed, line


@pytest.mark.parametrize("width", [NARROW, DASHBOARD_RIGHT, 60, CONSOLE])
def test_a_pane_with_a_cursor_row_fits_its_width(width: int) -> None:
    """The profile column is the widest name, and the label column is now six cells wide.

    Not at `SMALLEST`: a paced week's pace line has never fit 28 cells, Cursor or not.
    """
    for content in limit_rows_content(_with_cursor(), width):
        assert cell_len(content.plain) <= width, f"at {width}: {content.plain!r}"


def test_a_cursor_row_without_a_reset_ends_each_line_at_its_figure() -> None:
    rows = (*_paced_rows(), _cursor_row(resets_in=None))
    first, second = _cursor_lines(rows, NARROW)
    assert first.endswith("62%") and second.endswith("18%"), (first, second)


def test_a_switched_off_cursor_row_stacks_like_any_absence() -> None:
    rows = (*_paced_rows(), LimitRow("cursor-agent", (), None, None, absence="off in Settings"))
    lines = [content.plain for content in limit_rows_content(rows, DASHBOARD_RIGHT)][6:]
    assert sum("░░░░░░░░" in line for line in lines) == 2, lines
    assert lines[-1].endswith("off in Settings"), lines
    for line in lines:
        assert cell_len(line) <= DASHBOARD_RIGHT, line


def _quiet_with_cursor() -> tuple[LimitRow, ...]:
    """Cursor the only row with a reading: no pace line is there to narrow the name column."""
    return (
        LimitRow("claude", (), None, None, absence="no reading yet"),
        LimitRow("codex", (), None, None, absence="unreadable"),
        LimitRow(
            "cursor-agent",
            (
                LimitWindow("5h", 100, "31d", name="Cursor"),
                LimitWindow("week", 100, "31d", name="other"),
            ),
            "Cursor API",
            None,
        ),
    )


@pytest.mark.parametrize("width", [SMALLEST, 33, NARROW, DASHBOARD_RIGHT, 45, 60, CONSOLE])
@pytest.mark.parametrize("rows", [_quiet_with_cursor(), _quiet_with_cursor()[2:]], ids=["3", "1"])
def test_a_cursor_row_fits_the_pane_when_no_row_beside_it_has_pace(
    rows: tuple[LimitRow, ...], width: int
) -> None:
    """The widest figures and a two-digit day count, because those are the longest lines."""
    lines = [content.plain for content in limit_rows_content(rows, width)]
    cursor = " ".join(_cursor_lines(rows, width))
    assert cursor.count("100%") == 2 and cursor.count("↻ 31d") == 2, cursor
    for line in lines:
        assert cell_len(line) <= width, f"at {width}: {line!r}"
        assert line == line.rstrip(), repr(line)


def test_a_stacked_cell_too_wide_for_the_pane_moves_its_reset_under_its_bar() -> None:
    """At 28 cells `Cursor ████████ 100% ↻ 31d` cannot follow even a three-cell name."""
    lines = [c.plain for c in limit_rows_content(_quiet_with_cursor()[2:], SMALLEST)]
    assert lines == [
        "cu…  Cursor ████████ 100%",
        "            ↻ 31d",
        "     other  ████████ 100%",
        "            ↻ 31d",
    ], lines


def test_a_stacked_cell_that_fits_keeps_its_reset_beside_its_bar() -> None:
    lines = [c.plain for c in limit_rows_content(_quiet_with_cursor()[2:], 33)]
    assert lines == [
        "curs…  Cursor ████████ 100% ↻ 31d",
        "       other  ████████ 100% ↻ 31d",
    ], lines


def _paced_cursor_row() -> LimitRow:
    """25 days left of a 30-day cycle: an even spend is at 17%, the Cursor pool 12 over it."""
    windows = (
        LimitWindow("5h", 29, "25d", 17, 12, name="Cursor"),
        LimitWindow("week", 2, "25d", 17, -15, name="other"),
    )
    return LimitRow("cursor-agent", windows, "Cursor API", None)


def test_a_paced_cursor_row_puts_its_pace_line_under_the_cursor_bar() -> None:
    """Stacked, the row's one pace line belongs to the cell its pace slot shows: the Cursor
    pool. Its reset moves onto that line, as a paced week's does (DEC-106)."""
    rows = (*_paced_rows(), _paced_cursor_row())
    first, pace, other = _cursor_lines(rows, NARROW)[:3]
    assert "Cursor" in first and "↻" not in first, first
    assert pace == " " * _GAUGE_RUN.search(first).start() + "↻ 25d · exp 17%  ▲ 12 over", pace
    assert other.split()[0] == "other" and "┃" in other, other
    for content in limit_rows_content(rows, NARROW):
        assert cell_len(content.plain) <= NARROW, content.plain


async def test_end_scrolls_to_the_last_banked_reset_in_a_short_pane():
    from dataclasses import replace
    from datetime import UTC, datetime

    from remote_agents.domain.models import ProfileId
    from remote_agents.ports.agent_usage import AgentLimits, ResetGrant, ResetInventory

    grants = tuple(ResetGrant(f"Grant {n:02}", 1, None, True) for n in range(20))
    inventory = ResetInventory(datetime.now(UTC), "fixture", len(grants), grants, True)

    async def limits():
        return (AgentLimits(ProfileId("claude"), inventory=inventory),)

    context = _narrow_context()
    app = RemoteAgentsTui(replace(context, backend=replace(context.backend, limits=limits)))
    async with app.run_test(size=(38, 12)) as pilot:
        await app.push_screen(LimitsPaneScreen())
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        await pilot.press("end")
        await pilot.pause()
        painted = [pane.render_line(row).text for row in range(pane.size.height)]
        assert any("Grant 19" in line for line in painted), painted
