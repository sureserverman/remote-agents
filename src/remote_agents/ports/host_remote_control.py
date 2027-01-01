"""The host-level Remote Control boundary -- one machine's daemon, not one session's pane.

Claude's Remote Control rides `ports/terminal.py`, because its subject is a live owned pane
and the terminal is what can address one. Codex's subject is the shared app-server daemon
this machine runs, which no pane owns and no session identifies, so it gets its own port
rather than a session-shaped argument nobody could supply (DEC-070: one capability, one
package, one descriptor field).

The port declares three verbs. **What "off" does to a daemon is the provider's to say.** Codex's
flips a preference and leaves a daemon running; it never stops the daemon and leaves it down,
because every pane attached to that daemon exits when it goes. Antigravity's stops its daemon,
which no session here is attached to. The CLI spellings are adapter knowledge, named in one module
of each vertical. A provider with no pairing code refuses `pair`, and declares so
(`HostRemoteControlSpec.pairs`), so that no surface offers it.

**Flipping the preference still restarts the daemon, and that is what `DaemonGuard` is for.**
Measured on codex-cli 0.162.1 (`docs/acceptance-2026-10-codex-enable-race.md`): every verb that
changes the preference stops the running backend and starts a new one. A pane past its daemon
handshake reconnects. One still inside it exits. A launch brings up the daemon itself, so a
launch and a flip landing together can kill the pane just launched (BL-037). The guard is one
cross-process lock that both sides hold: a launch until its handshake is drawn, a flip for its
whole run.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Protocol

from remote_agents.domain.models import SessionId
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    PairingAnswer,
    PairingCode,
    PairingLook,
    RemoteControlState,
)


class HostRemoteControl(Protocol):
    """What one provider's host-level Remote Control can be asked.

    Implementations run outside the process and can fail in ways the caller must be able to
    render: `status()` answers with a snapshot for every reachable outcome, including
    `DAEMON_ABSENT` and `ERRORED`, rather than raising for the ordinary ones. When one of
    them genuinely cannot answer it raises `ProviderUnavailable`, which is named in `ports/`
    precisely so a use case can catch it without reaching across the boundary (ARCH-02).
    """

    async def status(self) -> HostRemoteControlStatus:
        """This host's current Remote Control reading, without changing it."""
        ...

    async def set_state(self, desired: RemoteControlState) -> HostRemoteControlStatus:
        """Drive the host to `desired` and answer with the reading that followed.

        `ACTIVE` makes this machine reachable and starts the daemon if it is absent; `INACTIVE`
        ends that, by whatever the provider's own "off" is. Where a change restarts a daemon
        that launches attach to, the caller holds `DaemonGuard` around it.
        `UNKNOWN` is not a destination -- it is what a reading says, never what a caller asks
        for -- and an implementation refuses it.
        """
        ...

    async def pair(self) -> PairingCode:
        """Mint a short-lived manual pairing code, for rendering once and never storing.

        A provider that has none refuses with `ProviderUnavailable`.
        """
        ...


class RemoteControlPane(Protocol):
    """The narrow pane port beside `AskPane` that a panel-driven host switch needs.

    A provider whose switch lives inside one of its panes cannot answer `status()` by looking
    at the pane: a redraw asks for status many times, and opening a panel each time would send
    keys in the middle of the owner's work. A change instead gets one idle, empty, verified
    pane (an existing one, or one the port starts and closes for the purpose), sends only the
    keys a screen it just read allows, and reads the result.
    """

    async def idle_session(self) -> SessionId | None:
        """An idle, empty, verified pane of this agent, or None when none is open."""
        ...

    def temporary_session(self) -> AbstractAsyncContextManager[SessionId | None]:
        """Start a pane kept outside managed sessions for one read-and-press, and end it."""
        ...

    def has_leftover(self) -> bool:
        """Whether a temporary pane is there now: one in use, or one a killed process left."""
        ...

    async def end_leftover(self) -> bool:
        """End it, and say whether there was one. Only the holder of the change lock may ask:
        then no pane is in use, so one that is there was left."""
        ...

    def temporary_folder(self) -> str | None:
        """The fixed folder a temporary pane uses, when one is configured, for its refusals."""
        ...

    async def screen(self, session_id: SessionId) -> str | None:
        """This pane's styled capture, verified to run the agent, or None when unreadable."""
        ...

    async def pane_idle(self, session_id: SessionId) -> bool:
        """Whether this pane shows the agent's empty composer, with no turn or dialog."""
        ...

    async def press_when(
        self, session_id: SessionId, key: str, allowed: Callable[[str], bool]
    ) -> bool:
        """Send one key only onto a screen `allowed` accepts under the pane's key lock."""
        ...

    async def open_command_menu(
        self,
        session_id: SessionId,
        command: str,
        allowed: Callable[[str], bool],
        between: Callable[[str], bool],
    ) -> bool:
        """Type `command` and press Enter, each only onto a screen its predicate accepts."""
        ...


class HostRemoteControlRequests(Protocol):
    """An optional second capability: answering a phone that asks to pair with this computer.

    A provider declares it once its own screen was measured (Grok). One whose Remote Control
    pairs another way (minting a code with `pair`) declares `requests=None`. Each call may open
    the provider's panel, so a surface makes one only for an owner's press, never for a redraw.
    """

    async def waiting(self) -> PairingLook:
        """The phones that ask now, each with a key for one answer."""
        ...

    async def approve(self, key: str) -> PairingAnswer:
        """Approve the phone that `key` was given for, if it still asks exactly as shown."""
        ...

    async def refuse(self, key: str) -> PairingAnswer:
        """Refuse it, on the same condition."""
        ...


@dataclass(frozen=True, slots=True)
class HostRemoteControlSpec:
    """A provider's per-computer Remote Control, as its vertical declares it (DEC-167).

    Both surfaces draw one row from each, in registry order, in the vertical's words. `row` is
    the title of at most 30 cells for a list whose heading already says Remote Control.

    `cautions` says what each direction does, and is drawn before the press, which acts at once
    (DEC-169). `summary` is the sentence of the row's group. `explanations` says what a reading
    means, before a press and as its result; one it does not name is explained in the surface's own
    words for a daemon with a link to a relay. `pairs` says that `pair` can mint a code.
    `launches_share_daemon` says that the provider's launches attach to the daemon a change
    restarts, so both hold `DaemonGuard`. `requests` answers a phone that asks to pair;
    `requests_title` then names the row that looks for one, and `requests_row` is that title in at
    most 30 cells. `requests_need` is the sentence for what a phone needs before it can ask.
    """

    control: HostRemoteControl
    title: str
    row: str
    summary: str
    cautions: Mapping[RemoteControlState, str]
    explanations: Mapping[HostConnection, str] = field(default_factory=dict)
    pairs: bool = False
    launches_share_daemon: bool = False
    requests: HostRemoteControlRequests | None = None
    requests_title: str = ""
    requests_row: str = ""
    requests_need: str = ""


class CodexRemoteControlBusy(RuntimeError):
    """The daemon guard stayed held past this caller's bound (BL-037).

    Raised before anything is changed: a launch refused here has no record and no pane, and a
    toggle refused here ran no `codex` command. Each surface says which side was waiting, so
    the message carries no owner-facing wording.
    """


class DaemonGuard(Protocol):
    """One lock between launches of the daemon's agent and changes to its Remote Control.

    Shared by launches, which do not race each other, and held alone by a change. Cross-process,
    because the bot's service and the local surface both launch and both toggle. `hold` waits
    at most `wait` seconds and then raises `CodexRemoteControlBusy`; a caller holding nothing
    else when it calls this cannot deadlock on it.
    """

    def hold(self, wait: float, *, alone: bool) -> AbstractAsyncContextManager[None]:
        """Hold the guard for the `async with` block, or raise once `wait` has passed.

        `alone=False` for a launch, resume or trust answer; `True` for a change.
        """
        ...
