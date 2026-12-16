"""The host-level Remote Control use case: policy, command types, and the service.

A sibling of `session_actions.remote_control_directions`, not a generalisation of it. The
pane toggle's subject is one live owned Claude session; this one's subject is the machine.
Folding them into a single function would produce one whose argument means two different
things depending on who called it, and both surfaces would then have to know which.

The two once shared the vocabulary by identity rather than by agreement --
`HOST_REMOTE_CONTROL_LABELS` **was** `REMOTE_CONTROL_LABELS`, because both subjects offered
the same two directions and re-stating two identical strings in two modules is the drift
DEC-007 exists to end.

**That alias is gone as of 2026-09-11, and its going is the sibling rule being honored
rather than broken.** The pane toggle became one button whose direction is read from the
pane when the owner presses it, so its table holds a single direction-free word. This one
still offers a direction per press: the daemon's enrollment is a persisted preference this
project reads over a socket, not a screen it can classify on demand, so "which way" is still
a rendering-time question here and "on" / "off" are still the honest labels for it. One
object could no longer carry both truths, and the drift the identity prevented is prevented
now by `tests/unit/application/test_host_remote_control_policy.py`, which pins this table's
contents and that the two no longer overlap.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from enum import StrEnum

from remote_agents.application.errors import DuplicateCommandError
from remote_agents.application.reconcile import SessionLocks
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    PairingCode,
    RemoteControlState,
)
from remote_agents.ports.host_pairing import (
    HostPairing,
    PairingFailure,
    PairingLink,
    PairingReading,
    PairingState,
    RemoteRouteState,
    ServiceAvailability,
    ServiceConfiguration,
)
from remote_agents.ports.host_remote_control import DaemonGuard, HostRemoteControl
from remote_agents.ports.provider_errors import ProviderUnavailable
from remote_agents.ports.session_store import SessionStore

TOGGLE_WAIT_SECONDS = 30.0
"""How long a Remote Control change waits for a Codex launch, resume or trust answer to finish
starting (BL-037). A launch holds the guard through its startup budget (20 s) and its daemon
handshake, so 30 s outlasts one that is merely slow; past it the change is refused by name."""

#: What each direction is called on screen. This host's own table since 2026-09-11 -- see the
#: module docstring for why it stopped being the pane toggle's, and what replaced the alias
#: as the guard against the two drifting apart.
HOST_REMOTE_CONTROL_LABELS: dict[RemoteControlState, str] = {
    RemoteControlState.ACTIVE: "Remote Control on",
    RemoteControlState.INACTIVE: "Remote Control off",
}

#: What the fact itself is called. Named for the provider because the subject is the host:
#: an owner who already knows the Claude pane toggle would otherwise read a bare "Remote
#: Control" as that one, and act on the wrong machine-versus-pane assumption.
HOST_REMOTE_CONTROL_TITLE = "Codex Remote Control"

#: The connections in which there is a live relay link to pair a phone *to*. Pairing while
#: disabled would mint a code that expires unused, which reads to an owner as a broken
#: feature rather than as an action that was never available.
_PAIRABLE = frozenset({HostConnection.CONNECTED, HostConnection.CONNECTING})

#: The direction worth offering for each reading. ERRORED offers both for the reason the
#: pane policy offers both on an unknown observation: acting on a guess is the failure this
#: kind of function exists to avoid, not to introduce. DAEMON_ABSENT offers "on" because
#: that is the action that would make the host reachable, even though its *state* is UNKNOWN
#: -- which is why this table keys off the connection and not the derived state.
_DIRECTIONS: dict[HostConnection, tuple[RemoteControlState, ...]] = {
    HostConnection.CONNECTED: (RemoteControlState.INACTIVE,),
    HostConnection.CONNECTING: (RemoteControlState.INACTIVE,),
    HostConnection.DISABLED: (RemoteControlState.ACTIVE,),
    HostConnection.DAEMON_ABSENT: (RemoteControlState.ACTIVE,),
    HostConnection.ERRORED: (RemoteControlState.ACTIVE, RemoteControlState.INACTIVE),
    # Both, for the same reason ERRORED offers both and a different one besides: a boundary
    # that would not answer is frequently transient, and the owner pressing a direction is
    # how they find out whether it still will not. What must NOT happen is the surface
    # naming this "errored" -- see the member's own docstring.
    HostConnection.UNREACHABLE: (RemoteControlState.ACTIVE, RemoteControlState.INACTIVE),
}


def host_remote_control_directions(
    status: HostRemoteControlStatus | None,
) -> tuple[RemoteControlState, ...]:
    """Which directions a surface should offer for this host's Remote Control.

    `None` means the composition wired no host-level toggle at all -- a declared absence
    (DEC-061), not a failure -- and the answer is `()`. Returning that rather than raising
    lets a surface render this without first consulting a separate availability predicate it
    could then disagree with, which is the shape `remote_control_directions` already uses.
    """
    if status is None:
        return ()
    return _DIRECTIONS[status.connection]


def pair_available(status: HostRemoteControlStatus | None) -> bool:
    """Whether offering `Pair` would produce a code that can actually pair anything."""
    if status is None:
        return False
    return status.connection in _PAIRABLE


@dataclass(frozen=True, slots=True)
class HostRemoteControlCommand:
    """One owner-issued host toggle, carrying no session because its subject is the host.

    That absence is the whole structural difference from `RemoteControlCommand`, and it is
    the reason this is a separate type rather than that one with an optional field: a
    session id that is sometimes meaningful is a field every reader has to ask about.
    """

    desired_state: RemoteControlState
    idempotency_key: str

    def __post_init__(self) -> None:
        if self.desired_state is RemoteControlState.UNKNOWN:
            raise ValueError("remote control state must be active or inactive")


@dataclass(frozen=True, slots=True)
class PairCommand:
    """One owner-issued request to mint a pairing code."""

    idempotency_key: str


class HostRemoteControlService:
    """Drive this host's Remote Control: serialised, claimed once, and fail-closed.

    **Why a lock of its own, and what it does not give.** `SessionLocks.operation()` is a
    drain counter, not a mutex -- it increments, clears an event, and yields, so two callers
    inside it run concurrently by design. `SessionService`'s mutations get their exclusion
    from `for_session(...)` beside it, and a host action has no session to key on. So this
    service owns one lock, because it has exactly one subject: the machine.

    Stated precisely, since the neighbouring guarantee is easy to assume: this lock
    serialises *host toggles against each other*. Toggles against launches are the
    `DaemonGuard`'s job (BL-037). Every toggle that changes the preference restarts the
    daemon, and a Codex pane still in its daemon handshake exits when that happens. So a
    toggle holds the guard that `SessionService` holds across a Codex launch, resume or trust
    answer, waiting up to `TOGGLE_WAIT_SECONDS` for one to finish starting. A launch from
    outside remote-agents takes no guard and still races; that residual is accepted.

    **The lock is per-process, and the subject is not.** `compose_backend` is called
    independently by the TUI and the bot compositions, each minting its own `SessionLocks`
    and its own service with its own lock. So this serialises host toggles *within one
    process*; an owner toggling from the terminal while the phone toggles from the bot gets
    two concurrent calls to one daemon, with distinct idempotency keys the shared SQLite
    claim cannot join. That is DEC-005's accepted multi-writer world and the operation
    converges rather than corrupting -- but it is stated here because the rest of this
    docstring is careful about what is not provided, and this is the qualifier that applies
    to its own lock.

    `operation()` is still entered, and earns its place for the other reason: an enable in
    flight is a network round trip that enrols this machine, and shutdown should finish it
    rather than abandon it half-done. `serve` drains the one lock set this shares with
    `SessionService` before it cancels its passes (BL-130), so an enable in flight at a stop
    is waited on for up to `DRAIN_TIMEOUT_SECONDS`, and one that outlasts that bound is cut
    off as every shutdown did before. The local TUI drains nothing on exit, so an enable it
    started is still abandoned when its window closes.
    """

    def __init__(
        self,
        control: HostRemoteControl,
        store: SessionStore,
        locks: SessionLocks,
        *,
        guard: DaemonGuard | None = None,
    ) -> None:
        self._control = control
        self._store = store
        self._locks = locks
        self._host_lock = asyncio.Lock()
        self._guard = guard

    async def aclose(self) -> None:
        """Reclaim whatever the provider boundary opened, if it can be reclaimed.

        Codex's adapter keeps one `codex app-server proxy` child alive from the first
        `status()` onward. That is one helper process per service, not one per call -- the
        composition builds exactly one of these -- so this is orderly shutdown rather than a
        leak being plugged. Tolerant of a port that has no `aclose`, because the protocol
        does not require one: a provider whose boundary opens nothing has nothing to close.
        """
        close = getattr(self._control, "aclose", None)
        if close is None:
            return
        # Under the same lock the toggles take. Closing the proxy's pipes out from under an
        # in-flight `set_state` would break this class's fail-closed promise at exactly the
        # moment its own docstring says matters most -- the mid-flight call would fail with
        # something that is not `ProviderUnavailable`, so the `except` that exists to turn a
        # failure into a reading would not catch it.
        async with self._host_lock:
            await close()

    async def status(self) -> HostRemoteControlStatus:
        """Read the host's Remote Control. Unlocked, unclaimed, and it never raises.

        Unlocked because a surface rendering a list would otherwise block a toggle the owner
        is trying to issue -- the reason `trust_state` is unlocked too. Unclaimed because a
        read that burns an idempotency key would exhaust the key space by being looked at.

        A `ProviderUnavailable` becomes UNREACHABLE rather than propagating: this answer is rendered
        into a status line by surfaces that have one branch for a reading and none for a
        traceback, and "the daemon would not answer" IS a reading.
        """
        try:
            return await self._control.status()
        except (ProviderUnavailable, OSError):
            return HostRemoteControlStatus.observed(HostConnection.UNREACHABLE, server_name=None)

    async def set_state(self, command: HostRemoteControlCommand) -> HostRemoteControlStatus:
        """Flip this host's Remote Control once for an exact owner press.

        A press that ends in an ERRORED or UNREACHABLE reading has still burned its key, so a
        redelivery of that same press is refused as "already handled" for something that
        demonstrably did not happen. Harmless because both surfaces mint a fresh key per
        press -- the owner presses again and gets a real attempt -- but written down because
        the two operations on this service read inconsistently side by side otherwise, and
        `pair`'s docstring explains the same trade in the opposite direction.

        **A launch still starting refuses the toggle by name.** The guard is waited on for up
        to `TOGGLE_WAIT_SECONDS`, before the key is claimed; past that this raises
        `CodexRemoteControlBusy` with nothing run and the key unspent.
        """
        guard = (
            contextlib.nullcontext()
            if self._guard is None
            else self._guard.hold(TOGGLE_WAIT_SECONDS, alone=True)
        )
        # The guard first, holding nothing else, as `SessionService.launch` takes it: a toggle
        # waiting out a starting launch is not yet an operation, so a shutdown does not wait
        # for it.
        async with guard, self._locks.operation(), self._host_lock:
            if not await self._store.claim_idempotency_key(command.idempotency_key):
                raise DuplicateCommandError("host remote control callback was already handled")
            try:
                return await self._control.set_state(command.desired_state)
            except (ProviderUnavailable, OSError):
                return HostRemoteControlStatus.observed(
                    HostConnection.UNREACHABLE, server_name=None
                )

    async def pair(self, command: PairCommand) -> PairingCode:
        """Mint one pairing code for one owner press, and store none of it.

        Claimed for a sharper reason than the toggle's: two codes minted from one press are
        two live secrets, and only one of them is on the owner's screen.

        **The key is burned before the code is minted, and stays burned if the mint fails.**
        That ordering is deliberate and it is the safe one -- claiming afterwards would let a
        redelivered callback mint a second secret -- but its cost is worth naming: a `pair`
        that fails validation *after* `codex` has already produced a code leaves a live
        secret nobody rendered and nobody can revoke from here. It expires on its own. Both
        surfaces mint a fresh key per press, so the owner is never stuck; the exposure is the
        unrendered code's lifetime, not the owner's ability to retry.

        Unlike the two paths above, a failure here RAISES. There is no honest empty
        `PairingCode` to answer with -- a surface must render "that did not work" rather
        than a box the owner would try to read out (DEC-013).
        """
        async with self._locks.operation(), self._host_lock:
            if not await self._store.claim_idempotency_key(command.idempotency_key):
                raise DuplicateCommandError("host pairing callback was already handled")
            return await self._control.pair()


# --------------------------------------------------------------------------- OpenCode pairing


class PairingAction(StrEnum):
    """A host pairing transition an owner can ask for, with its impact in structured flags."""

    START_SERVICE = "start_service"
    STOP_SERVICE = "stop_service"
    PAIR_LOCAL = "pair_local"
    PAIR_REMOTE = "pair_remote"
    DISABLE_ROUTE = "disable_route"
    REVOKE_CLIENTS = "revoke_clients"


@dataclass(frozen=True, slots=True)
class PairingImpact:
    """What a transition changes, as facts a surface words in its own language (DEC-043)."""

    starts_shared_service: bool = False
    stops_shared_service: bool = False
    interrupts_shared_service: bool = False
    disconnects_clients: bool = False
    exposes_host_to_internet: bool = False
    disables_remote_route: bool = False
    revokes_granted_access: bool = False
    issues_credential: bool = False


@dataclass(frozen=True, slots=True)
class PairingProposal:
    """A read-only description of one intended transition and its impact.

    `allowed=False` carries the structured refusal; nothing is mutated by proposing.
    """

    action: PairingAction
    impact: PairingImpact
    reading: PairingReading
    allowed: bool
    refusal: PairingFailure | None


@dataclass(frozen=True, slots=True)
class PairingOutcome:
    """What actually happened: the fresh reading, optional link, and any refusal."""

    action: PairingAction
    reading: PairingReading
    refusal: PairingFailure | None = None
    link: PairingLink | None = None

    @property
    def succeeded(self) -> bool:
        return self.refusal is None


def _unreadable_reading() -> PairingReading:
    return PairingReading(
        PairingState.UNREADABLE,
        False,
        configured=ServiceConfiguration.UNREADABLE,
        availability=ServiceAvailability.UNREADABLE,
        route=RemoteRouteState.UNREADABLE,
    )


def _reading_signature(reading: PairingReading) -> tuple[object, ...]:
    identity = reading.identity
    return (
        reading.state,
        reading.configured,
        reading.availability,
        reading.route,
        reading.remote_route,
        reading.identity_verified,
        None
        if identity is None
        else (identity.verified, identity.service_id, identity.version, identity.pid, identity.url),
    )


def _impact(action: PairingAction, reading: PairingReading) -> PairingImpact:
    serving = reading.availability is ServiceAvailability.SERVING
    if action is PairingAction.START_SERVICE:
        return PairingImpact(starts_shared_service=True)
    if action is PairingAction.STOP_SERVICE:
        return PairingImpact(
            stops_shared_service=True,
            interrupts_shared_service=serving,
            disconnects_clients=serving,
        )
    if action is PairingAction.PAIR_LOCAL:
        return PairingImpact(issues_credential=True)
    if action is PairingAction.PAIR_REMOTE:
        return PairingImpact(
            exposes_host_to_internet=True,
            issues_credential=True,
        )
    if action is PairingAction.DISABLE_ROUTE:
        return PairingImpact(
            disables_remote_route=True,
            interrupts_shared_service=serving,
            disconnects_clients=serving,
        )
    return PairingImpact(
        revokes_granted_access=True,
        interrupts_shared_service=serving,
        disconnects_clients=True,
    )


class HostPairingService:
    """Coordinate OpenCode's host pairing with claims, freshness and explicit confirmation.

    Reads are unlocked and fail closed to an UNREADABLE reading. A proposal is read-only; a
    confirmation re-reads the current state, refuses a proposal whose reading went stale, and
    only then claims its idempotency key and drives the provider boundary. The adapter holds
    the cross-process file lock around mutations; this service adds the in-process lock and
    participates in the app's shutdown drain. `confirmed=False` is the Cancel path and never
    claims a key or calls the boundary.
    """

    def __init__(
        self,
        pairing: HostPairing,
        store: SessionStore,
        locks: SessionLocks,
    ) -> None:
        self._pairing = pairing
        self._store = store
        self._locks = locks
        self._host_lock = asyncio.Lock()

    async def reading(self) -> PairingReading:
        try:
            return await self._pairing.reading()
        except (ProviderUnavailable, OSError):
            return _unreadable_reading()
        except Exception:  # noqa: BLE001 - a reading never raises into a surface
            return _unreadable_reading()

    async def _cleanup_ready(self) -> bool:
        try:
            return bool(await self._pairing.cleanup_ready())
        except Exception:  # noqa: BLE001 - an unverifiable cleanup is refused
            return False

    async def propose(self, action: PairingAction) -> PairingProposal:
        reading = await self.reading()
        cleanup = (
            await self._cleanup_ready()
            if action in {PairingAction.PAIR_REMOTE, PairingAction.REVOKE_CLIENTS}
            else None
        )
        return self._proposal(action, reading, cleanup)

    def _proposal(
        self,
        action: PairingAction,
        reading: PairingReading,
        cleanup_ok: bool | None,
    ) -> PairingProposal:
        impact = _impact(action, reading)
        refusal = self._refusal(action, reading, cleanup_ok)
        return PairingProposal(
            action=action,
            impact=impact,
            reading=reading,
            allowed=refusal is None,
            refusal=refusal,
        )

    def _refusal(
        self,
        action: PairingAction,
        reading: PairingReading,
        cleanup_ok: bool | None,
    ) -> PairingFailure | None:
        if reading.state is PairingState.UNREADABLE or (
            reading.configured is ServiceConfiguration.UNREADABLE
            or reading.availability is ServiceAvailability.UNREADABLE
            or reading.route is RemoteRouteState.UNREADABLE
        ):
            return PairingFailure.UNREADABLE_STATE
        if action is PairingAction.START_SERVICE:
            if reading.configured is ServiceConfiguration.DISABLED:
                return PairingFailure.DISABLED_CONFIGURATION
            if reading.availability is ServiceAvailability.FOREIGN_LISTENER:
                return PairingFailure.FOREIGN_LISTENER
            if reading.availability is ServiceAvailability.SERVING and reading.identity_verified:
                return PairingFailure.ALREADY_IN_STATE
            if reading.availability is ServiceAvailability.STOPPED:
                return None
            return PairingFailure.SERVICE_NOT_SERVING
        if action is PairingAction.STOP_SERVICE:
            if reading.availability is ServiceAvailability.FOREIGN_LISTENER:
                return PairingFailure.FOREIGN_LISTENER
            if reading.availability in {
                ServiceAvailability.STOPPED,
                ServiceAvailability.ABSENT,
            }:
                return PairingFailure.ALREADY_IN_STATE
            if reading.availability is ServiceAvailability.SERVING and reading.identity_verified:
                return None
            return PairingFailure.SERVICE_NOT_SERVING
        if action is PairingAction.PAIR_LOCAL:
            if reading.configured is ServiceConfiguration.DISABLED:
                return PairingFailure.DISABLED_CONFIGURATION
            if reading.availability is ServiceAvailability.FOREIGN_LISTENER:
                return PairingFailure.FOREIGN_LISTENER
            if (
                reading.availability is not ServiceAvailability.SERVING
                or not reading.identity_verified
            ):
                return PairingFailure.SERVICE_NOT_SERVING
            return None
        if action is PairingAction.PAIR_REMOTE:
            if reading.configured is ServiceConfiguration.DISABLED:
                return PairingFailure.DISABLED_CONFIGURATION
            if reading.availability is ServiceAvailability.FOREIGN_LISTENER:
                return PairingFailure.FOREIGN_LISTENER
            if (
                reading.availability is not ServiceAvailability.SERVING
                or not reading.identity_verified
            ):
                return PairingFailure.SERVICE_NOT_SERVING
            if reading.route in {
                RemoteRouteState.BROKEN,
                RemoteRouteState.UNREADABLE,
            }:
                return PairingFailure.ROUTE_NOT_VALID
            if cleanup_ok is not True:
                return PairingFailure.CLEANUP_UNVERIFIED
            return None
        if action is PairingAction.DISABLE_ROUTE:
            if reading.route is RemoteRouteState.NONE:
                return PairingFailure.ALREADY_IN_STATE
            if reading.availability is ServiceAvailability.FOREIGN_LISTENER:
                return PairingFailure.FOREIGN_LISTENER
            return None
        if reading.availability is ServiceAvailability.FOREIGN_LISTENER:
            return PairingFailure.FOREIGN_LISTENER
        if reading.availability is ServiceAvailability.ABSENT:
            return PairingFailure.SERVICE_NOT_SERVING
        if action is PairingAction.REVOKE_CLIENTS:
            if cleanup_ok is not True:
                return PairingFailure.CLEANUP_UNVERIFIED
            return None
        return PairingFailure.MUTATION_FAILED

    async def confirm(
        self,
        proposal: PairingProposal,
        *,
        idempotency_key: str,
        confirmed: bool,
    ) -> PairingOutcome:
        """Apply a proposed transition only after a fresh explicit confirmation.

        `confirmed=False` is Cancel: it returns NOT_CONFIRMED without reading, claiming or
        mutating. A proposal whose reading no longer matches is STALE_STATE and mutates
        nothing. Every remote exposure needs this fresh confirmation on each call, even when
        the route was already configured by a previous pairing.
        """
        if not confirmed:
            return PairingOutcome(
                action=proposal.action,
                reading=proposal.reading,
                refusal=PairingFailure.NOT_CONFIRMED,
            )
        async with self._locks.operation(), self._host_lock:
            current = await self.reading()
            if _reading_signature(current) != _reading_signature(proposal.reading):
                return PairingOutcome(
                    action=proposal.action,
                    reading=current,
                    refusal=PairingFailure.STALE_STATE,
                )
            cleanup = (
                await self._cleanup_ready()
                if proposal.action in {PairingAction.PAIR_REMOTE, PairingAction.REVOKE_CLIENTS}
                else None
            )
            fresh = self._proposal(proposal.action, current, cleanup)
            if not fresh.allowed:
                return PairingOutcome(
                    action=proposal.action,
                    reading=current,
                    refusal=fresh.refusal,
                )
            if not await self._store.claim_idempotency_key(idempotency_key):
                raise DuplicateCommandError("host pairing callback was already handled")
            link: PairingLink | None = None
            try:
                if proposal.action is PairingAction.START_SERVICE:
                    ok = await self._pairing.enable()
                elif proposal.action is PairingAction.STOP_SERVICE:
                    ok = await self._pairing.disable()
                elif proposal.action is PairingAction.PAIR_LOCAL:
                    link = await self._pairing.pair(remote=False, confirmed=True)
                    ok = link is not None
                elif proposal.action is PairingAction.PAIR_REMOTE:
                    link = await self._pairing.pair(remote=True, confirmed=True)
                    ok = link is not None
                elif proposal.action is PairingAction.DISABLE_ROUTE:
                    ok = await self._pairing.disable_route()
                else:
                    ok = await self._pairing.revoke_clients()
            except (ProviderUnavailable, OSError):
                after = await self.reading()
                return PairingOutcome(
                    action=proposal.action,
                    reading=after,
                    refusal=PairingFailure.MUTATION_FAILED,
                )
            after = await self.reading()
            return self._outcome(proposal.action, after, ok, link)

    def _outcome(
        self,
        action: PairingAction,
        after: PairingReading,
        ok: bool,
        link: PairingLink | None,
    ) -> PairingOutcome:
        if not ok:
            refusal = PairingFailure.MUTATION_FAILED
            if action is PairingAction.START_SERVICE and (
                after.configured is ServiceConfiguration.DISABLED
            ):
                refusal = PairingFailure.DISABLED_CONFIGURATION
            elif action is PairingAction.START_SERVICE and (
                after.availability is ServiceAvailability.FOREIGN_LISTENER
            ):
                refusal = PairingFailure.FOREIGN_LISTENER
            return PairingOutcome(action=action, reading=after, refusal=refusal)
        if action is PairingAction.START_SERVICE:
            if not (
                after.configured is ServiceConfiguration.ENABLED
                and after.availability is ServiceAvailability.SERVING
                and after.identity_verified
            ):
                return PairingOutcome(
                    action=action,
                    reading=after,
                    refusal=PairingFailure.MUTATION_FAILED,
                )
        elif action is PairingAction.STOP_SERVICE:
            if after.availability is not ServiceAvailability.STOPPED:
                return PairingOutcome(
                    action=action,
                    reading=after,
                    refusal=PairingFailure.MUTATION_FAILED,
                )
        elif action in {PairingAction.PAIR_LOCAL, PairingAction.PAIR_REMOTE}:
            if link is None or not (
                after.availability is ServiceAvailability.SERVING and after.identity_verified
            ):
                return PairingOutcome(
                    action=action,
                    reading=after,
                    refusal=PairingFailure.MUTATION_FAILED,
                )
            if action is PairingAction.PAIR_REMOTE and (
                after.route is not RemoteRouteState.CONFIGURED
            ):
                return PairingOutcome(
                    action=action,
                    reading=after,
                    refusal=PairingFailure.ROUTE_NOT_VALID,
                )
        elif action is PairingAction.DISABLE_ROUTE:
            if after.route is not RemoteRouteState.NONE:
                return PairingOutcome(
                    action=action,
                    reading=after,
                    refusal=PairingFailure.ROUTE_NOT_VALID,
                )
        return PairingOutcome(action=action, reading=after, link=link)
