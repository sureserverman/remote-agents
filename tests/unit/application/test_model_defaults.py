"""Resolving an agent's stored model and effort defaults for a launch."""

from __future__ import annotations

import pytest

from remote_agents.application.model_defaults import (
    MODEL_EFFORT_TITLE,
    ModelDefault,
    ModelDefaultSettings,
    ModelDefaultStaleError,
    launch_arguments,
    model_default,
    stored_choice,
)
from remote_agents.domain.model_defaults import (
    MODEL_NAME_RULE,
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


# --- The Settings object, and the calls both surfaces make through it ----------------


class _Store:
    """A stored pair per agent, held in memory; the port the Settings object reads and writes."""

    def __init__(self, models: dict[str, str] | None = None, efforts: dict[str, str] | None = None):
        self.models = dict(models or {})
        self.efforts = dict(efforts or {})

    async def read(self, profile_id: ProfileId) -> tuple[str | None, str | None]:
        return self.models.get(str(profile_id)), self.efforts.get(str(profile_id))

    async def write_model(self, profile_id: ProfileId, value: str) -> None:
        self.models[str(profile_id)] = value

    async def write_effort(self, profile_id: ProfileId, value: str) -> None:
        self.efforts[str(profile_id)] = value


NAMES = {
    ProfileId("claude"): "Claude",
    ProfileId("codex"): "Codex",
    ProfileId("pi"): "Pi",
}


def _settings(
    store: _Store | None = None,
    declarations: dict | None = None,
    names: dict | None = None,
) -> ModelDefaultSettings:
    return ModelDefaultSettings(
        store if store is not None else _Store(),
        declarations=declarations
        if declarations is not None
        else {ProfileId("claude"): CLAUDE, ProfileId("codex"): CODEX},
        names=names if names is not None else NAMES,
    )


def test_the_settings_object_holds_only_the_agents_that_declare_a_default() -> None:
    settings = _settings()

    assert list(settings.profiles) == [ProfileId("claude"), ProfileId("codex")]
    assert ProfileId("pi") in settings.unoffered
    assert "Pi" in settings.unoffered[ProfileId("pi")]
    assert settings.title(ProfileId("claude")) == "Claude model and effort"
    assert settings.model_row(ProfileId("claude")) == "Claude model"
    assert settings.effort_row(ProfileId("claude")) == "Claude effort"
    assert MODEL_EFFORT_TITLE == "Model and effort"


async def test_the_settings_object_reads_stored_values_and_own_as_unset() -> None:
    store = _Store({"claude": "model-x"}, {"claude": "high"})
    settings = _settings(store)

    assert await settings.read(ProfileId("claude")) == ModelDefault("model-x", "high")
    assert settings.model_word("model-x") == "model-x"
    assert settings.effort_word("high") == "high"
    assert settings.model_word(None) == settings.model_word("own")
    assert settings.effort_word(None) == settings.model_word(None)

    store.models["claude"] = "own"
    store.efforts["claude"] = "own"
    assert await settings.read(ProfileId("claude")) == ModelDefault(None, None)


async def test_setting_a_model_or_effort_writes_through_and_own_clears_it() -> None:
    store = _Store()
    settings = _settings(store)
    claude = ProfileId("claude")

    await settings.set_model(claude, "model-y", shown=None)
    await settings.set_effort(claude, "medium", shown=None)
    assert store.models["claude"] == "model-y"
    assert store.efforts["claude"] == "medium"
    assert await settings.read(claude) == ModelDefault("model-y", "medium")

    await settings.set_model(claude, None, shown="model-y")
    await settings.set_effort(claude, "own", shown="medium")
    assert store.models["claude"] == "own"
    assert store.efforts["claude"] == "own"
    assert await settings.read(claude) == ModelDefault(None, None)


async def test_a_typed_model_name_and_effort_are_checked_by_their_rules() -> None:
    store = _Store()
    settings = _settings(store)
    claude = ProfileId("claude")

    with pytest.raises(ModelDefaultError) as refused:
        await settings.set_model(claude, "has space", shown=None)
    assert str(refused.value) == MODEL_NAME_RULE
    assert store.models.get("claude") is None

    with pytest.raises(ModelDefaultError):
        await settings.set_model(claude, "-leading", shown=None)
    with pytest.raises(ModelDefaultError):
        await settings.set_effort(claude, "max", shown=None)
    with pytest.raises(ModelDefaultError):
        await settings.set_effort(ProfileId("codex"), "high", shown=None)
    assert store.efforts.get("claude") is None
    assert store.efforts.get("codex") is None


async def test_a_change_is_refused_when_the_shown_value_is_no_longer_the_stored_one() -> None:
    store = _Store({"claude": "old"}, {"claude": "low"})
    settings = _settings(store)
    claude = ProfileId("claude")

    assert await settings.read(claude) == ModelDefault("old", "low")
    store.models["claude"] = "new"
    store.efforts["claude"] = "high"

    with pytest.raises(ModelDefaultStaleError):
        await settings.set_model(claude, "mine", shown="old")
    with pytest.raises(ModelDefaultStaleError):
        await settings.set_effort(claude, "medium", shown="low")
    assert store.models["claude"] == "new"
    assert store.efforts["claude"] == "high"

    await settings.set_model(claude, "mine", shown="new")
    await settings.set_effort(claude, "medium", shown="high")
    assert store.models["claude"] == "mine"
    assert store.efforts["claude"] == "medium"


def test_an_effort_cycle_offers_the_declared_levels_and_the_agents_own() -> None:
    settings = _settings()

    assert settings.effort_choices(ProfileId("claude")) == (None, "low", "medium", "high")
    assert settings.next_effort(ProfileId("claude"), None) == "low"
    assert settings.next_effort(ProfileId("claude"), "high") is None
    assert settings.effort_choices(ProfileId("codex")) == (None,)


async def test_an_agent_with_no_effort_levels_stores_no_effort() -> None:
    store = _Store()
    settings = _settings(store)
    codex = ProfileId("codex")

    for value in ("high", None, "own"):
        with pytest.raises(ModelDefaultError, match="declares no effort levels"):
            await settings.set_effort(codex, value, shown=None)
    assert store.efforts == {}
