"""Grok's context reading, off the header it draws (`grok_context.py`).

The figures below are what a person reads on each capture, not what the parser answers.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from remote_agents.adapters.agents.cursor.grok_context import header_context

_CAPTURES = Path(__file__).parents[4] / "fixtures" / "grok_migration"

#: `None` is a screen with no header: the welcome screen, and the plan card drawn over it.
_SIGNED_IN = {
    "signed_in_busy_100.txt": (0, 256_000),
    "signed_in_busy_50.txt": (0, 256_000),
    "signed_in_cancelled_100.txt": (17_000, 256_000),
    "signed_in_cancelled_50.txt": (17_000, 256_000),
    "signed_in_connection_retry_100.txt": (0, 256_000),
    "signed_in_connection_retry_50.txt": (0, 256_000),
    "signed_in_draft_100.txt": (0, 256_000),
    "signed_in_draft_50.txt": (0, 256_000),
    "signed_in_idle_100.txt": None,
    "signed_in_idle_50.txt": None,
    "signed_in_idle_status_line.txt": (0, 256_000),
    "signed_in_permission_100.txt": (17_000, 256_000),
    "signed_in_permission_50.txt": (17_000, 256_000),
    "signed_in_plan_approval_100.txt": None,
    "signed_in_plan_approval_50.txt": None,
    "signed_in_quoted_prompt_100.txt": (17_000, 256_000),
    "signed_in_quoted_prompt_50.txt": (17_000, 256_000),
}


def _figures(screen: str) -> tuple[int, int | None] | None:
    context = header_context(screen)
    return None if context is None else (context.used_tokens, context.limit_tokens)


def _header(figures: str) -> str:
    return f"\n  /fixture/workspace      {figures} │ [Dashboard]\n\n\n     ❯ hello\n"


def test_every_signed_in_capture_is_named_here() -> None:
    assert {path.name for path in _CAPTURES.glob("signed_in_*")} == set(_SIGNED_IN)


@pytest.mark.parametrize("name,expected", _SIGNED_IN.items())
def test_a_signed_in_capture_gives_its_figures(name: str, expected) -> None:
    assert _figures((_CAPTURES / name).read_text(encoding="utf-8")) == expected


def test_a_long_conversation_on_the_installed_version_is_read() -> None:
    """Grok 2.0.25 at 160 columns, a branch and a shortened path before the figures."""
    screen = (_CAPTURES / "adopt_line_sent_160.txt").read_text(encoding="utf-8")

    assert _figures(screen) == (103_000, 256_000)


@pytest.mark.parametrize(
    "figures,expected",
    [
        ("999 / 256k", (999, 256_000)),
        ("17.8k / 256k", (17_800, 256_000)),
        ("1.2M / 2M", (1_200_000, 2_000_000)),
        ("103k / 1.0M", (103_000, 1_000_000)),
    ],
)
def test_suffixes_and_decimals_are_read(figures: str, expected: tuple[int, int]) -> None:
    assert _figures(_header(figures)) == expected


@pytest.mark.parametrize(
    "screen",
    [
        "",
        "\n\n",
        _header("17k / 0"),
        _header("17k / 0k"),
        _header("17k / 0.0M"),
        _header("17k /"),
        _header("/ 256k"),
        _header("1.7.8k / 256k"),
        "\n  /fixture/workspace      17k /\n  256k │ [Dashboard]\n",
        "\n  /fixture/workspace      17\n  k / 256k │ [Dashboard]\n",
        "\n  /fixture/workspace      17k / 256k\n",
    ],
)
def test_a_figure_that_is_not_whole_gives_no_reading(screen: str) -> None:
    assert header_context(screen) is None


def test_figures_anywhere_but_the_header_are_not_a_reading() -> None:
    """The owner's own status line and the conversation can both quote such a figure."""
    quoted = "\n  /fixture/workspace\n\n     17k / 256k │ [Dashboard]\n  Grok | 9k / 256k (3%)\n"

    assert header_context(quoted) is None
