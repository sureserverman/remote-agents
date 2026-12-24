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

import itertools
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from backends import SessionUseCaseDouble, backend_for
from rich.cells import cell_len
from textual.widgets import OptionList

from remote_agents.adapters.agents.registry import profile_names
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.rows import limit_rows_content, limit_rows_lines
from remote_agents.adapters.tui.screens.base import row_width
from remote_agents.adapters.tui.screens.dashboard import LimitsPaneScreen
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.session_views import BankedView, GrantView, LimitRow, LimitWindow
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import AgentLimits, UsageWindow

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
    ),
    LimitRow("opencode", (), None, None, absence="no reading yet"),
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
    LimitRow("cursor-agent", (), None, None, absence="off in Settings", name="grok"),
    LimitRow("opencode", (LimitWindow("week", 22, "5d", 30, -8),), None, None, read="12s"),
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
    keyed = [line.profile for line in limit_rows_lines((*ROWS[:3], silent), 73) if line.profile]
    assert keyed == ["claude", "codex", "cursor-agent"]
    banked_only = LimitRow(
        "codex", (), None, None, absence="no reading yet", banked=BankedView(total=2)
    )
    assert [line.profile for line in limit_rows_lines((banked_only,), 73)][0] == "codex"


def test_each_layout_keys_the_first_line_of_an_agent() -> None:
    for width in (96, 38):
        lines = limit_rows_lines(ROWS, width)
        keyed = [(line.profile, line.content.plain) for line in lines if line.profile]
        assert [profile for profile, _plain in keyed] == ["claude", "codex", "cursor-agent"]
        # Keyed by the stored id, drawn under the provider's name.
        assert [plain.split()[0] for _profile, plain in keyed] == ["claude", "codex", "grok"]


def test_an_opened_row_adds_lines_beneath_its_own_and_no_summary_line() -> None:
    closed = _drawn(ROWS, 73)
    opened = _drawn(ROWS, 73, expanded="codex")
    assert any(line.startswith("codex · 3 banked resets") for line in closed)
    assert not any(line.startswith("codex · ") for line in opened)
    assert any("banked  3 resets" in line for line in opened)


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
            for opened in (None, *(row.profile for row in rows)):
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


def _console(column: _Column | None) -> RemoteAgentsTui:
    names = ("claude", "codex", "cursor-agent", "opencode", "agy")
    context = TuiContext(
        backend=backend_for(
            sessions=SessionUseCaseDouble(),  # type: ignore[arg-type]
            projects=object(),  # type: ignore[arg-type]
            refresh_catalogue=tuple,
            catalogue=(),
            limits=_five_agents,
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


@pytest.mark.parametrize(("height", "most"), [(7, 11), (15, 30)])
async def test_an_opened_row_is_whole_beside_a_scroll_bar_and_says_when_it_resets(
    height: int, most: int
) -> None:
    app = _console(_Column(most=most))
    async with app.run_test(size=(31, height)) as pilot:
        await app.push_screen(LimitsPaneScreen())
        await _pane_rows(app, pilot)
        await app.screen.open_limits_row("limits:row:agy")
        drawn = await _pane_rows(app, pilot)
        pane = app.screen.query_one("#limits-pane", OptionList)
        assert pane.show_vertical_scrollbar
        room = row_width(pane)
        assert max(map(cell_len, drawn)) <= room == 25
        said = " ".join(" ".join(drawn).split())
        assert "17 points under an even spend" in said
        (line,) = [row for row in drawn if row.startswith("antig")]
        assert "resets in 2d" in said if "…" in line else "↻ 2d" in said

        await app.screen.open_limits_row("limits:row:agy")
        await _pane_rows(app, pilot)
        assert row_width(pane) == 27 == app.screen._limits_width, "drawn wide again without a bar"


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
            "grok",
            "openc…",
            "antig…",
        ]
        assert column.asked[-1] == 5 + 2, "and the feed keeps the rows it does not need"

        # The owner makes the window taller: the pane asks at each draw while it is compact.
        column.most = 30
        app.screen._draw_limits()
        assert len(await _pane_rows(app, pilot)) == 13
        assert column.asked[-1] == 13 + 2
