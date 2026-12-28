"""Resolving one agent's stored model and effort defaults for a launch or an apply pass."""

from __future__ import annotations

from dataclasses import dataclass

from remote_agents.domain.model_defaults import OWN_DEFAULT, validate_model_name
from remote_agents.domain.profiles import ModelDefaults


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
