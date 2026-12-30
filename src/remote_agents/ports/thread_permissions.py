"""Set a running thread's permissions on the provider's shared server, after launch.

No permission preset is a launch argument (`domain.profiles.PermissionPreset`): Codex runs a TUI
started with any config override on an embedded app server, off the shared daemon, and so
without Codex Remote Control. A provider whose threads live on a shared server declares this
port in its descriptor (`ProviderDescriptor.thread_permissions`) and applies a preset to a
thread the service already knows is the session's (DEC-128, DEC-138). Nothing here names a
provider (DEC-122).
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from remote_agents.domain.profiles import PermissionPreset


class ThreadPermissionsError(Exception):
    """The preset could not be applied. `reason` is short, owner-readable and holds no secret.

    `not_loaded` says the server does not have the thread, which a pane that is still starting,
    or one reloading after the server restarted, fixes by itself: the caller may wait.
    `not_offered` says this server does not have the call at all, which only another one can fix.
    """

    def __init__(self, reason: str, *, not_loaded: bool = False, not_offered: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.not_loaded = not_loaded
        self.not_offered = not_offered


class ThreadPermissions(Protocol):
    """Apply one preset to one thread, or raise `ThreadPermissionsError` saying why not."""

    async def apply(
        self,
        thread_id: str,
        preset: PermissionPreset,
        *,
        writable_roots: tuple[Path, ...] = (),
    ) -> None:
        """Set the preset. `writable_roots` are folders outside the thread's own workspace that
        a sandboxed preset also lets it write: only a cross-project successor's source handoff
        folder, as the owner ruled for BL-144. A preset with no sandbox, or none at all, ignores
        them."""
        ...

    async def apply_model(
        self,
        thread_id: str,
        model: str,
        effort: str | None = None,
    ) -> None:
        """Give this thread its default model and optional effort, once after launch."""
        ...

    async def server_identity(self) -> str | None:
        """Which server instance is running, or None when that cannot be read.

        Opaque, and equal only for the same running instance: a restarted server has forgotten
        what was applied, so a changed identity means every thread is owed its preset again.
        """
        ...
