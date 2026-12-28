"""What may be approved from a surface: only text the owner sees, all of it, in its own order."""

from __future__ import annotations

import pytest

from remote_agents.application.ask_text import whole_request


@pytest.mark.parametrize(
    "text",
    (
        "cp a b",
        "line one\nline two",
        "a \\\n b\\ c",
        "a  \n b",
        "echo '\u00e9\u00df \u65e5\u672c \u0416'",
        "touch \U0001f600",
    ),
)
def test_text_that_is_seen_as_it_is_can_be_approved(text) -> None:
    assert whole_request((text,), 100) == text


@pytest.mark.parametrize(
    "text",
    (
        "cp \u05d0\u05d1\u05d0 \u05d2\u05de\u05dc",  # drawn with its two names swapped
        "mv \u0627 \u0628",
        "rm x\u3164",
        "rm x\u2800y",
        "rm x\U0001d159y",
        "rm x\U00013441y",
        "rm x\ufe0f",
        "rm x\u115f",
        "rm x\u202ey",
        "rm x\u200b",
        "rm x\u00a0y",
        "rm\tx",
        "a\x1b[2Jb",
        # `rm` is a command of its own here, and a word of `echo` without the space.
        "echo \\ \nrm -r x",
        "echo \\  \n\nrm -r x",
        "echo \\ ",
    ),
    ids=ascii,
)
def test_text_that_is_not_seen_as_it_is_cannot(text) -> None:
    assert whole_request((text,), 100) is None


def test_a_helpers_question_says_who_asks_and_the_stated_wait() -> None:
    from remote_agents.application.ask_text import HELPER_ASK_NOTE

    assert "helper agent" in HELPER_ASK_NOTE.lower()
    assert "30 seconds" in HELPER_ASK_NOTE


def test_a_helpers_wait_over_says_the_question_is_in_the_pane() -> None:
    from remote_agents.application.ask_text import HELPER_IN_THE_PANE

    assert "question is in the pane" in HELPER_IN_THE_PANE
