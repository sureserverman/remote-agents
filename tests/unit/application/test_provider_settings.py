"""The settings a provider's vertical declares, as both surfaces read them off `Backend`.

`application/provider_settings.py` holds the two settings records and the two decisions a
row asks -- what one press advances to, and whether that value asks first. They return values
and never a sentence (DEC-043): each surface words the row itself, from the spec's labels.
"""

from __future__ import annotations

import dataclasses

import pytest

from remote_agents.application.provider_settings import (
    LimitsSourceSetting,
    RemoteControlDefaultSetting,
    needs_confirmation,
    next_choice,
)
from remote_agents.domain.models import ProfileId
from remote_agents.ports.provider_descriptor import LimitsSourceSpec

_ASKS = LimitsSourceSpec(
    title="Example limits",
    labels={"off": "off", "on": "on (calls out)"},
    cycle=("off", "on"),
    config_key="example_limits_source",
    default="off",
    confirm_value="on",
    confirm_question="Turn on?",
    confirm_label="Yes, turn on",
)
_SILENT = dataclasses.replace(_ASKS, confirm_value=None, confirm_question=None, confirm_label=None)


@pytest.mark.parametrize(
    ("cycle", "current", "expected"),
    [
        (("a", "b"), "a", "b"),
        (("a", "b"), "b", "a"),
        (("a", "b", "c"), "b", "c"),
        (("a", "b", "c"), "c", "a"),
        (("a", "b"), "written-by-a-later-version", "a"),
        (("a", "b"), "", "a"),
    ],
)
def test_next_choice_walks_the_cycle_and_lands_on_its_first_value_from_an_unknown_one(
    cycle: tuple[str, ...], current: str, expected: str
) -> None:
    assert next_choice(cycle, current) == expected


def test_next_choice_never_answers_the_value_it_was_given_in_a_cycle_of_two_or_more() -> None:
    for cycle in (("a", "b"), ("x", "y", "z")):
        assert all(next_choice(cycle, value) != value for value in cycle)


def test_needs_confirmation_is_true_only_for_the_spec_s_confirm_value() -> None:
    assert needs_confirmation(_ASKS, "on") is True
    assert needs_confirmation(_ASKS, "off") is False
    assert needs_confirmation(_SILENT, "on") is False
    assert needs_confirmation(_SILENT, "off") is False


def test_the_settings_are_frozen_records_carrying_the_profile_and_the_port() -> None:
    port = object()
    limits = LimitsSourceSetting(ProfileId("example"), _ASKS, port)  # type: ignore[arg-type]
    default = RemoteControlDefaultSetting(ProfileId("example"), "Example RC", port)  # type: ignore[arg-type]
    example = ProfileId("example")
    assert (limits.profile_id, limits.spec, limits.port) == (example, _ASKS, port)
    assert (default.profile_id, default.title, default.port) == (example, "Example RC", port)
    with pytest.raises(dataclasses.FrozenInstanceError):
        limits.port = None  # type: ignore[misc]


@pytest.mark.parametrize("missing", ["confirm_question", "confirm_label", "confirm_value"])
def test_a_half_declared_confirmation_is_refused(missing: str) -> None:
    """The two surfaces fall back differently for a missing question or label, so a spec
    declares the three together or not at all."""
    with pytest.raises(ValueError, match="together"):
        dataclasses.replace(_ASKS, **{missing: None})


def test_a_confirmation_for_a_value_outside_the_cycle_is_refused() -> None:
    with pytest.raises(ValueError, match="not in cycle"):
        dataclasses.replace(_ASKS, confirm_value="maybe")
