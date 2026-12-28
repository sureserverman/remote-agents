"""Resolving one agent's stored model and effort defaults for a launch or an apply pass."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from remote_agents.domain.model_defaults import OWN_DEFAULT, ModelDefaultError, validate_model_name
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import ModelDefaults

#: What the sixth Settings section is called on both surfaces.
MODEL_EFFORT_TITLE = "Model and effort"

#: How "the agent's own" reads on a model or effort row.
MODEL_OWN_WORD = "agent's own"


class ModelDefaultStaleError(ValueError):
    """The row's shown value is no longer the stored one; nothing was written."""


class ModelDefaultSettingPort(Protocol):
    """Persist one agent's stored model and effort defaults, read afresh on each call."""

    async def read(self, profile_id: ProfileId) -> tuple[str | None, str | None]: ...

    async def write_model(self, profile_id: ProfileId, value: str) -> None: ...

    async def write_effort(self, profile_id: ProfileId, value: str) -> None: ...


@dataclass(frozen=True, slots=True)
class ModelDefault:
    """The resolved model and effort one agent was given, with `own` already read as unset."""

    model: str | None = None
    effort: str | None = None

    @property
    def adds_nothing(self) -> bool:
        return self.model is None and self.effort is None


def stored_choice(value: str | None) -> str | None:
    """The stored value as a choice, or None for absence and the stored word `own`.

    `own` is kept in `config.toml` because there is no delete path (DEC-088). It means the
    same thing as no stored value: the agent keeps its own configuration.
    """
    if value is None or value == OWN_DEFAULT:
        return None
    return value


def model_default(
    declaration: ModelDefaults | None,
    stored_model: str | None,
    stored_effort: str | None,
) -> ModelDefault | None:
    """This agent's resolved default, or None when it declares none.

    The values are checked again here as well as at config load: a file edited by hand between
    a service start and a launch must not put a value outside the rule on a launch line.
    """
    if declaration is None:
        return None
    model = stored_choice(stored_model)
    effort = stored_choice(stored_effort)
    if model is not None:
        validate_model_name(model)
    if effort is not None:
        declaration.validate_effort(effort)
    return ModelDefault(model, effort)


def launch_arguments(
    declaration: ModelDefaults | None,
    stored_model: str | None,
    stored_effort: str | None,
) -> tuple[str, ...]:
    """The words a fresh launch adds for this default, or none for an absent/own default."""
    resolved = model_default(declaration, stored_model, stored_effort)
    if declaration is None or resolved is None or resolved.adds_nothing:
        return ()
    return declaration.launch_arguments(resolved.model, resolved.effort)


class ModelDefaultSettings:
    """Each declaring agent's model and effort defaults, read and changed by both surfaces.

    The rows exist only for agents whose descriptor declares a `ModelDefaults`; the others
    are named in `unoffered` so the section says which agents take no default. Every change
    checks the value the row showed against what is stored first (DEC-199): a row that is
    out of date changes nothing, and the surface reads it again before offering another press.
    """

    def __init__(
        self,
        port: ModelDefaultSettingPort,
        *,
        declarations: Mapping[ProfileId, ModelDefaults],
        names: Mapping[ProfileId, str],
    ) -> None:
        self._port = port
        self.profiles: Mapping[ProfileId, ModelDefaults] = MappingProxyType(dict(declarations))
        self._names = dict(names)

    @property
    def unoffered(self) -> dict[ProfileId, str]:
        """Every named agent that declares no default, and what both surfaces say of it."""
        return {
            profile_id: f"{name} has no model or effort to choose here. "
            f"It keeps its own configuration."
            for profile_id, name in self._names.items()
            if profile_id not in self.profiles
        }

    def title(self, profile_id: ProfileId) -> str:
        return f"{self._name(profile_id)} {MODEL_EFFORT_TITLE.lower()}"

    def row(self, profile_id: ProfileId) -> str:
        """The row title of an agent that declares no default, beside the one it has."""
        return self._name(profile_id)

    def model_row(self, profile_id: ProfileId) -> str:
        return f"{self._name(profile_id)} model"

    def effort_row(self, profile_id: ProfileId) -> str:
        return f"{self._name(profile_id)} effort"

    def model_word(self, value: str | None) -> str:
        return MODEL_OWN_WORD if value in (None, OWN_DEFAULT) else value

    def effort_word(self, value: str | None) -> str:
        return MODEL_OWN_WORD if value in (None, OWN_DEFAULT) else value

    def effort_choices(self, profile_id: ProfileId) -> tuple[str | None, ...]:
        """`the agent's own` first, then the levels this agent declares."""
        declaration = self.profiles.get(profile_id)
        if declaration is None:
            return ()
        return (None, *declaration.effort_levels)

    def next_effort(self, profile_id: ProfileId, current: str | None) -> str | None:
        """What one press advances to: the next level, then the agent's own again."""
        choices = self.effort_choices(profile_id)
        if not choices:
            raise ValueError("model or effort defaults are unavailable for this agent")
        stored = None if current in (None, OWN_DEFAULT) else current
        index = choices.index(stored) if stored in choices else -1
        return choices[(index + 1) % len(choices)]

    async def read(self, profile_id: ProfileId) -> ModelDefault:
        declaration = self.profiles.get(profile_id)
        if declaration is None:
            return ModelDefault()
        model, effort = await self._port.read(profile_id)
        return model_default(declaration, model, effort) or ModelDefault()

    async def set_model(
        self, profile_id: ProfileId, value: str | None, *, shown: str | None
    ) -> None:
        self._declaration(profile_id)
        model, _effort = await self._port.read(profile_id)
        self._refuse_stale(stored_choice(model), shown, "model")
        stored = OWN_DEFAULT if value in (None, OWN_DEFAULT) else validate_model_name(value)
        await self._port.write_model(profile_id, stored)
        model, _effort = await self._port.read(profile_id)
        if stored_choice(model) != stored_choice(stored):
            raise ValueError("could not save the model default; reopen Settings and retry")

    async def set_effort(
        self, profile_id: ProfileId, value: str | None, *, shown: str | None
    ) -> None:
        declaration = self._declaration(profile_id)
        _model, effort = await self._port.read(profile_id)
        self._refuse_stale(stored_choice(effort), shown, "effort")
        if not declaration.effort_levels:
            raise ModelDefaultError(
                f"{self._name(profile_id)} declares no effort levels; it keeps its own."
            )
        if value in (None, OWN_DEFAULT):
            stored = OWN_DEFAULT
        else:
            stored = declaration.validate_effort(value)
        await self._port.write_effort(profile_id, stored)
        _model, effort = await self._port.read(profile_id)
        if stored_choice(effort) != stored_choice(stored):
            raise ValueError("could not save the effort default; reopen Settings and retry")

    def _declaration(self, profile_id: ProfileId) -> ModelDefaults:
        declaration = self.profiles.get(profile_id)
        if declaration is None:
            raise ValueError("model or effort defaults are unavailable for this agent")
        return declaration

    @staticmethod
    def _refuse_stale(stored: str | None, shown: str | None, which: str) -> None:
        expected = stored_choice(shown)
        if stored != expected:
            raise ModelDefaultStaleError(
                f"the {which} row is out of date; it now shows {stored or MODEL_OWN_WORD}. "
                "Nothing was changed. Read the row and press again."
            )

    def _name(self, profile_id: ProfileId) -> str:
        return self._names.get(profile_id, str(profile_id))
