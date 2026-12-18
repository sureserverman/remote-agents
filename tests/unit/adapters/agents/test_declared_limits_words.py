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

from remote_agents.application.provider_settings import next_choice

#: What v0.84.2 drew, copied from `git show v0.84.2:src/remote_agents/application/limits_source.py`.
_V0842 = {
    "claude": {
        "title": "Claude limits source",
        "labels": {
            "status-line": "status line",
            "usage-api": "usage API (reads your Claude credential, calls Anthropic)",
        },
        "cycle": ("status-line", "usage-api"),
        "confirm": (None, None, None),
        "config": ("claude_limits_source", "status-line"),
    },
    "cursor-agent": {
        "title": "Cursor limits",
        "labels": {"off": "off", "usage-api": "on (reads your Cursor login, calls Cursor)"},
        "cycle": ("off", "usage-api"),
        "confirm": (
            "usage-api",
            "Turn on Cursor limits?\n"
            "This service will read the login token the Cursor CLI keeps on this machine and "
            "send it to Cursor's server to ask for your usage, at most once a minute from each "
            "surface. It never changes or refreshes that token. Once that login is unusable, "
            "it runs `cursor-agent --version`, and if that is Grok, `cursor-agent usage "
            "--json`, which uses and may renew Grok's own login. Nothing is read or sent while "
            "this is off.",
            "Yes, turn on Cursor limits",
        ),
        "config": ("cursor_limits_source", "off"),
    },
    "opencode": {
        "title": "OpenCode limits",
        "labels": {
            "off": "off",
            "usage-api": "on (unqualified: no measured sample; limits stay withheld)",
        },
        "cycle": ("off", "usage-api"),
        "confirm": (
            "usage-api",
            "Turn on OpenCode limits?\n"
            "The OpenCode metered shape has no authorized measured sample yet, so readings "
            "remain unqualified and are withheld from normal decisions. Once qualified, this "
            "service would ask the running OpenCode shared service for your OpenCode Go "
            "allowance and Console budgets, at most once a minute from each surface. That "
            "OpenCode service uses the Console workspace login it already holds and contacts "
            "opencode.ai. This service never reads or copies that login, never starts the "
            "shared service, and changes no OpenCode setting. Nothing is read or sent while "
            "this is off.",
            "Yes, turn on OpenCode limits",
        ),
        "config": ("opencode_limits_source", "off"),
    },
}


def _declared() -> dict[str, object]:
    from remote_agents.adapters.agents.registry import provider_descriptors

    return {str(d.profile_id): d.limits_source for d in provider_descriptors()}


def test_the_switches_declared_are_the_three_v0842_had() -> None:
    declared = {profile for profile, spec in _declared().items() if spec is not None}
    assert declared == set(_V0842)


@pytest.mark.parametrize("profile", list(_V0842))
def test_each_vertical_declares_the_words_v0842_showed(profile: str) -> None:
    """Red if a title, label, cycle, question or config key drifts from what the owner saw."""
    spec, was = _declared()[profile], _V0842[profile]

    assert spec.title == was["title"]
    assert dict(spec.labels) == was["labels"]
    assert spec.cycle == was["cycle"]
    assert (spec.confirm_value, spec.confirm_question, spec.confirm_label) == was["confirm"]
    assert (spec.config_key, spec.default) == was["config"]


def test_each_declared_config_key_and_default_is_the_config_s() -> None:
    """The spec restates the config's key and default; pinned against `config` itself."""
    from remote_agents import config

    declared = _declared()
    assert declared["claude"].default == config.DEFAULT_CLAUDE_LIMITS_SOURCE
    assert declared["cursor-agent"].default == config.DEFAULT_CURSOR_LIMITS_SOURCE
    assert declared["opencode"].default == config.DEFAULT_OPENCODE_LIMITS_SOURCE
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
def test_one_press_reaches_the_other_value_and_a_second_returns(profile: str) -> None:
    first, second = _declared()[profile].cycle
    assert next_choice(_declared()[profile].cycle, first) == second
    assert next_choice(_declared()[profile].cycle, second) == first


@pytest.mark.parametrize("profile", list(_V0842))
def test_advancing_from_an_unknown_value_lands_on_the_default(profile: str) -> None:
    """Total like the config readers: a `config.toml` written by a later version reads as the
    default, so a press from that state must not be the one place the unknown value survives."""
    spec = _declared()[profile]

    assert next_choice(spec.cycle, "carrier-pigeon") == spec.default
    assert next_choice(spec.cycle, "") == spec.default
