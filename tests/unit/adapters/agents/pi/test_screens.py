"""Every capture of Pi 0.85.1 reads as its own state (`docs/acceptance-pi-screens.md`)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.composer import (
    PaneState,
    classify,
    composer_draft,
    enter_refusal,
)
from remote_agents.ports.prompt_rules import pre_paste_refusal
from remote_agents.ports.terminal import PromptReason

PANES = Path(__file__).parents[4] / "fixtures" / "panes" / "pi"
(PI,) = [d for d in provider_descriptors() if str(d.profile_id) == "pi"]
NAMES = sorted(path.stem for path in PANES.glob("*.txt"))
STATES = {
    "idle": PaneState.IDLE,
    "busy": PaneState.BUSY,
    "draft": PaneState.COMPOSING,
    "menu": PaneState.COMPOSING,
    "command": PaneState.COMPOSING,
    "shell": PaneState.COMPOSING,
    "dialog": PaneState.DIALOG,
}


def screen(name: str) -> str:
    return (PANES / f"{name}.txt").read_text(encoding="utf-8")


def test_there_are_captures_of_every_state_at_both_widths() -> None:
    for state in STATES:
        found = [name for name in NAMES if name.startswith(state)]
        assert any(name.endswith("_50") for name in found), state
        assert any(not name.endswith("_50") for name in found), state


@pytest.mark.parametrize("name", NAMES)
def test_a_capture_reads_as_what_it_shows(name: str) -> None:
    assert classify(screen(name), PI) is STATES[name.split("_")[0]]


@pytest.mark.parametrize("width", ["", "_50"])
def test_a_draft_is_read_as_typed(width: str) -> None:
    held = composer_draft(screen(f"draft_lines{width}"), PI)
    assert held is not None and held.split() == "first line third line".split()
    assert composer_draft(screen(f"idle_after_shell{width}"), PI) == ""


@pytest.mark.parametrize("width", ["", "_50"])
def test_a_long_message_is_submitted_by_what_the_box_shows_of_it(width: str) -> None:
    rows = "\n".join(f"row {number}" for number in range(10))
    assert enter_refusal(screen(f"draft_scrolled{width}"), PI, rows) is None
    other = rows.replace("row 9", "row 8")
    assert enter_refusal(screen(f"draft_scrolled{width}"), PI, other) is PromptReason.DRAFT_NOT_SEEN
    assert enter_refusal(screen(f"draft_folded{width}"), PI, "x\n" * 15) is None
    assert enter_refusal(screen(f"draft_folded_characters{width}"), PI, "x" * 1500) is None


@pytest.mark.parametrize("width", ["", "_50"])
def test_a_command_runs_only_as_pasted_and_with_no_menu_open(width: str) -> None:
    assert PI.composer is not None
    assert pre_paste_refusal("/session", PI.composer) is None
    assert enter_refusal(screen(f"command_pasted{width}"), PI, "/session") is None
    pasted = screen(f"command_arguments_pasted{width}")
    assert enter_refusal(pasted, PI, "/name my session") is None
    assert enter_refusal(pasted, PI, "/name another") is PromptReason.DRAFT_NOT_SEEN
    assert enter_refusal(screen(f"menu_prefix{width}"), PI, "/mo") is PromptReason.MENU
    assert enter_refusal(screen(f"menu{width}"), PI, "/") is PromptReason.MENU


def test_an_agent_that_cannot_show_its_menu_closed_takes_no_command() -> None:
    assert PI.composer is not None
    blind = replace(PI.composer, menu_absent=None)
    assert pre_paste_refusal("/session", blind) is PromptReason.MENU
    shown = screen("command_pasted")
    assert enter_refusal(shown, replace(PI, composer=blind), "/session") is PromptReason.MENU


RULE = "─" * 100
FOOT = "~/project\n0.0%/128k (auto)      stand-in-model"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Pi is starting",
        f"{RULE}\n\n{RULE}",
        f"{RULE}\n\n{FOOT}",
        f"{RULE}\n\n{RULE}\n{FOOT}\na\nb\nc\nd\ne",
    ],
)
def test_a_screen_that_is_not_pi_s_box_reads_unknown(text: str) -> None:
    assert classify(text, PI) is PaneState.UNKNOWN


@pytest.mark.parametrize(
    "quoted",
    [
        " - Press Esc (escape to cancel)",
        " > Running... (escape/ctrl+c to cancel)",
        " Retrying (1/3) in 3s... (escape to cancel)",
        "── ⠧ Working ───",
        " ↑↓ navigate  enter select  escape/ctrl+c cancel",
        " Escape/Ctrl+C to cancel",
    ],
)
def test_what_the_last_words_of_an_answer_quote_decides_nothing(quoted: str) -> None:
    assert classify(f"{quoted}\n\n{RULE}\n\n{RULE}\n{FOOT}", PI) is PaneState.IDLE


def test_a_status_row_the_conversation_has_moved_past_decides_nothing() -> None:
    row = " ⠼ Retrying (1/3) in 3s... (escape to cancel)\n"
    since = "".join(f" line {number}\n" for number in range(14))
    assert classify(f"{row}{since}\n{RULE}\n\n{RULE}\n{FOOT}", PI) is PaneState.IDLE


@pytest.mark.parametrize("above", [f"── ↑ 3 more {'─' * 88}\n", f"{RULE}\n"])
def test_a_tall_draft_whose_drawn_rows_are_blank_is_not_an_empty_box(above: str) -> None:
    """The rest of the draft is out of sight, and a message would be sent joined to it."""
    below = RULE if "more" in above else f"── ↓ 3 more {'─' * 88}"
    shown = f"{above}\n\n\n{below}\n{FOOT}"
    assert classify(shown, PI) is PaneState.COMPOSING
    assert enter_refusal(shown, PI, "") is PromptReason.DRAFT_NOT_SEEN


def test_a_command_runs_with_an_extension_s_rows_under_the_box() -> None:
    shown = screen("idle_widget_below").replace(f"{RULE}\n\n{RULE}", f"{RULE}\n/session\n{RULE}")
    assert enter_refusal(shown, PI, "/session") is None
    listed = shown.replace(" Plan: 2 of 5 done", "→ session        Show the session")
    assert enter_refusal(listed, PI, "/session") is PromptReason.MENU


def test_a_draft_that_ends_in_a_line_of_its_own_is_never_taken_for_an_empty_box() -> None:
    shown = f"{RULE}\nabove\n{'─' * 30}\n{RULE}\n{FOOT}"
    assert classify(shown, PI) is PaneState.COMPOSING


@pytest.mark.parametrize("word", ["Reticulating", "Working hard on it"])
def test_an_extension_s_own_word_for_the_work_is_busy(word: str) -> None:
    shown = f"── ⠧ {word} {'─' * 60}\n\n{RULE}\n{FOOT}"
    assert classify(shown, PI) is PaneState.BUSY
