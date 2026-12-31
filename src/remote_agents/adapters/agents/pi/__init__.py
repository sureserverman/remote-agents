"""Pi's provider vertical, and its descriptor."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from remote_agents.adapters.agents.pi.context import footer_context
from remote_agents.adapters.agents.pi.hooks import HOOK_LICENCE
from remote_agents.adapters.agents.pi.key_store import PiKeyStore
from remote_agents.adapters.agents.pi.message_route import INBOX_DIRECTORY, PiMessageRoute
from remote_agents.adapters.agents.pi.reported_context import ReportedContext
from remote_agents.adapters.agents.pi.screens import (
    PI_COMPOSER,
    PI_INTERRUPT,
    PI_SCREEN_CHECK,
    PI_TRUST_DIALOG,
)
from remote_agents.adapters.agents.pi.sessions import PiSessionCatalogue
from remote_agents.adapters.agents.pi.usage import PiUsageReader
from remote_agents.domain.models import ProfileId, ProjectId
from remote_agents.domain.profiles import ModelDefaults, ModelDefaultWay
from remote_agents.ports.message_inbox import MessageInboxes
from remote_agents.ports.provider_descriptor import ProviderDescriptor
from remote_agents.ports.worktree_store import ProjectWorktreeFolders

#: Pi's own folder under the home. A pane is never given the variable that moves it.
_AGENT_FOLDER = Path(".pi") / "agent"


def descriptor(
    *, home: Path | None = None, activity_directory: Path | None = None
) -> ProviderDescriptor:
    """This provider's declared capability set (ARCH-04).

    Its screens, keys and files were measured on Pi 0.85.1 (`docs/acceptance-pi-screens.md`,
    `docs/acceptance-pi-events.md`). Without `activity_directory` a session's context is read off
    its footer alone.
    """
    user_home = home or Path.home()
    agent_folder = user_home / _AGENT_FOLDER

    reported = None if activity_directory is None else ReportedContext(activity_directory)

    def sessions(
        project_paths: Mapping[ProjectId, Path],
        worktree_folders: ProjectWorktreeFolders | None = None,
        *,
        version: str | None = None,
    ) -> PiSessionCatalogue:
        return PiSessionCatalogue(
            project_paths,
            sessions_root=agent_folder / "sessions",
            worktree_folders=worktree_folders,
        )

    return ProviderDescriptor(
        ProfileId("pi"),
        # Told by its shape from the star, the two diamonds and the triangle (DEC-010), and not a
        # plain circle, which is what every status mark is.
        glyph="🥧",
        name="Pi",
        model_defaults=ModelDefaults(
            ProfileId("pi"),
            ModelDefaultWay.LAUNCH,
            ("off", "minimal", "low", "medium", "high", "xhigh", "max"),
        ),
        sessions=sessions,
        usage=PiUsageReader(reported),
        context_screen=footer_context,
        turn_interrupt=PI_INTERRUPT,
        hooks="pi",
        activity=HOOK_LICENCE,
        # staged-planning's Pi host expands a `/skill:` command: measured adopting on Pi 1.12.0
        # (`docs/acceptance-pi-plan-rollover.md`, 2026-12-29).
        adopt_template="/skill:executing-plans --adopt-handoff {handoff_id}",
        note_rollover=True,
        composer=PI_COMPOSER,
        trust_dialog=PI_TRUST_DIALOG,
        marks_unreported=True,
        limits_layout=None,
        screen_check=PI_SCREEN_CHECK,
        key_store=PiKeyStore(user_home),
        message_route=lambda context: PiMessageRoute(
            MessageInboxes(context.activity_directory / INBOX_DIRECTORY)
        ),
        message_inbox=INBOX_DIRECTORY,
        step_source="our extension in it",
    )
