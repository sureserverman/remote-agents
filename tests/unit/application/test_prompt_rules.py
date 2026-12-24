"""The one pre-paste refusal rule, asked by the terminal's send and by a schedule's save."""

from __future__ import annotations

import pytest

from remote_agents.application.ask_text import _UNSEEN
from remote_agents.ports.prompt_rules import pre_paste_refusal, prompt_text
from remote_agents.ports.provider_descriptor import ComposerScreen
from remote_agents.ports.terminal import PromptReason

_WITH_MENU = ComposerScreen(composer=r"(?P<draft>.*)\Z", command_menu=r"(?P<first>\S+)")
_NO_MENU = ComposerScreen(composer=r"(?P<draft>.*)\Z")


@pytest.mark.parametrize("text", ["", "   ", "\n\t\n", "\u200b"])
def test_an_empty_message_is_refused(text: str) -> None:
    assert pre_paste_refusal(text, _WITH_MENU) is PromptReason.EMPTY


@pytest.mark.parametrize("text", ["!rm -rf build", "  !ls", "\u200b!rm -rf build"])
def test_a_leading_bang_is_refused_as_shell(text: str) -> None:
    assert pre_paste_refusal(text, _WITH_MENU) is PromptReason.SHELL


def test_a_slash_command_is_refused_where_the_menu_cannot_be_read() -> None:
    assert pre_paste_refusal("/review", _NO_MENU) is PromptReason.MENU
    assert pre_paste_refusal("\ufeff/logout", _NO_MENU) is PromptReason.MENU


def test_a_slash_command_is_allowed_where_the_menu_can_be_read() -> None:
    assert pre_paste_refusal("/review", _WITH_MENU) is None


def test_an_agent_without_a_composer_is_refused() -> None:
    assert pre_paste_refusal("hello", None) is PromptReason.NO_COMPOSER


def test_the_text_checks_come_before_the_composer_check() -> None:
    # The terminal refuses an empty or shell message before it looks at the pane at all, so
    # the order is part of the rule.
    assert pre_paste_refusal("", None) is PromptReason.EMPTY
    assert pre_paste_refusal("!ls", None) is PromptReason.SHELL


def test_ordinary_text_is_allowed() -> None:
    assert pre_paste_refusal("summarise the open PRs", _NO_MENU) is None
    assert pre_paste_refusal("a path like /etc is fine mid-text", _NO_MENU) is None


def test_the_rule_reads_the_text_the_send_would_paste() -> None:
    assert prompt_text("  one\r\ntwo  ") == "one\ntwo"


def test_a_tab_becomes_the_spaces_it_stands_for() -> None:
    """Taken out, it would join two words; pasted, it could act as a key."""
    assert prompt_text("name\tprice\nall:\n\tmake test") == "name    price\nall:\n    make test"
    assert prompt_text("one\x0btwo\x0cthree\x1ffour") == "one two three four"


_DRAWN_AS_NOTHING = [
    "\u00ad", "\u034f", "\u115f", "\u1160", "\u17b4", "\u180b", "\u180e", "\u180f", "\u200b",
    "\u202e", "\u2060", "\u2065", "\u2800", "\u3164", "\ufe0f", "\ufeff", "\uffa0", "\ufff0",
    "\U000e0001", "\U000e0100",
    "\U00016fe4", "\U0001d159", "\U00013441", "\U00013442",
]  # fmt: skip


@pytest.mark.parametrize("sign", _DRAWN_AS_NOTHING, ids=ascii)
def test_no_sign_drawn_as_nothing_hides_how_a_message_starts(sign: str) -> None:
    assert pre_paste_refusal(f"{sign} {sign}!ls", _WITH_MENU) is PromptReason.SHELL
    assert pre_paste_refusal(f"{sign}/quit", _NO_MENU) is PromptReason.MENU
    assert pre_paste_refusal(f" {sign}", _WITH_MENU) is PromptReason.EMPTY


def test_what_a_permission_question_calls_unseen_is_unseen_here_too() -> None:
    for sign in _UNSEEN:
        assert prompt_text(f"{sign}!ls") == "!ls", ascii(sign)


def test_a_sign_that_styles_the_one_before_it_stays_in_the_message() -> None:
    assert prompt_text("⚠\ufe0f ok ❤\ufe0f") == "⚠\ufe0f ok ❤\ufe0f"


def test_the_blanks_around_a_message_are_taken_off_and_those_inside_it_stay() -> None:
    assert prompt_text("\tmake test\n\tmake lint\n") == "make test\n    make lint"
