"""The limits pane's three layouts against the handoff pack's golden text, and their widths.

The goldens (`golden/limits/tui-*.txt`) are the pack's own: `SPEC.md` says where prose and a
golden file disagree the golden file is the specification, so these are compared character for
character. The fixture rows below are the prototype's (`ROWS`, `STATES`), built as real
`LimitRow`s with `read` and `banked` on them. Nothing here depends on the clock: every figure
is a string on the row.

The width test is the prototype's `fuzz()` for the terminal layouts: every width from 28 to
100 cells, over extreme figures, with every row opened in turn. No line may be wider than its
pane -- the pane draws `nowrap`, so a wide line is a cut one.
"""

from __future__ import annotations

import asyncio
import itertools
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from account_rows import MIXED_ROWS, agent_rows
from backends import SessionUseCaseDouble, backend_for
from rich.cells import cell_len
from textual.events import Resize
from textual.geometry import Size
from textual.widgets import OptionList

from remote_agents.adapters.agents.registry import profile_names
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.rows import layout_height, limit_rows_content, limit_rows_lines
from remote_agents.adapters.tui.screens.base import row_width
from remote_agents.adapters.tui.screens.dashboard import LimitsPaneScreen
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.session_views import (
    BankedView,
    GrantView,
    LimitAmount,
    LimitRow,
    LimitWindow,
)
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import AgentLimits, LimitsAbsence, UsageWindow
from remote_agents.ports.limit_account import RowLayout

GOLDEN = Path(__file__).parent / "golden" / "limits"

FULL_RESET = "Full reset (Weekly + 5 hr)"

ROWS = (
    LimitRow(
        "claude",
        (LimitWindow("5h", 34, "2h"), LimitWindow("week", 61, "3d", 53, 8)),
        "status-line cache",
        None,
        read="4m",
        banked=BankedView(total=0, source="usage API"),
    ),
    LimitRow(
        "codex",
        (LimitWindow("5h", 12, "4h"), LimitWindow("week", 71, "3d", 57, 14)),
        None,
        None,
        read="40s",
        banked=BankedView(
            total=3,
            next_in="21d",
            source="account API",
            age="2h",
            grants=(GrantView("26 Dec", FULL_RESET, 1, 0), GrantView("2 Jan", FULL_RESET, 1, 1)),
        ),
    ),
    LimitRow("opencode", (), None, None, absence="no reading yet"),
    LimitRow(
        "cursor-agent",
        (
            LimitWindow("5h", 62, "12d", 60, 2, name="Cursor"),
            LimitWindow("week", 18, "12d", 60, -42, name="other"),
        ),
        "Cursor API",
        None,
        read="40s",
        name="grok",
        layout=RowLayout.CELLS,
    ),
)

STATES = (
    LimitRow(
        "claude",
        (LimitWindow("5h", 4, "2h"), LimitWindow("week", 49, "3d")),
        "status line",
        "3h",
        read="3h",
    ),
    LimitRow(
        "codex",
        (LimitWindow("5h", 100, "41m"), LimitWindow("week", 71, "3d", 57, 14)),
        None,
        None,
        read="12s",
        banked=BankedView(total=None, unavailable=True),
    ),
    LimitRow("opencode", (LimitWindow("week", 22, "5d", 30, -8),), None, None, read="12s"),
    LimitRow(
        "cursor-agent",
        (),
        None,
        None,
        absence="sign in to grok",
        name="grok",
        layout=RowLayout.CELLS,
    ),
)

#: `MIXED_ROWS` on the day OpenCode Go's month runs out.
MONTH_SPENT = tuple(
    replace(row, windows=(*row.windows[:2], replace(row.windows[2], percent=100, pace_delta=39)))
    if row.account == "opencode-go"
    else row
    for row in MIXED_ROWS
)

#: golden file -> (rows, pane width, how it is drawn)
CASES: dict[str, tuple[tuple[LimitRow, ...], int, dict[str, object]]] = {
    "tui-wide-96": (ROWS, 96, {}),
    "tui-wide-73": (ROWS, 73, {}),
    "tui-wide-72": (ROWS, 72, {}),
    "tui-wide-60-week-bar-8": (ROWS[:2], 60, {}),
    "tui-wide-73-expanded-codex": (ROWS, 73, {"expanded": "codex"}),
    "tui-wide-73-expanded-claude": (ROWS, 73, {"expanded": "claude"}),
    "tui-wide-73-expanded-cursor": (ROWS, 73, {"expanded": "cursor-agent"}),
    "tui-wide-73-states": (STATES, 73, {}),
    "tui-stacked-39": (ROWS, 39, {}),
    "tui-stacked-39-expanded-codex": (ROWS, 39, {"expanded": "codex"}),
    "tui-stacked-38": (ROWS, 38, {}),
    "tui-stacked-28": (ROWS, 28, {}),
    "tui-stacked-38-states": (STATES, 38, {}),
    "tui-wide-73-accounts": (MIXED_ROWS, 73, {}),
    "tui-wide-69-accounts": (MIXED_ROWS, 69, {}),
    "tui-wide-69-accounts-month-spent": (MONTH_SPENT, 69, {}),
    "tui-wide-73-accounts-expanded-go": (MIXED_ROWS, 73, {"expanded": "opencode-go"}),
    "tui-wide-73-accounts-expanded-openrouter": (MIXED_ROWS, 73, {"expanded": "openrouter"}),
    "tui-stacked-38-accounts": (MIXED_ROWS, 38, {}),
    "tui-compact-38-accounts": (MIXED_ROWS, 38, {"compact": True}),
    "tui-compact-28": (ROWS, 28, {"compact": True}),
    "tui-compact-28-states": (STATES, 28, {"compact": True}),
}


def _drawn(rows, width, **how) -> list[str]:
    return [content.plain.rstrip() for content in limit_rows_content(rows, width, **how)]


def test_every_golden_file_is_covered() -> None:
    assert {path.stem for path in GOLDEN.glob("tui-*.txt")} == set(CASES)


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_pane_draws_the_golden_text_exactly(name: str) -> None:
    rows, width, how = CASES[name]
    expected = (GOLDEN / f"{name}.txt").read_text(encoding="utf-8").splitlines()
    assert _drawn(rows, width, **how) == expected


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_goldens_fit_the_pane_they_were_drawn_for(name: str) -> None:
    rows, width, how = CASES[name]
    assert all(content.cell_length <= width for content in limit_rows_content(rows, width, **how))


def test_the_compact_name_column_is_as_wide_as_the_name_drawn_not_the_id() -> None:
    row = LimitRow("cursor-agent", (LimitWindow("week", 61, "3d", 53, 8),), None, None, name="grok")

    (line,) = _drawn((row,), 60, compact=True)

    assert line.startswith("grok  wk "), line


def test_a_row_with_no_reading_draws_no_bar_in_any_layout() -> None:
    silent = LimitRow("opencode", (), None, None, absence="no reading yet")
    for width, how in ((96, {}), (38, {}), (28, {"compact": True})):
        lines = _drawn((ROWS[0], silent), width, **how)
        assert "no reading yet" in lines[-1]
        assert not any(mark in lines[-1] for mark in "█░┃·%"), lines[-1]


def test_one_missing_window_is_a_dotted_track_and_not_an_empty_bar() -> None:
    line = next(line for line in _drawn(STATES, 73) if line.startswith("opencode"))
    assert "········" in line
    assert "░░░░░░░░ " not in line.split("····")[0]


def test_enter_opens_only_a_row_with_a_reading_or_an_inventory() -> None:
    silent = LimitRow("opencode", (), None, None, absence="no reading yet")
    keyed = [line.account for line in limit_rows_lines((*ROWS, silent), 73) if line.account]
    assert keyed == ["claude", "codex", "cursor-agent"]
    banked_only = LimitRow(
        "codex", (), None, None, absence="no reading yet", banked=BankedView(total=2)
    )
    assert [line.account for line in limit_rows_lines((banked_only,), 73)][0] == "codex"


def test_each_layout_keys_the_first_line_of_an_agent() -> None:
    for width in (96, 38):
        lines = limit_rows_lines(ROWS, width)
        keyed = [(line.account, line.content.plain) for line in lines if line.account]
        assert [profile for profile, _plain in keyed] == ["claude", "codex", "cursor-agent"]
        # Keyed by the stored id, drawn under the provider's name.
        assert [plain.split()[0] for _profile, plain in keyed] == ["claude", "codex", "grok"]


@pytest.mark.parametrize("row", [row for row in MIXED_ROWS if row.key], ids=lambda r: r.account)
def test_an_opened_row_says_whose_key_was_read(row: LimitRow) -> None:
    opened = _drawn(MIXED_ROWS, 73, expanded=row.account)

    assert any(line.endswith(f"via {row.borrowed} · {row.key}") for line in opened), opened
    assert not any(row.key in line for line in _drawn(MIXED_ROWS, 73))


def test_a_note_is_in_the_opened_row_and_nowhere_else() -> None:
    """No layout writes a line under the table: red if a closed pane names a banked reset."""
    for width, how in ((73, {}), (38, {}), (38, {"compact": True})):
        for rows in (ROWS, STATES, MIXED_ROWS):
            closed = "\n".join(_drawn(rows, width, **how))
            assert "banked" not in closed and "resets unavailable" not in closed, closed
    opened = _drawn(MIXED_ROWS, 73, expanded="claude")
    assert "  banked  unavailable" in opened
    assert any("banked  3 resets" in line for line in _drawn(ROWS, 73, expanded="codex"))


# --- one table, one header (DEC-200) ------------------------------------------------------


def test_each_header_is_drawn_once_and_the_reset_arrow_only_in_a_header() -> None:
    lines = _drawn(MIXED_ROWS, 73)
    fixed = [at for at, line in enumerate(lines) if "5h" in line and "week" in line]
    pools = [at for at, line in enumerate(lines) if "Cursor pool" in line]
    counts = [at for at, line in enumerate(lines) if "free today" in line]
    grok = next(at for at, line in enumerate(lines) if line.startswith("grok"))

    assert fixed == [0] and pools == [grok - 1], lines
    assert counts == [grok + 1] == [len(lines) - 2], lines
    assert [at for at, line in enumerate(lines) if "↻" in line] == [0, grok - 1, grok + 1], lines
    assert lines[counts[0]].count("↻") == 1, "dollars have no countdown to head"


def test_a_third_window_has_a_line_of_its_own_and_no_column() -> None:
    lines = _drawn(MIXED_ROWS, 73)
    slot = lines[0].index("vs pace")
    go = next(at for at, line in enumerate(lines) if line.startswith("opencode go"))
    said = {line[:slot].split("  ")[0]: line[slot:] for line in lines[1 : go + 1]}

    assert said["opencode go"] == "▼ 9 under"
    assert lines[go + 1].split()[0] == "month" and lines[go + 1][slot:] == "▲ 10 over"
    assert said["ollama cloud"] == "▼ 3 under" and said["codex"] == "on pace"
    # It costs a line and no cell: the week bars are doubled here as they are without it.
    assert slot - lines[0].index("week") == 28, lines


def test_stacked_lines_say_each_pace_beside_its_own_window() -> None:
    """Red if the month is over its pace and the account's line says only that the week is under."""
    stacked = _drawn(MIXED_ROWS, 38)
    name = next(at for at, line in enumerate(stacked) if line.startswith("opencode go"))
    head, five, week, month = stacked[name : name + 4]

    assert head == "opencode go" and five.endswith("↻ 1h")
    assert week.split()[0] == "wk" and week.endswith("▼9") and len(week) == 38
    assert month.split()[0] == "mo" and month.endswith("▲10") and len(month) == 38
    claude = next(line for line in stacked if line.startswith("  5h"))
    assert {line.index("█") for line in (claude, five, week, month)} == {5}, "one edge for all"


def test_stacked_lines_too_narrow_for_two_paces_say_the_worse_on_the_accounts() -> None:
    def head(*changes: dict) -> str:
        (row,) = [row for row in MIXED_ROWS if row.account == "opencode-go"]
        windows = (
            replace(window, **change)
            for window, change in zip(row.windows, ({}, *changes), strict=True)
        )
        return _drawn((replace(row, windows=tuple(windows)),), 28)[0]

    assert head({}, {}) == "opencode go     mo ▲ 10 over"
    assert head({"pace_delta": 12}, {}) == "opencode go        ▲ 12 over"
    assert head({"pace_delta": 40}, {"percent": 100}) == "opencode go    mo ■ at limit"


@pytest.mark.parametrize(
    "windows, stale, said",
    [
        ((LimitWindow("month", 71, None),), "3h", ["as of 3h", "71%"]),
        ((LimitWindow("month", 100, "9d"),), None, ["", "full 9d ■ at limit"]),
        (
            (
                LimitWindow("5h", 10, "2h"),
                LimitWindow("week", 20, "3d", 30, -10),
                LimitWindow("month", 100, "9d"),
            ),
            None,
            ["▼ 10 under", "full 9d ■ at limit"],
        ),
        (
            (LimitWindow("5h", 100, "2h"), LimitWindow("month", 40, "9d", 50, -10)),
            None,
            ["■ at limit", "40% 9d ▼ 10 under"],
        ),
    ],
)
def test_a_figure_no_column_holds_is_never_lost_from_the_resting_row(windows, stale, said) -> None:
    """Red if the date or the limit mark of one line hides what the other has to say."""
    account, month = _drawn((LimitRow("ollama-cloud", windows, None, stale),), 80)[-2:]

    assert account.endswith(said[0]), account
    assert re.split(r"[█░┃]+", month)[-1].split() == said[1].split(), month


@pytest.mark.parametrize("width, how", [(73, {}), (38, {}), (38, {"compact": True})])
def test_every_layout_keeps_the_rows_in_the_order_given(width: int, how: dict) -> None:
    for rows in (ROWS, STATES, MIXED_ROWS):
        lines = _drawn(rows, width, **how)
        starts = [
            next(at for at, line in enumerate(lines) if line.startswith(row.shown[:5]))
            for row in rows
        ]
        assert starts == sorted(starts), lines


def test_a_named_cell_row_leaves_the_column_it_does_not_use_blank() -> None:
    """Dots say a window was not published; a row that names one cell promised no second."""
    month = LimitRow(
        "cursor-agent",
        (LimitWindow("month", 9, "20d"),),
        None,
        None,
        name="grok",
        layout=RowLayout.CELLS,
    )
    header, line = _drawn((*MIXED_ROWS[:1], month), 73)[-2:]

    assert header.split() == ["month", "↻"], header
    assert "·" not in line and line.split() == ["grok", "█░░░░░░░", "9%", "20d"], line


def _dollars(text: str, short: str) -> LimitAmount:
    return LimitAmount("credit", text, short, text)


def test_an_amount_with_no_count_beside_it_keeps_its_own_column() -> None:
    (count_row,) = MIXED_ROWS[-1:]
    header, line = _drawn((*MIXED_ROWS[:1], replace(count_row, windows=())), 73)[-2:]
    whole = _drawn((*MIXED_ROWS[:1], count_row), 73)

    assert header.split() == ["credit"] and header.index("credit") == whole[-2].index("credit")
    assert line.split(maxsplit=1) == ["openrouter", "$7.60 left of $10"]
    assert line.index("$") == whole[-1].index("$")


@pytest.mark.parametrize("stale", [None, "3h"])
def test_a_long_amount_never_widens_the_table(stale: str | None) -> None:
    """It runs on under an empty slot, and beside a slot that is taken it leaves the total out."""
    amount = _dollars("$123,456 left of $1,000,000", "$123,456 left")
    spent = replace(MIXED_ROWS[-1].windows[0], percent=100, resets_in="23h")
    row = replace(MIXED_ROWS[-1], amounts=(amount,), stale_for=stale)
    for width in range(28, 100):
        rows = (*MIXED_ROWS[:-1], replace(row, windows=(spent,)))
        lines = [content.plain for content in limit_rows_content(rows, width)]
        assert all(cell_len(line) <= width for line in lines), (width, lines)
        assert any("$123,456 left" in line for line in lines), (width, lines)
    (line,) = _drawn((*MIXED_ROWS[:-1], row), 60)[-1:]
    if stale:
        assert line.endswith("as of 3h") and " of $" not in line, line
    else:
        assert line.endswith("$123,456 left of $1,000,000"), line


@pytest.mark.parametrize("stale, said", [(None, "$7.60 left"), ("3h", "$7.60 left as of 3h")])
def test_an_account_with_dollars_alone_says_them_in_one_line(stale, said) -> None:
    row = replace(MIXED_ROWS[-1], windows=(), stale_for=stale)

    (line,) = _drawn((row,), 38, compact=True)

    assert line == f"openrou…  {said}"
    assert [each.account for each in limit_rows_lines((row,), 38, compact=True)] == ["openrouter"]


# --- widths -------------------------------------------------------------------------------


def _extreme_rows(percent: int, left: str, delta: int, absence: str) -> tuple[LimitRow, ...]:
    return (
        LimitRow(
            "claude",
            (LimitWindow("5h", percent, left), LimitWindow("week", percent, left, 50, delta)),
            "status-line cache",
            None,
            read="59m",
            banked=BankedView(total=0),
        ),
        LimitRow(
            "codex",
            (LimitWindow("week", 100 - percent, left, 50, -delta),),
            None,
            None,
            read="40s",
            banked=BankedView(
                total=12,
                next_in="21d",
                source="account API",
                age="23h",
                grants=(
                    GrantView("6 Dec 04:49", FULL_RESET, 2, 2),
                    GrantView("26 Dec 2027", "x" * 80, 3, 1),
                    GrantView("no expiry", "Bonus", 1, 0),
                ),
            ),
        ),
        LimitRow(
            "cursor-agent",
            (
                LimitWindow("5h", percent, left, 50, delta, name="Cursor"),
                LimitWindow("week", 0, left, 50, -50, name="other"),
            ),
            "Cursor API",
            None,
            read="40s",
            banked=BankedView(
                total=None, grants=(GrantView("unknown", "Unspecified reset", 1, 0),)
            ),
            layout=RowLayout.CELLS,
        ),
        LimitRow(
            "opencode", (), None, None, absence=absence, banked=BankedView(None, unavailable=True)
        ),
        LimitRow(
            "claude-stale",
            (LimitWindow("5h", percent, left), LimitWindow("week", percent, left)),
            "status line",
            "59m",
            read="59m",
        ),
        LimitRow(
            "claude-personal-max-20x",
            (LimitWindow("week", percent, left, 50, delta),),
            None,
            None,
            read="1s",
        ),
        LimitRow(
            "opencode-go",
            (LimitWindow("5h", 0, left), LimitWindow("month", percent, left, 50, delta)),
            None,
            None,
            read="1s",
        ),
        LimitRow(
            "grok",
            (LimitWindow("month", percent, left),),
            None,
            None,
            read="1s",
            layout=RowLayout.CELLS,
        ),
    )


def test_no_line_of_any_layout_is_wider_than_its_pane_at_any_width() -> None:
    """The prototype's `fuzz()` for the terminal: widths 28-100, extreme figures, every row open."""
    grid = itertools.product(
        (0, 61, 100), ("0m", "12d"), (-100, 100), ("no reading yet", "sign in to cursor-agent")
    )
    cases = 0
    for percent, left, delta, absence in grid:
        rows = _extreme_rows(percent, left, delta, absence)
        for width in range(25, 101):  # 25: an 80-column console with a scroll bar
            for opened in (None, *(row.account for row in rows)):
                layouts = [{"expanded": opened}]
                if opened is None:
                    layouts.append({"compact": True})
                for how in layouts:
                    cases += 1
                    too_wide = [
                        line.content.plain
                        for line in limit_rows_lines(rows, width, **how)
                        if line.content.cell_length > width
                    ]
                    assert not too_wide, (width, how, percent, left, delta, too_wide[0])
    assert cases > 10_000


class _Column:
    """The console's right column under a limits pane, as `fit_pane_height` answers for it."""

    def __init__(self, most: int | None | Exception) -> None:
        self.most = most
        self.asked: list[int] = []

    async def fit(self, rows: int) -> int | None:
        self.asked.append(rows)
        if isinstance(self.most, Exception):
            raise self.most
        return self.most


async def _five_agents() -> tuple[AgentLimits, ...]:
    def window(kind: str, days: float) -> UsageWindow:
        return UsageWindow(kind, 40.0, datetime.now(UTC) + timedelta(days=days))

    both = (window("5h", 0.1), window("week", 3))
    return (
        AgentLimits(ProfileId("claude"), both),
        AgentLimits(ProfileId("codex"), both),
        AgentLimits(ProfileId("cursor-agent"), (window("month", 9),)),
        AgentLimits(ProfileId("opencode"), both),
        AgentLimits(ProfileId("agy"), (window("week", 3),)),
    )


def _console(column: _Column | None, read=_five_agents) -> RemoteAgentsTui:
    names = ("claude", "codex", "cursor-agent", "opencode", "agy")
    context = TuiContext(
        backend=backend_for(
            sessions=SessionUseCaseDouble(),  # type: ignore[arg-type]
            projects=object(),  # type: ignore[arg-type]
            refresh_catalogue=tuple,
            catalogue=(),
            limits=read,
        ),
        profiles=tuple(ProfileAvailability(name, True) for name in names),
        names=profile_names(),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        console_hosted=True,
        console_fit_pane=column.fit if column else None,
    )
    return RemoteAgentsTui(context)


async def _pane_rows(app: RemoteAgentsTui, pilot) -> list[str]:
    for _ in range(4):
        await pilot.pause(0.05)
    pane = app.screen.query_one("#limits-pane", OptionList)
    return [str(pane.get_option_at_index(i).prompt) for i in range(pane.option_count)]


class _Tmux(_Column):
    """A column that also gives the pane the rows, as tmux does: at most `most` of them."""

    app: RemoteAgentsTui

    async def fit(self, rows: int) -> int | None:
        assert isinstance(self.most, int)
        size = Size(31, min(rows, self.most))
        if size != self.app.size:
            self.app._driver._size = (size.width, size.height)
            self.app.post_message(Resize(size, size))
        return await super().fit(rows)


def _silent(entry: AgentLimits, absence: LimitsAbsence) -> AgentLimits:
    return replace(entry, windows=(), absence=absence)


async def _one_not_read_yet() -> tuple[AgentLimits, ...]:
    *others, agy = await _five_agents()
    return (*others, _silent(agy, LimitsAbsence.NO_READING))


async def _two_silent() -> tuple[AgentLimits, ...]:
    *others, opencode, agy = await _five_agents()
    return (
        *others,
        _silent(opencode, LimitsAbsence.UNREADABLE),
        _silent(agy, LimitsAbsence.NO_READING),
    )


@pytest.mark.parametrize("read", [_five_agents, _one_not_read_yet, _two_silent])
async def test_the_pane_comes_to_rest_at_every_height_with_no_word_under_a_scroll_bar(
    read, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red if a draw follows the scroll bar that it caused: the pane then drew for ever where the
    lines just fit (measured at 80 by 32, with one CPU core taken)."""
    entries = await read()
    rows = agent_rows(entries, tuple(e.profile_id for e in entries), profile_names())
    if read is not _five_agents:
        assert layout_height(rows, 25) > layout_height(rows, 27), "the mix that could not rest"
    draw, draws, bars = LimitsPaneScreen._draw_limits, [], 0

    def counted(screen: LimitsPaneScreen) -> None:
        draws.append(screen)
        assert len(draws) < 20, "the pane goes on drawing"
        draw(screen)

    monkeypatch.setattr(LimitsPaneScreen, "_draw_limits", counted)
    for most in range(8, 18):
        column = _Tmux(most=most)
        app = column.app = _console(column, read)
        draws.clear()
        async with app.run_test(size=(31, 10)) as pilot:
            await app.push_screen(LimitsPaneScreen())
            pane = app.screen.query_one("#limits-pane", OptionList)
            for key in (None, "claude", "claude"):  # closed, opened, closed again
                if key:
                    await app.screen.open_limits_row(f"limits:row:{key}")
                drawn = await _pane_rows(app, pilot)
                assert app.size.height == min(len(drawn) + 2, most)
                assert pane.show_vertical_scrollbar == (len(drawn) + 2 > most), (most, key)
                assert row_width(pane) == (25 if pane.show_vertical_scrollbar else 27)
                assert max(map(cell_len, drawn)) <= row_width(pane), (most, key, drawn)
                bars += pane.show_vertical_scrollbar
                draws.clear()
    assert bars, "no height made the pane scroll, so this proved nothing"


async def test_a_pane_with_no_width_is_not_drawn_at_every_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A limits read that ends while the test waits draws once more, as on a slow machine: what
    counts is that the draws stop, not how many there were."""
    draw, draws = LimitsPaneScreen._draw_limits, []
    answer = asyncio.Event()
    answer.set()

    def counted(screen: LimitsPaneScreen) -> None:
        draws.append(screen)
        assert len(draws) < 20, "the pane goes on drawing"
        draw(screen)

    async def read() -> tuple[AgentLimits, ...]:
        await answer.wait()
        return await _five_agents()

    monkeypatch.setattr(LimitsPaneScreen, "_draw_limits", counted)
    app = _console(None, read)
    async with app.run_test(size=(31, 20)) as pilot:
        await app.push_screen(LimitsPaneScreen())
        shown = await _pane_rows(app, pilot)
        pane = app.screen.query_one("#limits-pane", OptionList)
        pane.display = False
        await pilot.pause()
        answer.clear()
        late = asyncio.create_task(app.screen._reload_limits())
        await pilot.pause()
        draws.clear()
        asked, ask = [], pane.call_after_refresh
        monkeypatch.setattr(pane, "call_after_refresh", lambda do: (asked.append(do), ask(do))[1])
        app.screen._draw_limits()
        assert app.screen._draw_limits in asked, "it is drawn once more after the refresh"
        answer.set()
        await late
        for _ in range(20):
            before = len(draws)
            await _pane_rows(app, pilot)
            if len(draws) == before:
                break
        assert len(draws) == before, "the pane goes on drawing"
        assert row_width(pane) == 0

        pane.display = True
        await pilot.pause()
        app.screen._draw_limits()
        assert await _pane_rows(app, pilot) == shown


async def test_an_opened_row_on_a_small_console_says_when_each_limit_resets() -> None:
    column = _Tmux(most=11)
    app = column.app = _console(column)
    async with app.run_test(size=(31, 7)) as pilot:
        await app.push_screen(LimitsPaneScreen())
        await _pane_rows(app, pilot)
        await app.screen.open_limits_row("limits:row:agy")
        said = " ".join(" ".join(await _pane_rows(app, pilot)).split())
        assert "17 points under an even spend" in said
        assert "resets in 2d" in said


@pytest.mark.parametrize("most", ["no console", None, RuntimeError("no such pane"), 15])
async def test_the_rows_stay_stacked_where_they_fit_or_tmux_names_no_number(most) -> None:
    app = _console(None if most == "no console" else _Column(most=most))
    async with app.run_test(size=(31, 8)) as pilot:
        await app.push_screen(LimitsPaneScreen())
        assert len(await _pane_rows(app, pilot)) == 13


@pytest.mark.parametrize("most", [11, 14])
async def test_five_agents_show_every_row_on_a_console_of_80_by_24(most: int) -> None:
    """The column there is 31 cells wide. Sessions keep 9 of its 23 rows, so this pane can have 11
    with one left for the feed, and five agents' stacked rows need 15 (red if they stay stacked).
    It has the 7 rows that it asked for, as tmux leaves it."""
    column = _Column(most=most)
    app = _console(column)
    async with app.run_test(size=(31, 7)) as pilot:
        await app.push_screen(LimitsPaneScreen())
        small = await _pane_rows(app, pilot)
        assert [line.split()[0] for line in small] == [
            "claude",
            "codex",
            "openc…",
            "antig…",
            "grok",
        ]
        assert column.asked[-1] == 5 + 2, "and the feed keeps the rows it does not need"

        # The owner makes the window taller: the pane asks at each draw while it is compact.
        column.most = 30
        app.screen._draw_limits()
        assert len(await _pane_rows(app, pilot)) == 13
        assert column.asked[-1] == 13 + 2
