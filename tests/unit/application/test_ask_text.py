"""What may be approved from a surface: only text the owner sees, all of it, in its own order."""

from __future__ import annotations

import pytest

from remote_agents.application.ask_answers import shown_whole
from remote_agents.application.ask_text import MOST_TOUCHES, ask_words, whole_request
from remote_agents.ports.agent_control import PendingPermission, Touch, TouchKind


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


def _ask(*touches: Touch, why: tuple[str, ...] = ()) -> PendingPermission:
    return PendingPermission("r1", "File edit", why, (), "g1", touches=touches)


def test_a_command_is_worded_as_it_is() -> None:
    ask = PendingPermission("r1", "Command", ("in /work", "rm -rf build"), (), "g1")
    words = ask_words(ask)
    assert words is not None and words.whole
    assert words.text == shown_whole(ask) == "in /work\nrm -rf build"


def test_an_edit_names_each_file_and_what_becomes_of_it() -> None:
    ask = _ask(
        Touch(TouchKind.ADD, "new.py", added=3),
        Touch(TouchKind.ADD, "there.py", added=1, replaces=True),
        Touch(TouchKind.CHANGE, "src/a.py", added=2, removed=1),
        Touch(TouchKind.DELETE, "old.py", removed=9),
        Touch(TouchKind.MOVE, "b.py", moved_to="c.py"),
        Touch(TouchKind.MOVE, "d.py", moved_to="e.py", added=1, removed=1, replaces=True),
        Touch(TouchKind.CHANGE, "/etc/hosts", outside=True, added=1),
        why=("Reason: tidy up",),
    )
    assert shown_whole(ask) == (
        "Reason: tidy up\n"
        "New file (+3 -0): new.py\n"
        "New file, replaces the one there (+1 -0): there.py\n"
        "Change (+2 -1): src/a.py\n"
        "Delete (+0 -9): old.py\n"
        "Move (+0 -0): b.py\n"
        "    to: c.py\n"
        "Move, replaces the one there (+1 -1): d.py\n"
        "    to: e.py\n"
        "OUTSIDE THE PROJECT - Change (+1 -0): /etc/hosts"
    )


def test_a_long_edit_says_how_many_more_and_is_not_answered_from_here() -> None:
    files = [Touch(TouchKind.CHANGE, f"{n}.py") for n in range(MOST_TOUCHES + 5)]
    words = ask_words(_ask(*files))
    assert words is not None and not words.whole and shown_whole(_ask(*files)) is None
    lines = words.text.splitlines()
    assert len(lines) == MOST_TOUCHES + 1 and lines[-1] == "and 5 more"
    assert shown_whole(_ask(*files[:MOST_TOUCHES])) is not None


def test_a_file_outside_the_project_is_never_among_those_only_counted() -> None:
    files = [Touch(TouchKind.CHANGE, f"{n}.py") for n in range(MOST_TOUCHES + 5)]
    words = ask_words(_ask(*files, Touch(TouchKind.DELETE, "/etc/hosts", outside=True)))
    assert words is not None and "/etc/hosts" in words.text and "and 6 more" in words.text


def test_a_permissions_request_lists_each_and_how_long_it_lasts() -> None:
    ask = _ask(
        Touch(TouchKind.NETWORK),
        Touch(TouchKind.READ, "docs"),
        Touch(TouchKind.WRITE, "/srv/data", outside=True),
    )
    assert shown_whole(ask) == (
        "Use the network\n"
        "Read: docs\n"
        "OUTSIDE THE PROJECT - Write: /srv/data\n"
        "A folder means everything in it. Allowed until this turn ends."
    )


@pytest.mark.parametrize("kind", TouchKind)
def test_every_kind_of_touch_has_words(kind) -> None:
    words = ask_words(_ask(Touch(kind, "a", moved_to="b" if kind is TouchKind.MOVE else None)))
    assert words is not None and words.whole


@pytest.mark.parametrize(
    "path",
    ("a\nDelete: b", "a\u202eb", "a\u3164", "\u05d0\u05d1", "", " ", "a\x1b[2J", "a\udcff"),
    ids=ascii,
)
@pytest.mark.parametrize("where", ("path", "moved_to"))
def test_a_name_that_is_not_seen_as_it_is_is_not_approved(path, where) -> None:
    touch = Touch(TouchKind.MOVE, **({"path": "a", "moved_to": "b"} | {where: path}))
    assert ask_words(_ask(touch)) is None and shown_whole(_ask(touch)) is None


def test_a_name_too_long_for_a_message_is_not_approved() -> None:
    assert shown_whole(_ask(Touch(TouchKind.ADD, "x" * 1600))) is None


def test_a_name_with_markup_reaches_the_bot_escaped() -> None:
    from remote_agents.adapters.telegram.ask_notice import request_markup

    markup = request_markup(_ask(Touch(TouchKind.ADD, "<b>x</b>&.py")))
    assert markup is not None and "&lt;b&gt;x&lt;/b&gt;&amp;.py" in markup
    assert "<b>x" not in markup


def test_an_edit_of_long_names_shows_as_many_as_fit_and_counts_the_rest() -> None:
    files = [Touch(TouchKind.CHANGE, f"{'deep/' * 25}{n}.py") for n in range(15)]
    words = ask_words(_ask(*files))
    assert words is not None and not words.whole and len(words.text) <= 1500
    lines = words.text.splitlines()
    assert len(lines) > 5 and lines[-1] == f"and {15 - len(lines) + 1} more"


def test_a_file_outside_the_project_is_never_among_the_ones_only_counted() -> None:
    files = [Touch(TouchKind.CHANGE, f"{'deep/' * 25}{n}.py") for n in range(15)]
    outside = Touch(TouchKind.CHANGE, "/elsewhere/last.py", outside=True)
    words = ask_words(_ask(*files, outside))
    assert words is not None and not words.whole
    assert "OUTSIDE THE PROJECT" in words.text
