"""How to start one agent with no login, so a new version's screens can be checked.

An agent update can change its screen so that no pattern reads it, and then every message to
it is refused (Codex 0.174, 2026-12-04). The screen check starts the installed agent in a
throwaway home, types a draft key by key and reads the screen back, without pressing Enter: no
turn runs and no quota is spent. A `ScreenCheck` is what one agent needs for that, declared in
its own vertical (DEC-070); the running is `adapters/tmux/screen_check.py`'s.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from remote_agents.ports.provider_descriptor import OwnerDialog, ProviderDescriptor

_NOTHING: Mapping[str, str] = MappingProxyType({})

NO_RECIPE = "needs a login"
"""What a descriptor declaring no `ScreenCheck` means, in the owner's words."""

NOT_ON_THIS_PLATFORM = "measured on Linux only"
"""Why a host other than Linux is not checked (DEC-155, BL-150)."""

NO_COMPOSER = "declares no composer"
"""Why a descriptor with a recipe but no composer screen is not checked."""

STOPPED = "stopped with the service"
"""Why a check stopped with the service learned nothing; the next start checks again."""


@dataclass(frozen=True, slots=True)
class ScreenCheck:
    """What one agent needs to reach its composer in a throwaway home with no login.

    The literal `{home}` and `{project}` in a file's contents, an environment value or an
    argument are replaced with the throwaway home and project folder -- replaced, not
    `str.format`ted, so a JSON file's own braces need no escaping. Nothing here may name a path
    outside them: a recipe that reached the owner's own home could read or overwrite a real
    login.
    A descriptor declaring `None` says the agent cannot reach its composer without a login,
    so its screens are never checked (OD-1).
    """

    files: Mapping[str, str] = field(default_factory=lambda: _NOTHING)
    """Files to write before the start: a path relative to the home, and its contents."""
    environment: Mapping[str, str] = field(default_factory=lambda: _NOTHING)
    """Environment variables set beside the home and XDG folders the check always sets."""
    arguments: tuple[str, ...] = ()
    """Arguments after the agent's executable."""
    shell_mode: bool = False
    """Whether to check shell mode too: `!` and a pasted line read back as a shell command."""
    opening_keys: tuple[str, ...] = ()
    """tmux key names pressed once, after the agent draws an opening screen only the owner may
    answer and before the idle step: Grok Build's `Escape` leaves its sign-in screen signed out.
    Never a key that submits a line; the check never sends one."""
    idle_dialog: OwnerDialog | None = None
    """The one owner dialog that may stand in for idle, and only over an empty composer: Grok
    Build's signed-out notice. Any other dialog still fails the idle step."""


@dataclass(frozen=True, slots=True)
class InstalledAgent:
    """An agent found on this host, and the version its `--version` printed."""

    executable: Path
    version: str
    version_line: str = ""
    """The whole first line `--version` printed, which says whether an alias still runs
    its profile's declared program (BL-155); `version` is only its number."""


class ScreenCheckOutcome(Enum):
    PASS = "pass"
    """Every step read the way the relay and the binder need before they press `Enter`."""
    FAIL = "fail"
    """A step did not read; messages to this agent version would be refused."""
    NOT_CHECKED = "not checked"
    """The check could not run (no recipe, no composer, not installed); `reason` says why."""


@dataclass(frozen=True, slots=True)
class ScreenCheckResult:
    outcome: ScreenCheckOutcome
    reason: str | None = None
    """Why a FAIL or NOT_CHECKED came out, in words fit for the owner."""
    step: str | None = None
    """The step a FAIL stopped at: `idle`, `draft`, `shell-start` or `shell-paste`."""
    captures: Path | None = None
    """The folder a FAIL's captures were kept in; None otherwise."""


class ScreenChecker(Protocol):
    def check(
        self, descriptor: ProviderDescriptor, executable: Path, version: str
    ) -> ScreenCheckResult:
        """Start `executable` in a throwaway home, read its screens, and remove every trace.

        Blocking, and bounded: a caller on the event loop runs it in a thread."""
        ...

    def cancel(self) -> None:
        """End a running check at its next poll and refuse later ones: the service is stopping."""
        ...


@dataclass(frozen=True, slots=True)
class ScreenCheckRecord:
    """The last check of one agent, and the versions it was made for.

    The service checks again only when `agent_version` or `remote_agents_version` changes: the
    screens are the agent's, and the patterns reading them are remote-agents'."""

    profile: str
    agent_version: str
    remote_agents_version: str
    outcome: ScreenCheckOutcome
    checked_at: datetime
    reason: str | None = None
    step: str | None = None
    captures: str | None = None
    agent_name: str | None = None
    """The program checked, where the profile's alias may run more than one (BL-155)."""


class ScreenCheckLedger(Protocol):
    def read(self) -> Mapping[str, ScreenCheckRecord]:
        """The last record of each agent checked, by profile; empty when none is kept."""
        ...

    def write(self, record: ScreenCheckRecord) -> None:
        """Keep `record` as its profile's last, replacing the one before."""
        ...
