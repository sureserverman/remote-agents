"""The host toggle is serialised, claimed once, and fails closed.

Three properties, and the reasons they are not interchangeable:

**Serialised**, because the subject is a single machine-wide daemon. Two enables racing is
not two harmless duplicates -- one of them can be the branch that brings a daemon up while
the other is asking it a question.

**Claimed**, because both surfaces deliver this action as a callback that a phone can
redeliver: Telegram retries, and a double-tap on a TUI key is one keypress the app pumped
twice. The claim is what makes "the owner pressed it once" true.

**Fail-closed**, because a boundary that raises where a surface expected a reading turns a
status line into a traceback. A `ProtocolError` is a reading -- the one that says the daemon
would not answer -- not an exception for a renderer to handle.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import asdict
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from backends import host_spec

from remote_agents.adapters.agents.protocols import ProtocolError
from remote_agents.application import host_remote_control as host_remote_control_module
from remote_agents.application.errors import DuplicateCommandError
from remote_agents.application.host_remote_control import (
    TOGGLE_WAIT_SECONDS,
    HostPairingService,
    HostRemoteControlCommand,
    HostRemoteControlService,
    PairCommand,
    PairingAction,
    PairingImpact,
    PhoneAnswerCommand,
    ServiceUse,
    SharedServiceUse,
    opencode_pairing_actions,
    opencode_pairing_consequence_text,
    opencode_pairing_offer_text,
    opencode_pairing_result_text,
    opencode_pairing_state_key,
)
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.reconcile import SessionLocks
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    PairingAnswer,
    PairingCode,
    PairingLook,
    PairingRequest,
    RemoteControlState,
)
from remote_agents.ports.host_pairing import (
    HostPairingCleanupError,
    HostPairingLockError,
    PairingFailure,
    PairingLink,
    PairingReading,
    PairingState,
    RemoteRouteState,
    ServiceAvailability,
    ServiceConfiguration,
    ServiceIdentity,
)
from remote_agents.ports.host_remote_control import CodexRemoteControlBusy
from remote_agents.ports.provider_errors import ProviderUnavailable

EXPIRES = datetime(2026, 9, 3, 12, 0, tzinfo=UTC)


@pytest.fixture
def remote_qualified(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_remote_control_module, "REMOTE_EXPOSURE_QUALIFIED", True)


class Store:
    """Records every write, so "stored nothing but the claim" is checkable."""

    def __init__(self) -> None:
        self.claims: set[str] = set()
        self.writes: list[tuple[str, object]] = []

    async def claim_idempotency_key(self, key: str) -> bool:
        if key in self.claims:
            return False
        self.claims.add(key)
        return True

    def __getattr__(self, name: str):
        async def recorder(*args, **kwargs):
            self.writes.append((name, args))

        return recorder


class FakeControl:
    """A scripted `HostRemoteControl`, recording the order it was driven in."""

    def __init__(
        self,
        connection: HostConnection = HostConnection.DISABLED,
        error: Exception | None = None,
    ) -> None:
        self.connection = connection
        self.error = error
        self.calls: list[str] = []
        self.entered = 0
        self.concurrent = 0
        self.max_concurrent = 0
        self.gate: asyncio.Event | None = None

    async def status(self) -> HostRemoteControlStatus:
        self.calls.append("status")
        if self.error is not None:
            raise self.error
        return HostRemoteControlStatus.observed(self.connection, server_name="Paisleys-Blender")

    async def set_state(self, desired: RemoteControlState) -> HostRemoteControlStatus:
        self.calls.append(f"set_state:{desired.value}")
        self.concurrent += 1
        self.max_concurrent = max(self.max_concurrent, self.concurrent)
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.error is not None:
                raise self.error
            return HostRemoteControlStatus.observed(
                HostConnection.CONNECTED
                if desired is RemoteControlState.ACTIVE
                else HostConnection.DISABLED,
                server_name="Paisleys-Blender",
            )
        finally:
            self.concurrent -= 1

    async def pair(self) -> PairingCode:
        self.calls.append("pair")
        if self.error is not None:
            raise self.error
        return PairingCode(code="ZZZZ-9999", expires_at=EXPIRES)


def service(control: FakeControl, store: Store | None = None) -> HostRemoteControlService:
    return HostRemoteControlService(host_spec(control), store or Store(), SessionLocks())


# ------------------------------------------------------------------------------- commands


def test_a_command_cannot_ask_for_the_state_that_only_a_reading_produces() -> None:
    """`UNKNOWN` is what a reading says; there is no command that makes a daemon uncertain."""
    with pytest.raises(ValueError):
        HostRemoteControlCommand(RemoteControlState.UNKNOWN, "key-1")


def test_a_command_carries_no_session_because_its_subject_is_the_host() -> None:
    """The one structural difference from `RemoteControlCommand`, stated as a test."""
    fields = HostRemoteControlCommand(RemoteControlState.ACTIVE, "key-1").__dataclass_fields__
    assert "session_id" not in fields
    assert set(fields) == {"desired_state", "idempotency_key"}


# ------------------------------------------------------------------------------ set_state


class Guard:
    """A `DaemonGuard` that records its bound and whether the port ran inside it."""

    def __init__(self, *, busy: bool = False) -> None:
        self.busy = busy
        self.waits: list[tuple[float, bool]] = []
        self.inside = False

    @contextlib.asynccontextmanager
    async def hold(self, wait: float, *, alone: bool):
        self.waits.append((wait, alone))
        if self.busy:
            raise CodexRemoteControlBusy("a Codex launch held the daemon")
        self.inside = True
        try:
            yield
        finally:
            self.inside = False


@pytest.mark.parametrize("desired", [RemoteControlState.ACTIVE, RemoteControlState.INACTIVE])
async def test_a_toggle_runs_inside_the_daemon_guard(desired: RemoteControlState) -> None:
    """Both directions restart the daemon when they change the preference (BL-037)."""
    guard = Guard()
    seen: list[bool] = []

    class Watching(FakeControl):
        async def set_state(self, desired: RemoteControlState) -> HostRemoteControlStatus:
            seen.append(guard.inside)
            return await super().set_state(desired)

    toggles = HostRemoteControlService(host_spec(Watching()), Store(), SessionLocks(), guard=guard)
    await toggles.set_state(HostRemoteControlCommand(desired, "key-1"))

    assert seen == [True]
    assert guard.waits == [(TOGGLE_WAIT_SECONDS, True)], "a change holds the daemon alone"


async def test_a_toggle_refused_by_the_guard_runs_nothing_and_spends_no_key() -> None:
    control = FakeControl()
    store = Store()
    toggles = HostRemoteControlService(
        host_spec(control), store, SessionLocks(), guard=Guard(busy=True)
    )
    with pytest.raises(CodexRemoteControlBusy):
        await toggles.set_state(HostRemoteControlCommand(RemoteControlState.ACTIVE, "key-1"))
    assert control.calls == []
    assert store.claims == set()


async def test_setting_the_state_drives_the_port_and_answers_with_the_reading() -> None:
    control = FakeControl()
    result = await service(control).set_state(
        HostRemoteControlCommand(RemoteControlState.ACTIVE, "key-1")
    )

    assert control.calls == ["set_state:active"]
    assert result.connection is HostConnection.CONNECTED


async def test_the_same_command_delivered_twice_runs_once() -> None:
    """Telegram redelivers, and a double-tap is one keypress the app pumped twice."""
    control = FakeControl()
    subject = service(control)
    command = HostRemoteControlCommand(RemoteControlState.ACTIVE, "key-1")

    await subject.set_state(command)
    with pytest.raises(DuplicateCommandError):
        await subject.set_state(command)

    assert control.calls == ["set_state:active"], "the port must not be driven twice"


async def test_a_second_toggle_waits_for_the_first_rather_than_racing_it() -> None:
    """The subject is one machine-wide daemon, so two in flight is not two duplicates."""
    control = FakeControl()
    control.gate = asyncio.Event()
    subject = service(control)

    first = asyncio.create_task(
        subject.set_state(HostRemoteControlCommand(RemoteControlState.ACTIVE, "key-1"))
    )
    await asyncio.sleep(0)
    second = asyncio.create_task(
        subject.set_state(HostRemoteControlCommand(RemoteControlState.INACTIVE, "key-2"))
    )
    await asyncio.sleep(0)

    assert control.max_concurrent == 1, "the second toggle entered while the first was open"
    control.gate.set()
    await asyncio.gather(first, second)

    assert control.max_concurrent == 1
    assert control.calls == ["set_state:active", "set_state:inactive"]


async def test_a_refused_duplicate_never_reaches_the_port() -> None:
    """The claim is taken before the daemon is touched, not after."""
    store = Store()
    store.claims.add("key-1")
    control = FakeControl()

    with pytest.raises(DuplicateCommandError):
        await service(control, store).set_state(
            HostRemoteControlCommand(RemoteControlState.ACTIVE, "key-1")
        )
    assert control.calls == []


async def test_a_toggle_participates_in_the_shutdown_drain() -> None:
    """A daemon enable in flight must finish before the process stops admitting work."""
    locks = SessionLocks()
    control = FakeControl()
    control.gate = asyncio.Event()
    subject = HostRemoteControlService(host_spec(control), Store(), locks)

    task = asyncio.create_task(
        subject.set_state(HostRemoteControlCommand(RemoteControlState.ACTIVE, "key-1"))
    )
    await asyncio.sleep(0)
    drain = asyncio.create_task(locks.drain())
    await asyncio.sleep(0)

    assert not drain.done(), "the drain finished while a toggle was still open"
    control.gate.set()
    await task
    await drain


# --------------------------------------------------------------------------------- status


async def test_reading_the_status_is_unlocked_and_takes_no_claim() -> None:
    """A surface rendering a list must not be able to block a toggle the owner is issuing."""
    store = Store()
    control = FakeControl(HostConnection.CONNECTED)

    result = await service(control, store).status()

    assert result.connection is HostConnection.CONNECTED
    assert store.claims == set(), "a read that claims a key would exhaust the key space"
    assert store.writes == []


async def test_a_boundary_that_will_not_answer_is_a_reading_not_an_exception() -> None:
    """A status line is rendered by a surface that has no branch for a traceback.

    UNREACHABLE rather than ERRORED: this is a failure to have the conversation, not a fact
    the daemon reported about itself.
    """
    control = FakeControl(error=ProtocolError("provider protocol is unavailable"))

    result = await service(control).status()

    assert result == HostRemoteControlStatus.observed(HostConnection.UNREACHABLE, server_name=None)
    assert result.state is RemoteControlState.UNKNOWN


async def test_a_toggle_whose_boundary_fails_also_answers_with_a_reading() -> None:
    """The same courtesy on the write path: the surface has one branch, not two."""
    control = FakeControl(error=ProtocolError("codex is not installed on this host"))

    result = await service(control).set_state(
        HostRemoteControlCommand(RemoteControlState.ACTIVE, "key-1")
    )

    assert result.connection is HostConnection.UNREACHABLE


# ----------------------------------------------------------------------------------- pair


async def test_pairing_returns_the_code_and_stores_nothing_but_the_claim() -> None:
    """DEC-013: what a provider hands this service is rendered, never stored."""
    store = Store()
    code = await service(FakeControl(), store).pair(PairCommand("pair-1"))

    assert code.code == "ZZZZ-9999"
    assert store.claims == {"pair-1"}
    assert store.writes == [], f"pairing wrote {store.writes}"


async def test_a_redelivered_pair_request_mints_no_second_code() -> None:
    """Two codes from one press is two live secrets, and only one is on the owner's screen."""
    control = FakeControl()
    subject = service(control)

    await subject.pair(PairCommand("pair-1"))
    with pytest.raises(DuplicateCommandError):
        await subject.pair(PairCommand("pair-1"))

    assert control.calls == ["pair"]


async def test_a_failed_pair_raises_rather_than_returning_a_hollow_code() -> None:
    """There is no honest empty `PairingCode`; a surface must render the failure."""
    control = FakeControl(error=ProtocolError("codex refused to mint a pairing code"))

    with pytest.raises(ProtocolError):
        await service(control).pair(PairCommand("pair-1"))


# ------------------------------------------------------------------------------- lifecycle


async def test_closing_the_service_reclaims_what_the_boundary_opened() -> None:
    """Codex's adapter keeps one `app-server proxy` child from the first status read on."""

    class ClosableControl(FakeControl):
        closed = False

        async def aclose(self) -> None:
            self.closed = True

    control = ClosableControl()
    await service(control).aclose()

    assert control.closed is True


async def test_closing_a_service_whose_port_opens_nothing_is_not_an_error() -> None:
    """The port does not require `aclose`; a boundary that opens nothing has none."""
    await service(FakeControl()).aclose()


# ------------------------------------------------- a boundary we cannot reach at all


async def test_a_boundary_we_cannot_reach_is_not_reported_as_the_daemon_erroring() -> None:
    """The two are different facts and only one of them is the daemon's.

    ERRORED means the daemon answered and said its own connection is broken -- enrollment
    ON, socket down. UNREACHABLE means this project never had the conversation. Collapsing
    them told an owner on a host with no `codex` installed that Remote Control was
    "errored", which is a specific claim about a daemon that is not running, and left them
    pressing a button that could never explain itself.
    """
    control = FakeControl(error=ProtocolError("codex is not installed on this host"))

    result = await service(control).status()

    assert result.connection is HostConnection.UNREACHABLE
    assert result.connection is not HostConnection.ERRORED
    assert result.state is RemoteControlState.UNKNOWN


async def test_an_os_error_from_the_boundary_is_also_a_reading() -> None:
    """`status()` promises it never raises, so it may not depend on the adapter's diligence.

    The adapter converts `FileNotFoundError` and `TimeoutError`; a `PermissionError` from
    `create_subprocess_exec` was escaping as a bare `OSError` into a render path that has
    one branch for a reading and none for a traceback.
    """
    control = FakeControl(error=PermissionError("cannot exec codex"))

    result = await service(control).status()

    assert result.connection is HostConnection.UNREACHABLE


async def test_a_toggle_against_an_unreachable_boundary_is_also_a_reading() -> None:
    control = FakeControl(error=PermissionError("cannot exec codex"))

    result = await service(control).set_state(
        HostRemoteControlCommand(RemoteControlState.ACTIVE, "key-1")
    )

    assert result.connection is HostConnection.UNREACHABLE


# ------------------------------------------------------------------ shutdown ordering


async def test_closing_waits_for_an_in_flight_toggle_rather_than_racing_it() -> None:
    """Closing the proxy's pipes under a live `set_state` breaks the fail-closed promise.

    The mid-flight call would fail with something that is not `ProviderUnavailable`, so the
    `except` that exists to turn a failure into a reading would not catch it -- at exactly
    the moment this class's docstring says matters most.
    """

    class ClosableControl(FakeControl):
        closed = False

        async def aclose(self) -> None:
            self.closed = True

    control = ClosableControl()
    control.gate = asyncio.Event()
    subject = service(control)

    toggle = asyncio.create_task(
        subject.set_state(HostRemoteControlCommand(RemoteControlState.ACTIVE, "key-1"))
    )
    await asyncio.sleep(0)
    closing = asyncio.create_task(subject.aclose())
    await asyncio.sleep(0)

    assert control.closed is False, "the close ran while a toggle held the lock"
    control.gate.set()
    await asyncio.gather(toggle, closing)
    assert control.closed is True


# ----------------------------------------------------- what a burned key actually costs


async def test_a_failed_toggle_still_burns_its_key() -> None:
    """Not a defect -- the safe ordering -- but pinned so it cannot change unnoticed.

    Claim-after-act would let a redelivered callback drive the daemon twice. The cost is
    that a redelivery of a press that failed is refused as "already handled". Both surfaces
    mint a fresh key per press, so the owner presses again and gets a real attempt.
    """
    store = Store()
    control = FakeControl(error=ProtocolError("unavailable"))
    subject = service(control, store)
    command = HostRemoteControlCommand(RemoteControlState.ACTIVE, "key-1")

    assert (await subject.set_state(command)).connection is HostConnection.UNREACHABLE
    assert store.claims == {"key-1"}
    with pytest.raises(DuplicateCommandError):
        await subject.set_state(command)


async def test_a_failed_pair_still_burns_its_key() -> None:
    """The same trade, with a sharper cost named in `pair`'s docstring."""
    store = Store()
    control = FakeControl(error=ProtocolError("codex refused to mint a pairing code"))
    subject = service(control, store)

    with pytest.raises(ProtocolError):
        await subject.pair(PairCommand("pair-1"))
    assert store.claims == {"pair-1"}
    with pytest.raises(DuplicateCommandError):
        await subject.pair(PairCommand("pair-1"))


# ------------------------------------------------------- OpenCode host pairing service

_URL = "http://127.0.0.1:49374"


def _identity() -> ServiceIdentity:
    return ServiceIdentity(
        verified=True,
        service_id="svc-1",
        version="2.5.1",
        pid=4242,
        url=_URL,
    )


def _reading(
    *,
    state: PairingState = PairingState.SERVING,
    configured: ServiceConfiguration = ServiceConfiguration.ENABLED,
    availability: ServiceAvailability = ServiceAvailability.SERVING,
    route: RemoteRouteState = RemoteRouteState.NONE,
    verified: bool = True,
) -> PairingReading:
    return PairingReading(
        state,
        route is RemoteRouteState.CONFIGURED,
        configured=configured,
        availability=availability,
        route=route,
        identity=_identity() if verified else None,
    )


def _serving(route: RemoteRouteState = RemoteRouteState.NONE) -> PairingReading:
    state = PairingState.BROKEN_ROUTE if route is RemoteRouteState.BROKEN else PairingState.SERVING
    return _reading(state=state, route=route)


def _stopped() -> PairingReading:
    return _reading(
        state=PairingState.STOPPED,
        availability=ServiceAvailability.STOPPED,
        verified=False,
    )


class FakePairing:
    """A scripted HostPairing boundary recording every call and its fresh confirmation."""

    def __init__(self, reading: PairingReading) -> None:
        self.current = reading
        self.calls: list[object] = []
        self.read_count = 0
        self.cleanup = True
        self.cleanup_calls = 0
        self.raise_reading: Exception | None = None
        self.after_reading: PairingReading | None = None
        self.pair_after: PairingReading | None = None
        self.enable_ok = True
        self.disable_ok = True
        self.disable_route_ok = True
        self.revoke_ok = True
        self.pair_error: Exception | None = None
        self.link: PairingLink | None = PairingLink(_URL + "/auth/connect/token-redacted")

    async def reading(self) -> PairingReading:
        self.calls.append("reading")
        self.read_count += 1
        if self.raise_reading is not None:
            raise self.raise_reading
        return self.current

    async def cleanup_ready(self) -> bool:
        self.cleanup_calls += 1
        return self.cleanup

    async def enable(self) -> bool:
        self.calls.append("enable")
        if self.enable_ok:
            if self.after_reading is not None:
                self.current = self.after_reading
            return True
        return False

    async def disable(self) -> bool:
        self.calls.append("disable")
        if self.disable_ok:
            if self.after_reading is not None:
                self.current = self.after_reading
            return True
        return False

    async def pair(self, *, remote: bool, confirmed: bool = False) -> PairingLink | None:
        self.calls.append(("pair", remote, confirmed))
        if self.pair_error is not None:
            raise self.pair_error
        if self.link is None:
            return None
        if self.pair_after is not None:
            self.current = self.pair_after
        return self.link

    async def disable_route(self) -> bool:
        self.calls.append("disable_route")
        if self.disable_route_ok:
            if self.after_reading is not None:
                self.current = self.after_reading
            return True
        return False

    async def revoke_clients(self) -> bool:
        self.calls.append("revoke_clients")
        if self.revoke_ok:
            if self.after_reading is not None:
                self.current = self.after_reading
            return True
        return False


class FakeUse:
    """Who depends on the service: a scripted reading, and who answers after a restart."""

    def __init__(self, *uses: ServiceUse | None) -> None:
        self.uses = list(uses) or [ServiceUse()]
        self.gone: tuple = ()
        self.asked: list[tuple] = []

    async def read(self) -> ServiceUse | None:
        return self.uses.pop(0) if len(self.uses) > 1 else self.uses[0]

    async def out_of_reach(self) -> ServiceUse | None:
        found = await self.read()
        return None if found is None else ServiceUse(private=found.private)

    async def not_back(self, sessions) -> tuple:
        self.asked.append(tuple(sessions))
        return self.gone


def _pairing_service(
    fake: FakePairing, store: Store | None = None, use: FakeUse | None = None
) -> tuple[HostPairingService, Store]:
    actual_store = store or Store()
    return (
        HostPairingService(fake, actual_store, SessionLocks(), use=use or FakeUse()),
        actual_store,
    )


def _mutations(fake: FakePairing) -> list[object]:
    return [call for call in fake.calls if call not in {"reading"}]


async def test_pairing_proposals_are_read_only_and_name_their_impact(
    remote_qualified: None,
) -> None:
    serving = _serving()
    stopped = _stopped()
    cases = [
        (stopped, PairingAction.START_SERVICE, {"starts_shared_service"}),
        (serving, PairingAction.STOP_SERVICE, {"stops_shared_service", "disconnects_clients"}),
        (serving, PairingAction.PAIR_LOCAL, {"issues_credential"}),
        (serving, PairingAction.PAIR_REMOTE, {"exposes_host_to_internet", "issues_credential"}),
        (serving, PairingAction.REVOKE_CLIENTS, {"revokes_granted_access"}),
        (
            _serving(RemoteRouteState.CONFIGURED),
            PairingAction.DISABLE_ROUTE,
            {"disables_remote_route"},
        ),
    ]
    for reading, action, expected in cases:
        fake = FakePairing(reading)
        service, store = _pairing_service(fake)
        proposal = await service.propose(action)
        assert proposal.allowed is True
        assert proposal.refusal is None
        assert {name for name, value in asdict(proposal.impact).items() if value} >= expected
        assert _mutations(fake) == [], "a proposal must not drive the boundary"
        assert store.claims == set()


async def test_remote_exposure_is_held_while_local_revocation_and_route_controls_remain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the switch off (DEC-164 turned it on), exposure is refused and the rest remains."""
    monkeypatch.setattr(host_remote_control_module, "REMOTE_EXPOSURE_QUALIFIED", False)
    reading = _serving()
    offered = opencode_pairing_actions(reading)
    assert PairingAction.PAIR_REMOTE not in offered
    assert PairingAction.PAIR_LOCAL in offered
    assert PairingAction.STOP_SERVICE in offered
    assert PairingAction.REVOKE_CLIENTS in offered
    fake = FakePairing(reading)
    service, store = _pairing_service(fake)
    proposal = await service.propose(PairingAction.PAIR_REMOTE)
    assert proposal.allowed is False
    assert proposal.refusal is PairingFailure.EXPOSURE_HELD
    outcome = await service.confirm(proposal, idempotency_key="held-key", confirmed=True)
    assert outcome.succeeded is False
    assert outcome.refusal is PairingFailure.EXPOSURE_HELD
    assert _mutations(fake) == []
    assert store.claims == set()

    local = await service.propose(PairingAction.PAIR_LOCAL)
    assert local.allowed is True
    local_outcome = await service.confirm(local, idempotency_key="local-key", confirmed=True)
    assert local_outcome.succeeded is True
    revoke = await service.propose(PairingAction.REVOKE_CLIENTS)
    assert revoke.allowed is True
    revoke_outcome = await service.confirm(revoke, idempotency_key="revoke-key", confirmed=True)
    assert revoke_outcome.succeeded is True


def test_remote_exposure_is_offered_by_default() -> None:
    """DEC-164: the owner turned internet exposure on; it is offered on a serving reading."""
    assert PairingAction.PAIR_REMOTE in opencode_pairing_actions(_serving())


async def test_disabled_malformed_foreign_broken_route_and_unverified_cleanup_refuse(
    remote_qualified: None,
) -> None:
    cases: list[tuple[PairingReading, PairingAction, PairingFailure, bool]] = [
        (
            _reading(
                state=PairingState.DISABLED,
                configured=ServiceConfiguration.DISABLED,
                availability=ServiceAvailability.STOPPED,
                verified=False,
            ),
            PairingAction.START_SERVICE,
            PairingFailure.DISABLED_CONFIGURATION,
            True,
        ),
        (
            _reading(
                state=PairingState.UNREADABLE,
                configured=ServiceConfiguration.UNREADABLE,
                availability=ServiceAvailability.UNREADABLE,
                route=RemoteRouteState.UNREADABLE,
                verified=False,
            ),
            PairingAction.PAIR_LOCAL,
            PairingFailure.UNREADABLE_STATE,
            True,
        ),
        (
            _reading(
                state=PairingState.FOREIGN_LISTENER,
                availability=ServiceAvailability.FOREIGN_LISTENER,
                verified=False,
            ),
            PairingAction.START_SERVICE,
            PairingFailure.FOREIGN_LISTENER,
            True,
        ),
        (
            _reading(
                state=PairingState.STOPPED,
                availability=ServiceAvailability.STOPPED,
                verified=False,
            ),
            PairingAction.PAIR_LOCAL,
            PairingFailure.SERVICE_NOT_SERVING,
            True,
        ),
        (
            _serving(RemoteRouteState.BROKEN),
            PairingAction.PAIR_REMOTE,
            PairingFailure.ROUTE_NOT_VALID,
            True,
        ),
        (
            _serving(),
            PairingAction.PAIR_REMOTE,
            PairingFailure.CLEANUP_UNVERIFIED,
            False,
        ),
    ]
    for reading, action, expected, cleanup in cases:
        fake = FakePairing(reading)
        fake.cleanup = cleanup
        service, store = _pairing_service(fake)
        proposal = await service.propose(action)
        assert proposal.allowed is False
        assert proposal.refusal is expected
        outcome = await service.confirm(proposal, idempotency_key="key", confirmed=True)
        assert outcome.refusal is expected
        assert outcome.succeeded is False
        assert _mutations(fake) == []
        assert store.claims == set(), "a refused transition must not burn its key"


async def test_a_stale_proposal_never_mutates_or_reports_success() -> None:
    fake = FakePairing(_stopped())
    service, store = _pairing_service(fake)
    proposal = await service.propose(PairingAction.START_SERVICE)
    assert proposal.allowed is True
    fake.current = _serving()

    outcome = await service.confirm(proposal, idempotency_key="stale-key", confirmed=True)

    assert outcome.refusal is PairingFailure.STALE_STATE
    assert outcome.succeeded is False
    assert _mutations(fake) == []
    assert store.claims == set()


async def test_failed_transitions_never_report_false_success() -> None:
    start_fake = FakePairing(_stopped())
    start_service, start_store = _pairing_service(start_fake)
    start_proposal = await start_service.propose(PairingAction.START_SERVICE)
    start_outcome = await start_service.confirm(
        start_proposal, idempotency_key="start-key", confirmed=True
    )
    assert start_outcome.refusal is PairingFailure.MUTATION_FAILED
    assert start_outcome.succeeded is False
    assert "enable" in start_fake.calls
    assert start_store.claims == {"start-key"}

    stop_fake = FakePairing(_serving())
    stop_service, _ = _pairing_service(stop_fake)
    stop_proposal = await stop_service.propose(PairingAction.STOP_SERVICE)
    stop_outcome = await stop_service.confirm(
        stop_proposal, idempotency_key="stop-key", confirmed=True
    )
    assert stop_outcome.refusal is PairingFailure.MUTATION_FAILED
    assert stop_outcome.succeeded is False

    pair_fake = FakePairing(_serving())
    pair_fake.pair_after = _stopped()
    pair_service, _ = _pairing_service(pair_fake)
    pair_proposal = await pair_service.propose(PairingAction.PAIR_LOCAL)
    pair_outcome = await pair_service.confirm(
        pair_proposal, idempotency_key="pair-key", confirmed=True
    )
    assert pair_outcome.refusal is PairingFailure.MUTATION_FAILED
    assert pair_outcome.succeeded is False
    assert pair_outcome.link is None


async def test_every_remote_exposure_needs_a_fresh_confirmed_decision(
    remote_qualified: None,
) -> None:
    fake = FakePairing(_serving(RemoteRouteState.CONFIGURED))
    service, store = _pairing_service(fake)
    first = await service.propose(PairingAction.PAIR_REMOTE)

    cancelled = await service.confirm(first, idempotency_key="key-1", confirmed=False)
    assert cancelled.refusal is PairingFailure.NOT_CONFIRMED
    assert store.claims == set()
    assert not any(isinstance(call, tuple) for call in fake.calls)

    done = await service.confirm(first, idempotency_key="key-1", confirmed=True)
    assert done.succeeded is True
    assert done.link is not None
    assert store.claims == {"key-1"}

    second = await service.propose(PairingAction.PAIR_REMOTE)
    again = await service.confirm(second, idempotency_key="key-2", confirmed=False)
    assert again.refusal is PairingFailure.NOT_CONFIRMED
    assert store.claims == {"key-1"}
    pair_calls = [call for call in fake.calls if isinstance(call, tuple)]
    assert pair_calls == [("pair", True, True)]
    done_again = await service.confirm(second, idempotency_key="key-2", confirmed=True)
    assert done_again.succeeded is True
    assert store.claims == {"key-1", "key-2"}
    assert [call for call in fake.calls if isinstance(call, tuple)] == [
        ("pair", True, True),
        ("pair", True, True),
    ]


async def test_cancel_invokes_no_mutation_claim_or_reread() -> None:
    fake = FakePairing(_stopped())
    service, store = _pairing_service(fake)
    proposal = await service.propose(PairingAction.START_SERVICE)
    reads_before = fake.read_count

    outcome = await service.confirm(proposal, idempotency_key="cancel-key", confirmed=False)

    assert outcome.refusal is PairingFailure.NOT_CONFIRMED
    assert outcome.succeeded is False
    assert fake.read_count == reads_before
    assert _mutations(fake) == []
    assert store.claims == set()


async def test_remote_cleanup_is_rechecked_at_confirmation(remote_qualified: None) -> None:
    fake = FakePairing(_serving(RemoteRouteState.CONFIGURED))
    service, store = _pairing_service(fake)
    proposal = await service.propose(PairingAction.PAIR_REMOTE)
    assert proposal.allowed is True
    fake.cleanup = False

    outcome = await service.confirm(proposal, idempotency_key="key", confirmed=True)

    assert outcome.refusal is PairingFailure.CLEANUP_UNVERIFIED
    assert _mutations(fake) == []
    assert store.claims == set()


async def test_a_duplicate_confirmation_runs_once() -> None:
    fake = FakePairing(_serving())
    service, store = _pairing_service(fake)
    proposal = await service.propose(PairingAction.PAIR_LOCAL)

    first = await service.confirm(proposal, idempotency_key="same-key", confirmed=True)
    assert first.succeeded is True
    with pytest.raises(DuplicateCommandError):
        await service.confirm(proposal, idempotency_key="same-key", confirmed=True)

    pairs = [call for call in fake.calls if isinstance(call, tuple)]
    assert pairs == [("pair", False, True)]
    assert store.claims == {"same-key"}


async def test_route_disablement_and_client_revocation_have_distinct_outcomes() -> None:
    route_fake = FakePairing(_serving(RemoteRouteState.CONFIGURED))
    route_fake.after_reading = _serving(RemoteRouteState.NONE)
    route_service, _ = _pairing_service(route_fake)
    route_proposal = await route_service.propose(PairingAction.DISABLE_ROUTE)
    assert route_proposal.impact.disables_remote_route is True
    assert route_proposal.impact.revokes_granted_access is False
    route_outcome = await route_service.confirm(
        route_proposal, idempotency_key="route-key", confirmed=True
    )
    assert route_outcome.succeeded is True
    assert route_outcome.reading.route is RemoteRouteState.NONE
    assert "disable_route" in route_fake.calls

    stuck_route = FakePairing(_serving(RemoteRouteState.CONFIGURED))
    stuck_service, _ = _pairing_service(stuck_route)
    stuck_proposal = await stuck_service.propose(PairingAction.DISABLE_ROUTE)
    stuck_outcome = await stuck_service.confirm(
        stuck_proposal, idempotency_key="stuck-key", confirmed=True
    )
    assert stuck_outcome.refusal is PairingFailure.ROUTE_NOT_VALID

    revoke_fake = FakePairing(_serving())
    revoke_service, _ = _pairing_service(revoke_fake)
    revoke_proposal = await revoke_service.propose(PairingAction.REVOKE_CLIENTS)
    assert revoke_proposal.impact.revokes_granted_access is True
    assert revoke_proposal.impact.disables_remote_route is False
    revoke_outcome = await revoke_service.confirm(
        revoke_proposal, idempotency_key="revoke-key", confirmed=True
    )
    assert revoke_outcome.succeeded is True
    assert "revoke_clients" in revoke_fake.calls

    failed_revoke = FakePairing(_serving())
    failed_revoke.revoke_ok = False
    failed_service, _ = _pairing_service(failed_revoke)
    failed_proposal = await failed_service.propose(PairingAction.REVOKE_CLIENTS)
    failed_outcome = await failed_service.confirm(
        failed_proposal, idempotency_key="failed-key", confirmed=True
    )
    assert failed_outcome.refusal is PairingFailure.MUTATION_FAILED

    degraded_revoke = FakePairing(_serving())
    degraded_revoke.after_reading = _reading(
        state=PairingState.UNREADABLE,
        availability=ServiceAvailability.UNREADABLE,
        route=RemoteRouteState.UNREADABLE,
        verified=False,
    )
    degraded_service, _ = _pairing_service(degraded_revoke)
    degraded_proposal = await degraded_service.propose(PairingAction.REVOKE_CLIENTS)
    degraded_outcome = await degraded_service.confirm(
        degraded_proposal, idempotency_key="degraded-key", confirmed=True
    )
    assert degraded_outcome.refusal is PairingFailure.MUTATION_FAILED


async def test_lock_and_failed_cleanup_are_reported_as_their_own_refusals(
    remote_qualified: None,
) -> None:
    locked = FakePairing(_serving())
    locked.pair_error = HostPairingLockError("busy")
    lock_service, _ = _pairing_service(locked)
    lock_proposal = await lock_service.propose(PairingAction.PAIR_LOCAL)
    lock_outcome = await lock_service.confirm(
        lock_proposal, idempotency_key="lock-key", confirmed=True
    )
    assert lock_outcome.refusal is PairingFailure.LOCK_UNAVAILABLE
    assert lock_outcome.succeeded is False

    dirty = FakePairing(_serving())
    dirty.pair_error = HostPairingCleanupError("cleanup failed")
    cleanup_service, _ = _pairing_service(dirty)
    cleanup_proposal = await cleanup_service.propose(PairingAction.PAIR_REMOTE)
    cleanup_outcome = await cleanup_service.confirm(
        cleanup_proposal, idempotency_key="cleanup-key", confirmed=True
    )
    assert cleanup_outcome.refusal is PairingFailure.CLEANUP_FAILED
    assert cleanup_outcome.succeeded is False


async def test_a_reading_that_raises_is_unreadable_not_an_exception() -> None:
    fake = FakePairing(_serving())
    fake.raise_reading = ProviderUnavailable("opencode will not answer")
    service, store = _pairing_service(fake)

    reading = await service.reading()

    assert reading.state is PairingState.UNREADABLE
    assert reading.configured is ServiceConfiguration.UNREADABLE
    assert reading.availability is ServiceAvailability.UNREADABLE
    assert reading.route is RemoteRouteState.UNREADABLE
    proposal = await service.propose(PairingAction.START_SERVICE)
    assert proposal.allowed is False
    assert proposal.refusal is PairingFailure.UNREADABLE_STATE
    assert store.claims == set()


async def test_a_confirmation_rechecks_freshness_before_claiming() -> None:
    fake = FakePairing(_serving())
    service, store = _pairing_service(fake)
    proposal = await service.propose(PairingAction.PAIR_LOCAL)
    fake.current = _reading(
        state=PairingState.DISABLED,
        configured=ServiceConfiguration.DISABLED,
        availability=ServiceAvailability.SERVING,
    )
    outcome = await service.confirm(proposal, idempotency_key="fresh", confirmed=True)
    assert outcome.refusal is PairingFailure.STALE_STATE
    assert _mutations(fake) == []
    assert store.claims == set()


async def test_local_pairing_never_publishes_a_nonlocal_link():
    fake = FakePairing(_serving())
    fake.link = PairingLink("https://example.invalid/auth/connect/synthetic")
    service, _ = _pairing_service(fake)
    proposal = await service.propose(PairingAction.PAIR_LOCAL)
    outcome = await service.confirm(proposal, idempotency_key="single-pair", confirmed=True)
    assert not outcome.succeeded and outcome.link is None


async def test_local_pairing_discards_link_after_service_restart():
    from dataclasses import replace

    current = _serving()
    fake = FakePairing(current)
    fake.pair_after = replace(current, identity=replace(current.identity, pid=9001))
    service, _ = _pairing_service(fake)
    proposal = await service.propose(PairingAction.PAIR_LOCAL)
    outcome = await service.confirm(proposal, idempotency_key="restarted", confirmed=True)
    assert outcome.refusal is PairingFailure.STALE_STATE and outcome.link is None


def _session(name: str):
    return SimpleNamespace(
        session_id=SessionId.new(),
        display=SimpleNamespace(rendered=name),
        profile_id="opencode",
        project_id="p" * 24,
    )


_A, _B = _session("project - a"), _session("project - b")
_RESTARTS = (PairingAction.REVOKE_CLIENTS, PairingAction.DISABLE_ROUTE)


async def test_stop_is_refused_with_the_number_of_sessions_that_use_the_service() -> None:
    """A pane starts the service again at once, so the stop would not even hold."""
    fake = FakePairing(_serving())
    service, store = _pairing_service(fake, use=FakeUse(ServiceUse((_A, _B))))

    proposal = await service.propose(PairingAction.STOP_SERVICE)
    outcome = await service.confirm(proposal, idempotency_key="k", confirmed=True)

    assert proposal.refusal is outcome.refusal is PairingFailure.SESSIONS_IN_USE
    assert "2 managed sessions" in opencode_pairing_result_text(proposal)
    assert "2 managed sessions" in opencode_pairing_result_text(outcome)
    assert _mutations(fake) == []
    assert store.claims == set()


async def test_stop_is_allowed_once_no_session_uses_the_service() -> None:
    fake = FakePairing(_serving())
    fake.after_reading = _stopped()
    service, _ = _pairing_service(fake)

    proposal = await service.propose(PairingAction.STOP_SERVICE)
    outcome = await service.confirm(proposal, idempotency_key="k", confirmed=True)

    assert outcome.succeeded and "disable" in fake.calls


@pytest.mark.parametrize("action", (PairingAction.STOP_SERVICE, *_RESTARTS))
async def test_an_unreadable_count_refuses(action: PairingAction) -> None:
    """It is not zero, and a surface that said so would promise an interruption of nothing."""
    fake = FakePairing(_serving(RemoteRouteState.CONFIGURED))
    service, store = _pairing_service(fake, use=FakeUse(None))

    proposal = await service.propose(action)
    outcome = await service.confirm(proposal, idempotency_key="k", confirmed=True)

    assert proposal.refusal is outcome.refusal is PairingFailure.UNREADABLE_STATE
    assert (_mutations(fake), store.claims) == ([], set())


@pytest.mark.parametrize("action", _RESTARTS)
async def test_a_session_that_cannot_say_whether_it_works_is_named_and_blocks_nothing(
    action: PairingAction,
) -> None:
    """Revoking a leaked credential must not wait for one session that gives no answer."""
    fake = FakePairing(_serving(RemoteRouteState.CONFIGURED))
    fake.after_reading = _serving()
    service, _ = _pairing_service(fake, use=FakeUse(ServiceUse((_A, _B), unknown=(_B,))))

    proposal = await service.propose(action)
    said = opencode_pairing_consequence_text(action, proposal.impact)
    outcome = await service.confirm(proposal, idempotency_key="k", confirmed=True)

    assert "2 managed sessions" in said and "none of them is known to be working" in said
    assert "could not be read: project - b." in said
    assert outcome.succeeded


@pytest.mark.parametrize("action", _RESTARTS)
async def test_a_restart_is_confirmed_with_both_counts(action: PairingAction) -> None:
    fake = FakePairing(_serving(RemoteRouteState.CONFIGURED))
    fake.after_reading = _serving()
    use = FakeUse(ServiceUse((_A, _B), working=(_A,)))
    service, _ = _pairing_service(fake, use=use)

    proposal = await service.propose(action)
    assert (proposal.impact.managed_sessions, proposal.impact.running_turns) == (2, 1)
    said = opencode_pairing_consequence_text(action, proposal.impact)
    assert "2 managed sessions" in said and "1 of them is working" in said

    outcome = await service.confirm(proposal, idempotency_key="k", confirmed=True)
    assert outcome.succeeded
    assert use.asked == [(_A, _B)]
    assert opencode_pairing_result_text(outcome) == ""


async def test_offered_proposes_every_offered_action_against_one_reading() -> None:
    """The list a one-press surface draws (DEC-169): every action the policy offers, read once,
    each with the state key that a press is later held against."""
    fake = FakePairing(_serving(RemoteRouteState.CONFIGURED))
    use = FakeUse(ServiceUse((_A, _B), working=(_A,)))
    service, store = _pairing_service(fake, use=use)

    reading, proposals = await service.offered()

    assert [p.action for p in proposals] == list(opencode_pairing_actions(reading))
    assert fake.calls.count("reading") == 1, fake.calls
    assert fake.cleanup_calls <= 1
    for proposal in proposals:
        again = await service.propose(proposal.action)
        assert opencode_pairing_state_key(again) == opencode_pairing_state_key(proposal)
        assert (again.allowed, again.refusal, again.impact) == (
            proposal.allowed,
            proposal.refusal,
            proposal.impact,
        )
    assert (_mutations(fake), store.claims) == ([], set()), "drawing the list acts on nothing"


@pytest.mark.parametrize("action", _RESTARTS)
async def test_the_list_says_both_counts_before_any_press(action: PairingAction) -> None:
    """The count of sessions and of working turns is on the list, not only in the result."""
    fake = FakePairing(_serving(RemoteRouteState.CONFIGURED))
    service, store = _pairing_service(fake, use=FakeUse(ServiceUse((_A, _B), working=(_A,))))

    _, proposals = await service.offered()
    said = opencode_pairing_offer_text(next(p for p in proposals if p.action is action))

    assert "2 managed sessions" in said and "1 of them is working" in said, said
    assert (_mutations(fake), store.claims) == ([], set())


async def test_a_change_in_who_uses_the_service_changes_the_key_a_press_carries() -> None:
    """A press drawn before a session started working must not act on the new state."""
    fake = FakePairing(_serving(RemoteRouteState.CONFIGURED))
    # Drawing reads use twice -- who a link cannot reach, then who a restart interrupts -- and
    # the press reads it a third time, after the session started working.
    use = FakeUse(ServiceUse((_A,)), ServiceUse((_A,)), ServiceUse((_A,), working=(_A,)))
    service, _ = _pairing_service(fake, use=use)

    _, proposals = await service.offered()
    drawn = next(p for p in proposals if p.action is PairingAction.REVOKE_CLIENTS)
    pressed = await service.propose(PairingAction.REVOKE_CLIENTS)

    assert opencode_pairing_state_key(pressed) != opencode_pairing_state_key(drawn)


def test_the_key_differs_when_only_whether_the_action_is_allowed_changed() -> None:
    from remote_agents.application.host_remote_control import PairingProposal

    def drawn(allowed: bool) -> PairingProposal:
        return PairingProposal(
            PairingAction.PAIR_REMOTE,
            PairingImpact(),
            _serving(),
            allowed=allowed,
            refusal=None if allowed else PairingFailure.CLEANUP_UNVERIFIED,
        )

    assert opencode_pairing_state_key(drawn(False)) != opencode_pairing_state_key(drawn(True))


def test_a_refused_entry_says_why_instead_of_what_it_would_do() -> None:
    from remote_agents.application.host_remote_control import PairingProposal

    proposal = PairingProposal(
        PairingAction.STOP_SERVICE,
        PairingImpact(),
        _serving(),
        allowed=False,
        refusal=PairingFailure.FOREIGN_LISTENER,
    )

    said = opencode_pairing_offer_text(proposal)

    assert "not available now" in said and "another process" in said, said
    assert (
        opencode_pairing_consequence_text(PairingAction.STOP_SERVICE, PairingImpact()) not in said
    )


@pytest.mark.parametrize("action", _RESTARTS)
async def test_a_confirmation_for_no_session_names_no_interruption(action) -> None:
    service, _ = _pairing_service(FakePairing(_serving(RemoteRouteState.CONFIGURED)))

    proposal = await service.propose(action)

    assert "No managed session uses it" in opencode_pairing_consequence_text(
        action, proposal.impact
    )


@pytest.mark.parametrize(
    "now",
    (
        ServiceUse((_A, _B)),
        ServiceUse((_B,)),
        ServiceUse(),
        ServiceUse((_A,), working=(_A,)),
        None,
    ),
)
@pytest.mark.parametrize("action", _RESTARTS)
async def test_a_count_that_changed_after_it_was_shown_changes_nothing(action, now) -> None:
    fake = FakePairing(_serving(RemoteRouteState.CONFIGURED))
    service, store = _pairing_service(fake, use=FakeUse(ServiceUse((_A,)), now))

    proposal = await service.propose(action)
    outcome = await service.confirm(proposal, idempotency_key="k", confirmed=True)

    assert outcome.refusal is PairingFailure.STALE_STATE
    assert (_mutations(fake), store.claims) == ([], set())


async def test_the_key_a_telegram_button_carries_follows_the_counts() -> None:
    keys = set()
    for use in (ServiceUse(), ServiceUse((_A,)), ServiceUse((_B,)), ServiceUse((_A,), (_A,))):
        service, _ = _pairing_service(FakePairing(_serving()), use=FakeUse(use))
        keys.add(opencode_pairing_state_key(await service.propose(PairingAction.REVOKE_CLIENTS)))
    assert len(keys) == 4
    again, _ = _pairing_service(FakePairing(_serving()), use=FakeUse(ServiceUse((_A,))))
    assert opencode_pairing_state_key(await again.propose(PairingAction.REVOKE_CLIENTS)) in keys


@pytest.mark.parametrize("revoked", (True, False, ProviderUnavailable("gone")))
async def test_a_session_that_did_not_come_back_is_named(revoked, monkeypatch) -> None:
    """Also when the action itself failed: the restart may have happened all the same."""
    fake = FakePairing(_serving())
    if isinstance(fault := revoked, Exception):

        async def revoke_clients() -> bool:
            raise fault

        monkeypatch.setattr(fake, "revoke_clients", revoke_clients)
        revoked = False
    fake.revoke_ok = revoked
    use = FakeUse(ServiceUse((_A, _B)))
    use.gone = (_B,)
    service, _ = _pairing_service(fake, use=use)

    proposal = await service.propose(PairingAction.REVOKE_CLIENTS)
    outcome = await service.confirm(proposal, idempotency_key="k", confirmed=True)

    assert outcome.succeeded is revoked
    said = opencode_pairing_result_text(outcome)
    assert "project - b" in said and "project - a" not in said
    assert ("did not confirm the change" in said) is not revoked


async def test_only_a_running_service_has_sessions_to_interrupt() -> None:
    """A stopped one interrupts nobody, so revoking its clients needs no count."""
    use = FakeUse(None)
    service, _ = _pairing_service(FakePairing(_stopped()), use=use)

    assert (await service.propose(PairingAction.REVOKE_CLIENTS)).allowed
    assert (await service.propose(PairingAction.START_SERVICE)).allowed


# -- who uses the service --


class _Servers:
    def __init__(self, places, reachable=True) -> None:  # noqa: ANN001
        self._places, self.reachable = places, reachable

    def places(self):  # noqa: ANN201
        return self._places


class _Records(Store):
    def __init__(self, *records, broken: bool = False) -> None:  # noqa: ANN002
        super().__init__()
        self.records, self.broken = records, broken

    async def list(self, states=None):  # noqa: ANN001, ANN201
        if self.broken:
            raise OSError("locked")
        return [record for record in self.records if states is None or record.state in states]


class _Control:
    def __init__(self, **answers) -> None:  # noqa: ANN003
        self.answers = answers

    async def at_work(self, session_id):  # noqa: ANN001, ANN201
        answer = self.answers[next(n for n, s in _NAMED.items() if s.session_id == session_id)]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


_NAMED = {
    name: _session(name)
    for name in ("busy", "idle", "odd", "private", "unrecorded", "other", "ended", "kept")
}
_NAMED["other"].profile_id = "other"
for _name, _record in _NAMED.items():
    _record.state = {"ended": SessionState.ENDED, "kept": SessionState.PRESERVED}.get(
        _name, SessionState.RUNNING
    )
_PLACES = {
    record.session_id: name != "private"
    for name, record in _NAMED.items()
    if name not in {"unrecorded", "other"}
}


def _use(places=_PLACES, *, broken: bool = False, **answers) -> SharedServiceUse:  # noqa: ANN001, ANN003
    answers = {"busy": True, "idle": False, "odd": None} | answers
    return SharedServiceUse(
        _Records(*_NAMED.values(), broken=broken),
        {"opencode": _Servers(places), "other": None},
        {"opencode": _Control(**answers)},
    )


async def test_the_sessions_counted_are_the_running_ones_on_the_shared_service() -> None:
    use = await _use().read()

    assert use is not None
    named = {record.display.rendered for record in use.sessions}
    assert named == {"busy", "idle", "odd"}, "an ended or exited session restarts nothing"
    assert [record.display.rendered for record in use.working] == ["busy"]
    assert [record.display.rendered for record in use.unknown] == ["odd"]
    assert use.private == ()


async def test_a_session_whose_provider_fails_is_unknown_and_not_idle() -> None:
    use = await _use(idle=RuntimeError("refused")).read()

    assert use is not None
    assert [record.display.rendered for record in use.unknown] == ["idle", "odd"]


@pytest.mark.parametrize("case", ("places", "records"))
async def test_who_uses_the_service_is_none_when_either_side_is_unreadable(case: str) -> None:
    found = _use(None) if case == "places" else _use(broken=True)

    assert await found.read() is None


async def test_a_session_is_back_once_it_answers_again(monkeypatch) -> None:
    """Right after the restart nobody answers yet, so one look would name every session."""
    monkeypatch.setattr(host_remote_control_module, "BACK_WAIT_SECONDS", 0.3)
    monkeypatch.setattr(host_remote_control_module, "_BACK_POLL_SECONDS", 0.02)
    use = _use(busy=[None, None, True], idle=RuntimeError("down"))

    left = await use.not_back((_NAMED["busy"], _NAMED["idle"]))

    assert [record.display.rendered for record in left] == ["idle"]


async def test_the_real_count_reaches_the_refusal_and_no_provider_command_runs() -> None:
    fake = FakePairing(_serving())
    use = _use(busy=RuntimeError("down"))
    service = HostPairingService(fake, Store(), SessionLocks(), use=use)

    proposal = await service.propose(PairingAction.STOP_SERVICE)
    outcome = await service.confirm(proposal, idempotency_key="k", confirmed=True)

    assert proposal.refusal is outcome.refusal is PairingFailure.SESSIONS_IN_USE
    assert "3 managed sessions" in opencode_pairing_result_text(outcome)
    assert _mutations(fake) == []


async def test_a_service_that_hangs_costs_one_wait_however_many_sessions_there_are(
    monkeypatch,
) -> None:
    monkeypatch.setattr(host_remote_control_module, "ANSWER_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(host_remote_control_module, "BACK_WAIT_SECONDS", 0.2)

    class Hanging:
        async def at_work(self, session_id):  # noqa: ANN001, ANN202
            await asyncio.sleep(60)

    use = SharedServiceUse(
        _Records(*_NAMED.values()), {"opencode": _Servers(_PLACES)}, {"opencode": Hanging()}
    )
    started = time.monotonic()
    read = await use.read()
    assert read is not None and len(read.unknown) == len(read.sessions) == 3
    assert await use.not_back(read.sessions) == read.sessions
    assert time.monotonic() - started < 0.55, "the sessions were asked one after another"


async def test_the_sessions_out_of_reach_are_the_running_ones_off_the_service() -> None:
    """One with no server record runs its engine in its own pane, so no client reaches it."""
    use = await _use().out_of_reach()

    assert use is not None and use.sessions == use.working == use.unknown == ()
    named = [record.display.rendered for record in use.private]
    assert named == ["private", "unrecorded"], "another provider's sessions are not its own"
    assert await _use(None).out_of_reach() is None


async def test_a_link_is_confirmed_with_what_it_grants_and_what_it_cannot_reach() -> None:
    fake = FakePairing(_serving())
    service, store = _pairing_service(fake, use=FakeUse(ServiceUse(private=(_A,))))

    proposal = await service.propose(PairingAction.PAIR_LOCAL)
    said = opencode_pairing_consequence_text(PairingAction.PAIR_LOCAL, proposal.impact)

    assert "every OpenCode session on this host" in said and "400 days" in said
    assert "cannot control" in said and "project - a" in said
    assert (_mutations(fake), store.claims) == ([], set())


async def test_a_link_says_when_the_sessions_it_cannot_reach_are_unread() -> None:
    service, _ = _pairing_service(FakePairing(_serving()), use=FakeUse(None))

    proposal = await service.propose(PairingAction.PAIR_LOCAL)

    assert proposal.allowed
    said = opencode_pairing_consequence_text(PairingAction.PAIR_LOCAL, proposal.impact)
    assert "could not be read" in said
    service, _ = _pairing_service(FakePairing(_serving()))
    proposal = await service.propose(PairingAction.PAIR_LOCAL)
    said = opencode_pairing_consequence_text(PairingAction.PAIR_LOCAL, proposal.impact)
    assert "could not be read" not in said and "cannot control" not in said


@pytest.mark.parametrize("now", (ServiceUse(), ServiceUse(private=(_A, _B)), None))
async def test_a_link_is_not_minted_once_its_confirmation_names_the_wrong_sessions(now) -> None:
    fake = FakePairing(_serving())
    service, store = _pairing_service(fake, use=FakeUse(ServiceUse(private=(_A,)), now))

    proposal = await service.propose(PairingAction.PAIR_LOCAL)
    outcome = await service.confirm(proposal, idempotency_key="k", confirmed=True)

    assert (outcome.refusal, outcome.link) == (PairingFailure.STALE_STATE, None)
    assert (_mutations(fake), store.claims) == ([], set())


def test_every_transition_has_a_question_of_its_own() -> None:
    questions = {opencode_pairing_consequence_text(a, PairingImpact()) for a in PairingAction}
    assert len(questions) == len(PairingAction) and "" not in questions


async def test_the_sessions_are_named_as_every_other_screen_names_them() -> None:
    """A record carries its project's opaque id, which no owner can match to a session."""
    record = _NAMED["private"]
    raw = SessionRecord(
        record.session_id,
        ProjectId("p" * 24),
        ProfileId("opencode"),
        SessionDisplayIdentity("p" * 24, "opencode", "regular", 3),
        SessionState.RUNNING,
        datetime.now(UTC),
    )
    use = SharedServiceUse(
        _Records(raw),
        {"opencode": _Servers({raw.session_id: False})},
        {},
        catalogue=lambda: (CatalogProject("p" * 24, "notes", "infra", "Registered"),),
    )

    found = await use.out_of_reach()

    assert found is not None
    assert [each.display.rendered for each in found.private] == ["notes · opencode · regular · #3"]


# --- Phones that ask to pair -----------------------------------------------------------------


class _Requests:
    def __init__(self, fails: Exception | None = None) -> None:
        self.fails, self.calls = fails, []

    async def waiting(self) -> PairingLook:
        self.calls.append("waiting")
        if self.fails is not None:
            raise self.fails
        return PairingLook((PairingRequest("k", "One", "ABCD-1234"),))

    async def approve(self, key: str) -> PairingAnswer:
        self.calls.append(f"approve:{key}")
        if self.fails is not None:
            raise self.fails
        return PairingAnswer(True, device="One")

    async def refuse(self, key: str) -> PairingAnswer:
        self.calls.append(f"refuse:{key}")
        return PairingAnswer(True, device="One")


class _ReadAsOn:
    async def status(self) -> HostRemoteControlStatus:
        return HostRemoteControlStatus.observed(HostConnection.CONNECTED, server_name=None)


def _asked(requests: object) -> HostRemoteControlService:
    return HostRemoteControlService(
        host_spec(_ReadAsOn(), requests=requests), Store(), SessionLocks()
    )


async def test_an_answer_to_a_phone_is_claimed_once_and_goes_the_way_it_was_pressed() -> None:
    requests = _Requests()
    service = _asked(requests)
    assert (await service.waiting_phones()).requests[0].device == "One"
    assert (await service.answer_phone(PhoneAnswerCommand("k", True, "press-1"))).done
    with pytest.raises(DuplicateCommandError):
        await service.answer_phone(PhoneAnswerCommand("k", True, "press-1"))
    assert (await service.answer_phone(PhoneAnswerCommand("k", False, "press-2"))).done
    assert requests.calls == ["waiting", "approve:k", "refuse:k"]


async def test_a_switch_without_requests_or_out_of_reach_is_told_and_never_raised() -> None:
    gone = _asked(_Requests(ProviderUnavailable("no ABCD-1234")))
    for service in (_asked(None), gone):
        look = await service.waiting_phones()
        assert look.requests == () and look.problem and "ABCD" not in look.problem
        answer = await service.answer_phone(PhoneAnswerCommand("k", True, f"press-{id(service)}"))
        assert not answer.done and answer.why and "ABCD" not in answer.why
