"""Change a running session's permissions, addressed by the session.

A launch preset is told before the agent starts (`server_permissions`, `launch_permissions`);
a thread preset is told on a shared server (`thread_permissions`). This port is the one seam a
provider declares when the owner may change a running session's permissions from either
surface: the choices it offers live and how one is applied, keyed by the managed session.

Nothing here names a provider (DEC-122): a provider's vertical declares what its running
sessions offer and how a choice is applied, and both surfaces read that declaration.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import PermissionPreset

if TYPE_CHECKING:
    from remote_agents.ports.agent_server import AgentServers
    from remote_agents.ports.ask_answer import AskPane
    from remote_agents.ports.mode_changes import ModeChanges
    from remote_agents.ports.turn_interrupt import PresentConversation


@dataclass(frozen=True, slots=True)
class LivePermissionOutcome:
    """What a live change did. `reason` is owner-readable, holds no secret, and is None only
    when the change was made. `retryable` is False when another pass cannot clear the refusal:
    the request stays recorded and the owner may pick it again."""

    changed: bool
    reason: str | None = None
    retryable: bool = True

    @classmethod
    def done(cls) -> LivePermissionOutcome:
        return cls(True)

    @classmethod
    def refused(cls, reason: str, *, retryable: bool = True) -> LivePermissionOutcome:
        return cls(False, reason, retryable)


class LivePermissions(Protocol):
    """One provider's live choices and their session-addressed applier."""

    @property
    def choices(self) -> Collection[PermissionPreset]:
        """The presets a running session can be changed to, in the provider's declaration."""
        ...

    @property
    def note(self) -> str | None:
        """What both surfaces add beside each live choice, or None when there is nothing to say."""
        ...

    async def apply(self, session_id: SessionId, preset: PermissionPreset) -> LivePermissionOutcome:
        """Change this session's permissions to `preset` and say what was done or why not."""
        ...

    async def shows(self, session_id: SessionId, preset: PermissionPreset) -> bool | None:
        """Whether the session's own screen says it is on `preset` now. Reads only. None when
        the screen does not say, or the agent draws no mode there."""
        ...


@dataclass(frozen=True, slots=True)
class LivePermissionsContext:
    """What the composition hands a vertical to build its session-addressed applier."""

    activity_directory: Path
    pane: AskPane
    present_conversation: PresentConversation
    mode_changes: ModeChanges
    """Where a change made of keys is held, from before the first one."""
    servers: Mapping[ProfileId, AgentServers] | None = None


type LivePermissionsFactory = Callable[[LivePermissionsContext], LivePermissions]
