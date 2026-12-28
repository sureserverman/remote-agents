"""Pi's context reading, off the footer it draws (`context.py`), and its constant account answer.

The figures below are what a person reads on each capture, not what the parser answers.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from remote_agents.adapters.agents.pi.context import footer_context
from remote_agents.adapters.agents.pi.usage import PiUsageReader
from remote_agents.adapters.tmux.composer import unstyled
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import AgentUsage, LimitsAbsence

_CAPTURES = Path(__file__).parents[4] / "fixtures" / "panes" / "pi"
_RULE = "─" * 50
#: What stands in every capture's last footer, and what it means at the window's own precision.
_READ = {"0.0%/128k": (0, 128_000), "1.0%/128k": (1_280, 128_000), "51.1%/128k": (65_408, 128_000)}


def _figures(screen: str) -> tuple[int, int | None] | None:
    context = footer_context(screen)
    return None if context is None else (context.used_tokens, context.limit_tokens)


def _screen(footer: str, above: str = " an answer", box: str = "", under: str = "") -> str:
    return f"{above}\n\n{_RULE}\n{box}\n{_RULE}\n{under}~/project\n{footer}\n"


@pytest.mark.parametrize("path", sorted(_CAPTURES.glob("*.txt")), ids=lambda path: path.stem)
def test_each_capture_gives_the_figure_in_its_footer(path: Path) -> None:
    screen = unstyled(path.read_text(encoding="utf-8"))
    shown = [figure for figure in _READ if f"{figure} " in screen]
    #: The trust question comes before any footer; after `/compact` Pi draws `?`; signed out, a
    #: window of 0; and one capture has its window cut.
    none = ("dialog_trust", "dialog_trust_50", "idle_footer_figure_cut_50")
    if path.stem in none or path.stem.startswith(("idle_after_compaction", "idle_signed_out")):
        assert _figures(screen) is None
        return
    assert len(shown) == 1, "the capture draws one figure, in its footer"
    assert _figures(screen) == _READ[shown[0]]


@pytest.mark.parametrize(
    ("footer", "expected"),
    [
        ("12.5%/8.2k", (1_025, 8_200)),
        ("70.4%/1.0M (auto)          a-model", (704_000, 1_000_000)),
        ("3.0%/200k (auto) • xp", (6_000, 200_000)),
        ("↑144k ↓101k R540k W1.2M CH78.9% $44.874 51.1%/128k (auto)", (65_408, 128_000)),
        ("↑1.2k ↓80 $0.000 (sub) 1.0%/200k (auto)   (kimi) a-model", (2_000, 200_000)),
        ("104.2%/10k", (10_420, 10_000)),
    ],
)
def test_the_amounts_in_front_and_the_window_s_scale_are_read(footer: str, expected) -> None:
    assert _figures(_screen(footer)) == expected


@pytest.mark.parametrize(
    "footer",
    [
        "",
        "?/128k (auto)",
        "0.0%/0 (auto)",
        "51.1%/12...",
        "51.1%/1...",
        "51.1%/...",
        "51.1...",
        "51.1%/128k...",
        "↑144k ↓101k R540k CH78.9%...",
        "CH78.9% $44.874",
        "%/128k",
        "1%/128k",
        "something 1.0%/128k (auto)",
    ],
)
def test_a_figure_that_is_not_whole_gives_no_reading(footer: str) -> None:
    assert _figures(_screen(footer)) is None


@pytest.mark.parametrize("figure", ["99.0%/200k (auto)", "~/elsewhere\n99.0%/200k (auto)"])
def test_a_figure_anywhere_but_the_footer_is_not_a_reading(figure: str) -> None:
    """An answer, the owner's draft, an extension's rows and its status line can all quote one."""
    whole = f"{_RULE}\n\n{_RULE}\n{figure}"
    real, cut = "1.0%/128k (auto)", "51.1%/12..."
    indented = "".join(f" {row}\n" for row in figure.splitlines())
    for quoted in (
        {"above": figure},
        {"above": whole},
        {"box": figure},
        {"under": indented},
    ):
        assert _figures(_screen(real, **quoted)) == (1_280, 128_000), quoted
        assert _figures(_screen(cut, **quoted)) is None, quoted
    assert _figures(_screen(f"{real}\n{figure}")) == (1_280, 128_000)
    assert _figures(_screen(f"{cut}\n{figure}")) is None


@pytest.mark.parametrize("screen", ["", "\n\n", "1.0%/128k (auto)", "~/project\n1.0%/128k (auto)"])
def test_a_screen_without_pi_s_box_gives_no_reading(screen: str) -> None:
    """The trust question, a shell after Pi has gone, an empty pane."""
    assert _figures(screen) is None


def test_a_footer_left_behind_by_a_pi_that_has_gone_gives_no_reading() -> None:
    """Up to three rows may stand under the figures: an extension's status lines."""
    footer = "1.0%/128k (auto)"
    assert _figures(_screen(f"{footer}\none\ntwo\nthree")) == (1_280, 128_000)
    assert _figures(_screen(f"{footer}\n$ ls\none\ntwo\n$")) is None


def test_pi_s_account_is_said_to_publish_nothing() -> None:
    reader = PiUsageReader()

    assert reader.profiles == {ProfileId("pi")}
    assert reader.read(None) == AgentUsage()  # type: ignore[arg-type]
    assert reader.limits().absence is LimitsAbsence.NOT_REPORTED
    assert reader.limits().windows == ()
