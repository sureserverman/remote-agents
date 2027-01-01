"""Every capture of Antigravity 1.6.3, 1.6.4 and 1.6.7 reads as its own state
(`docs/acceptance-agy-screens.md`, `docs/acceptance-agy-remote-control.md`)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from remote_agents.adapters.agents.agy.ask_card import card_on
from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.composer import (
    PaneState,
    classify,
    composer_draft,
    enter_refusal,
    in_shell_mode,
)
from remote_agents.adapters.tmux.trust import classify_trust_capture, plan_trust_keys
from remote_agents.domain.trust import TrustState
from remote_agents.ports.prompt_rules import pre_paste_refusal
from remote_agents.ports.terminal import PromptReason

PANES = Path(__file__).parents[4] / "fixtures" / "panes" / "agy"
(AGY,) = [d for d in provider_descriptors() if str(d.profile_id) == "agy"]
NAMES = sorted(path.stem for path in PANES.glob("*.txt"))
#: By how a capture's name begins, the longest beginning first.
STATES = {
    "command_card_declined": PaneState.IDLE,
    "edit_card_declined": PaneState.IDLE,
    "background_running": PaneState.IDLE,
    "exit_confirm": PaneState.IDLE,
    # The main turn is over and its box takes a message; `Ctrl+K` is what answers the subagent.
    "subagent_card": PaneState.IDLE,
    "idle": PaneState.IDLE,
    "busy": PaneState.BUSY,
    "draft": PaneState.COMPOSING,
    "menu": PaneState.COMPOSING,
    "shell_mode": PaneState.COMPOSING,
    "command_card": PaneState.DIALOG,
    "create_card": PaneState.DIALOG,
    "edit_card": PaneState.DIALOG,
    "question_card": PaneState.DIALOG,
    "dialog": PaneState.DIALOG,
    "signed_out": PaneState.DIALOG,
    "remote_idle": PaneState.IDLE,
    "remote_busy": PaneState.BUSY,
}


def screen(name: str) -> str:
    return (PANES / f"{name}.txt").read_text(encoding="utf-8")


def state_of(name: str) -> PaneState:
    return STATES[max((each for each in STATES if name.startswith(each)), key=len)]


def test_the_main_states_were_captured_at_both_widths() -> None:
    for state in ("idle", "busy", "draft", "menu", "command_card", "edit_card", "dialog_trust"):
        assert {state, f"{state}_50"} <= set(NAMES), state


@pytest.mark.parametrize("name", NAMES)
def test_a_capture_reads_as_what_it_shows(name: str) -> None:
    assert classify(screen(name), AGY) is state_of(name)


#: A row of keys, styled or not: what stands before its first capital stays.
_KEYS = re.compile(r"(?m)^( {2,3}(?:\x1b\[[0-9;]*m)*(?:↑/↓|←/→|enter)|Keyboard: )(.*)$")


@pytest.mark.parametrize("name", [name for name in NAMES if _KEYS.search(screen(name))])
def test_a_row_of_keys_reads_the_same_in_lower_case(name: str) -> None:
    """1.6.7 writes `navigate` where 1.6.4 wrote `Navigate`."""
    lowered = _KEYS.sub(lambda row: row[1] + row[2].lower(), screen(name))
    assert classify(lowered, AGY) is state_of(name)
    assert (card_on(lowered) is None) is (card_on(screen(name)) is None)


@pytest.mark.parametrize(
    ("name", "words"),
    [
        ("command_card_v167_styled", "$ sleep 12"),
        ("edit_card_v167", "/tmp/a-throwaway-folder/of-one-drill/for-agy-v167/x/projec/there.txt"),
        ("question_card_v167", "Which one do you want?"),
    ],
)
def test_a_card_of_the_new_version_is_told_by_its_words(name: str, words: str) -> None:
    card = card_on(screen(name))
    assert card is not None and card.shows(words) and not card.shows("something else")


@pytest.mark.parametrize("name", ["busy_queued", "busy_queued_v167"])
def test_the_row_of_a_queued_message_says_busy_by_itself(name: str) -> None:
    """The spinner may be drawn between two frames."""
    shown = re.sub(r"(?m)^[⠀-⣿] .*$", "", screen(name))
    assert shown != screen(name) and classify(shown, AGY) is PaneState.BUSY


def test_the_trust_question_is_answered_in_either_spelling() -> None:
    assert AGY.trust_dialog is not None
    for name in ("dialog_trust", "dialog_trust_v167"):
        assert classify_trust_capture(screen(name), AGY.trust_dialog) is TrustState.AWAITING, name
        assert plan_trust_keys(screen(name), AGY.trust_dialog) is not None, name


@pytest.mark.parametrize("name", [name for name in NAMES if state_of(name) is PaneState.DIALOG])
def test_no_message_is_ever_submitted_onto_a_card(name: str) -> None:
    """A digit typed there answers it, so the message `4` would cancel a command."""
    assert enter_refusal(screen(name), AGY, "4") is PromptReason.DIALOG


@pytest.mark.parametrize(
    "name", ["dialog_hooks", "dialog_resume_50", "dialog_tasks", "dialog_usage"]
)
def test_a_page_under_an_empty_box_is_never_an_idle_prompt(name: str) -> None:
    """The box is still drawn, and what is typed goes to the page."""
    shown = screen(name)
    assert "\n>" in shown and classify(shown, AGY) is PaneState.DIALOG
    keys = ("Keyboard:", "tab Switch Tab", "↑/↓ Navigate", "↑/↓ Scroll")
    rows = [row for row in shown.splitlines() if not any(key in row for key in keys)]
    assert classify("\n".join(rows), AGY) is PaneState.UNKNOWN


@pytest.mark.parametrize("mode", ["accept_edits", "plan", "auto"])
@pytest.mark.parametrize("width", ["", "_50"])
def test_the_hint_of_a_mode_is_no_draft(mode: str, width: str) -> None:
    """Shift+Tab in the pane: the empty box then holds a sentence of Antigravity's own."""
    capture = screen(f"idle_{mode}{width}")
    assert " mode: " in capture

    assert composer_draft(capture, AGY) == ""


@pytest.mark.parametrize(
    "typed",
    [
        "Plan mode: research & plan only (shift+tab to cycle), then stop",
        "Plan mode: do this...",
        "Plan...",
        "Accept-edits mode",
    ],
)
def test_a_draft_that_begins_like_a_hint_is_a_draft(typed: str) -> None:
    hint = "Plan mode: research & plan only (shift+tab to cycle)"
    assert composer_draft(screen("idle_plan").replace(hint, typed), AGY) == typed


def test_a_card_without_its_row_of_keys_reads_unknown() -> None:
    rows = [row for row in screen("command_card").splitlines() if "↑/↓ Navigate" not in row]
    assert classify("\n".join(rows), AGY) is PaneState.UNKNOWN


def test_a_draft_is_read_as_typed() -> None:
    lines = "\n".join(f"line {number}" for number in range(1, 16))
    assert enter_refusal(screen("draft_lines"), AGY, lines) is None
    assert enter_refusal(screen("draft_lines"), AGY, lines[:-1]) is PromptReason.DRAFT_NOT_SEEN
    wrapped = "a draft that is long enough to be wrapped at the end of a narrow pane"
    assert enter_refusal(screen("draft_50"), AGY, wrapped) is None
    assert composer_draft(screen("draft_after_interrupt"), AGY) == "kept draft"
    assert composer_draft(screen("idle_after_turn"), AGY) == ""


def words(size: int) -> str:
    return " ".join(f"w{number:04}" for number in range(size // 6 + 1))[:size]


@pytest.mark.parametrize(
    ("name", "size"), [("draft_scrolled_80", 1000), ("draft_scrolled_39", 800)]
)
def test_a_draft_taller_than_its_box_is_submitted_by_the_end_it_shows(name: str, size: int) -> None:
    """Up to 1,000 characters are not folded, and a small pane shows the end of them alone."""
    shown = screen(name)
    assert " more lines\n" in shown and "w0000" not in shown
    assert enter_refusal(shown, AGY, words(size)) is None
    assert enter_refusal(shown, AGY, words(size) + " more") is PromptReason.DRAFT_NOT_SEEN
    unmarked = shown.replace(" more lines\n", " more words\n")
    assert enter_refusal(unmarked, AGY, words(size)) is PromptReason.DRAFT_NOT_SEEN


DRAFTS = json.loads((PANES.parents[1] / "agy_draft_rows.json").read_text(encoding="utf-8"))[
    "drafts"
]


@pytest.mark.parametrize("name", DRAFTS)
def test_a_draft_is_known_whole_and_by_its_end(name: str) -> None:
    text, rows, width = (DRAFTS[name][key] for key in ("text", "rows", "w"))
    rule = "─" * width
    under = [f"{rule[10:]} ctx 0% ──", " " * 20 + "Gemini"]
    assert enter_refusal("\n".join([rule, *rows, *under]), AGY, text) is None
    for cut in range(1, len(rows)):
        if "".join(rows[cut:]).strip():
            end = "\n".join([rule, f"> ↑ {cut} more lines", *rows[cut:], *under])
            assert enter_refusal(end, AGY, text) is None, cut


def test_a_message_goes_to_the_main_agent_while_a_subagent_s_question_waits() -> None:
    """Measured: `1` and `y` typed there stay in the box, and the question is not answered."""
    assert classify(screen("subagent_card"), AGY) is PaneState.IDLE
    assert "ctrl+k approve" in screen("draft_subagent")
    assert enter_refusal(screen("draft_subagent"), AGY, "hello1y") is None


@pytest.mark.parametrize("words", ["+60 lines", "3000 chars"])
def test_a_folded_paste_is_submitted(words: str) -> None:
    shown = screen("draft_folded").replace("+60 lines", words)
    assert enter_refusal(shown, AGY, "x\n" * 60) is None


def test_a_draft_in_shell_mode_is_told_from_a_message() -> None:
    assert in_shell_mode(screen("shell_mode"), AGY)
    assert enter_refusal(screen("shell_mode"), AGY, "ls") is PromptReason.DRAFT_NOT_SEEN
    empty = screen("shell_mode").replace("\n! ls", "\n!   ")
    assert classify(empty, AGY) is PaneState.COMPOSING
    assert not in_shell_mode(screen("draft"), AGY)


def test_a_command_runs_only_when_the_list_offers_exactly_it() -> None:
    assert AGY.composer is not None
    assert pre_paste_refusal("/model", AGY.composer) is None
    assert enter_refusal(screen("menu_pasted"), AGY, "/model") is None
    assert enter_refusal(screen("menu_fuzzy"), AGY, "/chlog") is PromptReason.MENU
    assert enter_refusal(screen("menu"), AGY, "/") is PromptReason.MENU
    assert enter_refusal(screen("menu_none"), AGY, "/nosuchcommand") is PromptReason.MENU


def test_a_command_with_arguments_runs_when_no_list_is_drawn() -> None:
    assert enter_refusal(screen("menu_arguments"), AGY, "/btw what is this") is None
    listed = screen("menu_none").replace("/nosuchcommand", "/btw what is this")
    assert enter_refusal(listed, AGY, "/btw what is this") is PromptReason.MENU


RULE = "─" * 100
CONTEXT = f"{'─' * 90} ctx 5% ──"
LAST = "? for shortcuts" + " " * 65 + "Gemini Helium · high"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Antigravity CLI is starting",
        f"{RULE}\n>\n{RULE}\n{LAST}",
        f">\n{CONTEXT}\n{LAST}",
        f"{RULE}\nwords\n{CONTEXT}\n{LAST}",
        f"{RULE}\n>\n{CONTEXT}\n" + "a page under the box\n" * 20 + LAST,
    ],
)
def test_a_screen_that_is_not_antigravity_s_box_reads_unknown(text: str) -> None:
    assert classify(text, AGY) is PaneState.UNKNOWN


@pytest.mark.parametrize(
    "quoted",
    [
        "  ⣟ Generating...",
        "  esc to cancel",
        "  ↑/↓ Navigate · tab Amend",
        "  Press up to edit queued messages",
        "  Run this command?\n  > 1. Yes, run command",
        "  press ctrl+d again to exit",
    ],
)
def test_what_an_answer_quotes_decides_nothing(quoted: str) -> None:
    assert classify(f"{quoted}\n{RULE}\n>\n{CONTEXT}\n{LAST}", AGY) is PaneState.IDLE


def test_the_question_of_a_second_quit_key_is_read_off_the_last_row_alone() -> None:
    assert AGY.composer is not None and AGY.composer.exit_confirm is not None
    asked = re.compile(AGY.composer.exit_confirm, re.MULTILINE)
    assert asked.search(screen("exit_confirm")) and asked.search(screen("exit_confirm_50"))
    assert asked.search(screen("busy_exit_confirm")), "in a running turn, over a queued message"
    assert not asked.search(f"press ctrl+d again to exit\n{RULE}\n>\n{CONTEXT}\n{LAST}")
    assert not asked.search(screen("idle"))
    assert AGY.composer.exit_ends_turn, "measured: the turn ends with the program"


def test_a_row_the_terminal_draws_wider_than_the_box_counts_is_left_in_the_box() -> None:
    """agy 1.6.3 counts `⚠️` as one cell and tmux draws two, so a full row of them spills over
    to the first column (measured at 39x24). `Enter` is for a draft that reads as the message."""
    rule = "─" * 39
    box = [rule, "> ⚠ ok ⚠ ok ⚠ ok ⚠ ok ⚠ ok ⚠ ok", "⚠ ok", f"{rule[10:]} ctx 0% ──"]
    capture = "\n".join([*box, " " * 19 + "Gemini Helium · high"])

    assert enter_refusal(capture, AGY, "⚠\ufe0f ok " * 7) is PromptReason.DRAFT_NOT_SEEN
    assert enter_refusal(capture.replace("\n⚠ ok", ""), AGY, "⚠\ufe0f ok " * 6) is None
