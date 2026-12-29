"""The limits pane's stacked layout (R13): a line for the agent, a line per window.

The dashboard's right column is a `2fr` slice of a `3fr/2fr` split, which at this project's
100-column baseline leaves about 38 cells -- and the wide table needs about 60. So the pane has
a second layout: where the table does not fit, each agent's name takes a line to itself with
the slot after its bars (a stale date, `■ at limit`, or its pace words) right-aligned on it,
and each published window takes a line under that.

The pane draws `nowrap`, so **what `limit_rows_content` returns is literally what the owner
sees**. Nothing downstream will re-wrap a line that is too long; it is simply cut. That makes
two properties load-bearing rather than cosmetic:

* **A gauge is never split across two lines.** Half an eight-cell bar reads as a different
  figure, not as a truncated one, and the owner has no way to tell which.
* **The slot is never the part that gives way.** It is what stops a stale number being read as
  current, and what says a limit is hit, so a long name is cut to make room for it and not the
  other way round.

**This file exists as its own module rather than as more cases in `test_limits_pane_grid.py`
because the two layouts are different contracts and mixing them lets a regression in either
hide behind the other.** The grid file asserts that rows agree on their columns, which is a
statement about a *set of rows on one line each*; this file asserts what happens when that
line cannot exist.

**The trailing-whitespace assertion is not tidiness.** Trailing spaces are counted by
`cell_length`, and a pane that draws `nowrap` cuts what is past its edge.

The goldens in `golden/limits/` (`test_limits_pane_layouts.py`) pin the exact text of this
layout; what is here is the property each of its rules was written for.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from account_rows import MIXED_ROWS
from backends import SessionUseCaseDouble, backend_for
from rich.cells import cell_len
from textual.widgets import OptionList

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.rows import limit_rows_content
from remote_agents.adapters.tui.screens.dashboard import LimitsPaneScreen
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.session_views import LimitRow, LimitWindow
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import AgentLimits, ResetGrant, ResetInventory, UsageWindow
from remote_agents.ports.limit_account import RowLayout

#: Narrower than the table needs, and close to the dashboard's own right column. Measured
#: rather than picked: 38 cells at the 100-column baseline.
NARROW = 38

#: The gauge is eight cells, always (`session_views._GAUGE_CELLS`). A line carrying part of one
#: is the failure this file's first assertion is about.
GAUGE_CELLS = 8

_GAUGE_RUN = re.compile(r"[█░┃]+")

#: The dashboard's right region at a 100-column terminal, per the handoff's cell budget.
DASHBOARD_RIGHT = 39

#: The dashboard's right region at an 80x24 terminal, where nothing but a bar and a short word
#: fits beside a name.
SMALLEST = 28

#: The console's limits pane on the owner's host, measured 2026-09-30: a 76-cell tmux pane.
CONSOLE = 72


def _stale_row() -> LimitRow:
    """An agent whose reading is old and borrowed -- the row with the most to say.

    Stale, so every countdown is suppressed and the slot carries the date instead; two windows,
    so the stacked layout has something to break across lines.
    """
    return LimitRow(
        account="claude",
        windows=(LimitWindow("5h", 34, "2h"), LimitWindow("week", 61, "3d")),
        borrowed="a-cache-file",
        stale_for="2h",
    )


def _fresh_row() -> LimitRow:
    return LimitRow(
        account="codex",
        windows=(LimitWindow("5h", 3, "45m"), LimitWindow("day", 97, "6h")),
        borrowed=None,
        stale_for=None,
    )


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


def _plain(rows, width: int) -> list[str]:
    return [content.plain for content in limit_rows_content(rows, width)]


def test_a_narrow_pane_gives_each_agent_a_line_and_each_window_its_own() -> None:
    """Windows that cannot share a line are stacked, not truncated -- one line per window.

    Only what the agent published is drawn here: the name line says which, and a window it did
    not publish is not a line of dots (R13). Codex's `day` follows its `5h`.
    """
    lines = _plain((_fresh_row(),), NARROW)
    assert len(lines) == 3, f"a name and one line per published window, got {lines}"
    assert lines[0].startswith("codex"), lines
    assert [line.split()[0] for line in lines[1:]] == ["5h", "day"], lines
    assert all(line.startswith("  ") for line in lines[1:]), "windows are indented two"


def test_no_narrow_line_ever_carries_part_of_a_gauge() -> None:
    """Every gauge on the page is a whole one.

    Swept over both rows and every line rather than checked on the one that happened to
    overflow: a bar cut to six cells reads as a different figure, and which line it lands on
    is a function of the profile id's length.
    """
    for line in _plain((_stale_row(), _fresh_row()), NARROW):
        for run in _GAUGE_RUN.finditer(line):
            assert len(run.group()) == GAUGE_CELLS, (
                f"a gauge of {len(run.group())} cells, not {GAUGE_CELLS}, in: {line!r}"
            )


def test_the_staleness_date_survives_the_stacked_layout() -> None:
    """A stale reading still says it is stale, whatever the width.

    The countdown is the part a narrow pane may lose; the date is not. It is what stops a
    number read two hours ago being read as current, and it sits on the name line, right-aligned.
    """
    lines = _plain((_stale_row(), _fresh_row()), NARROW)
    assert lines[0].startswith("claude") and lines[0].endswith("as of 2h"), lines
    assert all("↻" not in line for line in lines[:3]), "a stale row draws no countdown"
    for line in lines:
        assert cell_len(line) <= NARROW, line


def test_no_narrow_line_ends_in_padding() -> None:
    """A stacked line carries no trailing spaces: nothing follows it to align with."""
    trailing = [
        line for line in _plain((_stale_row(), _fresh_row()), NARROW) if line != line.rstrip()
    ]
    assert not trailing, f"lines ending in padding: {trailing!r}"


def test_the_wide_layout_is_still_one_line_per_agent() -> None:
    """The fallback is a fallback -- given room, each agent is one row.

    Guards the repair direction: making the narrow case correct by always stacking would pass
    every assertion above and destroy the table.
    """
    header, *lines = limit_rows_content((_stale_row(), _fresh_row()), 120)
    assert header.plain.split()[0] == "5h", header.plain
    assert len(lines) == 2, [content.plain for content in lines]


def test_one_render_never_mixes_the_two_layouts() -> None:
    """Either every agent is a row, or every agent is a stack -- never some of each.

    A gate-evaluator Material finding. The fit decision used to be taken per row against that
    row's own length, which left a band of widths where a short row stayed on one line while a
    longer one stacked. The layout is a property of the table, so it is decided once.
    """
    rows = (_stale_row(), _fresh_row())
    for width in range(30, 100):
        lines = _plain(rows, width)
        counts = [len(_GAUGE_RUN.findall(line)) for line in lines]
        wide = "5h" in lines[0] and "week" in lines[0]
        if wide:
            assert lines[0].lstrip() != lines[0], f"at {width} the header is not first"
            assert sum(1 for line in lines if line.startswith(("claude", "codex"))) == 2
        else:
            assert max(counts) == 1, f"at {width} a stacked render has a wide row:\n" + "\n".join(
                lines
            )


# --- what the pane does with a line that does not fit ---------------------------------------


class _Launcher(SessionUseCaseDouble):
    async def refresh_readiness(self) -> None:
        return None

    async def list_sessions(self) -> tuple[()]:
        return ()


_NARROW_PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")


def _narrow_context(limits=None) -> TuiContext:
    return TuiContext(
        backend=backend_for(
            sessions=_Launcher(),  # type: ignore[arg-type]
            projects=object(),  # type: ignore[arg-type]
            refresh_catalogue=lambda: (_NARROW_PROJECT,),
            catalogue=(_NARROW_PROJECT,),
            limits=limits,
        ),
        profiles=(ProfileAvailability("claude", True), ProfileAvailability("codex", True)),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
    )


async def test_no_line_of_the_pane_wraps_at_the_smallest_width() -> None:
    """Every line is cut by the layout, never wrapped by the widget.

    A *wrapped* row costs the pane a line it was not sized for, and `_fit_to_content` counts one
    row per option, so the continuation would be drawn outside the pane's height. The layout
    has already cut and wrapped every line to the pane, so the widget has nothing to do.
    """

    async def limits() -> tuple[AgentLimits, ...]:
        return (
            AgentLimits(ProfileId("claude"), (UsageWindow("5h", 34.0), UsageWindow("week", 61.0))),
            AgentLimits(ProfileId("codex"), absence=None, windows=(UsageWindow("week", 100.0),)),
        )

    app = RemoteAgentsTui(_narrow_context(limits))
    async with app.run_test(size=(SMALLEST, 24)) as pilot:
        await app.push_screen(LimitsPaneScreen())
        await pilot.pause()
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        painted = [pane.render_line(row).text for row in range(pane.size.height)]

        drawn_rows = [line for line in painted if line.strip()]
        assert len(drawn_rows) == pane.option_count - sum(
            not str(pane.get_option_at_index(i).prompt).strip() for i in range(pane.option_count)
        ), f"the pane paints {len(drawn_rows)} lines for {pane.option_count} rows: {painted}"
        for line in drawn_rows:
            assert cell_len(line.rstrip()) <= SMALLEST, line


# --- the stacked layout draws what was published (R13) --------------------------------------


def _labels_in(lines: list[str]) -> list[str]:
    """The window label in front of each gauge, in the order drawn."""
    return [
        line[: run.start()].rstrip().split()[-1]
        for line in lines
        for run in _GAUGE_RUN.finditer(line)
    ]


def test_stacked_mode_draws_each_published_window_and_a_silent_row_is_its_phrase() -> None:
    """A row with one window is one window line; a row with none is its name and its phrase."""
    rows = (
        LimitRow("claude", (LimitWindow("week", 61, "3d"),), None, None),
        LimitRow("codex", (), None, None, absence="no reading yet"),
    )
    lines = _plain(rows, NARROW)
    assert _labels_in(lines) == ["wk"], "\n".join(lines)
    assert lines[-1].startswith("codex") and lines[-1].endswith("no reading yet"), lines
    assert not _GAUGE_RUN.search(lines[-1]), "a row with no reading draws no bar"


def test_each_absence_and_the_stale_date_stay_distinct_in_both_layouts() -> None:
    """DEC-061: `no reading yet`, `unreadable` and a stale date stay distinct, as words."""
    cases = (
        (LimitRow("codex", (), None, None, absence="no reading yet"), "no reading yet"),
        (LimitRow("codex", (), None, None, absence="unreadable"), "unreadable"),
        (LimitRow("codex", (LimitWindow("5h", 3, "4h"),), None, "2h"), "as of 2h"),
    )
    for row, phrase in cases:
        for width in (120, SMALLEST):
            lines = _plain((row,), width)
            assert any(phrase in line for line in lines), f"at {width} {phrase!r} fell off: {lines}"
            if not row.windows:
                assert not any(_GAUGE_RUN.search(line) for line in lines), lines


def test_no_line_outgrows_the_pane_where_the_week_gauge_widens() -> None:
    """A long profile at a 70-cell pane once stacked into a 71-cell week line and the pane cut
    its figure off (DEC-106)."""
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
            for line in _plain(rows, width):
                assert cell_len(line) <= width, f"{length} at {width}: {line!r}"


# --- the slot on the name line (R9, R13) ----------------------------------------------------


def test_the_slot_is_right_aligned_on_the_name_line() -> None:
    first, *_rest = _plain(_paced_rows()[:1], DASHBOARD_RIGHT)
    assert (
        first == "claude" + " " * (DASHBOARD_RIGHT - len("claude") - len("▼ 7 under")) + "▼ 7 under"
    )
    assert cell_len(first) == DASHBOARD_RIGHT


def test_the_slot_keeps_its_pace_colour_and_the_name_its_own() -> None:
    first = limit_rows_content(_paced_rows()[1:], DASHBOARD_RIGHT)[0]
    styles = {first.plain[s.start : s.end].strip(): str(s.style) for s in first.spans}
    assert styles == {"▲ 14 over": "$warning"}, styles


def test_a_stacked_pane_has_no_pace_line_and_no_expected_share() -> None:
    """The stacked pace line is gone, and `exp N%` with it: it moved into the opened row."""
    for width in (SMALLEST, NARROW, DASHBOARD_RIGHT, 50):
        lines = _plain(_paced_rows(), width)
        assert not any("exp" in line for line in lines), lines
        assert len(lines) == 6, "one line per agent plus one per window"


def test_every_stacked_line_fits_the_smallest_pane_even_with_pace() -> None:
    """`test_limits_pane_narrow.py` used to record that a paced week's pace line never fit 28
    cells. Nothing exceeds 28 now (R13)."""
    for content in limit_rows_content(_paced_rows(), SMALLEST):
        assert cell_len(content.plain) <= SMALLEST, content.plain


def test_a_long_name_is_cut_before_its_slot_gives_way() -> None:
    """The slot says whether the figure can be trusted, so it is the name that ends in `…`."""
    row = replace(_paced_rows()[1], account="a-very-long-profile-name-indeed")
    first = _plain((row,), SMALLEST)[0]
    assert first.endswith("▲ 14 over"), first
    assert "…" in first and cell_len(first) <= SMALLEST, first


def test_a_phrase_too_long_for_the_name_line_takes_the_next_line() -> None:
    rows = (
        _paced_rows()[0],
        LimitRow("cursor-agent", (), None, None, absence="sign in to cursor-agent"),
    )
    assert _plain(rows, SMALLEST)[-2:] == ["cursor-agent", "  sign in to cursor-agent"]
    beside = _plain(rows, DASHBOARD_RIGHT)[-1]
    assert beside.startswith("cursor-agent") and beside.endswith("sign in to cursor-agent"), beside


def test_the_readme_stacked_example() -> None:
    """The handoff's stacked example as this pane draws it, at the dashboard's region."""
    assert _plain(_paced_rows(), DASHBOARD_RIGHT) == [
        "claude                        ▼ 7 under",
        "  5h ███░░░░░  28%  ↻ 1h",
        "  wk █┃░░░░░░   7%  ↻ 6d",
        "codex                         ▲ 14 over",
        "  5h ██░░░░░░  18%  ↻ 1h",
        "  wk █████┃░░  71%  ↻ 3d",
    ]


# --- Cursor's pools, stacked (the owner's layout, 2026-10-01) -----------------------------


def _cursor_row(*, resets_in: str | None = "4d", cursor: int = 62, other: int = 18) -> LimitRow:
    windows = (
        LimitWindow("5h", cursor, resets_in, name="Cursor"),
        LimitWindow("week", other, resets_in, name="other"),
    )
    return LimitRow("cursor-agent", windows, "Cursor API", None, layout=RowLayout.CELLS)


def _with_cursor() -> tuple[LimitRow, ...]:
    return (*_paced_rows(), _cursor_row())


def _cursor_lines(rows: tuple[LimitRow, ...], width: int) -> list[str]:
    lines = _plain(rows, width)
    return lines[next(i for i, line in enumerate(lines) if line.startswith("cu")) + 1 :]


def test_a_stacked_cursor_row_labels_each_line_by_its_pool() -> None:
    """`Cursor` and `other`, never `5h` and `wk`: a monthly pool is not a five-hour figure."""
    first, second = _cursor_lines(_with_cursor(), DASHBOARD_RIGHT)
    assert first.split() == ["Cursor", "█████░░░", "62%"], first
    assert second.split() == ["other", "██░░░░░░", "18%", "↻", "4d"], second


def test_a_pooled_row_ends_its_last_line_with_the_one_shared_countdown() -> None:
    """R13: the pools share one reset, so it is said once, on the last pool line."""
    lines = _cursor_lines(_with_cursor(), DASHBOARD_RIGHT)
    assert sum("↻" in line for line in lines) == 1 and "↻" in lines[-1], lines


def test_the_label_is_padded_within_the_agent_and_not_across_them() -> None:
    """Claude's `5h`/`wk` lines stay two cells wide beside a Cursor row's `Cursor`/`other`."""
    lines = _plain(_with_cursor(), DASHBOARD_RIGHT)
    assert lines[1].startswith("  5h █"), lines[1]
    first, second = _cursor_lines(_with_cursor(), DASHBOARD_RIGHT)
    assert first.index("█") == second.index("█") == len("  Cursor "), (first, second)


@pytest.mark.parametrize("width", [SMALLEST, NARROW, DASHBOARD_RIGHT, 60, CONSOLE])
def test_a_cursor_row_never_cuts_a_gauge_or_leaves_padding_behind(width: int) -> None:
    for line in _cursor_lines(_with_cursor(), width):
        assert line == line.rstrip(), repr(line)
        for run in _GAUGE_RUN.finditer(line):
            assert len(run.group()) == GAUGE_CELLS, line


@pytest.mark.parametrize("width", [SMALLEST, NARROW, DASHBOARD_RIGHT, 50])
def test_a_pane_with_a_cursor_row_fits_its_width(width: int) -> None:
    """The profile no longer shares a line with a bar, so even 28 cells fits (R13)."""
    for line in _plain(_with_cursor(), width):
        assert cell_len(line) <= width, f"at {width}: {line!r}"


def test_a_cursor_row_without_a_reset_ends_each_line_at_its_figure() -> None:
    rows = (*_paced_rows(), _cursor_row(resets_in=None))
    first, second = _cursor_lines(rows, NARROW)
    assert first.endswith("62%") and second.endswith("18%"), (first, second)


def test_a_switched_off_cursor_row_is_its_name_and_its_phrase() -> None:
    rows = (*_paced_rows(), LimitRow("cursor-agent", (), None, None, absence="off in Settings"))
    lines = _plain(rows, DASHBOARD_RIGHT)[6:]
    assert len(lines) == 1 and not _GAUGE_RUN.search(lines[0]), lines
    assert lines[0].startswith("cursor-agent") and lines[0].endswith("off in Settings"), lines
    assert cell_len(lines[0]) <= DASHBOARD_RIGHT


def _quiet_with_cursor() -> tuple[LimitRow, ...]:
    """Cursor the only row with a reading: the widest figures and a two-digit day count."""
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
            layout=RowLayout.CELLS,
        ),
    )


@pytest.mark.parametrize("width", [60, CONSOLE])
def test_a_cursor_only_pane_fits_where_it_is_wide(width: int) -> None:
    for line in _plain(_quiet_with_cursor(), width):
        assert cell_len(line) <= width, f"at {width}: {line!r}"


@pytest.mark.parametrize("width", [SMALLEST, 33, NARROW, DASHBOARD_RIGHT, 45])
@pytest.mark.parametrize("rows", [_quiet_with_cursor(), _quiet_with_cursor()[2:]], ids=["3", "1"])
def test_a_cursor_row_fits_the_pane_when_no_row_beside_it_has_pace(
    rows: tuple[LimitRow, ...], width: int
) -> None:
    """The widest figures and a two-digit day count, because those are the longest lines."""
    lines = _plain(rows, width)
    cursor = " ".join(_cursor_lines(rows, width))
    assert cursor.count("full") == 2 and cursor.count("↻ 31d") == 1, cursor
    assert any(line.endswith("■ at limit") for line in lines), lines
    for line in lines:
        assert cell_len(line) <= width, f"at {width}: {line!r}"
        assert line == line.rstrip(), repr(line)


def test_a_countdown_closes_its_gap_to_one_space_before_it_would_pass_the_edge() -> None:
    """R13: `full  ↻ 31d` is two spaces where it fits and one where it would pass the pane."""
    spaced = _cursor_lines(_quiet_with_cursor()[2:], 33)[-1]
    closed = _cursor_lines(_quiet_with_cursor()[2:], SMALLEST)[-1]
    assert spaced == "  other  ████████ full  ↻ 31d", spaced
    assert closed == "  other  ████████ full ↻ 31d", closed


def _paced_cursor_row() -> LimitRow:
    """25 days left of a 30-day cycle: an even spend is at 17%, the Cursor pool 12 over it."""
    windows = (
        LimitWindow("5h", 29, "25d", 17, 12, name="Cursor"),
        LimitWindow("week", 2, "25d", 17, -15, name="other"),
    )
    return LimitRow("cursor-agent", windows, "Cursor API", None, layout=RowLayout.CELLS)


def test_a_paced_cursor_row_says_its_pace_on_its_name_line() -> None:
    """Stacked, the row's one pace slot belongs to the cell its pace slot shows: the Cursor
    pool. Both pool lines keep their tick (R13); the expected share is in the opened row."""
    rows = (*_paced_rows(), _paced_cursor_row())
    name, cursor, other = _plain(rows, NARROW)[6:9]
    assert name.startswith("cursor-agent") and name.endswith("▲ 12 over"), name
    assert "Cursor" in cursor and "┃" in cursor and "↻" not in cursor, cursor
    assert other.split()[0] == "other" and "┃" in other, other
    for line in _plain(rows, NARROW):
        assert cell_len(line) <= NARROW, line


async def test_an_opened_long_inventory_can_be_scrolled_to_in_a_short_pane() -> None:
    """The reachability the old pane promised (`End` reaches the last banked reset), through R12.

    A pane tmux cannot grow still has to reach every line of the row the owner opened, so the
    open row's lines are reachable (the closed pane's other lines stay disabled) and Enter on
    one of them closes the row.
    """
    grants = tuple(ResetGrant(f"Grant {n:02}", 1, None, True) for n in range(20))
    inventory = ResetInventory(datetime.now(UTC), "fixture", len(grants), grants, True)

    async def limits():
        return (AgentLimits(ProfileId("claude"), inventory=inventory),)

    app = RemoteAgentsTui(_narrow_context(limits))
    async with app.run_test(size=(38, 12)) as pilot:
        await app.push_screen(LimitsPaneScreen())
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        await pilot.press("down", "enter")
        await pilot.pause()
        assert app.screen._expanded == "claude"
        await pilot.press("end")
        await pilot.pause()
        painted = [pane.render_line(row).text for row in range(pane.size.height)]
        assert any("Grant 19" in line for line in painted), painted

        await pilot.press("enter")
        await pilot.pause()
        assert app.screen._expanded is None
        assert pane.highlighted is not None
        assert pane.get_option_at_index(pane.highlighted).id == "limits:row:claude"


def _month_slots(rows: tuple[LimitRow, ...]) -> dict[int, str]:
    """What OpenCode Go's row says after its two columns, at every width that has the table."""
    slots = {}
    for width in range(28, 140):
        header, *lines = _plain(rows, width)
        if "vs pace" not in header:
            continue
        (line,) = [line for line in lines if line.startswith("openc")]
        assert all(len(each) <= width for each in (header, *lines)), (width, lines)
        assert "…" not in line[header.index("vs pace") :], (width, line)
        slots[width] = line[header.index("vs pace") :]
    return slots


def test_a_month_gauge_loses_its_countdown_first_and_then_gives_way_to_words() -> None:
    """Red if a narrower pane clips the slot, or the words come before the countdown goes."""
    forms = [
        "gauge and countdown"
        if re.fullmatch(r"mo [█┃░]{4,} 71% 12d", slot)
        else "gauge"
        if re.fullmatch(r"mo [█┃░]{4,} 71%", slot)
        else slot
        for _width, slot in sorted(_month_slots(MIXED_ROWS).items())
    ]

    assert [form for form, _run in itertools.groupby(forms)] == [
        "month 71%",
        "gauge",
        "gauge and countdown",
    ]


def test_a_month_gauge_never_cuts_a_name_or_moves_where_the_table_stacks() -> None:
    """The room for the gauge is room to spare: without it the table is the one drawn before."""
    plain = tuple(
        replace(row, windows=row.windows[:2], nearer=None) if row.nearer else row
        for row in MIXED_ROWS
    )
    for width in range(28, 140):
        with_month, without = _plain(MIXED_ROWS, width), _plain(plain, width)
        assert ("vs pace" in with_month[0]) == ("vs pace" in without[0]), width
        if "vs pace" not in with_month[0]:
            continue
        names = [line.split("  ")[0] for line in with_month[1:]]
        if any("mo " in line for line in with_month):
            assert not [name for name in names if name.endswith("…")], (width, names)


def test_the_consoles_own_width_has_room_for_the_whole_gauge() -> None:
    """The pane the owner quoted: 73 cells with its border and padding, 69 to draw in."""
    assert re.fullmatch(r"mo [█┃░]{4} 71% 12d", _month_slots(MIXED_ROWS)[69])


def test_a_spent_month_keeps_its_countdown_at_the_consoles_own_width() -> None:
    """`full` is a cell longer than `71%`. Red if that cell comes from the countdown, which is
    what the owner reads a spent month for."""
    spent = tuple(
        replace(row, windows=(*row.windows[:2], replace(row.windows[2], percent=100)))
        if row.account == "opencode-go"
        else row
        for row in MIXED_ROWS
    )

    assert re.fullmatch(r"mo [█┃]{3} full 12d", _month_slots(spent)[69])
