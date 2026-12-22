"""The requirements table and the registry must agree about every capability's None-ness."""

from __future__ import annotations

import pytest
from requirements import CONDITIONAL_CAPABILITIES, DECLARATIONS, Requirement

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.ports.provider_descriptor import capability_fields

#: Asked of the port rather than derived here. The predicate -- a capability is the field
#: with a declared `None` absence (DEC-061) -- is a statement about `ProviderDescriptor`,
#: and this module is one of two that gate the kit on it; a copy in each agreed the day it
#: was written and was answerable to nothing afterwards.
CAPABILITIES = capability_fields()


def _rows():
    for descriptor in provider_descriptors():
        for capability in CAPABILITIES:
            yield str(descriptor.profile_id), capability, getattr(descriptor, capability)


@pytest.mark.parametrize(("profile", "capability", "wired"), list(_rows()))
def test_every_capability_has_exactly_one_declared_state(profile, capability, wired) -> None:
    declared = DECLARATIONS[profile][capability]
    assert isinstance(declared, tuple) and isinstance(declared[0], Requirement), declared
    state, reason = declared
    assert reason, f"{profile}.{capability} declares no reason"
    if state is Requirement.SUPPORTED:
        assert wired is not None, (
            f"{profile}.{capability} is declared supported but the registry wired None — "
            "the declaration invents a capability (DEC-061)"
        )
    if state is Requirement.CONDITIONAL:
        assert capability in CONDITIONAL_CAPABILITIES, (
            f"{profile}.{capability} declares CONDITIONAL, but only "
            f"{sorted(CONDITIONAL_CAPABILITIES)} may — an unrestricted conditional is an "
            "escape hatch from the supported/unsupported agreement (DEC-061)"
        )
    if state is Requirement.UNSUPPORTED:
        assert wired is None, (
            f"{profile}.{capability} is declared unsupported but the registry wired "
            f"{type(wired).__name__} — the declaration hides real coverage"
        )


#: Words a reason may use only when the descriptor bears them out. A reason is prose, so this
#: holds the claims about *another* field, which is where three of them had gone stale.
_CLAIMS = {
    "turns run in the pane": lambda d: d.runtime is None,
    "no server outside the pane": lambda d: d.runtime is None,
    "has no remote control": lambda d: d.runtime is None and d.remote_control is None,
    "its hooks see every ask": lambda d: ActivityKind.NEEDS_ANSWER in d.activity.reports,
    "publishes nothing": lambda d: d.limits_source is None,
}


def test_no_reason_contradicts_the_descriptor_it_explains() -> None:
    wrong = [
        f"{descriptor.profile_id}.{capability}: {reason!r}"
        for descriptor in provider_descriptors()
        for capability, (_, reason) in DECLARATIONS[str(descriptor.profile_id)].items()
        for words, holds in _CLAIMS.items()
        if words in reason and not holds(descriptor)
    ]
    assert wrong == []


def test_no_declaration_names_an_unknown_provider_or_capability() -> None:
    profiles = {str(descriptor.profile_id) for descriptor in provider_descriptors()}
    assert set(DECLARATIONS) == profiles
    for profile, row in DECLARATIONS.items():
        assert set(row) == set(CAPABILITIES), (profile, sorted(row))
