"""Which arguments a permission choice adds to an agent's launch: reviewed rows, one agent each."""

import json

import pytest

from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import (
    LaunchPermissions,
    PermissionPreset,
    ProfileError,
    closed_profiles,
)

ASK, APPROVE, FULL = (
    PermissionPreset.ASK,
    PermissionPreset.APPROVE_FOR_ME,
    PermissionPreset.FULL_ACCESS,
)
AGY = ProfileId("agy")


@pytest.mark.parametrize("agent", ["claude", "cursor-agent"])
def test_claude_and_grok_say_what_they_said(agent: str) -> None:
    """Byte for byte what v0.94.0 sent."""
    declared = LaunchPermissions.reviewed(ProfileId(agent), ASK, APPROVE, FULL)
    assert {preset: declared.arguments(preset) for preset in (ASK, APPROVE, FULL)} == {
        ASK: ("--permission-mode", "default"),
        APPROVE: ("--permission-mode", "auto"),
        FULL: ("--permission-mode", "bypassPermissions"),
    }


def test_antigravitys_rows() -> None:
    declared = LaunchPermissions.reviewed(AGY, ASK, FULL)
    assert declared.arguments(ASK) == (
        "--settings",
        '{"usageIndicators":["context"],"agentMode":"","toolPermission":"request-review"}',
    )
    assert declared.arguments(FULL) == ("--dangerously-skip-permissions",)


def test_antigravitys_last_settings_argument_holds_every_key() -> None:
    """Antigravity takes the last `--settings` alone (measured on 1.6.4)."""
    (agy,) = [profile for profile in closed_profiles() if profile.profile_id == AGY]
    declared = LaunchPermissions.reviewed(AGY, ASK, FULL)

    def in_force(argv: tuple[str, ...]) -> dict[str, object]:
        given = [argv[at + 1] for at, word in enumerate(argv) if word == "--settings"]
        return json.loads(given[-1])

    ours = in_force(agy.launch_argv)
    assert ours
    for preset in (ASK, FULL):
        assert in_force((*agy.launch_argv, *declared.arguments(preset))).items() >= ours.items()


@pytest.mark.parametrize(
    ("agent", "preset"), [("agy", APPROVE), ("claude", PermissionPreset.PROVIDER_DEFAULT)]
)
def test_a_preset_without_a_row_is_refused(agent: str, preset: PermissionPreset) -> None:
    with pytest.raises(ProfileError):
        LaunchPermissions.reviewed(ProfileId(agent), ASK, preset)


def test_a_preset_that_was_not_declared_is_refused_and_not_replaced() -> None:
    declared = LaunchPermissions.reviewed(AGY, ASK)
    with pytest.raises(ProfileError):
        declared.arguments(FULL)
    with pytest.raises(ProfileError):
        declared.arguments(APPROVE)


@pytest.mark.parametrize("agent", ["claude", "cursor-agent", "agy"])
def test_the_agents_own_default_adds_nothing(agent: str) -> None:
    declared = LaunchPermissions.reviewed(ProfileId(agent), ASK)
    assert declared.arguments(None) == ()
    assert declared.arguments(PermissionPreset.PROVIDER_DEFAULT) == ()


@pytest.mark.parametrize("agent", ["pi", "codex", "opencode"])
def test_an_agent_without_rows_has_no_declaration(agent: str) -> None:
    with pytest.raises(ProfileError):
        LaunchPermissions.reviewed(ProfileId(agent), ASK)
    with pytest.raises(ProfileError):
        LaunchPermissions(ProfileId(agent), {ASK: ("--permission-mode", "default")})


@pytest.mark.parametrize(
    ("agent", "rows"),
    [
        ("claude", {}),
        ("claude", {ASK: ("--permission-mode", "bypassPermissions")}),
        ("claude", {ASK: ("--permission-mode", "default", "--resume")}),
        ("claude", {ASK: ("--permission-mode",)}),
        ("claude", {ASK: ("--permission-mode default",)}),
        ("claude", {ASK: ()}),
        ("claude", {FULL: ("--dangerously-skip-permissions",)}),
        ("agy", {FULL: ("--permission-mode", "bypassPermissions")}),
        ("agy", {ASK: ("--dangerously-skip-permissions",)}),
        ("agy", {APPROVE: ("--mode", "auto")}),
        ("agy", {PermissionPreset.PROVIDER_DEFAULT: ("--dangerously-skip-permissions",)}),
    ],
)
def test_an_argument_that_is_not_the_reviewed_row_is_refused(agent: str, rows: dict) -> None:
    with pytest.raises(ProfileError):
        LaunchPermissions(ProfileId(agent), rows)
