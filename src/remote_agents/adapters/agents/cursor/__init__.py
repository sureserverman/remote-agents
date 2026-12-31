"""The `cursor-agent` profile's vertical: Grok Build's sessions, usage, screens and descriptor.

The profile id, this package's name and the pool readings keep the vendor's older name; the
program the profile drives is Grok Build alone.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path

from remote_agents.adapters.agents.cursor.ask_answer import GrokAskAnswers, standing_card
from remote_agents.adapters.agents.cursor.generation import GROK, GROK_VERSION_LINE
from remote_agents.adapters.agents.cursor.grok_context import header_context
from remote_agents.adapters.agents.cursor.grok_conversations import GrokConversations
from remote_agents.adapters.agents.cursor.grok_hooks import HOOK_LICENCE
from remote_agents.adapters.agents.cursor.grok_screens import (
    GROK_ADOPT_TEMPLATE,
    GROK_COMPOSER,
    GROK_SCREEN_CHECK,
    GROK_TRUST_DIALOG,
)
from remote_agents.adapters.agents.cursor.grok_usage import GrokUsageReader
from remote_agents.adapters.agents.cursor.limits_source import LIMITS_SOURCE, CursorLimitsSource
from remote_agents.adapters.agents.cursor.mode_steps import GrokLivePermissions
from remote_agents.adapters.agents.cursor.remote_control import host_remote_control
from remote_agents.adapters.agents.cursor.sessions import CursorSessionCatalogue
from remote_agents.adapters.agents.cursor.usage import CursorUsageReader
from remote_agents.adapters.agents.cursor.usage_api import CursorUsageApiReader
from remote_agents.domain.models import ProfileId, ProjectId
from remote_agents.domain.profiles import (
    LaunchPermissions,
    ModelDefaults,
    ModelDefaultWay,
    PermissionPreset,
)
from remote_agents.ports.limit_account import RowLayout
from remote_agents.ports.provider_descriptor import ProviderDescriptor, VerifiedProgram
from remote_agents.ports.turn_interrupt import InterruptKey
from remote_agents.ports.worktree_store import ProjectWorktreeFolders

__all__ = ["descriptor", "host_remote_control"]


def _sessions(
    conversations: GrokConversations,
    project_paths: Mapping[ProjectId, Path],
    worktree_folders: ProjectWorktreeFolders | None = None,
    *,
    version: str | None = None,  # noqa: ARG001 -- one factory shape for every provider
) -> CursorSessionCatalogue:
    return CursorSessionCatalogue(conversations, project_paths, worktree_folders=worktree_folders)


def _usage(
    limits_switch: Callable[[], str] | None, home: Path | None
) -> CursorUsageReader | CursorLimitsSource:
    """The constant reader alone, or the switch in front of it and the usage API behind it.

    Without a switch -- the default reader set, a test double's composition -- the constant
    reader is the capability, as it was before the API reader existed. With one, the router
    decides per account read, and off is still the constant answer (DEC-061/087: opt-in).
    """
    constant = CursorUsageReader()
    if limits_switch is None:
        return constant
    return CursorLimitsSource(
        limits_switch,
        CursorUsageApiReader(home=home),
        constant,
        # Nothing renews the API's login since the alias became Grok; Grok's own usage answers
        # when it lapses (OD-1).
        fallback=GrokUsageReader(home=home),
    )


def descriptor(
    *, limits_switch: Callable[[], str] | None = None, home: Path | None = None
) -> ProviderDescriptor:
    """This provider's declared capability set (ARCH-04).

    `hooks` names Grok's native hook file (`grok_hooks.py`), which is what lets the prompt relay
    queue for it (DEC-099). `remote_control` is Grok's panel switch: its control reads the
    panel on demand and presses only what it read (`docs/acceptance-grok-remote-control.md`).
    `usage` is deliberately NOT None:
    its session read answers "nothing on disk", which renders as "not reported by this agent";
    a None here
    would render "no conversation matched yet" forever (DEC-061 — the two must never
    conflate; the fold regression test pins the consequence). A running session's context comes
    from `context_screen` instead. The account read answers the
    same unless the owner's switch is wired and on (`_usage`).

    The two keyword arguments are the owner's switch for the account read and the home the
    Cursor CLI's login lives under, both handed down by the composition root (DEC-046).
    """
    conversations = GrokConversations(home)
    return ProviderDescriptor(
        ProfileId("cursor-agent"),
        glyph="🔶",
        name="Grok",
        # Measured 2026-12-22 on Grok 2.0.25: a launch with `--permission-mode` starts in the
        # mode named, whatever its own settings say. A resume passes the same argument.
        permission_presets=tuple(PermissionPreset),
        launch_permissions=LaunchPermissions.reviewed(
            ProfileId("cursor-agent"),
            PermissionPreset.ASK,
            PermissionPreset.APPROVE_FOR_ME,
            PermissionPreset.FULL_ACCESS,
        ),
        model_defaults=ModelDefaults(
            ProfileId("cursor-agent"),
            ModelDefaultWay.LAUNCH,
            ("none", "minimal", "low", "medium", "high", "xhigh", "max"),
        ),
        # Measured on 2.0.25 (`docs/acceptance-grok-mode-steps.md`): Shift+Tab steps between Ask
        # (Agent) and Approve for me (auto-review), passing plan, ask and always-approve. Full
        # access stays launch-only (DEC-133): only a session started with it shows always-approve.
        # Both surfaces carry the declared note because Grok saves the change to its config.
        live_permissions=GrokLivePermissions,
        # One `Ctrl+C` ended an answer and a running command and fired `StopCancelled`; `Esc` did
        # nothing. Onto a draft it clears the draft and the turn goes on (2.0.25, 2026-12-22,
        # `docs/acceptance-2026-12-21-grok-interrupt.md`).
        turn_interrupt=InterruptKey(
            "C-c", keeps_draft=False, cut_off=r"^ +Turn cancelled by user in "
        ),
        ask_answers=lambda context: GrokAskAnswers(context.pane, context.newest),
        standing_card=standing_card,
        sessions=partial(_sessions, conversations),
        # A restart resume launches `--resume <id>` only for an id Grok's own record holds for
        # the session's folder (Task 4.2, measured 2026-12-08).
        confirm_resume=conversations.holds,
        usage=_usage(limits_switch, home),
        hooks="grok",
        remote_control=host_remote_control(),
        activity=HOOK_LICENCE,
        trust_dialog=GROK_TRUST_DIALOG,
        composer=GROK_COMPOSER,
        # Grok's exhaustion screen is unmeasured (BL-112).
        limit_screen=None,
        # Grok writes its context nowhere this project reads, and draws it in its header.
        context_screen=header_context,
        adopt_template=GROK_ADOPT_TEMPLATE,
        # Grok 2.0.25 wrote its note where asked, and a fresh one carried on from it
        # (`docs/acceptance-2026-12-21-grok-note-rollover.md`).
        note_rollover=True,
        limits_source=LIMITS_SOURCE,
        # Its windows are pools of a month, or the one period its own usage names.
        limits_layout=RowLayout.CELLS,
        screen_check=GROK_SCREEN_CHECK,
        # Grok Build binds F2: the console's prefix-F2 forward must reach its pane.
        reserved_keys=frozenset({"F2"}),
        # The vendor can repoint the alias under a live pane, so each pane is read for the
        # program it runs and gets no keys until it is Grok (DEC-177).
        program=VerifiedProgram(
            GROK,
            "Grok Build",
            version_line=GROK_VERSION_LINE,
            # Grok Build also runs Claude- and Codex-format hooks; this switch was measured to
            # stop it running the Claude ones (grok-build-migration Stage 1 handoff).
            environment={"GROK_CLAUDE_HOOKS_ENABLED": "0"},
        ),
    )
