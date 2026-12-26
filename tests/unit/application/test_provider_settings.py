"""The settings a provider's vertical declares, as both surfaces read them off `Backend`.

`application/provider_settings.py` holds the two settings records and the one decision a row
asks -- what one press advances to; no value asks first (DEC-169). It returns values and never a
sentence (DEC-043): each surface words the row itself, from the spec's labels.
"""

from __future__ import annotations

import dataclasses

import pytest

from remote_agents.application.provider_settings import (
    LimitsSourceSetting,
    RemoteControlDefaultSetting,
    next_choice,
)
from remote_agents.domain.models import ProfileId
from remote_agents.domain.remote_control import RemoteControlDefault
from remote_agents.ports.provider_descriptor import LimitsSourceSpec, RemoteControlDefaultSpec

_SPEC = LimitsSourceSpec(
    title="Example limits",
    row="Example",
    labels={"off": "off", "on": "on (reads a login, calls out)"},
    short={"off": "off", "on": "on"},
    cycle=("off", "on"),
    config_key="example_limits_source",
    default="off",
)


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


def test_the_settings_are_frozen_records_carrying_the_profile_and_the_port() -> None:
    port = object()
    limits = LimitsSourceSetting(ProfileId("example"), _SPEC, port)  # type: ignore[arg-type]
    spec = RemoteControlDefaultSpec(
        "Example RC",
        "Example · new sessions",
        config_key="example",
        states=(RemoteControlDefault.ON, RemoteControlDefault.OFF),
    )
    default = RemoteControlDefaultSetting(ProfileId("example"), spec, port)  # type: ignore[arg-type]
    example = ProfileId("example")
    assert (limits.profile_id, limits.spec, limits.port) == (example, _SPEC, port)
    assert (default.profile_id, default.spec, default.port) == (example, spec, port)
    assert default.title == "Example RC"
    with pytest.raises(dataclasses.FrozenInstanceError):
        limits.port = None  # type: ignore[misc]


def test_a_spec_declares_no_question() -> None:
    """No switch asks before it moves (DEC-169): the spec has nowhere to put a question."""
    fields = {field.name for field in dataclasses.fields(LimitsSourceSpec)}
    assert not {name for name in fields if name.startswith("confirm")}, fields
