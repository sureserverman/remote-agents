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
import hashlib
import logging
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from remote_agents.application.errors import DuplicateCommandError
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.reconcile import SessionLocks
from remote_agents.application.relative_time import age as relative_age
from remote_agents.application.session_views import with_project_names
from remote_agents.domain.models import ProfileId, SessionId, SessionRecord, SessionState
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    PairingAnswer,
    PairingCode,
    PairingLook,
    PairingRequest,
    RemoteControlState,
)
from remote_agents.ports.agent_control import AgentControl
from remote_agents.ports.agent_server import AgentServers
from remote_agents.ports.host_pairing import (
    REMOTE_EXPOSURE_QUALIFIED,
    HostPairing,
    HostPairingCleanupError,
    HostPairingLockError,
    PairingFailure,
    PairingLink,
    PairingReading,
    PairingState,
    RemoteRouteState,
    ServiceAvailability,
    ServiceConfiguration,
)
from remote_agents.ports.host_remote_control import DaemonGuard, HostRemoteControlSpec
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
    # Both, for the reason ERRORED offers both and another besides: a boundary that would not
    # answer is often transient, and a press is how the owner finds out whether it still will not.
    # Off above all: one that may be on and cannot be read must have a way to be stopped (OD-46).
    HostConnection.UNREACHABLE: (RemoteControlState.ACTIVE, RemoteControlState.INACTIVE),
}

_LOG = logging.getLogger(__name__)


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


def host_remote_control_explanation(
    status: HostRemoteControlStatus,
    spec: HostRemoteControlSpec,
    otherwise: Mapping[HostConnection, str],
) -> str:
    """What a reading means: its own reason, else the declared words, else the surface's."""
    if status.reason:
        return status.reason
    return spec.explanations.get(status.connection, otherwise.get(status.connection, ""))


def host_remote_control_age(status: HostRemoteControlStatus) -> str | None:
    """`read 12s ago` for a reading with an age, else None where the provider serves none."""
    if status.age_seconds is None:
        return None
    seen_at = datetime.now(UTC) - timedelta(seconds=max(0.0, status.age_seconds))
    return f"read {relative_age(seen_at)}"


def host_remote_control_timed_word(word: str, status: HostRemoteControlStatus) -> str:
    """A surface's word for a reading, plus when it was last read where that matters."""
    age_text = host_remote_control_age(status)
    return word if age_text is None else f"{word} · {age_text}"


def pair_available(status: HostRemoteControlStatus | None, spec: HostRemoteControlSpec) -> bool:
    """Whether offering `Pair` would produce a code that can actually pair anything."""
    if status is None or not spec.pairs:
        return False
    return status.connection in _PAIRABLE


PHONES_COMPARE = (
    "Approve only a phone that shows the same code. An approved phone can control this computer."
)
_PHONES_UNREAD = "The phones that ask to pair could not be read."


def phones_offered(status: HostRemoteControlStatus | None, spec: HostRemoteControlSpec) -> bool:
    """Whether looking for a phone that asks to pair makes sense: not while the switch is off."""
    if spec.requests is None:
        return False
    return status is None or status.connection is not HostConnection.DISABLED


def no_phones(spec: HostRemoteControlSpec) -> str:
    """What both surfaces say when no phone asks, with what this agent needs for one to ask."""
    said = ("No phone asks to pair now.", spec.requests_need, "Ask on the phone, then look again.")
    return " ".join(filter(None, said))


def phone_names(requests: Sequence[PairingRequest]) -> tuple[str, ...]:
    """What each asking phone is called, numbered where several ask: two may share a name."""
    if len(requests) == 1:
        return (requests[0].device,)
    return tuple(f"{number}. {one.device}" for number, one in enumerate(requests, 1))


def phone_answer_word(approve: bool, answer: PairingAnswer) -> str:
    """The result of one answer, as both surfaces say it."""
    done = "Approved" if approve else "Refused"
    return done if answer.done else f"Not {done.lower()}"


@dataclass(frozen=True, slots=True)
class PhoneAnswerCommand:
    """One owner-issued answer to the phone that `request` was given for."""

    request: str
    approve: bool
    idempotency_key: str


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


def pairing_profile(switches: Mapping[ProfileId, HostRemoteControlService]) -> ProfileId | None:
    """The agent whose switch pairs a phone, or None where none does."""
    return next((profile for profile, switch in switches.items() if switch.spec.pairs), None)


def first_profile(switches: Mapping[ProfileId, HostRemoteControlService]) -> ProfileId | None:
    """The agent whose switch a door with room for one opens: the pairing one, else the first."""
    return pairing_profile(switches) or next(iter(switches), None)


class HostRemoteControlService:
    """Drive this host's Remote Control: serialised, claimed once, and fail-closed.

    **Why a lock of its own, and what it does not give.** `SessionLocks.operation()` is a
    drain counter, not a mutex -- it increments, clears an event, and yields, so two callers
    inside it run concurrently by design. `SessionService`'s mutations get their exclusion
    from `for_session(...)` beside it, and a host action has no session to key on. So this
    service owns one lock, because it has exactly one subject: one agent's daemon on this
    machine. There is one service for each agent that declares such a switch.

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
        spec: HostRemoteControlSpec,
        store: SessionStore,
        locks: SessionLocks,
        *,
        guard: DaemonGuard | None = None,
    ) -> None:
        self.spec = spec
        self._control = spec.control
        self._store = store
        self._locks = locks
        self._host_lock = asyncio.Lock()
        self._guard = guard

    async def aclose(self) -> None:
        """Reclaim whatever the provider boundary opened, if it can be reclaimed.

        Codex's adapter keeps one `codex app-server proxy` child alive from the first `status()`
        onward. That is one helper process per service, not one per call -- the composition
        builds one of these for each agent that declares a switch -- so this is orderly shutdown
        rather than a leak being plugged. Tolerant of a port that has no `aclose`, because the
        protocol does not require one: a provider whose boundary opens nothing has nothing to
        close.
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

    async def end_leftover(self) -> bool:
        """End what a killed process left of an earlier change, and say whether anything was.

        Tolerant of a port that has no `end_leftover`, as `aclose` is: only a switch that starts
        something of its own for a change can leave it behind."""
        end = getattr(self._control, "end_leftover", None)
        return False if end is None else await end()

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

    async def waiting_phones(self) -> PairingLook:
        """The phones that ask to pair now. May open the agent's own panel, so it is for an owner's
        press only. Never raises: what could not be read is `problem`."""
        requests = self.spec.requests
        if requests is None:
            return PairingLook(problem=_PHONES_UNREAD)
        if not phones_offered(await self.status(), self.spec):
            return PairingLook(problem=f"{self.spec.title} is off, so no phone can ask.")
        async with self._locks.operation(), self._host_lock:
            try:
                return await requests.waiting()
            except (ProviderUnavailable, OSError):
                return PairingLook(problem=_PHONES_UNREAD)

    async def answer_phone(self, command: PhoneAnswerCommand) -> PairingAnswer:
        """Approve or refuse one phone for one owner press. Never raises for the provider."""
        requests = self.spec.requests
        if requests is None:
            return PairingAnswer(False, _PHONES_UNREAD)
        async with self._locks.operation(), self._host_lock:
            if not await self._store.claim_idempotency_key(command.idempotency_key):
                raise DuplicateCommandError("host pairing callback was already handled")
            answer = requests.approve if command.approve else requests.refuse
            try:
                return await answer(command.request)
            except (ProviderUnavailable, OSError):
                return PairingAnswer(False, _PHONES_UNREAD)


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
    managed_sessions: int = 0
    """How many managed sessions run on the service this transition stops or restarts."""
    running_turns: int = 0
    """How many of them are working, a subagent of theirs included."""
    unanswered: tuple[str, ...] = ()
    """The ones that could not say whether they are working."""
    out_of_reach: tuple[str, ...] | None = ()
    """The managed sessions a paired client cannot control; None when they could not be read."""


@dataclass(frozen=True, slots=True)
class ServiceUse:
    """The managed sessions at one moment, by the server they run on."""

    sessions: tuple[SessionRecord, ...] = ()
    """The ones on the shared service."""
    working: tuple[SessionRecord, ...] = ()
    unknown: tuple[SessionRecord, ...] = ()
    """Those of `sessions` that could not say whether they are working."""
    private: tuple[SessionRecord, ...] = ()
    """The ones off the shared service, which a client of it cannot control."""

    def signature(self) -> tuple[object, ...]:
        """Everything a confirmation says about them, so it is stale once any of it changed.

        A turn that ended counts too: the owner confirmed a number of working sessions.
        """
        return tuple(
            tuple(sorted(str(record.session_id) for record in group))
            for group in (self.sessions, self.working, self.unknown, self.private)
        )


#: The states whose agent may be running. One that has exited keeps no hold on the service.
_USING_STATES = frozenset(
    {
        SessionState.STARTING,
        SessionState.UNTRUSTED,
        SessionState.RUNNING,
        SessionState.STOP_REQUESTED,
        SessionState.ORPHANED,
    }
)

#: How long the sessions have to answer again after the service was restarted.
BACK_WAIT_SECONDS = 10.0

#: How long one session may take to say whether it is working. They are asked together, so a
#: service that hangs costs an owner's press this much once, however many sessions there are.
ANSWER_WAIT_SECONDS = 5.0

_BACK_POLL_SECONDS = 0.5


class SharedServiceUse:
    """Reads who depends on the shared service, from the records and from each session itself."""

    def __init__(
        self,
        store: SessionStore,
        servers: Mapping[str, AgentServers | None],
        controls: Mapping[ProfileId, AgentControl],
        catalogue: Callable[[], Iterable[CatalogProject]] = tuple,
    ) -> None:
        self._store = store
        self._servers = servers
        self._controls = controls
        self._catalogue = catalogue

    async def read(self) -> ServiceUse | None:
        """None when the sessions cannot all be named, which a caller must not read as none."""
        placed = await self._placed()
        if placed is None:
            return None
        shared = placed[0]
        answers = await self._answers(shared, ANSWER_WAIT_SECONDS)
        asked = tuple(zip(shared, answers, strict=True))
        return ServiceUse(
            shared,
            working=tuple(record for record, answer in asked if answer is True),
            unknown=tuple(record for record, answer in asked if answer is None),
        )

    async def out_of_reach(self) -> ServiceUse | None:
        """Only the sessions a client of the service cannot control. None when unreadable."""
        placed = await self._placed()
        return None if placed is None else ServiceUse(private=placed[1])

    async def _placed(
        self,
    ) -> tuple[tuple[SessionRecord, ...], tuple[SessionRecord, ...]] | None:
        """The sessions whose agent may be running: on the shared service, and not on it.

        A session with no record of a server runs its engine in its own pane, which is as far
        out of a client's reach as a server of its own.
        """
        try:
            places: dict[SessionId, bool] = {}
            for servers in self._servers.values():
                found = {} if servers is None else servers.places()
                if found is None:
                    return None
                places |= found
            # Under the names every other screen gives them: the owner is told which they are.
            records = with_project_names(await self._store.list(_USING_STATES), self._catalogue())
        except Exception:
            _LOG.exception("could not read which sessions use the shared service")
            return None
        served = [
            record for record in records if self._servers.get(str(record.profile_id)) is not None
        ]
        return (
            tuple(record for record in served if places.get(record.session_id) is True),
            tuple(record for record in served if places.get(record.session_id) is not True),
        )

    async def not_back(self, sessions: Sequence[SessionRecord]) -> tuple[SessionRecord, ...]:
        """Those of these sessions that still do not answer after the service was restarted."""
        left = tuple(sessions)
        deadline = time.monotonic() + BACK_WAIT_SECONDS
        while True:
            remaining = deadline - time.monotonic()
            answers = await self._answers(left, min(ANSWER_WAIT_SECONDS, max(remaining, 0)))
            left = tuple(r for r, answer in zip(left, answers, strict=True) if answer is None)
            if not left or time.monotonic() + _BACK_POLL_SECONDS >= deadline:
                return left
            await asyncio.sleep(_BACK_POLL_SECONDS)

    async def _answers(self, records: Sequence[SessionRecord], seconds: float) -> list[bool | None]:
        return await asyncio.gather(*(self._at_work(record, seconds) for record in records))

    async def _at_work(self, record: SessionRecord, seconds: float) -> bool | None:
        control = self._controls.get(record.profile_id)
        if control is None:
            return None
        try:
            return await asyncio.wait_for(control.at_work(record.session_id), seconds)
        except TimeoutError:
            return None
        except Exception:
            _LOG.exception("could not read whether %s is working", record.session_id)
            return None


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
    use: ServiceUse | None = ServiceUse()
    """Who the transition interrupts. None when that could not be read."""


@dataclass(frozen=True, slots=True)
class PairingOutcome:
    """What actually happened: the fresh reading, optional link, and any refusal."""

    action: PairingAction
    reading: PairingReading
    refusal: PairingFailure | None = None
    link: PairingLink | None = None
    impact: PairingImpact = PairingImpact()
    not_back: tuple[str, ...] = ()
    """The managed sessions that did not answer again after the service was restarted."""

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


def _signature(reading: PairingReading, use: ServiceUse | None) -> tuple[object, ...]:
    """What a confirmation was drawn from: the service, and who was using it."""
    return (_reading_signature(reading), None if use is None else use.signature())


def opencode_pairing_state_key(proposal: PairingProposal) -> str:
    """Opaque stable key for one drawn proposal, so a press can detect staleness.

    It covers whether the action was allowed, and why not, as well as the reading and its
    sessions. An entry drawn as "not available now" says why instead of what its press does,
    so a press on it must not act once it becomes allowed -- the cleanup check can turn
    true without the reading changing -- but redraw the list, where the consequence is said.
    """
    drawn = repr((_signature(proposal.reading, proposal.use), proposal.allowed, proposal.refusal))
    return hashlib.sha256(drawn.encode("utf-8")).hexdigest()[:24]


def _impact(
    action: PairingAction, reading: PairingReading, use: ServiceUse | None
) -> PairingImpact:
    impact = _action_impact(action, reading)
    if use is None:
        return replace(impact, out_of_reach=None)
    return replace(
        impact,
        managed_sessions=len(use.sessions),
        running_turns=len(use.working),
        unanswered=tuple(record.display.rendered for record in use.unknown),
        out_of_reach=tuple(record.display.rendered for record in use.private),
    )


def _action_impact(action: PairingAction, reading: PairingReading) -> PairingImpact:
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


#: The transitions that hand a client control of the sessions on the service.
_GRANTS = frozenset({PairingAction.PAIR_LOCAL, PairingAction.PAIR_REMOTE})

#: The transitions that stop or restart the service under whoever is using it.
_INTERRUPTS = frozenset(
    {PairingAction.STOP_SERVICE, PairingAction.DISABLE_ROUTE, PairingAction.REVOKE_CLIENTS}
)


class HostPairingService:
    """Coordinate OpenCode's host pairing with claims, freshness and one owner press each.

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
        *,
        use: SharedServiceUse,
    ) -> None:
        self._pairing = pairing
        self._use = use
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
        return self._proposal(action, reading, await self._concerned(action, reading), cleanup)

    async def offered(self) -> tuple[PairingReading, tuple[PairingProposal, ...]]:
        """One reading, and a proposal for every action the policy offers on it.

        What an action list is drawn from: each action acts on its one press (DEC-169), so
        the list must already say what each costs, counts included, and each proposal's
        `opencode_pairing_state_key` is what that press is later checked against. Read once:
        the reading, the cleanup check and each kind of service use are shared by every
        proposal rather than read again per action.
        """
        reading = await self.reading()
        actions = opencode_pairing_actions(reading)
        cleanup = (
            await self._cleanup_ready()
            if any(a in {PairingAction.PAIR_REMOTE, PairingAction.REVOKE_CLIENTS} for a in actions)
            else None
        )
        uses: dict[str, ServiceUse | None] = {}
        proposals: list[PairingProposal] = []
        for action in actions:
            kind = "grants" if action in _GRANTS else "interrupts" if action in _INTERRUPTS else ""
            if kind not in uses:
                uses[kind] = await self._concerned(action, reading)
            needs_cleanup = action in {PairingAction.PAIR_REMOTE, PairingAction.REVOKE_CLIENTS}
            proposals.append(
                self._proposal(action, reading, uses[kind], cleanup if needs_cleanup else None)
            )
        return reading, tuple(proposals)

    async def _concerned(self, action: PairingAction, reading: PairingReading) -> ServiceUse | None:
        """Who this transition interrupts, or who a link it grants cannot reach.

        A service that is not running interrupts nobody.
        """
        if action in _GRANTS:
            return await self._use.out_of_reach()
        if action not in _INTERRUPTS or reading.availability is not ServiceAvailability.SERVING:
            return ServiceUse()
        return await self._use.read()

    def _proposal(
        self,
        action: PairingAction,
        reading: PairingReading,
        use: ServiceUse | None,
        cleanup_ok: bool | None,
    ) -> PairingProposal:
        impact = _impact(action, reading, use)
        refusal = self._refusal(action, reading, cleanup_ok)
        if refusal is None:
            refusal = _use_refusal(action, use)
        return PairingProposal(
            action=action,
            impact=impact,
            reading=reading,
            allowed=refusal is None,
            refusal=refusal,
            use=use,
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
            if not REMOTE_EXPOSURE_QUALIFIED:
                return PairingFailure.EXPOSURE_HELD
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
        """Apply a proposed transition for one owner press.

        `confirmed=True` is that press: since DEC-169 no question stands between the action
        list and this call, and the list drawn from `offered` carried the warning instead.
        `confirmed=False` is Cancel: it returns NOT_CONFIRMED without reading, claiming or
        mutating. A proposal whose reading or whose sessions no longer match is STALE_STATE and
        mutates nothing. Every remote exposure needs its own press on each call, even when the
        route was already configured by a previous pairing.
        """
        if not confirmed:
            return PairingOutcome(
                action=proposal.action,
                reading=proposal.reading,
                refusal=PairingFailure.NOT_CONFIRMED,
            )
        async with self._locks.operation(), self._host_lock:
            current = await self.reading()
            use = await self._concerned(proposal.action, current)
            if _signature(current, use) != _signature(proposal.reading, proposal.use):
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
            fresh = self._proposal(proposal.action, current, use, cleanup)
            if not fresh.allowed:
                return PairingOutcome(
                    action=proposal.action,
                    reading=current,
                    refusal=fresh.refusal,
                    impact=fresh.impact,
                )
            if not await self._store.claim_idempotency_key(idempotency_key):
                raise DuplicateCommandError("host pairing callback was already handled")
            outcome = await self._driven(proposal.action, current)
            if use is None or not use.sessions:
                return outcome
            # Asked whatever the outcome was: an action that failed may have restarted it too.
            left = await self._use.not_back(use.sessions)
            return replace(outcome, not_back=tuple(record.display.rendered for record in left))

    async def _driven(self, action: PairingAction, current: PairingReading) -> PairingOutcome:
        """Run the provider's side of a claimed transition and read what it left."""
        link: PairingLink | None = None
        try:
            if action is PairingAction.START_SERVICE:
                ok = await self._pairing.enable()
            elif action is PairingAction.STOP_SERVICE:
                ok = await self._pairing.disable()
            elif action is PairingAction.PAIR_LOCAL:
                link = await self._pairing.pair(remote=False, confirmed=True)
                ok = link is not None
            elif action is PairingAction.PAIR_REMOTE:
                link = await self._pairing.pair(remote=True, confirmed=True)
                ok = link is not None
            elif action is PairingAction.DISABLE_ROUTE:
                ok = await self._pairing.disable_route()
            else:
                ok = await self._pairing.revoke_clients()
        except HostPairingLockError:
            after = await self.reading()
            return PairingOutcome(
                action=action,
                reading=after,
                refusal=PairingFailure.LOCK_UNAVAILABLE,
            )
        except HostPairingCleanupError:
            after = await self.reading()
            return PairingOutcome(
                action=action,
                reading=after,
                refusal=PairingFailure.CLEANUP_FAILED,
            )
        except (ProviderUnavailable, OSError):
            after = await self.reading()
            return PairingOutcome(
                action=action,
                reading=after,
                refusal=PairingFailure.MUTATION_FAILED,
            )
        after = await self.reading()
        if (
            action is PairingAction.PAIR_LOCAL
            and after.availability is ServiceAvailability.SERVING
            and after != current
        ):
            return PairingOutcome(action=action, reading=after, refusal=PairingFailure.STALE_STATE)
        return self._outcome(action, after, ok, link)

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
            if (action is PairingAction.PAIR_LOCAL and not after.accepts_local_link(link.url)) or (
                action is PairingAction.PAIR_REMOTE
                and after.route is not RemoteRouteState.CONFIGURED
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
        elif action is PairingAction.REVOKE_CLIENTS:
            if (
                after.configured is ServiceConfiguration.UNREADABLE
                or after.availability
                not in {ServiceAvailability.SERVING, ServiceAvailability.STOPPED}
                or (
                    after.availability is ServiceAvailability.SERVING
                    and not after.identity_verified
                )
            ):
                return PairingOutcome(
                    action=action,
                    reading=after,
                    refusal=PairingFailure.MUTATION_FAILED,
                )
        return PairingOutcome(action=action, reading=after, link=link)


def _use_refusal(action: PairingAction, use: ServiceUse | None) -> PairingFailure | None:
    if action in _GRANTS:
        return None  # It interrupts nobody, and the action list says what it could not read.
    if use is None:
        return PairingFailure.UNREADABLE_STATE
    if action is PairingAction.STOP_SERVICE and use.sessions:
        return PairingFailure.SESSIONS_IN_USE
    # A session that cannot say whether it is working is counted and named, and does not stand
    # in the way: revoking a leaked credential must not wait for it.
    return None


# ------------------------------------------------- OpenCode host pairing shared policy/words

OPENCODE_PAIRING_TITLE = "OpenCode Remote Control"
#: The same title where the row has one line of at most 30 cells.
OPENCODE_PAIRING_ROW = "OpenCode · this computer"

OPENCODE_PAIRING_STATUS_LABELS: dict[PairingState, str] = {
    PairingState.SERVING: "running",
    PairingState.STOPPED: "stopped",
    PairingState.DISABLED: "disabled in OpenCode settings",
    PairingState.ABSENT: "OpenCode not installed",
    PairingState.FOREIGN_LISTENER: "port held by another process",
    PairingState.BROKEN_ROUTE: "remote route broken",
    PairingState.UNREADABLE: "unreadable",
}

OPENCODE_PAIRING_ROUTE_LABELS: dict[RemoteRouteState, str] = {
    RemoteRouteState.NONE: "local only",
    RemoteRouteState.CONFIGURED: "remote route configured",
    RemoteRouteState.BROKEN: "remote route broken",
    RemoteRouteState.UNREADABLE: "route unreadable",
}

_OPENCODE_PAIRING_STATUS_WORDS: dict[PairingState, str] = {
    PairingState.SERVING: "running",
    PairingState.STOPPED: "stopped",
    PairingState.DISABLED: "disabled in OpenCode",
    PairingState.ABSENT: "not installed",
    PairingState.FOREIGN_LISTENER: "port in use",
    PairingState.BROKEN_ROUTE: "remote route broken",
    PairingState.UNREADABLE: "unreadable",
}

_OPENCODE_PAIRING_ROUTE_WORDS: dict[RemoteRouteState, str] = {
    RemoteRouteState.NONE: "local only",
    RemoteRouteState.CONFIGURED: "remote route",
    RemoteRouteState.BROKEN: "broken route",
    RemoteRouteState.UNREADABLE: "unknown route",
}

OPENCODE_PAIRING_STATE_NOTES: dict[PairingState, str] = {
    PairingState.SERVING: (
        "The shared service answered its health check with its recorded identity."
    ),
    PairingState.STOPPED: "The shared service is not running.",
    PairingState.DISABLED: (
        "OpenCode's own settings disable the shared service; Start will not override that."
    ),
    PairingState.ABSENT: "The OpenCode executable or service installation is not present.",
    PairingState.FOREIGN_LISTENER: (
        "Something other than the recorded OpenCode service is listening on the fixed port; "
        "it is not used or trusted."
    ),
    PairingState.BROKEN_ROUTE: (
        "A remote route object is stored but carries no valid route; remote pairing is blocked."
    ),
    PairingState.UNREADABLE: (
        "The service settings, status, identity or health check could not be read; this is "
        "not shown as off."
    ),
}

OPENCODE_PAIRING_SCOPE = (
    "Host scope: a paired client can see every OpenCode session on this host. It can answer "
    "and send prompts to each one on the shared service, where new managed sessions run. A "
    "session on a private server may be listed, but an answer sent there does nothing."
)

#: The tappable label of an internet pairing link, and how to copy it instead.
OPENCODE_PAIRING_OPEN_LINK = "Open this link on the phone you are pairing"
OPENCODE_PAIRING_COPY_HINT = "Or press Copy link below and paste it on that phone."
OPENCODE_PAIRING_SCAN_NOTE = "Scan the code below with the phone you are pairing."
OPENCODE_PAIRING_QR_TOO_SMALL = (
    "This pane is too small for the QR code ({columns} columns by {rows} rows). Zoom the pane "
    "(tmux prefix, then z) to show it, or use Copy link in the bot."
)

OPENCODE_PAIRING_LOCAL_ONLY_NOTE = (
    "A link pointing at 127.0.0.1 is local to this host only and is not a working phone connection."
)

OPENCODE_PAIRING_GRANT_NOTE = (
    "The link works once and its redemption code expires in five minutes. A paired client's "
    "granted access lasts about 400 days, survives stopping or restarting the service, and is "
    "ended only by revoking paired clients (rotating the service password)."
)

#: What each action does, said in the action list before the press: every action acts on its
#: one press (DEC-169, superseding DEC-163 and DEC-164), so this is the only warning there is.
#: Both surfaces draw it from here (DEC-091). The wording is what each confirmation asked,
#: restated as what the press does.
OPENCODE_PAIRING_LOCAL_CONSEQUENCE = (
    "Mints a pairing link. A client paired with it can see every OpenCode session on this "
    "host, and can answer approvals and send prompts in each one on the shared service, "
    "managed sessions included. The link expires in five minutes, but a paired client keeps "
    "access for about 400 days. Only revoking paired clients ends it."
)

OPENCODE_PAIRING_EXPOSURE_CONSEQUENCE = (
    "Exposes this host to the internet. The pairing link works through OpenCode's tunnel. "
    "Anyone who opens it can drive every session the shared OpenCode service owns. The link "
    "expires in five minutes, but a paired client keeps access for about 400 days and "
    "stopping the service does not revoke it. Disable the remote route and revoke paired "
    "clients to end it."
)

OPENCODE_PAIRING_START_CONSEQUENCE = (
    "Starts the machine-wide background service that new managed sessions and host pairing "
    "use. It does not move a session that already runs on a private server, and it never "
    "overrides a disabled configuration."
)

OPENCODE_PAIRING_STOP_CONSEQUENCE = (
    "Stops the shared service. Sessions attached to it lose their connection and paired "
    "clients are disconnected. This does not revoke access already granted: a paired client "
    "can reconnect after the service starts again. The stored remote route is kept."
)

OPENCODE_PAIRING_DISABLE_ROUTE_CONSEQUENCE = (
    "Removes the stored remote route (and restarts a running shared service so a live tunnel "
    "closes). Local pairing still works; already granted clients are not revoked."
)

OPENCODE_PAIRING_REVOKE_CONSEQUENCE = (
    "Rotates the shared service password and restarts a running service. Every previously "
    "granted pairing token stops working; session history is kept."
)

_OPENCODE_CONSEQUENCES: dict[PairingAction, str] = {
    PairingAction.PAIR_LOCAL: OPENCODE_PAIRING_LOCAL_CONSEQUENCE,
    PairingAction.PAIR_REMOTE: OPENCODE_PAIRING_EXPOSURE_CONSEQUENCE,
    PairingAction.START_SERVICE: OPENCODE_PAIRING_START_CONSEQUENCE,
    PairingAction.STOP_SERVICE: OPENCODE_PAIRING_STOP_CONSEQUENCE,
    PairingAction.DISABLE_ROUTE: OPENCODE_PAIRING_DISABLE_ROUTE_CONSEQUENCE,
    PairingAction.REVOKE_CLIENTS: OPENCODE_PAIRING_REVOKE_CONSEQUENCE,
}

_OPENCODE_ACTION_LABELS: dict[PairingAction, str] = {
    PairingAction.PAIR_LOCAL: "Mint local-only link",
    PairingAction.PAIR_REMOTE: "Expose and pair",
    PairingAction.START_SERVICE: "Start shared service",
    PairingAction.STOP_SERVICE: "Stop shared service",
    PairingAction.DISABLE_ROUTE: "Disable remote route",
    PairingAction.REVOKE_CLIENTS: "Revoke paired clients",
}

OPENCODE_PAIRING_REFUSALS: dict[PairingFailure, str] = {
    PairingFailure.NOT_CONFIRMED: "That action was not confirmed.",
    PairingFailure.STALE_STATE: (
        "The shared service changed since this screen was drawn. Refresh and try again."
    ),
    PairingFailure.DISABLED_CONFIGURATION: (
        "OpenCode's settings disable the shared service; change that in OpenCode first."
    ),
    PairingFailure.UNREADABLE_STATE: "The shared service state could not be read.",
    PairingFailure.SERVICE_NOT_SERVING: "The shared service is not verified as running.",
    PairingFailure.FOREIGN_LISTENER: (
        "The fixed port is held by another process, not the recorded OpenCode service."
    ),
    PairingFailure.ROUTE_NOT_VALID: "The stored remote route is not valid.",
    PairingFailure.CLEANUP_UNVERIFIED: (
        "Revocation could not be verified, so no credential was issued."
    ),
    PairingFailure.CLEANUP_FAILED: (
        "The pairing attempt failed and its cleanup could not be verified. Disable the remote "
        "route and revoke paired clients now."
    ),
    PairingFailure.EXPOSURE_HELD: "Internet exposure is switched off in this version.",
    PairingFailure.ALREADY_IN_STATE: "The shared service is already in that state.",
    PairingFailure.LOCK_UNAVAILABLE: (
        "Another pairing change is in progress or its lock could not be opened."
    ),
    PairingFailure.MUTATION_FAILED: "The shared service did not confirm the change.",
    PairingFailure.SESSIONS_IN_USE: (
        "Managed sessions use the shared service. Stop them first: an open pane starts the "
        "service again."
    ),
}


def opencode_pairing_line(reading: PairingReading | None) -> str:
    """The one-line status and reachability row shared by both surfaces."""
    if reading is None:
        return f"{OPENCODE_PAIRING_TITLE} · unavailable"
    return (
        f"{OPENCODE_PAIRING_TITLE} · {OPENCODE_PAIRING_STATUS_LABELS[reading.state]}"
        f" · {OPENCODE_PAIRING_ROUTE_LABELS[reading.route]}"
    )


def opencode_pairing_word(reading: PairingReading) -> str:
    """The reading in at most 24 cells, where the row has one line.

    The route is said beside a service that is there to be reached; every other state is a word
    alone. `opencode_pairing_line` says both in full.
    """
    word = _OPENCODE_PAIRING_STATUS_WORDS[reading.state]
    if reading.state not in {PairingState.SERVING, PairingState.STOPPED}:
        return word
    return f"{word} · {_OPENCODE_PAIRING_ROUTE_WORDS[reading.route]}"


def opencode_pairing_actions(reading: PairingReading | None) -> tuple[PairingAction, ...]:
    """The actions the shared policy offers for this reading, in one order for both surfaces."""
    if reading is None:
        return ()
    actions: list[PairingAction] = []
    if (
        reading.configured is ServiceConfiguration.ENABLED
        and reading.availability is ServiceAvailability.STOPPED
    ):
        actions.append(PairingAction.START_SERVICE)
    if reading.availability is ServiceAvailability.SERVING and reading.identity_verified:
        if reading.configured is ServiceConfiguration.ENABLED:
            actions.append(PairingAction.PAIR_LOCAL)
            if REMOTE_EXPOSURE_QUALIFIED and reading.route is not RemoteRouteState.BROKEN:
                actions.append(PairingAction.PAIR_REMOTE)
        actions.append(PairingAction.STOP_SERVICE)
    if reading.route in {RemoteRouteState.CONFIGURED, RemoteRouteState.BROKEN}:
        actions.append(PairingAction.DISABLE_ROUTE)
    if reading.configured is not ServiceConfiguration.UNREADABLE and reading.availability in {
        ServiceAvailability.SERVING,
        ServiceAvailability.STOPPED,
    }:
        actions.append(PairingAction.REVOKE_CLIENTS)
    return tuple(actions)


def opencode_pairing_consequence_text(action: PairingAction, impact: PairingImpact) -> str:
    """What one press of a transition does, with whom it interrupts or cannot reach."""
    said = _OPENCODE_CONSEQUENCES[action]
    if action in _GRANTS:
        return " ".join(filter(None, (said, _out_of_reach(impact))))
    if action not in _INTERRUPTS or not impact.interrupts_shared_service:
        return said
    return f"{said} {_interruption(impact)}"


def opencode_pairing_offer_text(proposal: PairingProposal) -> str:
    """One entry of the action list, drawn before the press (DEC-169): the action's label and
    what its press does, counts included -- or, for one the service would refuse now, why.

    Both surfaces draw the list from this, so the warning reads the same on each (DEC-091).
    """
    label = _OPENCODE_ACTION_LABELS[proposal.action]
    if not proposal.allowed:
        return f"{label}: not available now. {opencode_pairing_result_text(proposal)}"
    return f"{label}: {opencode_pairing_consequence_text(proposal.action, proposal.impact)}"


#: How many session names one entry of the action list spells out before it counts the rest.
#: The list is one Telegram message, capped at 4,096 characters, and every name is spelled in
#: up to two entries (both links) -- uncapped, a host with many sessions stopped the pairing
#: screen rendering at all.
_NAMES_SHOWN = 5


def _named(names: Sequence[str]) -> str:
    shown = ", ".join(names[:_NAMES_SHOWN])
    rest = len(names) - _NAMES_SHOWN
    return shown if rest <= 0 else f"{shown} and {rest} more"


def _out_of_reach(impact: PairingImpact) -> str:
    if impact.out_of_reach is None:
        return "Which managed sessions a paired client cannot control could not be read."
    if not impact.out_of_reach:
        return ""
    return (
        "A paired client cannot control these managed sessions, because they do not run on the "
        f"shared service: {_named(impact.out_of_reach)}."
    )


def _sessions(count: int) -> str:
    return "1 managed session uses" if count == 1 else f"{count} managed sessions use"


def _interruption(impact: PairingImpact) -> str:
    """What the restart does to the sessions, measured on OpenCode 2.5.1."""
    if not impact.managed_sessions:
        return "No managed session uses it now."
    turns = impact.running_turns
    working = "none" if not turns else str(turns)
    unread = (
        f" Whether these are working could not be read: {_named(impact.unanswered)}."
        if impact.unanswered
        else ""
    )
    return (
        f"{_sessions(impact.managed_sessions)} it, and {working} of them "
        f"{'is' if turns <= 1 else 'are'}{' known to be' if unread else ''} working.{unread} "
        "Their panes stay open. OpenCode continues a turn that the restart interrupts, and asks "
        "again for an approval that was waiting."
    )


def opencode_pairing_result_text(result: PairingProposal | PairingOutcome) -> str:
    """Why a transition was refused and which sessions it left behind; empty for neither."""
    said = opencode_pairing_refusal_text(result.refusal)
    impact = result.impact
    if result.refusal is PairingFailure.SESSIONS_IN_USE:
        said = (
            f"{_sessions(impact.managed_sessions)} the shared service. Stop "
            f"{'it' if impact.managed_sessions == 1 else 'them'} first: an open pane starts the "
            "service again."
        )
    if isinstance(result, PairingOutcome) and result.not_back:
        left = (
            "These sessions did not answer afterwards: "
            f"{_named(result.not_back)}. Open them to check."
        )
        said = f"{said} {left}".strip()
    return said


def opencode_pairing_action_label(action: PairingAction) -> str:
    """The action's row/button label, shared so the two surfaces cannot drift."""
    return _OPENCODE_ACTION_LABELS[action]


def opencode_pairing_refusal_text(failure: PairingFailure | None) -> str:
    if failure is None:
        return ""
    return OPENCODE_PAIRING_REFUSALS[failure]


def pairing_link_is_local(url: str) -> bool:
    """Whether a minted link names loopback and therefore cannot reach this host from afar."""
    from urllib.parse import urlparse

    try:
        hostname = urlparse(url).hostname
    except ValueError:
        return True
    return hostname in {None, "", "127.0.0.1", "localhost", "::1"}
