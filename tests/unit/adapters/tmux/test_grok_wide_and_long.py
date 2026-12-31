"""A wide Grok pane reads as the same pane without its sidebar, and a long draft is submitted.

Measured on Grok 2.0.25 (2026-12-22). At 140 columns and wider Grok opens a sidebar of the
owner's sessions down the left of the screen (`wide_*_183.txt`, its titles replaced here), and
every reading of the pane came back UNKNOWN. A draft taller than its box scrolls under a bar, one
row at a time on an 80x24 welcome screen (`draft_scrolled_*.txt`), and a paste of many lines folds
into a placeholder (`draft_folded_80.txt`); both were refused as a draft not seen.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from remote_agents.adapters.agents.cursor.grok_context import header_context
from remote_agents.adapters.agents.registry import profile_composers
from remote_agents.adapters.tmux.composer import (
    PaneState,
    classify,
    composer_draft,
    enter_refusal,
    main_area,
    owner_dialog,
    transcript_above_box,
    unstyled,
)
from remote_agents.ports.agent_usage import ContextWindow
from remote_agents.ports.terminal import PromptReason

_FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "grok_migration"
_GROK = profile_composers()["cursor-agent"]
_NAMES = sorted(
    path.name
    for path in _FIXTURES.glob("*.txt")
    if not path.name.startswith(("legacy_", "current_", "wide_"))
)
#: One title per way a sidebar row can upset a column count or a pattern.
_TITLES = (
    "Saved session",
    "修复终端侧边栏的宽度",
    "Fix the 📌 pin and 🧪 tests",
    "a │ b │ c",
    "Grok Build may run",
    "Ctrl+c:cancel",
    "[stop]",
)


def _capture(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


def _columns(text: str) -> int:
    import unicodedata

    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


#: The sidebar's own rows above its titles, on 2.0.25 and as recorded on 2.0.31 (2026-12-31, a
#: private home with a stand-in model).
_HEADS = {
    "2.0.25": ("", "  + New Agent", "", "  Sessions"),
    "2.0.31": tuple(
        row.split("│")[0].rstrip()
        for row in unstyled(_capture("wide_sidebar_183.txt")).split("\n")[:5]
    ),
}


def _beside_a_sidebar(screen: str, *, dim: bool = False, build: str = "2.0.25") -> str:
    """The screen drawn to the right of a sidebar, as Grok draws it: 39 columns, then `│`."""
    rows = screen.rstrip("\n").split("\n")
    panel = list(_HEADS[build])
    panel += [f"  ◇ {_TITLES[n % len(_TITLES)]}" for n in range(len(rows))]
    drawn = []
    for left, row in zip(panel, rows, strict=False):
        left += " " * (39 - _columns(left))
        drawn.append(f"\x1b[2m{left}\x1b[38;5;237m│\x1b[0m{row}" if dim else f"{left}│{row}")
    return "\n".join(drawn) + "\n"


@pytest.mark.parametrize("dim", [False, True])
@pytest.mark.parametrize("build", _HEADS)
@pytest.mark.parametrize("name", _NAMES)
def test_every_recorded_screen_reads_the_same_beside_a_sidebar(
    name: str, build: str, dim: bool
) -> None:
    alone = _capture(name)
    beside = _beside_a_sidebar(alone, dim=dim, build=build)

    assert classify(beside, _GROK) is classify(alone, _GROK)
    assert composer_draft(beside, _GROK) == composer_draft(alone, _GROK)
    assert owner_dialog(beside, _GROK) == owner_dialog(alone, _GROK)
    assert transcript_above_box(beside, _GROK) == transcript_above_box(alone, _GROK)
    draft = composer_draft(alone, _GROK) or "hello"
    assert enter_refusal(beside, _GROK, draft) is enter_refusal(alone, _GROK, draft)
    # The header is read off a plain capture.
    assert header_context(unstyled(main_area(beside, _GROK))) == header_context(unstyled(alone))


@pytest.mark.parametrize(
    ("name", "state", "draft"),
    [
        ("wide_welcome_183.txt", PaneState.IDLE, ""),
        ("wide_idle_183.txt", PaneState.IDLE, ""),
        ("wide_sidebar_183.txt", PaneState.IDLE, ""),
        ("wide_draft_183.txt", PaneState.COMPOSING, "a draft that is never sent"),
        ("wide_exit_confirm_183.txt", PaneState.DIALOG, ""),
    ],
)
def test_a_wide_pane_is_read(name: str, state: PaneState, draft: str) -> None:
    assert classify(_capture(name), _GROK) is state
    assert composer_draft(_capture(name), _GROK) == draft


def test_the_recorded_sidebar_has_its_hide_button() -> None:
    assert _HEADS["2.0.31"][1].split() == ["+", "New", "Agent", "[Hide]"]


@pytest.mark.parametrize("width", (34, 20))
def test_a_plan_card_on_a_narrow_pane_is_still_a_question(width: int) -> None:
    """Below 40 columns its action row holds `a approve` alone (2.0.31, 2026-12-31)."""
    card = _capture(f"plan_approval_{width}.txt")

    assert "request changes" not in unstyled(card)
    assert classify(card, _GROK) is PaneState.DIALOG


def test_a_draft_that_says_the_cards_words_is_a_draft() -> None:
    drafted = re.sub(
        r"(  │ ❯) {10}([^\n]*\n)",
        r"\1 a line   \2  │   a approve" + " " * 82 + "│\n",
        _capture("signed_in_idle_100.txt"),
        count=1,
    )

    assert classify(drafted, _GROK) is PaneState.COMPOSING


def test_a_wrapped_draft_on_a_wide_pane_may_be_entered() -> None:
    text = "first line of a draft\nsecond line of a draft " + "word " * 40

    assert enter_refusal(_capture("wide_draft_wrapped_183.txt"), _GROK, text) is None
    assert enter_refusal(_capture("wide_draft_wrapped_183.txt"), _GROK, "word") is not None


def test_a_wide_header_gives_its_figures() -> None:
    """Wide, `[Sidebar]` on the left replaces `[Dashboard]` on the right."""
    idle = main_area(_capture("wide_idle_183.txt"), _GROK)

    assert header_context(idle) == ContextWindow(0, 256_000)
    used = idle.replace("  0 / 256k", "17k / 256k")
    assert header_context(used) == ContextWindow(17_000, 256_000)
    assert header_context(main_area(_capture("wide_welcome_183.txt"), _GROK)) is None


def test_a_transcript_that_draws_a_sidebar_row_loses_nothing() -> None:
    """One row of it is not a panel: a panel has its edge on every row."""
    screen = _capture("signed_in_idle_100.txt")
    rows = screen.split("\n")
    rows[3] = "  + New Agent                          │ quoted"

    assert main_area("\n".join(rows), _GROK) == "\n".join(rows)


def test_an_agent_that_declares_no_sidebar_is_read_whole() -> None:
    beside = _beside_a_sidebar(_capture("signed_in_idle_100.txt"))

    assert main_area(beside, profile_composers()["claude"]) == beside


_WORDS = " ".join(f"w{number:03d}" for number in range(400))


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("draft_scrolled_welcome_80.txt", _WORDS[:157]),
        ("draft_scrolled_80.txt", _WORDS[:1000]),
        ("draft_folded_80.txt", "\n".join(f"line {n} of the message" for n in range(12))),
    ],
)
def test_a_draft_taller_than_its_box_is_entered(name: str, text: str) -> None:
    capture = _capture(name)

    assert classify(capture, _GROK) is PaneState.COMPOSING
    assert "█" not in (composer_draft(capture, _GROK) or "")
    assert enter_refusal(capture, _GROK, text) is None


@pytest.mark.parametrize("name", ["draft_scrolled_welcome_80.txt", "draft_scrolled_80.txt"])
def test_a_scrolled_draft_that_does_not_end_the_text_is_refused(name: str) -> None:
    assert enter_refusal(_capture(name), _GROK, _WORDS[:900]) is PromptReason.DRAFT_NOT_SEEN


def test_a_block_glyph_the_owner_typed_is_part_of_the_draft() -> None:
    """The bar stands one column from the border; a glyph further in is text."""
    capture = _capture("signed_in_idle_100.txt")
    drafted, count = re.subn(r"│ ❯ {8}", "│ ❯ bar █  ", capture)
    assert count == 1

    assert composer_draft(drafted, _GROK) == "bar █"
    assert enter_refusal(drafted, _GROK, "bar █") is None


def test_a_tail_is_enough_only_under_a_scroll_bar() -> None:
    """Without the bar the whole draft is on screen, so a missing start is a missing start."""
    whole = re.sub(r" █ │$", "   │", _capture("draft_scrolled_80.txt"), flags=re.MULTILINE)

    assert enter_refusal(whole, _GROK, _WORDS[:1000]) is PromptReason.DRAFT_NOT_SEEN
