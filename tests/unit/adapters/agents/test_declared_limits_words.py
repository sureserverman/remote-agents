"""Each vertical's limits switch: the words it declares, and the cycle a press walks (ARCH-10).

The words were `application/limits_source.py`'s, a table both surfaces read (DEC-007's one
table), until each vertical declared its own switch on its descriptor and that module went
(Task 3.4). The rule survives the move: one table per switch, now the vertical's spec, read by
both Settings screens. What the owner sees must not change with it, so the words v0.84.2
showed are pinned here as literal text, not read back from the spec they check.

The values stay pinned against `config`'s closed sets: the spec restates them, because which
spellings the operator's file accepts is configuration knowledge (DEC-088).
"""

from __future__ import annotations

import pytest
from rich.cells import cell_len

from remote_agents.application.provider_settings import next_choice

#: What the owner sees since DEC-169 (2026-12-18). The words were v0.84.2's, copied from
#: `git show v0.84.2:src/remote_agents/application/limits_source.py`, until no switch asked
#: first: the questions went, and the two on labels took what they said -- the read, the call,
#: and for Cursor the Grok step (DEC-160) and for OpenCode the withheld state.
_V0842 = {
    "claude": {
        "title": "Claude limits source",
        "labels": {
            "status-line": "status line",
            "usage-api": "usage API (reads your Claude credential, calls Anthropic)",
        },
        # One line in the console's list since 0.97.0; the label stays whole beside it.
        "row": "Claude",
        "short": {"status-line": "status line", "usage-api": "usage API"},
        "cycle": ("status-line", "usage-api"),
        "config": ("claude_limits_source", "status-line"),
    },
    "cursor-agent": {
        # Renamed in 0.88.1: the program under `cursor-agent` is Grok, and every limits surface
        # says so. The labels still name Cursor's login and server, which is what they read.
        "title": "Grok limits",
        "labels": {
            "off": "off",
            "usage-api": "on (reads your Cursor login, calls Cursor; then Grok's usage command)",
        },
        # One line in the console's list since 0.97.0; the label stays whole beside it.
        "row": "Grok",
        "short": {"off": "off", "usage-api": "on"},
        "cycle": ("off", "usage-api"),
        "config": ("cursor_limits_source", "off"),
    },
    "opencode": {
        "title": "OpenCode limits",
        "labels": {
            "off": "off",
            "usage-api": (
                "on (reads the OpenCode service, which calls opencode.ai; unqualified, so withheld)"
            ),
        },
        # One line in the console's list since 0.97.0; the label stays whole beside it.
        "row": "OpenCode",
        "short": {"off": "off", "usage-api": "OpenCode service"},
        "cycle": ("off", "usage-api"),
        "config": ("opencode_limits_source", "off"),
    },
    # Added in 0.95.0 with the agent.
    "agy": {
        "title": "Antigravity limits",
        "labels": {
            "off": "off",
            "usage-command": "on (reads `agy usage`, which calls Google with your login)",
        },
        # One line in the console's list since 0.97.0; the label stays whole beside it.
        "row": "Antigravity",
        "short": {"off": "off", "usage-command": "usage command"},
        "cycle": ("off", "usage-command"),
        "config": ("agy_limits_source", "off"),
    },
}

#: The values a `[limits]` switch uses for "read an account and call out" -- the config's
#: closed sets document them so (`config.CLAUDE_LIMITS_SOURCES` and its siblings).
_OUTBOUND = frozenset({"usage-api", "usage-command"})


def _declared() -> dict[str, object]:
    from remote_agents.adapters.agents.registry import provider_descriptors

    return {str(d.profile_id): d.limits_source for d in provider_descriptors()}


def test_the_switches_declared_are_the_three_v0842_had_and_antigravitys() -> None:
    declared = {profile for profile, spec in _declared().items() if spec is not None}
    assert declared == set(_V0842)


@pytest.mark.parametrize("profile", list(_V0842))
def test_each_vertical_declares_the_words_v0842_showed(profile: str) -> None:
    """Red if a title, label, cycle or config key drifts from what the owner sees."""
    spec, was = _declared()[profile], _V0842[profile]

    assert spec.title == was["title"]
    assert dict(spec.labels) == was["labels"]
    assert spec.cycle == was["cycle"]
    assert (spec.config_key, spec.default) == was["config"]
    assert (spec.row, dict(spec.short)) == (was["row"], was["short"])


@pytest.mark.parametrize("profile", list(_V0842))
def test_a_row_and_each_of_its_words_fit_one_line(profile: str) -> None:
    """30 cells for the title and 24 for the value: the two columns of the console's list."""
    spec = _declared()[profile]
    assert 0 < cell_len(spec.row) <= 30
    assert set(spec.short) == set(spec.cycle)
    for value, word in spec.short.items():
        assert 0 < cell_len(word) <= 24, (value, word)
    assert len(set(spec.short.values())) == len(spec.short), "two values read the same"


@pytest.mark.parametrize("profile", list(_V0842))
def test_a_switch_with_more_than_one_source_names_the_source(profile: str) -> None:
    """A click acts at once, so "on" is enough only where there is one thing to turn on."""
    spec = _declared()[profile]
    sources = [value for value in spec.cycle if value != "off"]
    if len(sources) > 1:
        assert not {spec.short[value] for value in sources} & {"on", "off"}, dict(spec.short)


def test_each_declared_config_key_and_default_is_the_config_s() -> None:
    """The spec restates the config's key and default; pinned against `config` itself."""
    from remote_agents import config

    declared = _declared()
    assert declared["claude"].default == config.DEFAULT_CLAUDE_LIMITS_SOURCE
    assert declared["cursor-agent"].default == config.DEFAULT_CURSOR_LIMITS_SOURCE
    assert declared["opencode"].default == config.DEFAULT_OPENCODE_LIMITS_SOURCE
    assert declared["agy"].default == config.DEFAULT_AGY_LIMITS_SOURCE
    assert set(declared["agy"].cycle) == set(config.AGY_LIMITS_SOURCES)
    assert set(declared["claude"].cycle) == set(config.CLAUDE_LIMITS_SOURCES)
    assert set(declared["cursor-agent"].cycle) == set(config.CURSOR_LIMITS_SOURCES)
    assert set(declared["opencode"].cycle) == set(config.OPENCODE_LIMITS_SOURCES)


@pytest.mark.parametrize("profile", list(_V0842))
def test_every_value_has_a_word_and_no_two_share_one(profile: str) -> None:
    labels = _declared()[profile].labels
    assert all(labels[value] for value in _declared()[profile].cycle)
    assert len(set(labels.values())) == len(labels)


def test_the_claude_api_label_says_what_it_costs() -> None:
    """The one Claude value that does something the owner cannot see: it reads a credential
    and calls out, so the label says so."""
    said = _declared()["claude"].labels["usage-api"]

    assert "usage API" in said
    assert "credential" in said
    assert "Anthropic" in said


@pytest.mark.parametrize("profile", list(_V0842))
def test_each_press_reaches_the_next_value_and_the_last_returns_to_the_first(
    profile: str,
) -> None:
    cycle = _declared()[profile].cycle
    for here, there in zip(cycle, (*cycle[1:], cycle[0]), strict=True):
        assert next_choice(cycle, here) == there


#: Each provider account's name and what "on" says. Ollama Cloud was OpenCode's third value until
#: 0.98.0 (DEC-170), an account's switch since (DEC-200).
_ACCOUNTS = {
    "ollama-cloud": ("Ollama Cloud", "on (reads your stored Ollama Cloud key, calls ollama.com)"),
    "opencode-go": (
        "OpenCode Go",
        "on (reads your stored OpenCode Go key, calls opencode.ai, "
        "which does not document this call and may stop answering)",
    ),
    "openrouter": ("OpenRouter", "on (reads your stored OpenRouter key, calls openrouter.ai)"),
}


def _account_switches() -> dict[str, object]:
    from remote_agents.adapters.accounts.registry import account_descriptors

    return {str(account.id): account for account in account_descriptors()}


def test_the_words_of_every_provider_account_are_pinned() -> None:
    assert list(_account_switches()) == list(_ACCOUNTS)


@pytest.mark.parametrize("account", list(_ACCOUNTS))
def test_a_provider_accounts_words_say_what_on_reads_and_calls(account: str) -> None:
    declared, (name, on) = _account_switches()[account], _ACCOUNTS[account]
    spec = declared.switch

    assert (declared.name, spec.title, spec.row) == (name, f"{name} limits", name)
    assert dict(spec.labels) == {"off": "off", "on": on}
    assert "reads" in on and "calls" in on
    assert dict(spec.short) == {"off": "off", "on": "on"}
    assert (spec.cycle, spec.config_key, spec.default) == (("off", "on"), account, "off")


@pytest.mark.parametrize("profile", list(_V0842))
def test_advancing_from_an_unknown_value_lands_on_the_default(profile: str) -> None:
    """Total like the config readers: a `config.toml` written by a later version reads as the
    default, so a press from that state must not be the one place the unknown value survives."""
    spec = _declared()[profile]

    assert next_choice(spec.cycle, "carrier-pigeon") == spec.default
    assert next_choice(spec.cycle, "") == spec.default


@pytest.mark.parametrize("profile", list(_V0842))
def test_a_value_that_reads_a_login_or_calls_out_says_so_in_its_label(profile: str) -> None:
    """No switch asks first (DEC-169), so the label is where the owner learns, before the
    press, what the value reads and where it calls. Read off every declared spec, so a new
    switch whose outbound value is labelled "on" alone fails here."""
    spec = _declared()[profile]

    for value in spec.cycle:
        label = spec.labels[value]
        if value in _OUTBOUND:
            assert "reads" in label, f"{spec.title} {value!r} names no read: {label!r}"
            assert "calls" in label, f"{spec.title} {value!r} names no call: {label!r}"
        else:
            assert "reads" not in label and "calls" not in label, label


def test_cursor_s_on_label_names_the_grok_step() -> None:
    """DEC-160 as amended by DEC-169: once the Cursor login is unusable, the service runs
    Grok's own `usage` command, and the label says so before the press."""
    assert "Grok" in _declared()["cursor-agent"].labels["usage-api"]
