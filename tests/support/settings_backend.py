"""A backend with a Settings row of every kind, over fakes: the words are the real declarations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from backends import (
    FakeHostPairingService,
    SessionUseCaseDouble,
    backend_for,
    declared_remote_defaults,
    with_declared_limits,
)

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.application.backend import Backend
from remote_agents.application.permission_presets import PermissionSettings
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    RemoteControlDefault,
)


class _NoSessions(SessionUseCaseDouble):
    async def refresh_readiness(self) -> tuple:
        return ()

    async def list_sessions(self) -> tuple:
        return ()


class Stored:
    """A setting's port over a value in memory."""

    def __init__(self, value: object) -> None:
        self.value = value

    async def read(self, *_of: object) -> object:
        return self.value

    async def write(self, *of_and_value: object) -> None:
        self.value = of_and_value[-1]


class _Switch:
    """A switch of this computer with the words its vertical declares."""

    def __init__(self, spec, connection: HostConnection) -> None:  # noqa: ANN001
        self.spec = spec
        self.reading = HostRemoteControlStatus.observed(
            connection, server_name="workbench" if connection is HostConnection.CONNECTED else None
        )

    async def status(self) -> HostRemoteControlStatus:
        return self.reading


def whole_backend(
    *, hosts: Mapping[str, HostConnection] | None = None, **fields: object
) -> Backend:
    """`hosts` is what a switch of this computer reads, off for one it does not name; `fields`
    replace whole fields of the `Backend`."""
    declared = {str(d.profile_id): d for d in provider_descriptors()}
    backend = backend_for(
        sessions=_NoSessions(),
        projects=object(),
        catalogue=(),
        refresh_catalogue=lambda: (),
        host_pairing=FakeHostPairingService(),
        host_remote_controls={
            d.profile_id: _Switch(
                d.remote_control, (hosts or {}).get(name, HostConnection.DISABLED)
            )
            for name, d in declared.items()
            if d.remote_control is not None
        },
        remote_control_defaults=declared_remote_defaults(
            claude=Stored(RemoteControlDefault.ON), agy=Stored(RemoteControlDefault.OFF)
        ),
    )
    backend = with_declared_limits(
        backend,
        claude=Stored("status-line"),
        cursor_agent=Stored("off"),
        opencode=Stored("off"),
        agy=Stored("off"),
    )
    return replace(
        backend,
        **{
            "early_reset_notice": Stored("1h"),
            "resume_after_limit": Stored(True),
            "resume_interrupted": Stored(True),
            "auto_rollover": Stored(False),
            "permission_presets": PermissionSettings(
                Stored(PermissionPreset.ASK),
                profiles={ProfileId("codex"): tuple(PermissionPreset)},
                names={ProfileId("codex"): "Codex", ProfileId("pi"): "Pi"},
            ),
            **fields,
        },
    )
