"""Where Claude's rate-limit windows are read from: the words, and the cycle a press walks.

The fourth row on Settings and the first whose subject is neither a provider's behaviour nor
this terminal's appearance. It decides whether the service reads the owner's Claude credential
and makes an outbound call, which is why DEC-088 puts the value in `config.toml` -- the
operator's file -- rather than beside the theme in the preference file.

The words live here for DEC-007's reason: the bot renders this row too, and a second table that
happened to agree would be free to stop agreeing. The *values* are restated here rather than
imported from `config`, because `application/` may not import the package root -- so the one
thing this file must not be allowed to do is drift from the config's closed set, and that is
pinned directly rather than trusted.
"""

from __future__ import annotations

import pytest

from remote_agents.application.limits_source import (
    LIMITS_SOURCE_LABELS,
    LIMITS_SOURCE_TITLE,
    next_limits_source,
)


def test_the_limits_source_words_cover_exactly_the_config_s_closed_set() -> None:
    """`application/` may not import `config`, so the two sets are pinned equal here rather
    than shared. A value the config accepts and this table has no word for is a row that
    renders a KeyError on the host that chose it."""
    from remote_agents.config import CLAUDE_LIMITS_SOURCES

    assert set(LIMITS_SOURCE_LABELS) == set(CLAUDE_LIMITS_SOURCES)


def test_the_limits_source_default_is_the_hop_which_grants_nothing_new() -> None:
    from remote_agents.config import DEFAULT_CLAUDE_LIMITS_SOURCE

    assert DEFAULT_CLAUDE_LIMITS_SOURCE in LIMITS_SOURCE_LABELS
    assert LIMITS_SOURCE_LABELS[DEFAULT_CLAUDE_LIMITS_SOURCE] == "status line"


def test_the_limits_source_row_says_what_the_api_option_costs() -> None:
    """The one row on this screen whose *on* state does something the owner cannot see: it
    reads a credential and calls out. The label says so, because a row reading `usage API`
    alone would make that an invisible consequence of a keypress."""
    said = LIMITS_SOURCE_LABELS["usage-api"]

    assert "usage API" in said
    assert "credential" in said
    assert "Anthropic" in said


def test_one_press_reaches_the_other_limits_source_and_a_second_returns() -> None:
    assert next_limits_source("status-line") == "usage-api"
    assert next_limits_source("usage-api") == "status-line"


def test_advancing_from_a_limits_source_this_build_does_not_know_lands_on_the_default() -> None:
    """Total like `read_claude_limits_source`, and answering what that reader answers: a
    `config.toml` written by a later version reads as the default, so a press from that state
    must not be the one place the unknown value survives."""
    from remote_agents.config import DEFAULT_CLAUDE_LIMITS_SOURCE

    assert next_limits_source("carrier-pigeon") == DEFAULT_CLAUDE_LIMITS_SOURCE
    assert next_limits_source("") == DEFAULT_CLAUDE_LIMITS_SOURCE


def test_the_limits_source_title_names_the_provider_it_is_about() -> None:
    """Settings carries two Claude rows and a Codex one; a bare "Limits" would name none."""
    assert "Claude" in LIMITS_SOURCE_TITLE


@pytest.mark.parametrize("value", ["status-line", "usage-api"])
def test_every_limits_source_has_a_word_and_no_two_share_one(value: str) -> None:
    assert LIMITS_SOURCE_LABELS[value]
    assert len(set(LIMITS_SOURCE_LABELS.values())) == len(LIMITS_SOURCE_LABELS)


def _declared_limits_sources() -> dict[str, object]:
    from remote_agents.adapters.agents.registry import provider_descriptors

    return {str(d.profile_id): d.limits_source for d in provider_descriptors()}


def test_each_vertical_declares_today_s_words_for_its_limits_switch() -> None:
    """ARCH-10, until Task 3.4 removes the constants here: each vertical's declared switch
    says, word for word, what this module says today. Red if a label, title, cycle or
    question drifts while both copies exist."""
    from remote_agents.application import limits_source as words

    declared = _declared_limits_sources()
    assert declared["codex"] is None
    claude, cursor, opencode = declared["claude"], declared["cursor-agent"], declared["opencode"]

    assert (claude.title, dict(claude.labels), claude.cycle) == (
        words.LIMITS_SOURCE_TITLE,
        words.LIMITS_SOURCE_LABELS,
        words._CYCLE,  # noqa: SLF001
    )
    assert (claude.confirm_value, claude.confirm_question, claude.confirm_label) == (None,) * 3
    assert (claude.config_key, claude.default) == ("claude_limits_source", "status-line")

    assert (cursor.title, dict(cursor.labels), cursor.cycle) == (
        words.CURSOR_LIMITS_SOURCE_TITLE,
        words.CURSOR_LIMITS_SOURCE_LABELS,
        words._CURSOR_CYCLE,  # noqa: SLF001
    )
    assert (cursor.confirm_value, cursor.confirm_question, cursor.confirm_label) == (
        words.CURSOR_LIMITS_ON,
        words.CURSOR_LIMITS_CONFIRM_QUESTION,
        words.CURSOR_LIMITS_CONFIRM_LABEL,
    )
    assert (cursor.config_key, cursor.default) == ("cursor_limits_source", "off")

    assert (opencode.title, dict(opencode.labels), opencode.cycle) == (
        words.OPENCODE_LIMITS_SOURCE_TITLE,
        words.OPENCODE_LIMITS_SOURCE_LABELS,
        words._OPENCODE_CYCLE,  # noqa: SLF001
    )
    assert (opencode.confirm_value, opencode.confirm_question, opencode.confirm_label) == (
        words.OPENCODE_LIMITS_ON,
        words.OPENCODE_LIMITS_CONFIRM_QUESTION,
        words.OPENCODE_LIMITS_CONFIRM_LABEL,
    )
    assert (opencode.config_key, opencode.default) == ("opencode_limits_source", "off")


def test_each_declared_config_key_and_default_is_the_config_s() -> None:
    """The spec restates the config's key and default; pinned against `config` itself."""
    from remote_agents import config

    declared = _declared_limits_sources()
    assert declared["claude"].default == config.DEFAULT_CLAUDE_LIMITS_SOURCE
    assert declared["cursor-agent"].default == config.DEFAULT_CURSOR_LIMITS_SOURCE
    assert declared["opencode"].default == config.DEFAULT_OPENCODE_LIMITS_SOURCE
    assert set(declared["claude"].cycle) == set(config.CLAUDE_LIMITS_SOURCES)
    assert set(declared["cursor-agent"].cycle) == set(config.CURSOR_LIMITS_SOURCES)
    assert set(declared["opencode"].cycle) == set(config.OPENCODE_LIMITS_SOURCES)
