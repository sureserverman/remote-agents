"""One mark for each action, one keyboard grammar, and an agent's icon in both its forms."""

from __future__ import annotations

import unicodedata

import pytest

from remote_agents.adapters.telegram.labels import MARKS, AgentIcons, button, marked, unmarked
from remote_agents.adapters.telegram.navigation import (
    DESTINATIONS,
    back_label,
    destination_of,
    navigation_keyboard,
    paging_row,
    paired_rows,
)
from remote_agents.adapters.telegram.presenters import Button, uniform_keyboard
from remote_agents.adapters.telegram.screen import inline_button

#: The marks Unicode draws as text unless U+FE0F asks for the emoji.
_NEEDS_SELECTOR = "⏹⏸🛡🗜🗂🗑✉✏⚙⌨▶♾♻↩⚠"


@pytest.mark.parametrize("action", sorted(MARKS))
def test_a_mark_comes_off_the_button_it_was_put_on(action: str) -> None:
    assert unmarked(marked(action, "Some words here")) == "Some words here"
    assert unmarked("Some words here") == "Some words here"


@pytest.mark.parametrize("action", sorted(MARKS))
def test_every_emoji_mark_is_written_fully_qualified(action: str) -> None:
    glyph = MARKS[action].glyph
    assert (glyph[0] in _NEEDS_SELECTOR) == glyph.endswith("\ufe0f"), unicodedata.name(glyph[0])


def test_a_colour_is_always_beside_a_mark_and_one_of_telegrams_three() -> None:
    for mark in MARKS.values():
        assert mark.glyph
        assert mark.style in {None, "primary", "success", "danger"}


def test_the_style_and_the_icon_reach_telegram_and_survive_the_padding() -> None:
    drawn = (Button("Go", "c1_go", style="danger", icon="5368324170671202286"),)
    (row,) = uniform_keyboard((drawn,))
    sent = inline_button(row[0])
    assert (sent.style, sent.icon_custom_emoji_id) == ("danger", "5368324170671202286")
    assert sent.callback_data == "c1_go"
    assert inline_button(button("session.trust", "Trust", "c1_t")).style == "success"


def test_a_keyboard_label_opens_its_screen_marked_or_bare() -> None:
    labels = [key.text for row in navigation_keyboard().keyboard for key in row]
    assert [destination_of(label) for label in labels] == list(DESTINATIONS)
    assert [destination_of(name) for name in DESTINATIONS] == list(DESTINATIONS)
    assert destination_of("📄 Sessions") is None
    assert destination_of("Sessions please") is None


def test_paging_shares_one_row_and_draws_only_the_pages_there_are() -> None:
    both = paging_row("c1_p", "c1_n")
    assert [[b.text for b in row] for row in both] == [["‹ Prev", "Next ›"]]
    assert [[b.text for b in row] for row in paging_row(None, "c1_n")] == [["Next ›"]]
    assert paging_row(None, None) == ()
    assert back_label("Sessions") == "‹ Sessions"


def test_a_long_label_takes_a_row_of_its_own_and_the_order_holds() -> None:
    short, long = "x" * 22, "y" * 23
    rows = paired_rows(Button(text, "c1_x") for text in ("a", "b", "c", long, short, "d", "e"))
    assert [[b.text for b in row] for row in rows] == [
        ["a", "b"],
        ["c"],
        [long],
        [short, "d"],
        ["e"],
    ]


def test_an_agents_icon_is_its_glyph_until_a_custom_emoji_is_configured() -> None:
    icons = AgentIcons({"claude": "✳️", "codex": "🔷"}, {"codex": "5368324170671202286"})
    assert icons.text("claude") == "✳️ "
    assert icons.button("claude", "#7", "c1_x") == Button("✳️ #7", "c1_x")
    assert icons.text("codex") == '<tg-emoji emoji-id="5368324170671202286">🔷</tg-emoji> '
    assert icons.button("codex", "#7", "c1_x") == Button("#7", "c1_x", icon="5368324170671202286")
    assert icons.text("unknown") == ""
    assert icons.button("unknown", "#7", "c1_x") == Button("#7", "c1_x")
