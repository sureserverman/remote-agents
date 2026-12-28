"""Resolving an agent's stored model and effort defaults for a launch."""

from __future__ import annotations

import pytest

from remote_agents.application.model_defaults import (
    ModelDefault,
    launch_arguments,
    model_default,
    stored_choice,
)
from remote_agents.domain.model_defaults import (
    OWN_DEFAULT,
    ModelDefaultError,
    ModelDefaultWay,
)
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import ModelDefaults

CLAUDE = ModelDefaults(ProfileId("claude"), ModelDefaultWay.LAUNCH, ("low", "medium", "high"))
CODEX = ModelDefaults(ProfileId("codex"), ModelDefaultWay.AFTER_LAUNCH)


def test_the_agents_own_is_the_stored_word_own_and_adds_nothing_to_a_launch() -> None:
    assert OWN_DEFAULT == "own"
    assert stored_choice("own") is None
    assert stored_choice(None) is None
    assert stored_choice("model-x") == "model-x"
    assert model_default(CLAUDE, "own", "own") == ModelDefault(None, None)
    assert model_default(CLAUDE, None, None) == ModelDefault(None, None)
    assert launch_arguments(CLAUDE, "own", "own") == ()
    assert launch_arguments(CLAUDE, None, None) == ()


def test_a_stored_model_and_effort_reach_launch_in_new_arguments() -> None:
    assert model_default(CLAUDE, "model-x", "high") == ModelDefault("model-x", "high")
    assert launch_arguments(CLAUDE, "model-x", "high") == (
        "--model",
        "model-x",
        "--effort",
        "high",
    )
    assert launch_arguments(CLAUDE, "model-x", "own") == ("--model", "model-x")
    assert launch_arguments(CLAUDE, "own", "high") == ("--effort", "high")


def test_an_agent_told_after_launch_resolves_values_but_adds_no_launch_words() -> None:
    assert model_default(CODEX, "model-x", None) == ModelDefault("model-x", None)
    assert launch_arguments(CODEX, "model-x", None) == ()


def test_a_stored_value_that_breaks_its_rule_is_still_refused() -> None:
    with pytest.raises(ModelDefaultError):
        model_default(CLAUDE, "has space", "high")
    with pytest.raises(ModelDefaultError):
        model_default(CLAUDE, "-leading", "high")
    with pytest.raises(ModelDefaultError):
        model_default(CLAUDE, "model-x", "max")
    with pytest.raises(ModelDefaultError):
        launch_arguments(CLAUDE, "has space", "high")


def test_an_agent_that_declares_no_model_default_gets_none() -> None:
    assert model_default(None, "model-x", "high") is None
    assert launch_arguments(None, "model-x", "high") == ()
