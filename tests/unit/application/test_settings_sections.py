"""The one list of Settings sections both surfaces draw (ARCH-07)."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace

import pytest
from backends import SessionUseCaseDouble, backend_for

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.application.settings_sections import (
    SettingKind,
    settings_sections,
)

OWNER, CHAT = 7, 11

#: One wired capability for each section the bot draws, by the field of `Backend` it is.
_ONE_EACH = {
    "Remote Control": {"host_pairing": object()},
    "Launch permissions": {"permission_presets": object()},
    "Usage limits": {"early_reset_notice": object()},
    "Recovery": {"auto_rollover": object()},
}
_WIRED = {field: port for fields in _ONE_EACH.values() for field, port in fields.items()}


def _backend(**fields: object):
    return replace(backend_for(sessions=SessionUseCaseDouble()), **fields)


def _section(title: str, **fields: object):
    return next(s for s in settings_sections(_backend(**fields)) if s.title == title)


def test_the_five_sections_are_in_one_order() -> None:
    assert [section.title for section in settings_sections(_backend())] == [
        "Remote Control",
        "Launch permissions",
        "Usage limits",
        "Recovery",
        "This terminal",
    ]


def test_every_kind_of_row_is_in_exactly_one_section() -> None:
    held = Counter(kind for section in settings_sections(_backend()) for kind in section.rows)
    assert held == Counter(SettingKind)


def test_the_early_reset_notice_is_a_usage_limits_row() -> None:
    assert SettingKind.EARLY_RESET in _section("Usage limits").rows
    assert SettingKind.EARLY_RESET not in _section("Recovery").rows


def test_no_section_and_no_kind_names_an_agent() -> None:
    words = " ".join(
        [str(kind) for kind in SettingKind]
        + [f"{section.key} {section.title}" for section in settings_sections(_backend())]
    )
    for descriptor in provider_descriptors():
        for name in (str(descriptor.profile_id), descriptor.name):
            assert not re.search(rf"\b{re.escape(name)}\b", words, re.IGNORECASE), name


@pytest.mark.parametrize("title", list(_ONE_EACH))
def test_a_section_is_wired_by_any_one_of_its_settings(title: str) -> None:
    assert not _section(title).wired
    assert _section(title, **_ONE_EACH[title]).wired


def test_only_this_terminal_is_the_console_s_alone_and_it_is_always_there() -> None:
    alone = [section for section in settings_sections(_backend()) if section.console_only]
    assert [(section.title, section.wired) for section in alone] == [("This terminal", True)]


def _root(**fields: object):
    bot = build_private_bot(OWNER, CHAT, backend=_backend(**fields))
    screen = bot.settings.root()
    drawn = []
    for row in screen.keyboard:
        (button,) = row
        state = bot.callbacks.reread(button.callback_data, owner_id=OWNER, chat_id=CHAT)
        drawn.append((unmarked(button.text).strip(), state.action, state.entity_id))
    return screen.text, drawn


def test_the_bot_draws_the_four_shared_sections_with_the_strings_it_minted_before() -> None:
    """A Settings message already on the phone answers by these strings, so none may change."""
    _text, drawn = _root(**_WIRED)
    assert drawn == [
        ("Remote Control", "settings.section", "remote"),
        ("Launch permissions", "settings.permissions.open", "default"),
        ("Usage limits", "settings.section", "limits"),
        ("Recovery", "settings.section", "recovery"),
    ]


def test_the_bot_says_which_sections_have_nothing_wired() -> None:
    text, drawn = _root()
    assert drawn == []
    for title in _ONE_EACH:
        assert f"{title} is unavailable." in text
    assert "This terminal" not in text
