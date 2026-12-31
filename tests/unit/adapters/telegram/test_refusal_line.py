"""A refusal that is only a sentence is a result too: a mark and a bold first sentence."""

from __future__ import annotations

import pytest

from remote_agents.adapters.telegram.grammar import refused
from remote_agents.adapters.telegram.inspection import inspect_capture, inspection_text


@pytest.mark.parametrize(
    ("words", "line"),
    (
        ("No projects found. Try another name.", "<b>No projects found.</b> Try another name."),
        ("Use a name of up to 40 characters.", "<b>Use a name of up to 40 characters.</b>"),
        # The stop of a list of characters does not end a sentence.
        ("Uses letters and . _ : / - only.", "<b>Uses letters and . _ : / - only.</b>"),
        ("Not <b> here", "<b>Not &lt;b&gt; here</b>"),
    ),
)
def test_the_first_sentence_is_the_bold_one(words, line) -> None:
    assert refused(words) == f"⚠️ {line}"


def test_no_words_are_no_line() -> None:
    assert refused("") == ""


def test_a_capture_is_headed_by_its_session_and_only_the_capture_is_drawn_as_output() -> None:
    heading = "📄 <b>Inspect</b> · #7 a&amp;b\n"
    assert inspection_text("#7 a&b", inspect_capture(b"ready")) == f"{heading}<pre>ready</pre>"
    long = inspect_capture(b"x" * 30, telegram_limit=20)
    assert inspection_text("#7 a&b", long) == f"{heading}Output is attached as UTF-8 text."
