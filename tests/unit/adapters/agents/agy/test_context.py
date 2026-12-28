"""Antigravity's context reading, off the lower rule of its prompt box (`context.py`).

The figures below are what a person reads on each capture, not what the parser answers.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from remote_agents.adapters.agents.agy.context import divider_context
from remote_agents.adapters.tmux.composer import unstyled
from remote_agents.ports.agent_usage import ContextWindow

_CAPTURES = Path(__file__).parents[4] / "fixtures" / "panes" / "agy"
_MARK = re.compile(r" ctx \d+% ")


def _saved(name: str) -> str:
    return unstyled((_CAPTURES / f"{name}.txt").read_text(encoding="utf-8"))


def _marked(name: str, words: str) -> str:
    """A saved screen whose one mark says something else, on a rule of the same width."""
    screen, count = _MARK.subn(words, _saved(name))
    assert count == 1
    return screen


def _percent(screen: str) -> float | None:
    context = divider_context(screen)
    if context is None:
        return None
    assert context == ContextWindow(None, reported_percent=context.reported_percent)
    return context.reported_percent


READ = {
    "an idle box": {"idle": 0, "idle_50": 0, "idle_after_turn": 5, "idle_after_turn_50": 5}
    | {"idle_banner": 0, "idle_interrupted": 5, "idle_interrupted_50": 5, "exit_confirm_50": 0}
    | {"command_card_declined": 5, "edit_card_declined_50": 5},
    "a draft": {"draft": 0, "draft_50": 0, "draft_lines": 0, "draft_folded": 0, "shell_mode": 0}
    | {"draft_scrolled_39": 0, "draft_scrolled_80": 0, "draft_after_interrupt": 5},
    "a running turn": {"busy": 5, "busy_50": 0, "busy_command": 5, "busy_draft": 5}
    | {"busy_queued": 5, "busy_thinking": 5, "busy_exit_confirm": 0, "busy_command_draft": 5},
    "background work": {"background_running": 5, "background_running_50": 5}
    | {"subagent_card": 5, "draft_subagent": 5},
    "a list": {"menu": 0, "menu_50": 0, "menu_fuzzy": 0, "busy_menu": 5, "draft_file_list": 0},
}


@pytest.mark.parametrize("name", [name for group in READ.values() for name in group])
def test_each_saved_box_gives_its_percentage(name: str) -> None:
    (expected,) = [group[name] for group in READ.values() if name in group]
    assert _percent(_saved(name)) == expected
    for share in (7, 42, 100):
        assert _percent(_marked(name, f" ctx {share}% ")) == share


@pytest.mark.parametrize(
    "name",
    [
        "command_card",
        "command_card_50",
        "command_card_long",
        "edit_card",
        "edit_card_50",
        "create_card",
        "create_card_50",
        "question_card",
        "question_card_50",
        "dialog_trust",
        "dialog_trust_50",
        "dialog_trust_39",
        "dialog_trust_24",
    ],
)
def test_a_question_draws_no_mark(name: str) -> None:
    assert divider_context(_saved(name)) is None


@pytest.mark.parametrize("name", ["idle_after_turn", "idle_after_turn_50", "busy", "busy_50"])
@pytest.mark.parametrize("words", ["─" * 8, " ctx ", " ctx 4", " ctx 42", " ctx % ", " tokens 5% "])
def test_a_rule_with_no_whole_mark_gives_none(name: str, words: str) -> None:
    assert divider_context(_marked(name, words)) is None


@pytest.mark.parametrize("name", ["idle_after_turn", "idle_after_turn_50"])
def test_a_mark_cut_at_the_panes_edge_gives_none(name: str) -> None:
    whole = _marked(name, " ctx 42% ")
    for cut in (" ctx 42%", " ctx 42", " ctx 4", " ctx"):
        screen = re.sub(r" ctx 42% ─+", cut, whole)
        assert screen != whole
        assert divider_context(screen) is None, cut


def _in_the_answer(name: str, *rows: str) -> str:
    """The rows put into the last answer: straight above the box."""
    lines = _saved(name).split("\n")
    lower = max(index for index, line in enumerate(lines) if _MARK.search(line))
    upper = max(index for index in range(lower) if re.fullmatch(r"─{10,}\s*", lines[index]))
    return "\n".join([*lines[:upper], *rows, *lines[upper:]])


@pytest.mark.parametrize("name", ["idle_after_turn", "idle_after_turn_50"])
def test_the_mark_in_an_answer_is_not_read(name: str) -> None:
    rows = ("  it says ctx 42% ", "ctx 42%", "  ──── ctx 42% ──", " ctx 42% ──")
    for row in rows:
        assert _percent(_in_the_answer(name, row)) == 5, row
        bare = _MARK.sub("─" * 8, _saved(name))
        assert divider_context(bare.replace("\n", f"\n{row}\n", 1)) is None, row
        no_mark = _in_the_answer(name, "@@").replace(" ctx 5% ", "─" * 8).replace("@@", row)
        assert divider_context(no_mark) is None, row


@pytest.mark.parametrize("name", ["idle_after_turn", "idle_after_turn_50"])
def test_a_whole_box_drawn_in_an_answer_is_not_the_box(name: str) -> None:
    rule = "─" * 40
    box = (rule, "> hello", f"{'─' * 30} ctx 42% ──", "? for shortcuts      Gemini")
    assert _percent(_in_the_answer(name, *box)) == 5
    # A page or a card has taken the box's place, and the drawn one is all that is left.
    page = "\n".join(box) + "\n\nCommand\n" + rule + "\n\nRun this command?\n> 1. Yes\n  2. No\n"
    assert divider_context(page) is None


@pytest.mark.parametrize("name", ["idle_after_turn", "idle_after_turn_50"])
@pytest.mark.parametrize("share", ["101", "250", "1000", "99999999999999999999"])
def test_a_share_over_a_hundred_is_not_one(name: str, share: str) -> None:
    assert divider_context(_marked(name, f" ctx {share}% ")) is None


def _of_other_agents() -> list[Path]:
    fixtures = _CAPTURES.parents[1]
    return sorted(
        path
        for path in fixtures.rglob("*.txt")
        if not path.is_relative_to(_CAPTURES) and path.stem != "agy"
    )


def test_another_agents_screen_gives_none() -> None:
    others = _of_other_agents()
    assert len([path for path in others if "_50" in path.stem]) > 10 and len(others) > 50
    for path in others:
        assert divider_context(unstyled(path.read_text(encoding="utf-8"))) is None, path


@pytest.mark.parametrize("screen", ["", "\n\n", " ctx 5% ──", "─" * 50 + "\n> \n"])
def test_what_holds_no_box_gives_none(screen: str) -> None:
    assert divider_context(screen) is None


@pytest.mark.parametrize("name", ["draft", "draft_50", "busy_draft"])
def test_a_draft_of_several_paragraphs_hides_no_mark(name: str) -> None:
    lines = _saved(name).split("\n")
    lower = max(index for index, line in enumerate(lines) if _MARK.search(line))
    for empty in ("", "  "):
        screen = "\n".join([*lines[:lower], empty, "  a second", empty, empty, *lines[lower:]])
        assert _percent(screen) == _percent(_saved(name)) is not None
