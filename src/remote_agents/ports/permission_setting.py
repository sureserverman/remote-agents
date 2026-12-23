"""Persist each agent's permission default; invalid reads and failed writes raise explicitly."""

from typing import Protocol

from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import PermissionPreset


class PermissionSettingPort(Protocol):
    async def read(self, profile_id: ProfileId) -> PermissionPreset: ...

    async def write(self, profile_id: ProfileId, value: PermissionPreset) -> None: ...
