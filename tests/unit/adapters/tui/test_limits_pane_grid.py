"""The limits pane is a table, so a reader can compare two agents down a column.

The pane draws one row per agent that publishes windows, and the owner's question of it is
almost always comparative: *which of these is closer to its ceiling.* That question is answered
by scanning down a column, and a column only exists if every row puts its Nth window in the
same place.

Until this file, none did. `limit_row_content` padded the **profile** to the widest profile id
and then appended each window with a bare `Content("  ")` join, so every cell after the first
started wherever the previous one happened to end. Three things vary between rows and all three
move the boundary:

* the **label** — Claude publishes `5h` and `week` (rendered `wk`), Codex derives its own from
  `window_minutes`, so the label is two or three cells depending on the agent and the window;
* the **percent** — `3%`, `34%` and `100%` are two, three and four cells;
* the **reset countdown** — `↻ 2h` is present only when the provider published a reset *and*
  the reading is fresh, so one row can carry it where the row above does not.

Stacked, a `codex  5h ███░░░░░ 3%` row and a `claude 5h ███░░░░░ 34% ↻ 2h` row put their
second window four cells apart, and the pane reads as two unrelated sentences rather than as a
table.

**The sessions pane already solved this and is the model, not a new idea.** `session_contents`
measures `state_width`, `age_width` and `gauge_width` across *every row of the listing* and
hands those widths to each row's `columns()` call, so the columns are a property of the set
rather than of whichever row is drawn first. `feed_rows` does the same with `kind_width` and
`age_width`. The limits pane is the one list in the surface that never learned the trick.

**What this file asserts is offsets, not appearance.** Two rows agreeing on where their gauges
start and where their percents end is what "tabulated" means operationally, and it is a
property of the whole rendered set — so the assertions quantify over every pair of rows and
every window index, rather than checking the two rows a screenshot happened to contain.

The locator is deliberately structural. It finds each window by its gauge run (`█`/`░`, the
one glyph pair `percent_gauge` emits and nothing else in the row does) rather than by
searching for a label, because a label like `day` is three ordinary letters that could appear
inside a profile id and a locator that can match the wrong thing turns a real failure into a
confusing one.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from account_rows import agent_rows
from backends import SessionUseCaseDouble, backend_for, codex_host, declared_remote_defaults
from textual.widgets import OptionList, Static

from remote_agents.adapters.tui import rows as rows_module
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.rows import (
    LIMITS_LEGEND,
    limit_gauge_content,
    limit_rows_content,
    pace_style,
    pace_text,
)
from remote_agents.adapters.tui.screens.dashboard import (
    _EMPTY_LIMITS_ROW,
    DashboardScreen,
    LimitsPaneScreen,
)
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.remote_control_default import UNAVAILABLE
from remote_agents.application.session_views import (
    LimitRow,
    LimitWindow,
)
from remote_agents.domain.models import ProfileId, SessionRecord
from remote_agents.domain.remote_control import RemoteControlDefault
from remote_agents.ports.agent_usage import AgentLimits, UsageWindow
from remote_agents.ports.limit_account import RowLayout

#: Wide enough that `limit_row_content` takes its one-line branch for every row here. The
#: narrow branch is a different layout with its own contract and its own test
#: (`test_limits_pane_narrow.py`); mixing the two in one assertion would let a regression in
#: either hide behind the other.
WIDE = 120

#: The two glyphs `percent_gauge` emits, and the only place in a limits row they occur.
_GAUGE = re.compile(r"[█░]+")


def _gauge_spans(line: str) -> list[tuple[int, int]]:
    """Where each window's gauge starts and ends, in cells, left to right."""
    return [(match.start(), match.end()) for match in _GAUGE.finditer(line)]


def _percent_ends(line: str) -> list[int]:
    """Where each window's percent figure ends, in cells.

    Measured from the gauge rather than by searching for digits: a profile id may contain
    digits and a reset countdown certainly does, so `line.index("34%")` is a locator that can
    land in the wrong window. The percent is the run immediately after a gauge, so its end is
    the end of the first `%` following that gauge.
    """
    ends = []
    spans = _gauge_spans(line)
    for index, (_start, gauge_end) in enumerate(spans):
        # Only up to the next gauge: an unpublished window's bar has no percent after it, and
        # searching past it would find the next window's.
        stop = spans[index + 1][0] if index + 1 < len(spans) else len(line)
        marker = line.find("%", gauge_end, stop)
        if marker >= 0:
            ends.append(marker + 1)
    return ends


def _grid(rows, width: int = WIDE) -> tuple[str, list[str]]:
    """The one-line layout as (header, row lines).

    Since DEC-106 the column names are a header row over the table rather than a label in
    every cell, so a column's label is read off the header, not off the row.
    """
    header, *lines = [content.plain for content in limit_rows_content(rows, width)]
    assert header.split()[0] == "5h", f"the first line is not the header: {header!r}"
    return header, lines


def _labelled_gauges(header: str, line: str) -> dict[str, tuple[int, int]]:
    """Each drawn window's gauge span, keyed by the label naming the column it sits in.

    Keyed by label rather than by position because that is what a column now *is* (BL-046).
    The label is the header word that begins where the gauge does -- the header names each
    column over its bar -- so these assertions follow the layout instead of restating its
    arithmetic. A gauge under no header word has no column, and is reported as `?`.
    """
    found = {}
    for start, end in _gauge_spans(line):
        word = header[start:].split()[0] if header[start : start + 1].strip() else "?"
        found[word] = (start, end)
    return found


def _column_offsets(header: str, lines: list[str]) -> dict[str, set[int]]:
    """Every offset each window kind was drawn at, across the whole render.

    A grid is exactly the claim that each of these sets has one member.
    """
    offsets: dict[str, set[int]] = {}
    for line in lines:
        for label, (start, _end) in _labelled_gauges(header, line).items():
            offsets.setdefault(label, set()).add(start)
    return offsets


def _rows() -> tuple[LimitRow, ...]:
    """Two agents whose windows differ in every dimension that moves a column boundary.

    Not invented: these are the shapes the two installed providers actually produce.
    `claude/usage.py` publishes `("five_hour", "5h")` and `("seven_day", "week")`;
    `codex/usage.py` derives its label from `window_minutes`. The percents
    span all three widths a whole percent can take, and only one agent's reading carries reset
    countdowns — which is the routine case, since a countdown is dropped whenever the reading
    is stale.
    """
    return (
        LimitRow(
            account="claude",
            windows=(
                LimitWindow("5h", 34, "2h"),
                LimitWindow("week", 61, "3d"),
            ),
            borrowed=None,
            stale_for=None,
        ),
        LimitRow(
            account="codex",
            windows=(
                LimitWindow("5h", 3, None),
                LimitWindow("week", 97, None),
            ),
            borrowed=None,
            stale_for=None,
        ),
    )


def test_a_window_kind_begins_at_one_offset_across_the_whole_render() -> None:
    """A column belongs to a window *kind*, and a kind is drawn at one offset (BL-046).

    This used to read "the gauge of window N begins at one offset", which was the same claim
    only for as long as every agent published the same kinds in the same order. The moment one
    did not -- the routine case, since Codex publishes whatever its rollout carried -- the
    positional version was satisfied by drawing a weekly window under a five-hour one.
    """
    header, lines = _grid(_rows())
    assert len(lines) == len(_rows()), "each row should occupy exactly one line at this width"

    offsets = _column_offsets(header, lines)
    # Read back as drawn: the header names the week column `week` (the stacked layout's cells
    # abbreviate it to `wk`), and these assertions are about what the owner sees.
    assert set(offsets) == {"5h", "week"}, offsets
    for label, starts in offsets.items():
        assert len(starts) == 1, (
            f"{label} is drawn at {sorted(starts)}; a column is one offset.\n" + "\n".join(lines)
        )

    # And the columns are laid out in one fixed order, left to right -- `5h`, then `wk` -- so a
    # row's windows cannot be permuted into somebody else's columns while still "aligning".
    ordered = [label for label, _ in sorted(offsets.items(), key=lambda pair: min(pair[1]))]
    assert ordered == ["5h", "week"], ordered


def test_a_window_kind_ends_its_percent_at_one_offset() -> None:
    """A percent is read by comparing figures, so a kind's figures share a right edge.

    Separate from the gauge assertion because the two fail for different repairs: aligning the
    starts alone still lets `3%` and `100%` push the following cell apart, which is the defect
    one column over rather than the defect fixed.
    """
    header, lines = _grid(_rows())
    ends: dict[str, set[int]] = {}
    for line in lines:
        for label, (_start, gauge_end) in _labelled_gauges(header, line).items():
            marker = line.find("%", gauge_end)
            if line[_start:gauge_end].strip("░"):
                ends.setdefault(label, set()).add(marker + 1)

    for label, edges in ends.items():
        assert len(edges) == 1, (
            f"{label}'s percent ends at {sorted(edges)} across rows.\n" + "\n".join(lines)
        )


@pytest.mark.parametrize(
    "profiles",
    [
        ("claude", "codex"),
        ("codex", "claude"),
        ("a", "much-longer-profile-id"),
    ],
    ids=["claude-first", "codex-first", "lopsided-names"],
)
def test_the_columns_are_a_property_of_the_set_not_of_the_first_row(
    profiles: tuple[str, str],
) -> None:
    """Reordering the rows, or widening one profile id, moves every row's columns together.

    The failure this guards is a fix that measures the widths from `rows[0]` and pads the rest
    to it. That passes the two assertions above on any input whose first row happens to be the
    widest, and fails the moment the order changes — which is exactly what an agent dropping
    out of the read does. `session_contents` takes the max across the listing for this reason.
    """
    first, second = _rows()
    reordered = (
        LimitRow(profiles[0], first.windows, first.borrowed, first.stale_for),
        LimitRow(profiles[1], second.windows, second.borrowed, second.stale_for),
    )
    header, lines = _grid(reordered)

    for label, starts in _column_offsets(header, lines).items():
        assert len(starts) == 1, (
            f"{label} is drawn at {sorted(starts)} for {profiles}.\n" + "\n".join(lines)
        )


# --- gate remediation, 2026-09-06 -----------------------------------------------------------
#
# Three cases the first round did not cover, two of them Material findings from the stage
# gate's evaluator and one a Tier-2 suggestion. Each is a shape real data takes and the
# original fixture did not.


def test_rows_with_different_window_counts_still_agree_on_window_zero() -> None:
    """One agent publishing one window beside another publishing three.

    Every row draws every column, so the one-window row carries a dotted one (R8); what
    this still guards is that no row's cells move window 0 on another.
    """
    rows = (
        LimitRow("solo", (LimitWindow("5h", 7, "1h"),), None, None),
        LimitRow(
            "trio",
            (
                LimitWindow("5h", 99, "2h"),
                LimitWindow("week", 3, None),
                LimitWindow("day", 44, "9h"),
            ),
            None,
            None,
        ),
    )
    _header, lines = _grid(rows)
    per_row = [_gauge_spans(line) for line in lines]
    # The one-window row draws its 5h and leaves the week it did not publish as a dotted track
    # (R8). The third window has no column: its bar is on a line of its own, under the row.
    assert [len(spans) for spans in per_row] == [1, 2, 1], lines

    assert len({spans[0][0] for spans in per_row}) == 1, "window 0 misaligned:\n" + "\n".join(lines)
    # Its own line's one figure ends under the week's, the column its bar runs on to.
    solo, trio, day = map(_percent_ends, lines)
    assert solo[0] == trio[0] and day == trio[1:], "\n".join(lines)


def test_one_long_profile_id_does_not_cost_every_row_its_gauge() -> None:
    """The name is the row's handle and the window is its payload, so it is the name that gives
    way: ellipsised on its own line where it cannot share it with its slot.

    A 23-character profile at a 22-cell pane used to make lines longer than the pane, which the
    widget's `text-overflow: ellipsis` then cut through the gauge.
    """
    rows = (
        LimitRow("claude-personal-max-20x", (LimitWindow("5h", 4, None),), None, None),
        LimitRow("codex", (LimitWindow("5h", 9, None),), None, None),
    )
    for width in (34, 28, 22):
        lines = [content.plain for content in limit_rows_content(rows, width)]
        assert sum(bool(_GAUGE.search(line)) for line in lines) == 2, (width, lines)
        for line in lines:
            assert len(line) <= width, f"at width {width}: {line!r} is {len(line)} cells"
    cut_name = limit_rows_content(rows, 22)[0].plain
    assert cut_name.endswith("…") and len(cut_name) <= 22, cut_name


# --- columns are a window kind, not a position (BL-046) ------------------------------------


def _asymmetric() -> tuple[LimitRow, ...]:
    """One agent publishing two windows, one publishing only the second of them.

    BL-046's own shape, and not a contrived one: Claude publishes a five-hour and a weekly
    window, Codex publishes whatever its rollout carried, and a host whose Codex has only
    crossed into its weekly window publishes exactly this. Positional layout puts `wk` under
    `5h` here -- two different questions in one column, both labelled truthfully, which is
    what makes the misreading so easy.
    """
    return (
        LimitRow(
            "claude", (LimitWindow("5h", 34, "2h"), LimitWindow("week", 61, "3d")), None, None
        ),
        LimitRow("codex", (LimitWindow("week", 9, None),), None, None),
    )


def test_a_window_lands_under_the_same_window_and_not_under_the_same_position() -> None:
    """BL-046: `wk` sits under `wk`, and the column `5h` owns stays `5h`'s.

    Asserted on the header's own word rather than the gauge's, because the header is what names
    the column; a gauge that happened to line up while the names did not would be the same
    defect drawn more carefully.
    """
    header, lines = _grid(_asymmetric())
    assert len(lines) == 2, "\n".join(lines)
    claude, codex = (_labelled_gauges(header, line) for line in lines)

    assert claude["week"] == codex["week"], (
        "the weekly window sits in two different columns, so the grid reads one agent's week "
        "against another's five hours.\n" + "\n".join((header, *lines))
    )
    # Codex's only window is its week: the bar under `week` carries a figure, and the cell
    # under `5h` is the dotted track of a window nobody published -- its week has not been
    # pulled into the column 5h owns.
    week_start, week_end = codex["week"]
    assert "█" in lines[1][week_start:week_end], "\n".join((header, *lines))
    assert "5h" not in codex, "\n".join((header, *lines))


def test_a_column_a_row_does_not_publish_is_a_dotted_track_and_no_figure() -> None:
    """No data is not zero (R8): a window a row did not publish is dots, never an empty bar.

    An empty bar and a blank figure read as zero percent used, which is a claim; the dots say
    nothing was drawn. The cell keeps its width, so the columns after it stay where they are.
    """
    header, lines = _grid(_asymmetric())
    _claude, codex = lines

    cell = slice(header.index("5h"), header.index("week"))
    drawn = codex[cell]
    assert drawn.split()[:1] == ["·" * 8], (
        f"codex's five-hour column should be a dotted track -- found {drawn!r}.\n"
        + "\n".join((header, *lines))
    )
    assert "░" not in drawn
    figures = drawn[drawn.index("·") + 8 :]
    assert not re.search(r"[0-9%]", figures), f"an unpublished window shows a figure: {drawn!r}"


def test_a_row_with_no_windows_is_its_name_and_the_silence_it_is() -> None:
    """DEC-061's three absences, drawn as words and no bars (R8).

    A word rather than a colour or a dash (DEC-010): the grid has to survive monochrome, and a
    dash would be a fourth thing meaning none of the three. Both muted, so a silent row is
    read as one at a glance.
    """
    rows = (
        LimitRow("claude", (LimitWindow("5h", 34, "2h"),), None, None),
        LimitRow("cursor-agent", (), None, None, absence="never reported"),
        LimitRow("opencode", (), None, None, absence="no reading yet"),
        LimitRow("codex", (), None, None, absence="unreadable"),
    )
    _header, lines = _grid(rows)
    assert len(lines) == 4, "\n".join(lines)

    for line, phrase in zip(lines[1:], ("never reported", "no reading yet", "unreadable")):
        assert not _GAUGE.search(line) and "·" not in line, line
        assert "%" not in line, line
        assert line.split(None, 1)[1] == phrase, line
    # Every silent row says its phrase from the same column: the first bar's.
    assert len({line.index(line.split(None, 1)[1]) for line in lines[1:]}) == 1
    muted = limit_rows_content(rows, WIDE)[2]
    assert {str(span.style) for span in muted.spans} == {"$text-muted"}
    assert len({line.split()[0] for line in lines}) == 4, "every agent keeps its own row"


def test_a_row_that_says_it_has_no_reading_does_not_also_date_one() -> None:
    """`no reading yet · as of 3d` is a row contradicting itself, and it was reachable.

    Codex stamps `observed_at` from the rollout record it read even when every window in that
    record has lapsed -- the ordinary idle host -- so the row carried a stale-age trailer with
    no figure to be stale. A reader takes "as of 3d" as *there is a reading, and it is 3d old*,
    which is the opposite of the phrase beside it.
    """
    rows = (
        LimitRow("claude", (LimitWindow("5h", 34, "2h"),), None, None),
        LimitRow("codex", (), None, "3d", absence="no reading yet"),
    )
    _header, lines = _grid(rows)
    _claude, codex = lines

    assert "no reading yet" in codex
    assert "as of" not in codex, f"the row dates a reading it says it does not have: {codex!r}"

    # And the date is not simply gone: a row that *does* have a stale figure says how old it is,
    # in the slot after its bars, since the stamp line it used to be on is gone (R10).
    dated = (LimitRow("claude", (LimitWindow("5h", 34, None),), None, "3d"),)
    assert limit_rows_content(dated, WIDE)[-1].plain.endswith("as of 3d")


# --- Remote Control: in the header on bare `tui`, not in the limits region (R15) -----------
#
# The two facts are about the host, not about the account, and they are not about the same
# thing as each other. `codex` is a reading of a daemon that is running right now; `claude` is
# the intention stored in a file, which decides what the *next* pane comes up as. They used to
# be the limits pane's last two lines; on bare `remote-agents tui` they are the header's words,
# beside the running count, in the order the console bar draws them (claude, then codex). Under
# console hosting the bar has them and nothing changes (`test_tui_host_remote_control.py`).
#
# These cases drive the real surface rather than `limit_rows_content`, because what they are
# about is the screen's composition -- where the words are drawn -- and that is not a property
# of the grid renderer the rest of this file measures.


class _Launcher(SessionUseCaseDouble):
    """A host with no sessions: this pane's rows do not depend on any."""

    async def refresh_readiness(self) -> None:
        return None

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        return ()


class _FakeClaudeDefault:
    """The stored-default port, answering a reading or refusing to answer at all.

    The real port promises never to raise -- every way a settings file can be unreadable
    resolves to `PROVIDER_DEFAULT` -- so `fail` models the shapes it cannot promise about: a
    composition that wired something else, a read cancelled under teardown. That is the branch
    the pane's stale-not-wrong contract is about, and it is unreachable through the real port.
    """

    def __init__(self, value: RemoteControlDefault = RemoteControlDefault.ON) -> None:
        self.value = value
        self.fail = False
        self.reads = 0

    async def read(self) -> RemoteControlDefault:
        self.reads += 1
        if self.fail:
            raise RuntimeError("the settings file changed shape under an upgrade")
        return self.value


def _context(*, claude_default: object | None = None, limits=None) -> TuiContext:
    """A surface wired with the stored default, and with or without a limits reader. Codex's
    switch is declared and cannot be read, so its word is *unavailable*.

    `replace` rather than a `backend_for` parameter, for the reason `test_settings_screen.py`
    gives: the support helper mirrors `Backend`'s fields by hand and this field is not among
    them, so stating it here keeps this file off a support-module edit it does not own.
    """
    backend = backend_for(
        sessions=_Launcher(),  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        refresh_catalogue=lambda: (_CLAUDE_ROW_PROJECT,),
        catalogue=(_CLAUDE_ROW_PROJECT,),
        limits=limits,
        host_remote_controls=codex_host(SimpleNamespace(status=AsyncMock(side_effect=OSError))),
    )
    return TuiContext(
        backend=replace(
            backend, remote_control_defaults=declared_remote_defaults(claude=claude_default)
        ),
        profiles=(ProfileAvailability("claude", True),),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
    )


_CLAUDE_ROW_PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")


def _drawn(app: RemoteAgentsTui) -> list[tuple[str | None, str]]:
    """Every row of the limits pane as `(id, text)`, in the order it was added.

    Keyed by id as well as text because the ordering claim is structural: a row found by
    searching for its title would still be found if the pane drew it twice, or drew it in a
    line belonging to something else.
    """
    pane = app.screen.query_one("#limits-pane", OptionList)
    return [
        (pane.get_option_at_index(index).id, str(pane.get_option_at_index(index).prompt))
        for index in range(pane.option_count)
    ]


def _header(app: RemoteAgentsTui) -> str:
    """The dashboard's status line as drawn: the running count and the Remote Control words."""
    shown = app.screen.query_one("#status", Static).content
    return getattr(shown, "plain", str(shown))


def _words(app: RemoteAgentsTui) -> dict[str, str]:
    """`claude on · codex off` read back from the header, keyed by provider."""
    tail = _header(app).split("Remote Control", 1)[-1].strip()
    found = {}
    for part in tail.split(" · "):
        provider, _space, word = part.strip().partition(" ")
        found[provider] = word
    return found


async def test_the_header_carries_claude_then_codex_beside_the_count() -> None:
    """The dashboard's header, which is what a bare `remote-agents tui` shows."""
    app = RemoteAgentsTui(_context(claude_default=_FakeClaudeDefault(RemoteControlDefault.OFF)))
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)
        header = _header(app)

        assert header.startswith("No sessions are running."), header
        assert "Remote Control  claude off · codex unavailable" in header, header
        assert header.index("claude") < header.index("codex")


async def test_a_cut_header_still_takes_the_new_remote_control_word_at_once() -> None:
    """BL-149 item 2: at 40x24 the counts are cut with an ellipsis, and a toggle still moves
    the header's words before the next sessions poll (red if the redraw still compares the
    shown text with the uncut counts)."""
    port = _FakeClaudeDefault(RemoteControlDefault.OFF)
    app = RemoteAgentsTui(_context(claude_default=port))
    async with app.run_test(size=(40, 24)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)
        header = _header(app)
        assert "…" in header and not header.startswith("No sessions are running."), header
        # The title goes first when the line is short; the provider words stay.
        assert re.search(r"\bclaude off\b", header), header

        port.value = RemoteControlDefault.ON
        await app.screen._reload_limits()
        await pilot.pause()

        assert re.search(r"\bclaude on\b", _header(app)), _header(app)


@pytest.mark.parametrize("size", [(40, 24), (100, 30)])
async def test_a_sentence_on_the_status_line_is_never_overwritten_by_the_words(
    size: tuple[int, int],
) -> None:
    """A refusal or a failure's next step stays until the owner has read it: a fresh Remote
    Control word redraws the header only while the header is what the line shows."""
    port = _FakeClaudeDefault(RemoteControlDefault.OFF)
    app = RemoteAgentsTui(_context(claude_default=port))
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        screen.set_status("Refused: nothing to stop.", severity="warning")
        await pilot.pause()

        port.value = RemoteControlDefault.ON
        await screen._reload_limits()
        await pilot.pause()

        assert _header(app).startswith("Refused: nothing to stop."), _header(app)


async def test_the_limits_region_carries_no_remote_control_line() -> None:
    """Both lines left the region (R15): nothing in it names Remote Control on either surface."""
    app = RemoteAgentsTui(_context(claude_default=_FakeClaudeDefault(RemoteControlDefault.ON)))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert not any("Remote Control" in text for _id, text in _drawn(app)), _drawn(app)
        await app.push_screen(LimitsPaneScreen())
        await pilot.pause()
        assert not any("Remote Control" in text for _id, text in _drawn(app)), _drawn(app)


async def test_an_unread_claude_default_says_unavailable_rather_than_going_missing() -> None:
    """A declared default that cannot be read keeps its word (DEC-009/DEC-061).

    The word is drawn, because a missing word is indistinguishable from a surface that forgot
    to draw one -- and it is the application's own, so the settings screen, the bar and this
    header cannot drift apart on how they spell it (DEC-007).
    """
    unreadable = SimpleNamespace(read=AsyncMock(side_effect=OSError))
    app = RemoteAgentsTui(_context(claude_default=unreadable))
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()

        assert _words(app)["claude"] == UNAVAILABLE


async def test_a_failing_read_leaves_the_claude_word_exactly_as_it_was_drawn() -> None:
    """Stale, not wrong: a background read having a bad moment never blanks a drawn word.

    The same contract `_reload_limits` keeps for the grid and `_reload_host_remote_control`
    keeps for the machine's word, asserted here because a third read is a third chance to get
    it wrong -- and the wrong version (clearing the reading on `except`) would repaint it as
    `unavailable`, which states that no Claude provider is wired at all.
    """
    port = _FakeClaudeDefault(RemoteControlDefault.OFF)
    app = RemoteAgentsTui(_context(claude_default=port))
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        assert _words(app)["claude"] == "off"

        port.fail = True
        await app.screen._reload_limits()
        await pilot.pause()

        assert _words(app)["claude"] == "off", "a read that raised took the last good word off"


async def test_the_words_survive_a_host_that_wired_no_limits_reader() -> None:
    """The third read is not conditional on the other two.

    Three separate capabilities, and a host wiring one and not the others is an ordinary
    composition rather than a broken one -- so an early return on an absent `limits` would take
    the words off a screen that could still draw them. The empty sentence is the *other* branch
    of `_draw_limits`, which is exactly where a word added in one branch only goes missing.
    """
    app = RemoteAgentsTui(
        _context(claude_default=_FakeClaudeDefault(RemoteControlDefault.PROVIDER_DEFAULT))
    )
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        assert [row_id for row_id, _ in _drawn(app)] == [_EMPTY_LIMITS_ROW]

        assert _words(app)["claude"] == "Claude's default"


async def test_a_pushed_claude_reading_is_drawn_without_a_second_read() -> None:
    """`show_remote_control_default` draws a pushed reading without re-reading.

    **This method has no production caller**, and saying so here is the point: a green test
    over dead code is worse than no test, because it reads as proof the method is wired into a
    live flow. It is not. `show_host_remote_control`, which it is shaped after, is called by
    `RemoteAgentsTui.set_host_remote_control` because the *app* issues that write; Claude's
    stored default is written by `SettingsScreen` on its own screen and never reaches this
    region. Nothing goes stale, because Settings is pushed over the dashboard and the escape
    back fires `on_reveal`, which re-reads.

    What this pins is therefore the method's contract rather than a live path -- draw the value
    handed in, do not ask the port again -- so that if a later surface does acquire a position
    that writes without passing through `on_reveal`, the seam it would push through already
    behaves. `dashboard.py`'s own docstring carries the same admission and the condition under
    which the honest change is to delete both.
    """
    port = _FakeClaudeDefault(RemoteControlDefault.OFF)
    app = RemoteAgentsTui(_context(claude_default=port))
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        reads = port.reads

        app.screen.show_remote_control_default(ProfileId("claude"), RemoteControlDefault.ON)
        await pilot.pause()

        assert _words(app)["claude"] == "on"
        assert port.reads == reads, "the pushed reading was drawn, not re-read"


async def test_the_counts_are_cut_before_the_words_where_the_header_is_too_narrow() -> None:
    """Both halves share one line: where they do not fit, the count gives way, never the words."""
    app = RemoteAgentsTui(_context(claude_default=_FakeClaudeDefault(RemoteControlDefault.ON)))
    async with app.run_test(size=(40, 24)) as pilot:
        await pilot.pause()

        header = _header(app)
        assert header.rstrip().endswith("claude on · codex unavailable"), header
        assert "…" in header, header


# --- one fixed column set (0.46.0) ----------------------------------------------------------
#
# The owner saw Codex's `week` and `5h` swap whenever Claude's five-hour window lapsed: the
# columns were collected first-seen across every row, and Claude's row is read first. The
# columns are now a fixed list by window kind, so no row's state can reorder another's.


def _claude_week_only_beside_codex_both() -> tuple[LimitRow, ...]:
    return (
        LimitRow("claude", (LimitWindow("week", 61, "3d"),), None, None),
        LimitRow("codex", (LimitWindow("5h", 3, "4h"), LimitWindow("week", 40, "5d")), None, None),
    )


@pytest.mark.parametrize("width", [120, 80, 60])
def test_codex_order_does_not_follow_claude(width: int) -> None:
    """Claude with only its week beside Codex with both: Codex still reads `5h` then `wk`."""
    lines = [
        content.plain
        for content in limit_rows_content(_claude_week_only_beside_codex_both(), width)
    ]
    text = "\n".join(lines)
    if lines[0].split()[0] == "5h":
        # One-line layout: the header names the columns, and codex's 5h figure (3%) sits under
        # `5h`, left of its week figure (40%) under `week`.
        header, codex = lines[0], next(line for line in lines if line.startswith("codex"))
        assert header.index("5h") < header.index("week"), f"at width {width}:\n{text}"
        assert codex.index("3%") < codex.index("40%"), f"at width {width}:\n{text}"
    else:
        codex = text[text.index("codex") :]
        assert codex.index("5h") < codex.index("wk"), f"at width {width}:\n{text}"


def test_a_missing_window_is_a_dotted_track_with_no_figure() -> None:
    """Claude's lapsed five-hour window is eight dots and no figure at all (R8)."""
    header, (claude, codex) = _grid(_claude_week_only_beside_codex_both())
    cell = claude[header.index("5h") : header.index("week")]
    assert "·" * 8 in cell, f"the missing window is not a dotted track: {claude!r}"
    assert "░" not in cell and "█" not in cell, cell
    figures = cell[cell.index("·") + 8 :]
    assert not re.search(r"[0-9%]", figures), f"the missing window shows a figure: {cell!r}"
    # The week column is where it was on the row that published both.
    assert _gauge_spans(claude)[0] == _gauge_spans(codex)[1]


_KINDS = ((), ("5h",), ("week",), ("5h", "week"))


@pytest.mark.parametrize("first", _KINDS, ids=lambda kinds: "+".join(kinds) or "none")
@pytest.mark.parametrize("second", _KINDS, ids=lambda kinds: "+".join(kinds) or "none")
def test_every_row_draws_every_column(first: tuple[str, ...], second: tuple[str, ...]) -> None:
    """Every combination of present and absent windows for two agents: same columns, same place.

    A window kind either row published is a bar where it did and dots where it did not; a row
    with none is a phrase. Where neither published anything there is no table at all.
    """

    def row(profile: str, kinds: tuple[str, ...]) -> LimitRow:
        windows = tuple(LimitWindow(kind, 50, "1h") for kind in kinds)
        return LimitRow(profile, windows, None, None, absence=None if windows else "no reading yet")

    if not first and not second:
        assert limit_rows_content((row("claude", first), row("codex", second)), WIDE)
        return
    header, lines = _grid((row("claude", first), row("codex", second)))
    assert len(lines) == 2, "\n".join(lines)
    # The columns are the fixed pair whatever was published: both are in the header, in order.
    assert header.index("5h") < header.index("week"), header
    offsets = _column_offsets(header, lines)
    published = {kind for kinds in (first, second) for kind in kinds}
    assert set(offsets) == published, "\n".join((header, *lines))
    for label, starts in offsets.items():
        assert len(starts) == 1, f"{label} is drawn at {sorted(starts)}.\n" + "\n".join(lines)
    for line, kinds in zip(lines, (first, second), strict=True):
        # A row never draws an empty bar for what it did not publish: dots, or a phrase.
        bars = [match.group() for match in _GAUGE.finditer(line)]
        assert len(bars) == len(kinds), line
        assert (not kinds) <= ("no reading yet" in line), line


# --- the pace tick (DEC-106) ----------------------------------------------------------------
#
# A week or day window with a live reading carries where an even spend would stand today, and
# the gauge shows it as a `┃` in its bar. A glyph, not a colour change (DEC-010): the fill on
# both sides keeps its threshold colour, so the tick alone marks the boundary.

_TICKED_GAUGE = re.compile(r"[█░┃]+")


def _style_at(content, index: int) -> str:
    """The style of the one cell at `index`, read off the spans that cover it."""
    styles = [str(span.style) for span in content.spans if span.start <= index < span.end]
    assert len(styles) == 1, f"cell {index} is covered by {styles}"
    return styles[0]


@pytest.mark.parametrize(
    ("expected", "cells", "index"),
    [
        (0, 8, 0),
        (14, 8, 1),
        (57, 8, 5),
        (100, 8, 7),
        (0, 16, 0),
        (14, 16, 2),
        (57, 16, 9),
        (100, 16, 15),
    ],
)
def test_the_pace_tick_sits_at_the_expected_share(expected: int, cells: int, index: int) -> None:
    """`round(expected/100 * cells)`, clamped to the last cell so 100% still draws inside."""
    bar = limit_gauge_content(40, cells, expected).plain
    assert len(bar) == cells, bar
    assert bar.count("┃") == 1 and bar.index("┃") == index, bar


def test_a_five_hour_gauge_never_has_a_pace_tick() -> None:
    """Fed from the application, so the rule under test is the whole path's, not a fixture's."""
    soon = datetime.now(UTC) + timedelta(hours=2)
    later = datetime.now(UTC) + timedelta(days=6)
    rows = agent_rows(
        (
            AgentLimits(
                ProfileId("claude"),
                (
                    UsageWindow("5h", 40.0, resets_at=soon),
                    UsageWindow("week", 7.0, resets_at=later),
                ),
            ),
        )
    )
    lines = [content.plain for content in limit_rows_content(rows, 80)]
    gauges = [match.group() for line in lines for match in _TICKED_GAUGE.finditer(line)]
    assert len(gauges) == 2, lines
    five_hour, week = gauges
    assert "┃" not in five_hour, lines
    assert week.count("┃") == 1, lines


def _one_paced_row() -> tuple[LimitRow, ...]:
    return (
        LimitRow(
            "claude",
            (
                LimitWindow("5h", 28, "1h"),
                LimitWindow("week", 71, "3d", expected_percent=57, pace_delta=14),
            ),
            None,
            None,
        ),
    )


def test_the_week_gauge_widens_with_the_pane_for_its_pace_tick() -> None:
    """16 cells from a 70-cell pane up, the 8 `_GAUGE_CELLS` below it; the 5h gauge never widens."""
    for width, week_cells in ((70, 16), (69, 8), (120, 16)):
        lines = [content.plain for content in limit_rows_content(_one_paced_row(), width)]
        gauges = [match.group() for line in lines for match in _TICKED_GAUGE.finditer(line)]
        assert [len(gauge) for gauge in gauges] == [8, week_cells], (width, lines)


def test_the_pace_tick_styles() -> None:
    """The tick is `$text`; fill on both sides of it keeps one threshold colour; the track
    stays `$secondary`."""
    content = limit_gauge_content(71, 16, 57)
    bar = content.plain
    assert bar == "█████████┃██░░░░", bar
    tick = bar.index("┃")
    assert _style_at(content, tick) == "$text"
    before, after = _style_at(content, tick - 1), _style_at(content, tick + 1)
    assert before == after == "$warning"
    assert _style_at(content, len(bar) - 1) == "$secondary"


# --- the header row and the pace column (DEC-106, DEC-100) ----------------------------------


def _readme_rows() -> tuple[LimitRow, ...]:
    """The handoff README's two example rows."""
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


def test_the_pace_column_is_a_property_of_the_set() -> None:
    """Widths measured across rows: a row with no pace leaves its cell blank at its width, and
    every row's column offsets are identical."""
    paced, _codex = _readme_rows()
    unpaced = LimitRow(
        "a-longer-name",
        (LimitWindow("5h", 3, "4h"), LimitWindow("week", 99, "1d")),
        None,
        None,
    )
    for rows in ((paced, unpaced), (unpaced, paced)):
        header, *lines = [content.plain for content in limit_rows_content(rows, WIDE)]
        assert len(lines) == 2, lines
        starts = {line.index("%") for line in lines}
        assert len(starts) == 1, "\n".join((header, *lines))
        (paced_line,) = [line for line in lines if line.startswith("claude")]
        (unpaced_line,) = [line for line in lines if not line.startswith("claude")]
        assert paced_line[header.index("vs pace") :] == "▼ 7 under", paced_line
        assert unpaced_line.rstrip() == unpaced_line[: header.index("vs pace")].rstrip(), (
            "a row with no pace draws nothing in the pace column"
        )


def test_pace_text_words() -> None:
    assert pace_text(0) == "on pace"
    assert pace_text(14) == "▲ 14 over"
    assert pace_text(-7) == "▼ 7 under"


def test_pace_style_thresholds() -> None:
    assert [pace_style(delta) for delta in (-30, -1, 0)] == ["$success"] * 3
    assert [pace_style(delta) for delta in (1, 25)] == ["$warning"] * 2
    assert pace_style(26) == "$error"


def test_the_header_row_labels_each_column() -> None:
    """`5h` and `week` over their bars, `vs pace` over its words -- and the rows below carry no
    labels of their own."""
    header, claude, codex = [content.plain for content in limit_rows_content(_readme_rows(), 80)]
    for line in (claude, codex):
        gauges = [match.start() for match in _TICKED_GAUGE.finditer(line)]
        assert gauges == [header.index("5h"), header.index("week")], (header, line)
        assert line[header.index("vs pace")] in "▲▼o", (header, line)
        assert " 5h " not in line and " wk " not in line, line
    (styles,) = {str(span.style) for span in limit_rows_content(_readme_rows(), 80)[0].spans}
    assert styles == "$text-muted"


def test_table_width_counts_the_pace_columns() -> None:
    """The stack decision flips at exactly the width of the header row.

    Measured below `_WIDE_PANE`, where the week bar keeps its eight cells: a header measured at
    `WIDE` carries the sixteen-cell bar, and the table it describes is wider than the one that
    is drawn at the width under test.
    """
    header = limit_rows_content(_readme_rows(), 69)[0].plain
    width = len(header.rstrip()) + len("▲ 14 over") - len("vs pace")
    assert len(limit_rows_content(_readme_rows(), width)) == 3, "fits: header and two rows"
    stacked = [content.plain for content in limit_rows_content(_readme_rows(), width - 1)]
    assert "vs pace" not in stacked[0], stacked


def test_the_readme_example_rows_at_width_80() -> None:
    """The handoff's two rows, cell for cell as this pane draws them.

    The `↻` is drawn once, in the header, over the countdown column (R6), and the percent
    column is four cells wide whatever it holds, so `7%` is right-aligned under `71%`.
    """
    lines = [content.plain for content in limit_rows_content(_readme_rows(), 80)]
    assert lines == [
        "        5h               ↻  week                     ↻  vs pace",
        "claude  ███░░░░░  28%   1h  ██┃░░░░░░░░░░░░░   7%   6d  ▼ 7 under",
        "codex   ██░░░░░░  18%   1h  █████████┃██░░░░  71%   3d  ▲ 14 over",
    ]


# --- the slot after the bars (R9) and the stale row (R10) -----------------------------------


def _slot(row: LimitRow, width: int = WIDE) -> str:
    """What a one-line row says in the slot, read off under the header's `vs pace` column."""
    header, line = [content.plain for content in limit_rows_content((row,), width)]
    at = header.find("vs pace")
    return "" if at < 0 else line[at:].strip()


def _live(*percents: int, stale: str | None = None, pace: int | None = None) -> LimitRow:
    week = LimitWindow("week", percents[-1], "3d", 50, pace) if pace is not None else None
    windows = (
        LimitWindow("5h", percents[0], "2h"),
        week or LimitWindow("week", percents[-1], "3d"),
    )
    return LimitRow("claude", windows, None, stale)


def test_the_slot_holds_one_thing_in_the_order_stale_then_full_then_pace() -> None:
    """R9: `as of 3h`, else `■ at limit`, else today's pace words, else nothing."""
    assert _slot(_live(10, 40, stale="3h", pace=8)) == "as of 3h"
    assert _slot(_live(100, 40, pace=8)) == "■ at limit"
    assert _slot(_live(10, 40, pace=8)) == "▲ 8 over"
    assert _slot(_live(10, 40)) == ""
    # A stale row that is also full still dates itself first: the full figure is old news.
    assert _slot(_live(100, 40, stale="3h", pace=8)) == "as of 3h"


def test_a_stale_row_dims_and_draws_no_countdown_and_no_tick() -> None:
    """R10: bar fill and percent `$text-muted`, no countdown, no tick; it dates itself."""
    row = _live(30, 70, stale="3h", pace=20)
    _header, line = limit_rows_content((row,), WIDE)
    text = line.plain
    assert "2h" not in text and "3d" not in text, "a stale row draws no countdown"
    assert "┃" not in text, "a stale row draws no pace tick"
    assert text.endswith("as of 3h")
    fills = {str(span.style) for span in line.spans if "█" in text[span.start : span.end]}
    assert fills == {"$text-muted"}, fills
    assert "$success" not in {str(span.style) for span in line.spans}
    assert "$warning" not in {str(span.style) for span in line.spans}


def test_a_full_window_says_full_in_the_percent_column() -> None:
    """R8: `full` is four cells like `100%`, so the column keeps its right edge."""
    full, nine = _live(100, 40), replace(_live(9, 40), account="codex")
    _header, spent, small = [c.plain for c in limit_rows_content((full, nine), WIDE)]
    assert spent.count("full") == 1 and "100%" not in spent, spent
    # Right-aligned in the four cells a `9%` ends in, so the column keeps its right edge.
    assert spent.index("full") + len("full") == small.index("9%") + len("9%"), (spent, small)


def test_no_row_line_carries_a_date_beside_a_countdown() -> None:
    for width in (WIDE, 80, 38):
        for content in limit_rows_content((_live(30, 70, stale="3h"), _live(30, 70)), width):
            plain = content.plain
            assert not ("as of" in plain and "↻" in plain), (width, plain)


def test_the_legend_the_border_used_to_carry_is_one_sentence_for_f1() -> None:
    """R5: the tick and the arrow are explained once, in the help panel."""
    assert LIMITS_LEGEND == (
        "┃ where an even spend would be today · ↻ time until the window resets · mo the month"
    )


# --- a window no column holds has a line of its own ----------------------------------------


def _with_month(percent: int, *, left: str | None = "12d", stale: str | None = None) -> LimitRow:
    month = LimitWindow("month", percent, left, *((None, None) if stale else (61, percent - 61)))
    windows = (LimitWindow("5h", 0, "4h"), LimitWindow("week", 41, "5d", 30, 11), month)
    return LimitRow("opencode-go", windows, "OpenCode Go API", stale, name="opencode go")


@pytest.mark.parametrize("width", [WIDE, 69, 60])
@pytest.mark.parametrize("percent", [0, 7, 70, 100])
def test_a_month_stands_on_the_weeks_own_edges(width: int, percent: int) -> None:
    """Below its limit or not, nearer it than the other windows or not. Red if any edge of the
    month's line is a cell off the table's: the bar's two ends, the figure's, the countdown's
    and the slot's."""
    row = _with_month(percent)
    header, account, month = [line.plain for line in limit_rows_content((row,), width)]
    (five, week), (bar,) = (
        [match.span() for match in re.finditer(r"[█░┃]+", line)] for line in (account, month)
    )

    assert month.startswith("  month ")
    assert bar == (five[0], week[1])
    figure = "full" if percent == 100 else f"{percent}%"
    assert month[week[1] :].split()[:2] == [figure, "12d"]
    assert month.index(figure) + len(figure) == account.index("41%") + 3
    assert month.index("12d") + 3 == header.rindex("↻") + 1
    slot = header.index("vs pace")
    said = {0: "▼ 61 under", 7: "▼ 54 under", 70: "▲ 9 over", 100: "■ at limit"}[percent]
    assert month[slot:] == said and account[slot:] == "▲ 11 over"


def test_a_month_takes_no_cell_from_any_other_line() -> None:
    """Red if the bars or a name beside it are cut to make room for the month, as its gauge in
    the slot halved every week bar."""
    other = LimitRow("claude", _with_month(70).windows[:2], None, None)
    with_month = limit_rows_content((other, _with_month(70)), WIDE)
    without = limit_rows_content((other, replace(_with_month(70), windows=other.windows)), WIDE)

    assert [line.plain for line in with_month[:3]] == [line.plain for line in without]


def test_a_stale_month_keeps_its_bar_and_is_dated_by_its_row() -> None:
    _header, account, month = limit_rows_content((_with_month(70, stale="3h"),), WIDE)

    assert account.plain.endswith("as of 3h")
    assert month.plain.rstrip().endswith("70%") and "┃" not in month.plain
    assert _style_at(month, month.plain.index("█")) == "$text-muted"


def test_the_month_takes_its_colours_from_its_own_figures() -> None:
    line = limit_rows_content((_with_month(90),), WIDE)[-1]
    fills = {str(span.style) for span in line.spans if "█" in line.plain[span.start : span.end]}
    assert fills == {"$error"}
    assert _style_at(line, line.plain.index("┃")) == "$text"
    assert _style_at(line, line.plain.index("▲")) == "$error"


def test_an_opened_month_says_the_day_and_an_even_share_and_a_spent_one_no_share() -> None:
    *windows, month = _with_month(70).windows
    dated = replace(month, resets_on="7 Jan", spare_a_day=2.5)
    spent = replace(month, percent=100, resets_on="7 Jan")

    def opened(window: LimitWindow) -> str:
        row = replace(_with_month(70), windows=(*windows, window))
        return "\n".join(
            line.plain for line in limit_rows_content((row,), 120, expanded=row.account)
        )

    assert "resets in 12d, on 7 Jan" in opened(dated)
    assert "left    30% for 12d · 2.5% a day spends it evenly" in opened(dated)
    assert "resets in 12d, on 7 Jan" in opened(spent) and "a day" not in opened(spent)


# --- Cursor's pools in the fixed columns (the owner's layout, 2026-10-01) -----------------


def _cursor_row(
    cursor: int = 62,
    other: int = 18,
    *,
    profile: str = "cursor",
    resets_in: str | None = "4d",
    stale_for: str | None = None,
) -> LimitRow:
    """Cursor's month as `limit_rows` places it: its own pool under 5h, the other under week."""
    windows = (
        LimitWindow("5h", cursor, resets_in, name="Cursor"),
        LimitWindow("week", other, resets_in, name="other"),
    )
    return LimitRow(profile, windows, "Cursor API", stale_for, layout=RowLayout.CELLS)


@pytest.mark.parametrize("width", [WIDE, 80])
def test_a_cursor_pool_gauge_starts_in_each_column_where_claudes_does(width: int) -> None:
    """The Cursor pool is a 5h cell and the other pool a week cell, aligned with every row."""
    header, claude, _codex, pools, cursor = [
        c.plain for c in limit_rows_content((*_readme_rows(), _cursor_row()), width)
    ]
    assert [m.start() for m in _TICKED_GAUGE.finditer(cursor)] == [
        m.start() for m in _TICKED_GAUGE.finditer(claude)
    ]
    assert (pools.index("Cursor pool"), pools.index("other pool")) == (
        header.index("5h"),
        header.index("week"),
    ), "the pools' own header names the columns the pools sit in"
    # Claude's figures end in the same cells, so the percents read down one right edge.
    assert cursor.index("62%") == claude.index("28%"), (claude, cursor)
    assert cursor.index("18%") == claude.index(" 7%"), (claude, cursor)


def test_each_cursor_cell_carries_its_own_pool_and_the_shared_reset_once() -> None:
    """R7: its own header line names the pools, and its one countdown is in the second cell."""
    pools, line = [c.plain for c in limit_rows_content((_cursor_row(),), WIDE)]
    assert "Cursor pool" in pools and "other pool" in pools, pools
    assert pools.rstrip().endswith("↻"), "the arrow is over the second cell's countdown only"
    assert "62%" in line and line.rstrip().endswith("18%   4d"), line
    assert line.count("4d") == 1, line
    assert "71" not in line and "│" not in line and "Cursor" not in line, line


@pytest.mark.parametrize("width", [WIDE, 80])
def test_a_cursor_row_moves_no_other_row(width: int) -> None:
    """The pools fill columns the table already has: the header and every other row stay put.

    The Cursor row here is named as long as the longest neighbour, so the profile column -- the
    one width a row's *name* is entitled to move -- stays put and any difference is the window's.
    The Cursor row adds a header line of its own above itself, and nothing else.
    """
    without = [content.plain for content in limit_rows_content(_readme_rows(), width)]
    drawn = [c.plain for c in limit_rows_content((*_readme_rows(), _cursor_row()), width)]
    assert drawn[: len(without)] == without, "\n".join(drawn)
    assert len(drawn) == len(without) + 2, "its header line and its row, and no more"
    assert "month" not in drawn[0], drawn[0]


def test_the_other_pool_widens_with_the_week_column_on_a_wide_pane() -> None:
    _pools, line = [content.plain for content in limit_rows_content((_cursor_row(),), WIDE)]
    widths = [end - start for start, end in _gauge_spans(line)]
    assert widths == [8, 16], line
    assert "┃" not in line, "a pool read without its cycle start has no pace tick"


@pytest.mark.parametrize(
    ("cursor", "other", "styles"),
    [(49, 86, ("$success", "$error")), (100, 50, ("$error", "$warning"))],
)
def test_each_cursor_cell_takes_its_threshold_colour_from_its_own_pool(
    cursor: int, other: int, styles: tuple[str, str]
) -> None:
    _pools, line = limit_rows_content((_cursor_row(cursor, other),), WIDE)
    spans = _gauge_spans(line.plain)
    assert (_style_at(line, spans[0][0]), _style_at(line, spans[1][0])) == styles


def test_a_stale_cursor_row_draws_no_countdown() -> None:
    """The rule every row follows: a countdown on a stale figure is a claim about the present."""
    _header, line = [
        content.plain for content in limit_rows_content((_cursor_row(stale_for="2h"),), WIDE)
    ]
    assert "4d" not in line and line.endswith("as of 2h"), line


def test_a_cursor_reset_is_muted_and_its_figures_are_not() -> None:
    _pools, line = limit_rows_content((_cursor_row(),), WIDE)
    assert _style_at(line, line.plain.index("4d")) == "$text-muted"
    assert not [span for span in line.spans if span.start <= line.plain.index("62%") < span.end]


@pytest.mark.parametrize("phrase", ["off in Settings", "sign in to cursor-agent", "unreadable"])
def test_a_cursor_row_with_no_reading_is_a_name_and_its_phrase(phrase: str) -> None:
    """Without a window there are no pools to place, so the row is any other absence row."""
    rows = (*_readme_rows(), LimitRow("cursor-agent", (), None, None, absence=phrase))
    *_rest, silent = [content.plain for content in limit_rows_content(rows, WIDE)]
    assert not _GAUGE.search(silent) and "·" not in silent, silent
    assert silent.rstrip().endswith(phrase), silent
    assert silent.startswith("cursor-agent  "), silent


def _quiet(profile: str) -> LimitRow:
    return LimitRow(profile, (), None, None, absence="no reading yet")


@pytest.mark.parametrize(
    "last",
    [
        _cursor_row(profile="cursor-agent"),
        LimitRow("cursor-agent", (), None, None, absence="off in Settings"),
    ],
    ids=["pools", "off"],
)
def test_a_long_cursor_name_does_not_stack_a_table_that_fits_without_it(last: LimitRow) -> None:
    """The name gives way, not the layout: its row has nothing in the columns to push apart.

    At 58 cells Claude and Codex fit on one line each with a cell to spare. `cursor-agent` is
    six cells longer than `claude`, so it is ellipsised into the one cell the column can grow.
    """
    without = [content.plain for content in limit_rows_content(_readme_rows(), 58)]
    assert "vs pace" in without[0], "the fixture no longer fits on one line at 58"
    lines = [content.plain for content in limit_rows_content((*_readme_rows(), last), 58)]
    header, claude, codex, *_pools, cursor = lines
    assert "vs pace" in header, header
    assert cursor.startswith("cursor…  "), cursor
    assert (claude, codex) == tuple(line[:6] + " " + line[6:] for line in without[1:]), (
        "the other rows moved by more than the one cell the column grew"
    )
    for line in lines:
        assert len(line) <= 58, line


def test_a_name_gives_way_only_down_to_six_cells_and_then_the_table_stacks() -> None:
    """Whatever the rows read: the rule is the names and the width, so no reading flips it."""
    rows = (*_readme_rows(), _cursor_row(profile="cursor-agent"))
    header = limit_rows_content(rows, 57)[0].plain
    assert "vs pace" in header, header
    assert limit_rows_content(rows, 57)[4].plain.startswith("curso…  █"), "six cells at 57"
    assert "vs pace" not in limit_rows_content(rows, 56)[0].plain, "and stacked at 56"
    unread = (*_readme_rows(), LimitRow("cursor-agent", (), None, None, absence="unreadable"))
    for width in range(45, 90):
        one_line = ["vs pace" in limit_rows_content(r, width)[0].plain for r in (rows, unread)]
        assert len(set(one_line)) == 1, f"at {width} the layout depends on the reading"


def _live_rows() -> tuple[LimitRow, ...]:
    """The owner's console on 2026-10-17: three paced agents, `cursor-agent` the longest name."""
    return (
        LimitRow(
            "claude",
            (LimitWindow("5h", 5, "2h"), LimitWindow("week", 47, "4d", 32, 15)),
            "usage API",
            None,
        ),
        LimitRow(
            "codex",
            (LimitWindow("5h", 99, "3h"), LimitWindow("week", 59, "5d", 27, 32)),
            None,
            None,
        ),
        LimitRow(
            "cursor-agent",
            (
                LimitWindow("5h", 29, "15d", 50, -21, name="Cursor"),
                LimitWindow("week", 47, "15d", 50, -3, name="other"),
            ),
            "Cursor API",
            None,
            layout=RowLayout.CELLS,
        ),
    )


@pytest.mark.parametrize("width", range(66, 90))
def test_the_wide_week_bar_never_cuts_a_name_the_plain_bar_leaves_whole(width: int) -> None:
    """At 70-73 cells the sixteen-cell bar used to cut `cursor-agent` to `cursor-…`, while 69
    and 74 drew it whole. The bar now doubles only where every name stays whole."""
    lines = [c.plain for c in limit_rows_content(_live_rows(), width)]
    assert "vs pace" in lines[0], lines
    assert lines[4].startswith("cursor-agent  "), f"at {width}: {lines[4]!r}"
    gauged = [line for line in lines if _TICKED_GAUGE.search(line)]
    weeks = {len(_TICKED_GAUGE.findall(line)[1]) for line in gauged}
    assert weeks == {16 if width >= 72 else 8}, f"at {width}: {lines}"


_LONG_NAME = "a-very-long-profile-name"


def _long_name_rows() -> tuple[LimitRow, ...]:
    """Claude and Codex beside a name longer than any agent's today (BL-139)."""
    claude, codex, cursor = _live_rows()
    return (claude, codex, replace(cursor, account=_LONG_NAME))


def _name_cell(lines: list[str]) -> str:
    """The long row's name as drawn: its first cell, ellipsised or whole."""
    (line,) = [line for line in lines if line.startswith(_LONG_NAME[:2])]
    return line.split("  ")[0].strip()


@pytest.mark.parametrize("width", range(60, 101))
def test_the_wide_week_bar_never_cuts_a_long_name_harder_than_the_plain_bar(
    width: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BL-139: the 16-cell bar used to win wherever the 8-cell table did not fit whole, so a
    name longer than any agent's lost eight more cells to it. Compared against the same rows
    with the doubling switched off: the chosen table shows the name at least as fully, and it
    stacks no earlier."""
    chosen = [c.plain for c in limit_rows_content(_long_name_rows(), width)]
    monkeypatch.setattr(rows_module, "_WIDE_PANE", 10**6)
    plain = [c.plain for c in limit_rows_content(_long_name_rows(), width)]

    if "vs pace" in plain[0]:
        assert "vs pace" in chosen[0], f"at {width} the chosen table stacks:\n" + "\n".join(chosen)
    if _name_cell(plain) == _LONG_NAME:
        assert _name_cell(chosen) == _LONG_NAME, f"at {width}: {chosen}"
    assert len(_name_cell(chosen)) >= len(_name_cell(plain)), f"at {width}: {chosen} vs {plain}"


def test_the_week_bar_still_doubles_where_it_costs_no_name() -> None:
    """Claude and Codex alone fit at sixteen cells from 70, so the bar doubles there as before."""
    lines = [c.plain for c in limit_rows_content(_live_rows()[:2], 70)]
    assert {len(_TICKED_GAUGE.findall(line)[1]) for line in lines[1:]} == {16}, lines


def test_a_cursor_name_is_drawn_whole_where_the_table_has_the_room() -> None:
    lines = [
        c.plain
        for c in limit_rows_content((*_readme_rows(), _cursor_row(profile="cursor-agent")), 80)
    ]
    assert lines[4].startswith("cursor-agent  █"), lines[4]


# --- Cursor's pace (the owner's pick, 2026-10-07; DEC-117) -----------------------------------


def _paced_cursor_row() -> LimitRow:
    """25 days left of a 30-day cycle: an even spend is at 17%, the Cursor pool 12 over it."""
    windows = (
        LimitWindow("5h", 29, "25d", 17, 12, name="Cursor"),
        LimitWindow("week", 2, "25d", 17, -15, name="other"),
    )
    return LimitRow("cursor", windows, "Cursor API", None, layout=RowLayout.CELLS)


@pytest.mark.parametrize("width", [WIDE, 80])
def test_a_cursor_row_fills_the_pace_column_from_its_cursor_pool(width: int) -> None:
    rows = (*_readme_rows(), _paced_cursor_row())
    header, claude, codex, pools, cursor = [c.plain for c in limit_rows_content(rows, width)]
    assert cursor[header.index("vs pace") :] == "▲ 12 over", "\n".join((header, claude, cursor))
    assert "vs pace" not in pools, "the pools' own header does not repeat the pace heading"
    # Both pools are paced over the one cycle, so each bar carries the tick.
    ticked = [match.group() for match in _TICKED_GAUGE.finditer(cursor)]
    assert [gauge.count("┃") for gauge in ticked] == [1, 1], cursor
    # Pacing the Cursor row moves no other row: Claude and Codex draw exactly as they do beside
    # the same Cursor row unpaced.
    unpaced = (*_readme_rows(), _cursor_row(29, 2, resets_in="25d"))
    assert [header, claude, codex] == [c.plain for c in limit_rows_content(unpaced, width)][:3]


# --- a wide, short region keeps the wide table (BL-149 item 4) ---------------------------------


async def _drawn_at(
    size: tuple[int, int], *, from_size: tuple[int, int] | None = None
) -> list[str]:
    """The dashboard's limits lines for three reading agents, on a host with every account:
    launched at `size`, or launched at `from_size` and then resized to `size`."""
    from remote_agents.ports.agent_usage import ResetGrant, ResetInventory

    later = datetime.now(UTC) + timedelta(days=3)
    inventory = ResetInventory(
        datetime.now(UTC), "fixture", 1, (ResetGrant("Full reset", 1, later, True),), True
    )

    def windows(week: float) -> tuple[UsageWindow, ...]:
        return (UsageWindow("5h", 4.0, resets_at=later), UsageWindow("week", week, resets_at=later))

    async def read() -> tuple[AgentLimits, ...]:
        return (
            AgentLimits(ProfileId("claude"), windows(49.0), inventory=inventory),
            AgentLimits(ProfileId("codex"), windows(61.0), inventory=inventory),
            AgentLimits(ProfileId("opencode"), windows(20.0)),
        )

    agents = tuple(
        ProfileAvailability(name, True) for name in ("claude", "codex", "opencode", "cursor-agent")
    )
    app = RemoteAgentsTui(replace(_context(limits=read), profiles=agents))
    async with app.run_test(size=from_size or size) as pilot:
        await pilot.pause()
        await pilot.pause()
        if from_size is not None:
            await pilot.resize_terminal(*size)
            for _ in range(4):
                await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)
        return [text for _id, text in _drawn(app)]


@pytest.mark.parametrize(
    "size", [(160, 45), (90, 45), (240, 20)], ids=["wide", "stacked", "compact"]
)
async def test_the_pane_draws_the_agents_name_and_opens_its_row_by_its_id(
    size: tuple[int, int],
) -> None:
    """The owner reads `grok`; what Enter opens is still remembered as `cursor-agent` (red if
    the open-row key follows the shown name)."""
    later = datetime.now(UTC) + timedelta(days=3)

    async def read() -> tuple[AgentLimits, ...]:
        return (
            AgentLimits(
                ProfileId("cursor-agent"),
                (UsageWindow("5h", 41.0, resets_at=later),),
                stale_source="Cursor API",
            ),
        )

    context = replace(
        _context(limits=read),
        profiles=(ProfileAvailability("cursor-agent", True),),
        names={"cursor-agent": "Grok"},
    )
    app = RemoteAgentsTui(context)
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        await pilot.pause()
        drawn = _drawn(app)
        named = [(key, text) for key, text in drawn if text.startswith("grok")]
        assert len(named) == 1, drawn
        assert named[0][0] == "limits:row:cursor-agent"
        assert not any("cursor-agent" in text for _key, text in drawn), drawn

        pane = app.screen.query_one("#limits-pane", OptionList)
        pane.focus()
        pane.highlighted = [key for key, _text in drawn].index("limits:row:cursor-agent")
        await pilot.press("enter")
        await pilot.pause()
        opened = [text for _key, text in _drawn(app)]
        assert any("via Cursor API" in text for text in opened), opened

        # The redraw between reads builds its rows anew, so it has to be handed the names too.
        screen = app.screen
        screen._limit_rows = None
        screen._tick_limit_ages()
        await pilot.pause()
        redrawn = [text for _key, text in _drawn(app)]
        assert any(text.startswith("grok") for text in redrawn), redrawn
        assert not any("cursor-agent" in text for text in redrawn), redrawn


async def test_a_first_read_that_fails_still_names_the_agent() -> None:
    async def read() -> tuple[AgentLimits, ...]:
        raise RuntimeError("the provider changed its layout under an upgrade")

    context = replace(
        _context(limits=read),
        profiles=(ProfileAvailability("cursor-agent", True),),
        names={"cursor-agent": "Grok"},
    )
    app = RemoteAgentsTui(context)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.pause()
        drawn = [text for _key, text in _drawn(app)]
        assert any(text.startswith("grok") for text in drawn), drawn
        assert not any("cursor-agent" in text for text in drawn), drawn


@pytest.mark.parametrize("size", [(200, 24), (240, 24), (300, 24)])
async def test_a_wide_short_dashboard_keeps_the_wide_table(size: tuple[int, int]) -> None:
    """The region has 9 rows and the wide table needs 6, so the table is drawn (red if it goes
    compact because the 11 stacked rows would not fit)."""
    drawn = await _drawn_at(size)

    assert len(drawn) == 6, drawn
    assert "5h" in drawn[0] and "week" in drawn[0], drawn
    assert not any(line.startswith("claude    wk ") for line in drawn), drawn


async def test_a_region_too_short_for_the_wide_table_still_goes_compact() -> None:
    """The room is compared with the layout the width selects: wide here, and its 6 rows do not
    fit a 16-row terminal's region either, so one line per account."""
    drawn = await _drawn_at((240, 16))

    assert len(drawn) == 5, drawn
    assert drawn[0].startswith("claude") and " wk " in drawn[0], drawn


@pytest.mark.parametrize("from_size", [(250, 26), (300, 20), (200, 30)])
async def test_a_size_draws_one_layout_however_the_terminal_reached_it(
    from_size: tuple[int, int],
) -> None:
    """200x22 draws what a fresh launch at 200x22 draws, whatever size came before (red if a
    resize from a wider terminal leaves one line per agent where a launch draws the table).

    Found by the Stage 3 demo (m3), and older than BL-149: the status line keeps the text it
    was padded to for the old width, wraps to two rows for one layout pass, and the region
    decided its layout from the right column in that pass.
    """
    fresh = await _drawn_at((200, 22))
    resized = await _drawn_at((200, 22), from_size=from_size)

    assert len(fresh) == 6, fresh
    assert resized == fresh, resized
