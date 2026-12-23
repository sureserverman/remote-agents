"""Pi's activity reporting: the one file the installer owns, and what its reports may record."""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType

from remote_agents.adapters.agents.hook_settings import (
    HookInstallError,
    _HookProvider,
    _OwnedFile,
)
from remote_agents.adapters.agents.pi.extension import (
    EXTENSION_FILE,
    EXTENSION_MARKER,
    extension_source,
)
from remote_agents.ports.agent_activity import ActivityKind, ActivitySource
from remote_agents.ports.provider_descriptor import EventLicence, HookLicence, TurnEdge

#: The events the extension reports. It listens to `agent_end` too, and reports none.
INSTALLED_EVENTS = ("session_start", "agent_start", "agent_settled")

_ROOT_VARIABLE = "PI_CODING_AGENT_DIR"


def _agent_folder(value: str, home: Path) -> Path:
    """The folder Pi 0.85.1 reads from its variable, which it expands a leading `~` in.

    It resolves a relative one against each session's own folder, so no one file would serve
    them all. A `file:` address is refused rather than decoded.
    """
    if value == "~" or value.startswith("~/"):
        return home / value[2:].lstrip("/")
    if not value.startswith("/"):
        raise HookInstallError(
            f"{_ROOT_VARIABLE} is {value!r}; give Pi's folder as a full path, or one from `~/`"
        )
    return Path(value)


PROVIDER = _HookProvider(
    "pi",
    Path(".pi") / "agent" / EXTENSION_FILE,
    INSTALLED_EVENTS,
    root_variable=_ROOT_VARIABLE,
    root_parts=2,
    read_root=_agent_folder,
    owned_file=_OwnedFile(marker=EXTENSION_MARKER, render=extension_source),
)

HOOK_LICENCE = HookLicence(
    events=MappingProxyType(
        {
            "session_start": EventLicence(means_nothing=True),
            "agent_start": EventLicence(turn=TurnEdge.STARTS),
            "agent_settled": EventLicence(
                kinds_by_reason=MappingProxyType({"finished": ActivityKind.COMPLETED}),
                discriminating_fields=("reason",),
                turn=TurnEdge.ENDS,
            ),
        }
    ),
    source=ActivitySource.HOOK_EXCLUSIVE,
    reports=frozenset({ActivityKind.COMPLETED}),
)
