"""The Telegram limits layouts, held to the design handoff's golden files byte for byte.

The goldens write `<b>` as `*` and `<code>` as a backtick. The fixtures are the pack's: the
same rows the reference renderer drew, built as real `LimitRow`s (with `read` and `banked`).
"""

from __future__ import annotations

import itertools
import re
from dataclasses import replace
from datetime import UTC, datetime
from html import unescape
from pathlib import Path

import pytest
from account_rows import MIXED_ROWS
from backends import SessionUseCaseDouble, accounts_of, backend_for

from remote_agents.adapters.telegram import sessions as sessions_module
from remote_agents.adapters.telegram.limits_block import WIDTH, limits_block, limits_pages
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.adapters.telegram.sessions import SessionScreens
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.session_views import (
    BankedView,
    GrantView,
    LimitRow,
    LimitWindow,
)
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import AgentLimits, LimitsAbsence, LimitsNote, UsageWindow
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
            grants=(
                GrantView("26 Dec", FULL_RESET, 1, 0),
                GrantView("2 Jan", FULL_RESET, 1, 1),
            ),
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

READ_AT = datetime(2026, 12, 5, 22, 36, tzinfo=UTC)


def _golden(name: str) -> str:
    return (GOLDEN / f"{name}.txt").read_text(encoding="utf-8")


def _starred(html: str) -> str:
    """The golden's notation: `<b>`/`</b>` -> `*`, `<code>`/`</code>` -> a backtick, unescaped."""
    for tag, mark in (("<b>", "*"), ("</b>", "*"), ("<code>", "`"), ("</code>", "`")):
        html = html.replace(tag, mark)
    return unescape(html)


def _boundary(
    monkeypatch: pytest.MonkeyPatch, rows: tuple[LimitRow, ...], at: datetime = READ_AT
) -> PrivateBotBoundary:
    bot = build_private_bot(
        4242,
        99,
        backend=backend_for(sessions=SessionUseCaseDouble(), catalogue=()),
        profiles=(ProfileAvailability("claude", True, None),),
    )

    async def fixed_rows() -> tuple[LimitRow, ...]:
        return rows

    # `bot.sessions` is built afresh on each access, so the seams are patched on the class.
    monkeypatch.setattr(SessionScreens, "_account_rows", lambda self: fixed_rows())
    monkeypatch.setattr(sessions_module, "read_time", lambda: at)
    return bot


@pytest.mark.parametrize(
    ("name", "rows"),
    [
        ("telegram-sessions-block", ROWS),
        ("telegram-sessions-block-states", STATES),
        ("telegram-sessions-block-accounts", MIXED_ROWS),
    ],
)
def test_the_sessions_block_is_the_golden_text(name: str, rows: tuple[LimitRow, ...]) -> None:
    assert _starred(limits_block(rows)) == "*Limits*\n" + "\n".join(
        f"`{line}`" for line in _golden(name).splitlines()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "rows"),
    [
        ("telegram-limits", ROWS),
        ("telegram-limits-states", STATES),
        ("telegram-limits-accounts", MIXED_ROWS),
    ],
)
async def test_the_limits_screen_is_the_golden_text(
    monkeypatch: pytest.MonkeyPatch, name: str, rows: tuple[LimitRow, ...]
) -> None:
    rendered = await _boundary(monkeypatch, rows).sessions.limits_reply()

    assert _starred(rendered.text) == "📊 " + _golden(name).rstrip("\n")


@pytest.mark.parametrize("stale, said", [(None, "$7.60 left"), ("3h", "$7.60 left as of 3h")])
def test_an_account_with_dollars_alone_says_them_in_one_line(stale, said) -> None:
    row = replace(MIXED_ROWS[-1], windows=(), stale_for=stale)

    assert limits_block((row,)).split("\n")[1:] == [f"<code>openrou…  {said}</code>"]
    (page,) = limits_pages((row,))
    assert "credit: $7.60 left of $10 · $2.40 spent" in page and "░" not in page


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["read", "failed-read"])
async def test_both_limits_screens_call_the_agent_by_its_name(fails: bool) -> None:
    """Through the bot's own read, so the names it was handed reach the rows (red if either
    renderer prints the profile id, or the bot builds its rows without the names)."""

    async def limits() -> tuple[AgentLimits, ...]:
        if fails:
            raise RuntimeError("the provider changed its file")
        return (AgentLimits(ProfileId("cursor-agent"), (UsageWindow("5h", 41.0),)),)

    bot = build_private_bot(
        4242,
        99,
        backend=backend_for(sessions=SessionUseCaseDouble(), catalogue=(), limits=limits),
        profiles=(ProfileAvailability("cursor-agent", True, None),),
        names={"cursor-agent": "Grok"},
    )

    page = (await bot.sessions.limits_reply()).text
    block = await bot.sessions._limit_block()

    assert "<b>grok</b>" in page
    # The list's line is for a live reading only: a read that failed leaves it out whole.
    assert ("<code>grok" in block) is not fails and bool(block) is not fails
    assert "cursor-agent" not in page + block


def test_a_name_too_long_for_the_phone_is_cut_by_the_name_it_shows() -> None:
    """The column is measured on what is drawn: a short name needs no cut, however long its id."""
    short = LimitRow("cursor-agent", (LimitWindow("week", 61, "3d", 53, 8),), None, None)

    assert "cursor-…" in limits_block((short,))
    # The padding is the measure: a column sized on the id leaves `grok` ten cells wide.
    assert "<code>grok  wk " in limits_block((replace(short, name="grok"),))
    assert "…" not in limits_block((replace(short, name="grok"),))


def _phone_lines(text: str) -> list[str]:
    return [unescape(line) for line in re.findall(r"<code>(.*?)</code>", text)]


def test_every_line_keeps_to_the_phone_at_the_widest_figures_of_a_long_name() -> None:
    """Red if a twelve-character account name, or a month's label, pushes a line past 34."""
    month = LimitWindow("month", 100, "31d")
    rows = tuple(
        replace(
            row,
            windows=(
                LimitWindow("5h", 98, "59m"),
                LimitWindow("week", 99, "23h", 14, 85),
                month,
            ),
        )
        if row.shown == "ollama cloud"
        else row
        for row in MIXED_ROWS
    )
    drawn = [*_phone_lines(limits_block(rows)), *_phone_lines("\n".join(limits_pages(rows)))]

    assert len(limits_block(rows).split("\n")) == 1 + len(rows)
    assert all(len(line) <= WIDTH for line in drawn), drawn
    assert not [line for line in drawn if line.endswith("…")], drawn


def test_a_section_for_each_row_in_order_and_the_month_on_its_own_line() -> None:
    (page,) = limits_pages(MIXED_ROWS)
    sections = page.split("\n\n")

    assert [re.match(r"<b>(.*?)</b>", section)[1] for section in sections] == [
        row.shown for row in MIXED_ROWS
    ]
    (go,) = [section for section in sections if "<b>opencode go</b>" in section]
    assert _phone_lines(go)[-1].startswith("mo ██████░░  71%"), go


@pytest.mark.asyncio
async def test_an_account_whose_switch_is_off_has_no_section_and_no_line() -> None:
    async def limits() -> tuple[AgentLimits, ...]:
        return (
            AgentLimits(ProfileId("claude"), (UsageWindow("5h", 41.0),)),
            AgentLimits(
                ProfileId("cursor-agent"), absence=LimitsAbsence.NOT_REPORTED, note=LimitsNote.OFF
            ),
        )

    bot = build_private_bot(
        4242,
        99,
        backend=backend_for(
            sessions=SessionUseCaseDouble(),
            catalogue=(),
            limits=limits,
            limit_accounts=accounts_of("claude", "cursor-agent"),
        ),
        profiles=(ProfileAvailability("claude", True, None),),
    )

    page = (await bot.sessions.limits_reply()).text
    block = await bot.sessions._limit_block()
    assert "claude" in page and "claude" in block
    assert "grok" not in page.lower() + block.lower()


def test_the_limits_pages_are_the_golden_sections_without_the_heading() -> None:
    (page,) = limits_pages(ROWS)

    assert _starred(page) == _golden("telegram-limits").split("\n\n", 1)[1].rstrip("\n")


@pytest.mark.asyncio
async def test_the_read_time_is_the_local_clock_time_of_the_read_before_any_page_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instant = datetime(2026, 12, 5, 9, 5, tzinfo=UTC)
    bot = _boundary(monkeypatch, ROWS, instant)
    # Low enough that the four agents spill onto a second page.
    monkeypatch.setattr(
        sessions_module,
        "limits_pages",
        lambda rows, icons=None: limits_pages(rows, budget=300, icons=icons),
    )
    expected = instant.astimezone().strftime("%H:%M")

    first = await bot.sessions.limits_reply()
    second = await bot.sessions.limits_reply(2)

    assert first.text.startswith(f"📊 <b>Limits</b> · read {expected} · page 1/")
    assert second.text.startswith(f"📊 <b>Limits</b> · read {expected} · page 2/")
    assert "\n\n<b>claude</b>" in first.text


def test_a_section_split_across_pages_repeats_the_agents_name() -> None:
    pages = limits_pages(ROWS, budget=170)

    assert len(pages) > 1
    assert "\n".join(pages).count("<b>codex</b>") >= 2
    assert all(len(page.encode("utf-16-le")) // 2 <= 170 for page in pages)
    assert not any(page.endswith("\n") or page.startswith("\n") for page in pages)


def test_no_rows_still_means_no_block() -> None:
    assert limits_block(()) == ""


# --- width: the bot's `fuzz()` --------------------------------------------------------------
_ABSENCES = ("no reading yet", "unreadable", "off in Settings", "sign in to opencode")


def _fuzz_rows(percent: int, left: str, delta: int, absence: str) -> tuple[LimitRow, ...]:
    banked = BankedView(
        total=12,
        next_in="21d",
        grants=(
            GrantView("6 Dec 04:49", FULL_RESET, 2, 2),
            GrantView("26 Dec 2027", "x" * 80, 3, 1),
            GrantView("no expiry", "Bonus", 1, 0),
        ),
    )
    return (
        LimitRow(
            "claude",
            (
                LimitWindow("5h", percent, left),
                LimitWindow("week", percent, left, 50, delta),
            ),
            "status-line cache",
            None,
            banked=banked,
        ),
        LimitRow(
            "codex",
            (LimitWindow("week", 100 - percent, left, 50, -delta),),
            None,
            None,
            banked=BankedView(total=None, unavailable=True),
        ),
        LimitRow(
            "cursor-agent",
            (
                LimitWindow("5h", percent, left, 50, delta, name="Cursor"),
                LimitWindow("week", 0, left, 50, -50, name="other"),
            ),
            "Cursor API",
            None,
        ),
        LimitRow("opencode", (), None, None, absence=absence),
        LimitRow(
            "claude-stale",
            (LimitWindow("5h", percent, left), LimitWindow("week", percent, left)),
            "status line",
            "59m",
        ),
        LimitRow(
            "a-very-long-agent-name",
            (LimitWindow("day", percent, left, 50, delta),),
            None,
            None,
        ),
    )


def _code_lines(html: str) -> list[str]:
    return [
        unescape(line.removeprefix("<code>").removesuffix("</code>"))
        for line in html.split("\n")
        if line.startswith("<code>")
    ]


def test_no_code_line_passes_the_phone_width_over_extreme_figures() -> None:
    checked = 0
    grid = itertools.product(
        (0, 7, 61, 100),
        ("0m", "23h", "12d", "31d"),
        (-100, 0, 8, 100),
        _ABSENCES,
    )
    for percent, left, delta, absence in grid:
        rows = _fuzz_rows(percent, left, delta, absence)
        for html in (limits_block(rows), *limits_pages(rows)):
            lines = _code_lines(html)
            assert lines
            too_wide = [line for line in lines if len(line) > WIDTH]
            assert not too_wide, (percent, left, delta, absence, too_wide)
            checked += len(lines)
    assert checked > 1000


def test_the_widest_limits_line_is_exactly_the_phone_width() -> None:
    """The gaps close to one space for a spent-down week with the longest pace words."""
    row = LimitRow(
        "codex",
        (LimitWindow("week", 0, "23h", expected_percent=100, pace_delta=-100),),
        None,
        None,
    )

    assert _code_lines(limits_pages((row,))[0]) == ["wk ░░░░░░░░   0% ↻ 23h ▼ 100 under"]
    assert len("wk ░░░░░░░░   0% ↻ 23h ▼ 100 under") == WIDTH
