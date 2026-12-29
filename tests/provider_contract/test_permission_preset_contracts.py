"""Drive preset support from the provider's own declaration."""

from types import SimpleNamespace

from kit import drive_or_skip

from remote_agents.domain.profiles import PermissionPreset


def _live_permissions(descriptor):
    factory = drive_or_skip(descriptor, "live_permissions")
    return factory(
        SimpleNamespace(
            activity_directory=None,
            pane=None,
            present_conversation=None,
            servers={},
        )
    )


def test_live_permissions_declare_only_choices_offered_at_launch(descriptor):
    live = _live_permissions(descriptor)
    offered = set(descriptor.permission_presets or ()) - {PermissionPreset.PROVIDER_DEFAULT}
    assert tuple(live.choices), "a declared live applier must declare at least one choice"
    assert set(live.choices) <= offered
    assert len(tuple(live.choices)) == len(set(live.choices))
    assert PermissionPreset.PROVIDER_DEFAULT not in live.choices
    assert callable(live.apply)
    assert live.note is None or (isinstance(live.note, str) and live.note)


def test_a_shared_servers_threads_are_read_by_the_hook_that_names_them(descriptor):
    """A list of threads is a sign to ask a pane, so its shells must be able to say theirs."""
    from remote_agents.adapters.agents.registry import profiles_bound_by_thread

    server = drive_or_skip(descriptor, "loaded_threads")
    assert callable(server.loaded_threads) and callable(server.thread_about)
    assert str(descriptor.profile_id) in profiles_bound_by_thread((descriptor,))
    assert descriptor.thread_permissions is not None


def test_codex_declares_the_three_explicit_modes():
    from remote_agents.adapters.agents.codex import descriptor

    live = descriptor().live_permissions(
        SimpleNamespace(
            activity_directory=None,
            pane=None,
            present_conversation=None,
            servers={},
        )
    )
    assert tuple(live.choices) == (
        PermissionPreset.APPROVE_FOR_ME,
        PermissionPreset.ASK,
        PermissionPreset.FULL_ACCESS,
    )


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


def test_a_preset_becomes_its_agents_own_argument_and_the_default_none(descriptor):
    declared = drive_or_skip(descriptor, "launch_permissions")
    explicit = set(descriptor.permission_presets) - {PermissionPreset.PROVIDER_DEFAULT}
    assert declared.profile_id == descriptor.profile_id, "another agent's rows"
    assert set(declared.rows) == explicit
    assert declared.arguments(None) == declared.arguments(PermissionPreset.PROVIDER_DEFAULT) == ()
    said = {preset: declared.arguments(preset) for preset in explicit}
    assert all(said.values()), "a choice that adds nothing starts the agent's own configuration"
    assert len(set(said.values())) == len(said), "two labels start the same freedom"
    broadest = [
        preset
        for preset, words in said.items()
        if {"bypassPermissions", "--dangerously-skip-permissions"} & set(words)
    ]
    assert broadest in ([], [PermissionPreset.FULL_ACCESS])


def test_the_presets_set_on_a_server_are_the_ones_offered(descriptor):
    declared = drive_or_skip(descriptor, "server_permissions")
    explicit = set(descriptor.permission_presets) - {PermissionPreset.PROVIDER_DEFAULT}
    assert set(declared.presets) == explicit
