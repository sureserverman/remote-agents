"""Antigravity's provider vertical, and its descriptor."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from remote_agents.adapters.agents.agy.ask_answer import AgyAskAnswers
from remote_agents.adapters.agents.agy.context import divider_context
from remote_agents.adapters.agents.agy.conversations import AgyConversationCatalogue
from remote_agents.adapters.agents.agy.hooks import ACTION_REQUIRED_TITLE, HOOK_LICENCE
from remote_agents.adapters.agents.agy.limits_source import LIMITS_SOURCE, AgyLimitsSource
from remote_agents.adapters.agents.agy.remote_control import host_remote_control
from remote_agents.adapters.agents.agy.remote_control_default import REMOTE_CONTROL_DEFAULT
from remote_agents.adapters.agents.agy.screens import (
    AGY_COMPOSER,
    AGY_INTERRUPT,
    AGY_TRUST_DIALOG,
)
from remote_agents.adapters.agents.agy.usage import AgyUsageReader
from remote_agents.adapters.agents.ask_notes import FileAskNotes
from remote_agents.domain.models import ProfileId, ProjectId
from remote_agents.domain.profiles import (
    LaunchPermissions,
    ModelDefaults,
    ModelDefaultWay,
    PermissionPreset,
)
from remote_agents.ports.provider_descriptor import ProviderDescriptor
from remote_agents.ports.worktree_store import ProjectWorktreeFolders

#: Antigravity's own folder under the home.
_AGENT_FOLDER = Path(".gemini") / "antigravity-cli"


#: What its `?` page and `keybindings.json` bind (1.6.4): `F2` and `F4` on an entry of a list, the
#: others on its voice modes. The console keeps `F4`, `F6` and `F7`. `F5`, and prefix with `F2`,
#: reach the pane.
_RESERVED_KEYS = frozenset({"F2", "F4", "F5", "F6", "F7"})


def descriptor(
    *,
    limits_switch: Callable[[], str] | None = None,
    home: Path | None = None,
    remote_control_lock: Path | None = None,
) -> ProviderDescriptor:
    """This provider's declared capability set (ARCH-04).

    Its screens, keys, hooks and files were measured on Antigravity CLI 1.6.3
    (`docs/acceptance-agy-screens.md` and the three beside it), its screens again on 1.6.7.
    """
    agent_folder = (home or Path.home()) / _AGENT_FOLDER

    def sessions(
        project_paths: Mapping[ProjectId, Path],
        worktree_folders: ProjectWorktreeFolders | None = None,
        *,
        version: str | None = None,
    ) -> AgyConversationCatalogue:
        return AgyConversationCatalogue(
            project_paths,
            database=agent_folder / "conversation_summaries.db",
            worktree_folders=worktree_folders,
        )

    return ProviderDescriptor(
        ProfileId("agy"),
        # Told by its shape from the other agents' marks (DEC-010).
        glyph="🛸",
        name="Antigravity",
        # "Approve for me" is not offered (the owner, 2026-12-23): its mode needs a sandbox that
        # this computer refuses, and Antigravity then asks instead without saying so.
        permission_presets=(
            PermissionPreset.ASK,
            PermissionPreset.FULL_ACCESS,
            PermissionPreset.PROVIDER_DEFAULT,
        ),
        launch_permissions=LaunchPermissions.reviewed(
            ProfileId("agy"), PermissionPreset.ASK, PermissionPreset.FULL_ACCESS
        ),
        model_defaults=ModelDefaults(
            ProfileId("agy"),
            ModelDefaultWay.LAUNCH,
            ("none", "low", "medium", "high", "xhigh", "max"),
        ),
        sessions=sessions,
        usage=AgyLimitsSource(limits_switch, AgyUsageReader(home=home)),
        limits_source=LIMITS_SOURCE,
        remote_control=host_remote_control(home=home, lock=remote_control_lock),
        remote_control_default=REMOTE_CONTROL_DEFAULT,
        reserved_keys=_RESERVED_KEYS,
        turn_interrupt=AGY_INTERRUPT,
        ask_answers=lambda context: AgyAskAnswers(
            FileAskNotes(context.activity_directory), context.pane
        ),
        context_screen=divider_context,
        composer=AGY_COMPOSER,
        trust_dialog=AGY_TRUST_DIALOG,
        hooks="agy",
        activity=HOOK_LICENCE,
        # staged-planning's Antigravity host loads the skill by its `/` command: measured
        # adopting on Antigravity 1.6.4 (`docs/acceptance-agy-plan-rollover.md`, 2026-12-29).
        adopt_template="/executing-plans --adopt-handoff {handoff_id}",
        # A fresh session follows a note under "Ask" and under "Full access"
        # (`docs/acceptance-agy-note-rollover.md`, 2027-01-01).
        note_rollover=True,
        action_required_title=ACTION_REQUIRED_TITLE,
        step_source="its hooks",
        marks_unreported=True,
    )
