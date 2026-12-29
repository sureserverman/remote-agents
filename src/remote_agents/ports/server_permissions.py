"""Give a session its permission preset on its agent's server, before its pane opens.

For an agent whose turns run in a server (`ports.agent_server`) and whose sessions carry their own
permission rules there. Told before the pane, so no turn runs without them; told once, so a running
session is not changed through here. `ports.thread_permissions` is the other shape: an agent told
after launch, whose running sessions can be.
"""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from typing import Protocol

from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.agent_server import AgentServerAddress


class ServerPermissions(Protocol):
    @property
    def presets(self) -> Collection[PermissionPreset]:
        """The presets this agent's rules can express, the agent's own configuration aside."""
        ...

    @property
    def limits(self) -> str:
        """What the owner must know before choosing one: which rules it outranks, how long it
        lasts. Shown with the choices on both surfaces."""
        ...

    async def set(
        self,
        address: AgentServerAddress,
        conversation: str,
        folder: Path,
        preset: PermissionPreset,
        *,
        create: bool = False,
    ) -> bool:
        """Make `conversation` carry `preset`, creating it in `folder` when it is new.

        True only once the server has been read back holding it. `PROVIDER_DEFAULT` takes away what
        an earlier launch set here and leaves any other rules alone. False holds the launch: the
        agent would otherwise run with more freedom than the owner chose.

        `create` asks for a new conversation to exist even when the preset gives it no rule,
        because a default model is owed to it. One that could not be created holds nothing: the
        agent makes it at its first prompt, on the owner's own configuration either way.
        """
        ...
