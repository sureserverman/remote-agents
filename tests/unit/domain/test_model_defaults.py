"""The rule for an owner-typed model name, and each agent's declared effort levels."""

from __future__ import annotations

import pytest

from remote_agents.domain.model_defaults import (
    MODEL_NAME_RULE,
    OWN_DEFAULT,
    ModelDefaultError,
    ModelDefaultWay,
    validate_model_name,
)
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import ModelDefaults, ProfileError

CLAUDE = ProfileId("claude")
CODEX = ProfileId("codex")


@pytest.mark.parametrize(
    "value",
    (
        "claude-opus-4",
        "provider/model:tag",
        "a.b_c-d",
        "A1",
        "x" * 100,
    ),
)
def test_a_model_name_with_the_allowed_characters_is_accepted(value: str) -> None:
    assert validate_model_name(value) == value


@pytest.mark.parametrize(
    "value",
    (
        "-opus",
        "--model",
        "has space",
        "has\ttab",
        'has"quote',
        "has'single",
        "has\nnewline",
        "x" * 101,
        "",
        "naïve",
    ),
)
def test_a_model_name_outside_the_rule_is_refused_with_the_rule(value: str) -> None:
    with pytest.raises(ModelDefaultError) as raised:
        validate_model_name(value)
    assert str(raised.value) == MODEL_NAME_RULE


def test_the_model_name_rule_is_one_sentence() -> None:
    assert MODEL_NAME_RULE.endswith(".")
    assert MODEL_NAME_RULE.count(".") == 2  # the allowed full stop and the closing one
    assert "100" in MODEL_NAME_RULE
    assert "does not start with -" in MODEL_NAME_RULE
    assert "letters, digits" in MODEL_NAME_RULE
    assert ". _ : / -" in MODEL_NAME_RULE


def test_an_effort_is_accepted_only_when_the_agent_declares_that_level() -> None:
    declared = ModelDefaults(CLAUDE, ModelDefaultWay.LAUNCH, ("low", "high"))
    assert declared.validate_effort("high") == "high"
    with pytest.raises(ModelDefaultError):
        declared.validate_effort("max")


def test_launch_arguments_carry_model_then_effort_as_their_own_arguments() -> None:
    declared = ModelDefaults(CLAUDE, ModelDefaultWay.LAUNCH, ("low", "high"))
    assert declared.launch_arguments("model-x", "high") == (
        "--model",
        "model-x",
        "--effort",
        "high",
    )
    assert declared.launch_arguments("model-x", None) == ("--model", "model-x")
    assert declared.launch_arguments(None, "high") == ("--effort", "high")


def test_the_agents_own_default_adds_nothing_to_a_launch() -> None:
    declared = ModelDefaults(CLAUDE, ModelDefaultWay.LAUNCH, ("low", "high"))
    assert OWN_DEFAULT == "own"
    assert declared.launch_arguments(OWN_DEFAULT, OWN_DEFAULT) == ()
    assert declared.launch_arguments(None, None) == ()


def test_a_launch_never_passes_a_model_or_effort_outside_the_rule() -> None:
    declared = ModelDefaults(CLAUDE, ModelDefaultWay.LAUNCH, ("low", "high"))
    with pytest.raises(ModelDefaultError):
        declared.launch_arguments("has space", None)
    with pytest.raises(ModelDefaultError):
        declared.launch_arguments("-leading", None)
    with pytest.raises(ModelDefaultError):
        declared.launch_arguments(None, "max")


def test_an_agent_told_after_launch_adds_no_launch_words() -> None:
    declared = ModelDefaults(CODEX, ModelDefaultWay.AFTER_LAUNCH, ())
    assert declared.launch_arguments("model-x", "high") == ()


def test_a_launch_declaration_needs_curated_launch_words() -> None:
    with pytest.raises(ProfileError):
        ModelDefaults(CODEX, ModelDefaultWay.LAUNCH, ("high",))


@pytest.mark.parametrize(
    "levels",
    (
        (),
        ("high", "high"),
        ("",),
        (" high",),
        ("high", " "),
    ),
)
def test_launch_effort_levels_must_be_distinct_nonempty_tokens(levels: tuple[str, ...]) -> None:
    with pytest.raises(ProfileError):
        ModelDefaults(CLAUDE, ModelDefaultWay.LAUNCH, levels)
