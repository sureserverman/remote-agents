"""The rule for an owner-typed model name, and the shape of a model default declaration.

A model name is typed by the owner and reaches an agent's launch line or its live settings.
It is accepted only under one strict rule, shared by both surfaces and by the config loader,
so no caller can select a looser spelling. An effort has no such typed rule: it is picked
from the levels the agent's own declaration names.
"""

from __future__ import annotations

import re
from enum import StrEnum

OWN_DEFAULT = "own"
"""The stored word meaning "the agent's own configuration": it adds nothing to a launch."""

MODEL_NAME_RULE = (
    "A model name uses at most 100 letters, digits and . _ : / - and does not start with -."
)
"""The one sentence a refused model name answers with, on every surface."""

_MODEL_NAME = re.compile(r"[A-Za-z0-9._:/-]{1,100}")


class ModelDefaultError(ValueError):
    """Raised when an owner-typed model name or a chosen effort breaks its rule."""


class ModelDefaultWay(StrEnum):
    """How an agent is told its default model and effort."""

    LAUNCH = "launch"
    AFTER_LAUNCH = "after_launch"


def validate_model_name(value: str) -> str:
    """Return `value` when it obeys the one rule, or raise with that rule's sentence.

    `fullmatch` is deliberate: `$` would accept a trailing newline, and a newline in a name
    would become a second argument or a line of its own on a launch line.
    """
    if (
        not isinstance(value, str)
        or not value
        or value.startswith("-")
        or _MODEL_NAME.fullmatch(value) is None
    ):
        raise ModelDefaultError(MODEL_NAME_RULE)
    return value
