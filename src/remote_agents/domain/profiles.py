"""Closed, schema-validated profiles for the only supported interactive agents."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from remote_agents.domain.model_defaults import (
    OWN_DEFAULT,
    ModelDefaultError,
    ModelDefaultWay,
    validate_model_name,
)
from remote_agents.domain.models import ProfileId


class PermissionPreset(StrEnum):
    """A requested session policy, independent of later native permission changes.

    How it reaches the agent is the vertical's fact: a launch argument (`LaunchPermissions`), or a
    call to the provider's shared server after launch. Codex takes the second way alone: it runs
    a TUI started with any config override on an embedded app server, off the shared daemon, which
    costs the session Codex Remote Control (`codex-rs/tui/src/daemon_startup.rs`, 0.167).
    """

    APPROVE_FOR_ME = "approve_for_me"
    ASK = "ask"
    FULL_ACCESS = "full_access"
    PROVIDER_DEFAULT = "provider_default"


_STRICTEST_FIRST = (
    PermissionPreset.ASK,
    PermissionPreset.APPROVE_FOR_ME,
    # What it allows is not known here, so it is never taken over a choice that is.
    PermissionPreset.PROVIDER_DEFAULT,
    PermissionPreset.FULL_ACCESS,
)


def stricter(first: PermissionPreset, second: PermissionPreset) -> PermissionPreset:
    """The one of two choices that lets the agent do less without asking."""
    return min(first, second, key=_STRICTEST_FIRST.index)


class ProfileError(ValueError):
    """Raised when profile data is not one of the reviewed fixed definitions."""


_CLAUDE_AND_GROK: Mapping[PermissionPreset, tuple[str, ...]] = MappingProxyType(
    {
        PermissionPreset.ASK: ("--permission-mode", "default"),
        PermissionPreset.APPROVE_FOR_ME: ("--permission-mode", "auto"),
        PermissionPreset.FULL_ACCESS: ("--permission-mode", "bypassPermissions"),
    }
)
#: What each preset adds to an agent's launch. Reviewed data, like `_EXPECTED_LAUNCHES`: a vertical
#: declares which of its rows it supports and can spell no other.
#:
#: Antigravity takes the last `--settings` alone (1.6.4), so its Ask repeats the launch's own key.
#: "Approve for me" has no row: it needs a sandbox this computer refuses, and Antigravity then asks
#: instead without a word (1.6.3, `docs/acceptance-agy-permissions.md`).
_PERMISSION_ARGUMENTS: Mapping[str, Mapping[PermissionPreset, tuple[str, ...]]] = MappingProxyType(
    {
        "claude": _CLAUDE_AND_GROK,
        "cursor-agent": _CLAUDE_AND_GROK,
        "agy": MappingProxyType(
            {
                PermissionPreset.ASK: (
                    "--settings",
                    '{"usageIndicators":["context"],'
                    '"agentMode":"","toolPermission":"request-review"}',
                ),
                PermissionPreset.FULL_ACCESS: ("--dangerously-skip-permissions",),
            }
        ),
    }
)


@dataclass(frozen=True, slots=True)
class LaunchPermissions:
    """The presets one agent takes at launch, and the arguments each becomes."""

    profile_id: ProfileId
    rows: Mapping[PermissionPreset, tuple[str, ...]]

    def __post_init__(self) -> None:
        reviewed = _PERMISSION_ARGUMENTS.get(str(self.profile_id), {})
        if not self.rows or any(reviewed.get(preset) != row for preset, row in self.rows.items()):
            raise ProfileError("permission arguments must be curated exactly")
        object.__setattr__(self, "rows", MappingProxyType(dict(self.rows)))

    @classmethod
    def reviewed(cls, profile_id: ProfileId, *presets: PermissionPreset) -> LaunchPermissions:
        """The reviewed rows of `presets` for this agent. One it has no row for raises."""
        rows = _PERMISSION_ARGUMENTS.get(str(profile_id), {})
        return cls(profile_id, {preset: rows.get(preset, ()) for preset in presets})

    def arguments(self, preset: PermissionPreset | None) -> tuple[str, ...]:
        """What a launch or resume adds for `preset`: nothing for the agent's own configuration.

        A preset this agent does not take refuses the launch. Started without the argument, the
        agent would run with whatever its own configuration allows, under the owner's choice.
        """
        if preset is None or preset is PermissionPreset.PROVIDER_DEFAULT:
            return ()
        row = self.rows.get(preset)
        if row is None:
            raise ProfileError("this agent takes no such permission preset at launch")
        return row


#: What each launch agent's default model and effort become on its launch line. Only the four
#: agents whose records say `told at launch` have a row: Codex and OpenCode are told after
#: launch through their own server and have no launch words (`docs/acceptance-model-defaults.md`).
_MODEL_ARGUMENTS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "claude": ("--model", "--effort"),
        "cursor-agent": ("--model", "--reasoning-effort"),
        "pi": ("--model", "--thinking"),
        "agy": ("--model", "--effort"),
    }
)


@dataclass(frozen=True, slots=True)
class ModelDefaults:
    """One agent's declared model default: how it is told, and the effort levels it accepts.

    A launch agent's words are curated in `_MODEL_ARGUMENTS`, beside the permission table, and
    validated against it: a provider cannot declare launch words the table does not hold, nor
    claim a launch route for an agent its record says is told after launch. An after-launch
    agent declares no launch words; the settings adapter later uses its own route. `None` on
    the descriptor is the declared answer for an agent whose record says `not offered`.
    """

    profile_id: ProfileId
    way: ModelDefaultWay
    effort_levels: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        row = _MODEL_ARGUMENTS.get(str(self.profile_id))
        if self.way is ModelDefaultWay.LAUNCH and row is None:
            raise ProfileError("a launch model default needs curated launch words")
        if self.way is not ModelDefaultWay.LAUNCH and row is not None:
            raise ProfileError("an agent told after launch has no model launch words")
        if self.way is ModelDefaultWay.LAUNCH and not self.effort_levels:
            raise ProfileError("a launch model default must declare its effort levels")
        if any(
            not isinstance(level, str)
            or not level
            or level.strip() != level
            or any(character.isspace() for character in level)
            for level in self.effort_levels
        ) or len(set(self.effort_levels)) != len(self.effort_levels):
            raise ProfileError("effort levels must be distinct non-empty words")
        for level in self.effort_levels:
            try:
                validate_model_name(level)
            except ValueError:
                raise ProfileError("effort levels must be launch-safe words") from None

    @property
    def model_flag(self) -> str | None:
        """The model flag this agent's launch takes, or None for an after-launch agent."""
        row = _MODEL_ARGUMENTS.get(str(self.profile_id))
        return None if row is None else row[0]

    @property
    def effort_flag(self) -> str | None:
        """The effort flag this agent's launch takes, or None for an after-launch agent."""
        row = _MODEL_ARGUMENTS.get(str(self.profile_id))
        return None if row is None else row[1]

    def validate_effort(self, value: str) -> str:
        """Return `value` when it is one of the levels this agent declares, or raise."""
        if value not in self.effort_levels:
            raise ModelDefaultError(
                "An effort must be one of the levels this agent declares: "
                + (", ".join(self.effort_levels) if self.effort_levels else "none")
                + "."
            )
        return value

    def launch_arguments(self, model: str | None, effort: str | None) -> tuple[str, ...]:
        """The arguments a fresh launch adds for this default, model then effort.

        `None` or `own` adds nothing: the agent's own configuration stands. Only an agent told
        at launch adds words here; an after-launch agent is given its default by its own pass.
        """
        if self.way is not ModelDefaultWay.LAUNCH:
            return ()
        if effort not in (None, OWN_DEFAULT):
            self.validate_effort(effort)
        return model_launch_arguments(self.profile_id, model, effort)


def model_launch_arguments(
    profile_id: ProfileId, model: str | None, effort: str | None
) -> tuple[str, ...]:
    """Build the launch words for one profile from the curated table.

    The adapter terminal calls this only after the service has checked the values against the
    agent's declaration. A profile with no row in `_MODEL_ARGUMENTS` (Codex and OpenCode) adds
    nothing, so its launch line stays plain (DEC-139).
    """
    row = _MODEL_ARGUMENTS.get(str(profile_id))
    if row is None:
        return ()
    arguments: list[str] = []
    if model not in (None, OWN_DEFAULT):
        arguments.extend((row[0], validate_model_name(model)))
    if effort not in (None, OWN_DEFAULT):
        arguments.extend((row[1], validate_model_name(effort)))
    return tuple(arguments)


#: Each profile's executable, its ordinary launch argv, and the one remote-control variant
#: it may be launched with instead -- `None` for an agent that has none.
#:
#: **Three columns rather than a second table**, because the third is curated on exactly the
#: same authority as the first two: it is an argv this project executes, and DEC-070 makes
#: this table's `__post_init__` validation "the guarantee that no launch argv is assembled
#: outside curated, reviewed data" -- a guarantee a second mapping would have to be given its
#: own copy of. That would be a second place to remember, which is the shape
#: `TmuxTerminal._trust_dialogs` records having gone wrong. (DEC-002 is cited nearby for a
#: different rule: an installed version is diagnosis, never a launch gate.)
#:
#: `agy` runs its turns in its pane rather than on Antigravity's shared server, whose hooks would
#: carry another pane's environment (DEC-126), and draws its context mark. `--settings` is for that
#: session only and saves nothing (`docs/acceptance-agy-screens.md`, 1.6.3).
#:
#: `claude` and `agy` carry a variant. Antigravity's connects that one session, needs no daemon and
#: leaves its settings as they were (`docs/acceptance-agy-remote-control.md` § Launch connected,
#: 1.6.4). `{managed_name}` is substituted per session by
#: `adapters/tmux/profiles.build_launch_profile`, and is the only substitution any argv here
#: takes.
_EXPECTED_LAUNCHES: dict[str, tuple[str, tuple[str, ...], tuple[str, ...] | None]] = {
    "claude": ("claude", ("claude",), ("claude", "--remote-control", "{managed_name}")),
    "codex": ("codex", ("codex",), None),
    "opencode": ("opencode", ("opencode",), None),
    "cursor-agent": ("cursor-agent", ("cursor-agent",), None),
    "pi": ("pi", ("pi",), None),
    "agy": (
        "agy",
        ("agy", "--no-server", "--settings", '{"usageIndicators":["context"]}'),
        ("agy", "--no-server", "--settings", '{"usageIndicators":["context"]}', "--remote-control"),
    ),
}
_GRACEFUL_KEYS = {
    "claude": ("/exit", "Enter"),
    "codex": ("/exit", "Enter", "Enter"),
    "opencode": ("C-c",),
    # Grok Build quits on `Ctrl+D` twice, the second after its notice (measured 2026-12-07); the
    # terminal sends it from a verified idle composer or into a running turn, never onto a draft or
    # a question (`ComposerScreen.exit_confirm`, `exit_ends_turn`).
    "cursor-agent": ("C-d", "C-d"),
    # `Ctrl+D` ends Pi from an empty box alone, and `Ctrl+C` empties it first. Sent together they
    # ended it from an empty box, a draft, a menu, a picker and a running turn
    # (`docs/acceptance-pi-screens.md`, 0.85.1).
    "pi": ("C-c", "C-d"),
    # The second after its notice, `press ctrl+d again to exit`. From an empty box, and into a
    # running turn, which it ends; onto a draft it does nothing (1.6.3).
    "agy": ("C-d", "C-d"),
}


@dataclass(frozen=True, slots=True)
class ProfileDefinition:
    """A reviewed agent command whose arguments never come from Telegram input."""

    profile_id: ProfileId
    executable: str
    launch_argv: tuple[str, ...]
    version_argv: tuple[str, ...]
    graceful_keys: tuple[str, ...]

    remote_control_argv: tuple[str, ...] | None = None
    """The one reviewed argv that starts this agent already under remote control.

    A second argv rather than a second profile. The retired `claude-remote` profile said the
    same thing as an agent of its own, which put the choice in every picker on both surfaces
    and made it a property of the session the owner happened to start. It is not: the answer
    comes from one host-wide setting for that agent (`remoteControlAtStartup` in Claude's own
    settings file, `remote_control.agy_start_connected` in ours), read at launch, so what varies
    between two launches of the same agent is a flag and not an identity.

    Defaulted to `None` because that is the correct value for every other profile --
    but **not** a value `claude` or `agy` may take: `__post_init__` requires the curated variant,
    so a definition that simply omitted it raises rather than launching unconnected while the
    Settings row reads *on*.
    """

    def __post_init__(self) -> None:
        expected = _EXPECTED_LAUNCHES.get(str(self.profile_id))
        if (
            expected is None
            or (
                self.executable,
                self.launch_argv,
                self.remote_control_argv,
            )
            != expected
        ):
            raise ProfileError("profile executable and launch argv must be curated exactly")
        if (
            self.version_argv != ("--version",)
            or self.graceful_keys != _GRACEFUL_KEYS[str(self.profile_id)]
        ):
            raise ProfileError("profile probe and graceful stop policy must be curated exactly")

    @property
    def version_command(self) -> tuple[str, ...]:
        """Return the fixed executable probe command, without user-controlled arguments."""
        return (self.executable, *self.version_argv)


@dataclass(frozen=True, slots=True)
class ProfileCompatibility:
    """Non-secret installed-agent availability and diagnostic version evidence."""

    profile_id: ProfileId
    available: bool
    version: str | None
    status: str
    reason: str | None


def closed_profiles() -> tuple[ProfileDefinition, ...]:
    """Return all and only the reviewed profiles in stable UI order.

    `claude-remote` was one of them until 0.41.0, and it was `claude --remote-control
    {managed_name}` -- one launch flag modelled as an agent of its own, which put the choice in
    every picker on both surfaces and made it a property of whichever session the owner started.
    It is `ProfileDefinition.remote_control_argv` on `claude` now, chosen once per launch from
    one host-wide setting rather than per session by whoever is looking at a menu.
    """
    return tuple(
        ProfileDefinition(
            ProfileId(profile_id),
            executable,
            argv,
            ("--version",),
            _GRACEFUL_KEYS[profile_id],
            remote_control_argv,
        )
        for profile_id, (executable, argv, remote_control_argv) in _EXPECTED_LAUNCHES.items()
    )


def opencode_session_id(managed_id: str) -> str:
    """OpenCode 2 accepts a caller-chosen root on first launch and on restart."""
    return "ses_" + managed_id.replace("-", "")
