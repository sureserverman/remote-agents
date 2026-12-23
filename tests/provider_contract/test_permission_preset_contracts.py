"""Drive preset support from the provider's own declaration."""

import pytest
from kit import drive_or_skip

from remote_agents.domain.profiles import LaunchPermissions, PermissionPreset, ProfileError


def test_permission_preset_contract(descriptor):
    presets = drive_or_skip(descriptor, "permission_presets")
    assert presets and len(presets) == len(set(presets))
    assert set(presets) <= set(PermissionPreset)
    assert PermissionPreset.PROVIDER_DEFAULT in presets, "today's launch must stay a choice"
    ways = (
        descriptor.launch_permissions,
        descriptor.server_permissions,
        descriptor.thread_permissions,
    )
    assert sum(way is not None for way in ways) == 1, "one way to say a preset, never two or none"


def test_a_preset_becomes_one_argument_and_the_default_none(descriptor):
    declared = drive_or_skip(descriptor, "launch_permissions")
    explicit = set(descriptor.permission_presets) - {PermissionPreset.PROVIDER_DEFAULT}
    assert set(declared.modes) == explicit
    assert declared.arguments(None) == declared.arguments(PermissionPreset.PROVIDER_DEFAULT) == ()
    said = {preset: declared.arguments(preset) for preset in explicit}
    assert all(len(words) == 2 and words[0] == "--permission-mode" for words in said.values())
    assert len(set(said.values())) == len(said), "two labels start the same freedom"
    broadest = [preset for preset, words in said.items() if words[1] == "bypassPermissions"]
    assert broadest in ([], [PermissionPreset.FULL_ACCESS])


def test_the_presets_set_on_a_server_are_the_ones_offered(descriptor):
    declared = drive_or_skip(descriptor, "server_permissions")
    explicit = set(descriptor.permission_presets) - {PermissionPreset.PROVIDER_DEFAULT}
    assert set(declared.presets) == explicit


@pytest.mark.parametrize(
    "modes",
    [
        {},
        {PermissionPreset.ASK: "bypassPermissions"},
        {PermissionPreset.PROVIDER_DEFAULT: "auto"},
        {PermissionPreset.ASK: "default --resume x"},
    ],
)
def test_a_vertical_can_spell_no_other_argument(modes):
    with pytest.raises(ProfileError):
        LaunchPermissions(modes)


def test_a_preset_the_agent_does_not_take_refuses_instead_of_starting_without_it():
    declared = LaunchPermissions({PermissionPreset.ASK: "default"})
    with pytest.raises(ProfileError):
        declared.arguments(PermissionPreset.FULL_ACCESS)
