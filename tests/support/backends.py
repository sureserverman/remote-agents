"""Build a `Backend` for a test that cares about one corner of it.

Both frontends are typed against `application.backend.Backend` (ARCH-B1), and the suite
constructs them at 127 sites. Almost none of those sites are about the backend: they are
about a navigation bar, a wizard step, a stop dispatch, and they carry one or two partial
doubles to get there. Making each of them state the whole composition would not just be
tedious — it would make every test assert a wiring it does not mean, and a test that
states a wiring it does not mean is a test that starts failing for reasons it is not
about.

So this fills the gaps, under two rules.

**It returns a real `Backend`.** Not a namespace, not a mock. The reason Stage 3 types the
frontends at all is that what they receive is what `compose_backend` builds; a factory
handing them a lookalike would put the untyped seam back one layer down, where nothing
checks it.

**It invents no capability.** An unstated field comes back as whatever `Backend` declares
it to be, read off the type rather than copied here — so `capture` and `activity_feed`
default to `None`, and a test that never mentions inspect sees a host that does not offer
it. That is a host the composition root really can build: those two are wired per process.
A factory that defaulted them to working stubs would hide every not-offered-here branch in
the suite behind a helper nobody opens.

That holds for `sessions` and `projects` too, and holding it there is the point: a boundary
carrying a session use case and no project creation is not a broken composition, it is a
host that cannot register a project and must not advertise Add Project. Forty-nine sites in
this suite are that host. A factory that filled those two with working stubs would make
every one of them advertise an affordance it cannot perform.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from remote_agents.adapters.agents.codex.remote_control import (
    host_remote_control as codex_switch,
)
from remote_agents.application.ask_answers import AskOutcome, AskReading
from remote_agents.application.backend import Backend
from remote_agents.application.errors import DuplicateCommandError
from remote_agents.application.host_remote_control import (
    PairingAction,
    PairingImpact,
    PairingOutcome,
    PairingProposal,
    opencode_pairing_actions,
)
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import ProfileCompatibility
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    PairingCode,
    RemoteControlState,
)
from remote_agents.domain.trust import TrustState
from remote_agents.ports.agent_activity import AgentActivity
from remote_agents.ports.agent_usage import AgentLimits, AgentUsage
from remote_agents.ports.host_pairing import (
    PairingFailure,
    PairingLink,
    PairingReading,
    PairingState,
    RemoteRouteState,
    ServiceAvailability,
    ServiceConfiguration,
    ServiceIdentity,
)
from remote_agents.ports.host_remote_control import HostRemoteControlSpec

_UNSET: object = object()


def declared_limits(**ports: object) -> dict:
    """`Backend.limit_accounts`: every agent's account, with the switches given over real specs.

    Keyword per profile id, with `_` for `-` (`claude=`, `opencode=`, `cursor_agent=`). An agent
    given none, or None, is an account with no switch. Registry order, as `compose_backend`
    builds it.
    """
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.application.limit_accounts import LimitAccountSetting
    from remote_agents.ports.limit_account import AccountId

    wanted = {name.replace("_", "-"): port for name, port in ports.items()}
    declared = {str(d.profile_id): d for d in provider_descriptors() if d.limits_layout is not None}
    unknown = set(wanted) - {name for name, d in declared.items() if d.limits_source is not None}
    assert not unknown, f"no vertical declares a limits switch for {sorted(unknown)}"
    return {
        AccountId(name): LimitAccountSetting(
            AccountId(name),
            d.name,
            d.limits_layout,
            d.limits_source if wanted.get(name) is not None else None,
            wanted.get(name),
        )
        for name, d in declared.items()
    }


def accounts_of(*agents: str) -> dict:
    """`Backend.limit_accounts` of a host with these agents alone, and no switch."""
    return {account: s for account, s in declared_limits().items() if str(account) in agents}


def with_declared_limits(backend: Backend, **ports: object) -> Backend:
    """`backend` with these limits switches wired over the ones it already has (a `None` port
    unwires one), still in registry order -- for a test that adds one switch at a time."""
    from dataclasses import replace

    current = {
        str(account).replace("-", "_"): setting.port
        for account, setting in backend.limit_accounts.items()
        if setting.port is not None
    }
    current.update(ports)
    return replace(backend, limit_accounts=declared_limits(**current))


def declared_remote_defaults(**ports: object) -> dict:
    """`Backend.remote_control_defaults` as composition builds it: `claude=<port>`."""
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.application.provider_settings import RemoteControlDefaultSetting

    declared = {
        str(d.profile_id): d for d in provider_descriptors() if d.remote_control_default is not None
    }
    unknown = set(ports) - set(declared)
    assert not unknown, f"no vertical declares a Remote Control default for {sorted(unknown)}"
    return {
        d.profile_id: RemoteControlDefaultSetting(
            d.profile_id, d.remote_control_default, ports[name]
        )
        for name, d in declared.items()
        if ports.get(name) is not None
    }


"""Distinguishes "the caller said nothing" from "the caller said None".

`None` is a meaningful value for four of these fields — it is how a host says it offers no
resume, no inspect, no feed — so it cannot double as the not-stated marker.
"""


def backend_for(
    *,
    sessions: object | None = _UNSET,
    projects: object | None = _UNSET,
    conversations: object | None = _UNSET,
    catalogue: tuple[CatalogProject, ...] = _UNSET,  # type: ignore[assignment]
    refresh_catalogue: Callable[[], tuple[CatalogProject, ...]] | None = _UNSET,  # type: ignore[assignment]
    profiles: tuple[ProfileCompatibility, ...] = _UNSET,  # type: ignore[assignment]
    capture: Callable[[SessionId], Awaitable[str]] | None = _UNSET,  # type: ignore[assignment]
    activity_feed: Callable[[], Awaitable[tuple[AgentActivity, ...]]] | None = _UNSET,  # type: ignore[assignment]
    usage: Callable[[SessionId], Awaitable[AgentUsage | None]] | None = _UNSET,  # type: ignore[assignment]
    limits: Callable[[], Awaitable[tuple[AgentLimits, ...]]] | None = _UNSET,  # type: ignore[assignment]
    waiting_reason: Callable[[SessionId], Awaitable[str | None]] | None = _UNSET,  # type: ignore[assignment]
    git_summary: Callable[[SessionId], Awaitable[object | None]] | None = _UNSET,  # type: ignore[assignment]
    shared_server: Callable[[object], bool | None] | None = _UNSET,  # type: ignore[assignment]
    pane_reconnect: object | None = _UNSET,
    message_delivery: object | None = _UNSET,
    host_pairing: object | None = _UNSET,
    host_remote_controls: object = _UNSET,
    limit_accounts: object = _UNSET,
    model_defaults: object = _UNSET,
    remote_control_defaults: object = _UNSET,
    auto_rollover: object | None = _UNSET,
    state_events: object | None = _UNSET,
    close_usage_readers: Callable[[], Awaitable[None]] | None = _UNSET,  # type: ignore[assignment]
    forget_usage_records: Callable[[], Awaitable[None]] | None = _UNSET,  # type: ignore[assignment]
    last_words: object | None = _UNSET,
    last_answers: object | None = _UNSET,
    paused_turns: object | None = _UNSET,
    current_work: object | None = _UNSET,
    last_active: object | None = _UNSET,
    mark_at: object | None = _UNSET,
    activity_unreported: Callable[[ProfileId], bool] | None = _UNSET,  # type: ignore[assignment]
    schedules: object | None = _UNSET,
    rollovers: object | None = _UNSET,
    registry_error: Callable[[], str | None] | None = _UNSET,  # type: ignore[assignment]
    max_label_length: int = _UNSET,  # type: ignore[assignment]
) -> Backend:
    """A `Backend` carrying what the caller stated and `Backend`'s own defaults for the rest.

    Every parameter mirrors a field, so a call reads as the composition it means. The
    defaults are deliberately *not* restated: an unstated field is dropped before
    construction and `Backend` supplies its own, which is what keeps this helper from
    drifting the first time one of those defaults changes.

    **The two Settings capabilities were missing until 2026-09-15, and the cost is the
    argument for keeping that first sentence true.** Claude's stored default (a named
    field then, `remote_control_defaults` since ARCH-10) shipped
    with no parameter here, so every test needing it reached past this helper with
    `dataclasses.replace` on the frozen result -- and each such site grew a comment explaining
    that editing shared support belonged to some other task. Three files carried that
    workaround before the third one was blocked outright: the snapshot suite could not wire
    the capability at all, so six committed baselines photographed a dashboard row reading
    *unavailable* on a host where production always wires it. A factory that mirrors most of
    a type is one whose callers each invent the rest.
    """
    stated = {
        "sessions": sessions,
        "projects": projects,
        "conversations": conversations,
        "catalogue": catalogue,
        "refresh_catalogue": refresh_catalogue,
        "profiles": profiles,
        "capture": capture,
        "activity_feed": activity_feed,
        "usage": usage,
        "pane_reconnect": pane_reconnect,
        "message_delivery": message_delivery,
        "host_pairing": host_pairing,
        "host_remote_controls": host_remote_controls,
        "limit_accounts": limit_accounts,
        "model_defaults": model_defaults,
        "remote_control_defaults": remote_control_defaults,
        "auto_rollover": auto_rollover,
        "state_events": state_events,
        "limits": limits,
        "waiting_reason": waiting_reason,
        "git_summary": git_summary,
        "shared_server": shared_server,
        "close_usage_readers": close_usage_readers,
        "forget_usage_records": forget_usage_records,
        "last_words": last_words,
        "last_answers": last_answers,
        "paused_turns": paused_turns,
        "current_work": current_work,
        "last_active": last_active,
        "mark_at": mark_at,
        "activity_unreported": activity_unreported,
        "schedules": schedules,
        "rollovers": rollovers,
        "registry_error": registry_error,
        "max_label_length": max_label_length,
    }
    if limits is not _UNSET and limits is not None:
        # What a surface draws comes from the same reading, by account, as composition wires it.
        stated["account_limits"] = _by_account(limits)
        if limit_accounts is _UNSET:
            stated["limit_accounts"] = declared_limits()
    return Backend(**{name: value for name, value in stated.items() if value is not _UNSET})


def _by_account(limits: Callable[[], Awaitable[tuple[AgentLimits, ...]]]):
    from remote_agents.application.limit_accounts import agent_account

    async def read():
        return tuple(map(agent_account, await limits()))

    return read


class SessionUseCaseDouble:
    """Answers the three reads a screen makes while drawing, as a host with none of them.

    Every session detail this bot renders asks the same three questions of its session use
    case, whatever the test is actually about: does this pane still exist (`inspect`), is it
    waiting on the folder-trust question (`trust_state`), and how recently has each project
    been launched into (`project_usage`). A double written for a navigation test models none
    of them, and until Stage 3 it did not have to — `service.py` asked by `getattr` and read
    a missing method as a missing capability.

    That probe is gone, because in production the field is a `SessionService` and every one
    of those methods exists; a composition that failed to wire the use case now says so
    instead of quietly withholding a row. What the probe was also doing, invisibly, was
    supplying these defaults to thirteen test doubles. So they are supplied here instead —
    once, in test support, where it is a statement about the double rather than a decision
    the product makes about itself.

    The three are exactly the render-time reads, plus `worktree_offered`, which every agent
    press asks before it launches. `rename` and `copy_attach` are deliberately
    absent: those are asked only when the owner takes an action, so a test that drives one
    models it, and a test that does not should fail loudly rather than pass against a stub.
    """

    async def inspect(self, query: object) -> None:
        """No pane on this host, which is what an unmodelled terminal honestly has."""
        del query
        return None

    async def trust_state(self, session_id: object) -> TrustState:
        """Not waiting on the dialog — the answer `trust_available` reads as "no row"."""
        del session_id
        return TrustState.UNKNOWN

    async def fresh_origin(self, session_id: object) -> None:
        return None

    async def gone_folder(self, record: object) -> None:
        """Every saved folder still there: no Fresh question names one as gone."""
        del record
        return None

    async def hook_review(self, session_id: object) -> None:
        return None

    async def pending_permission(self, session_id: object) -> None:
        """No server to ask, which is every host whose agents answer in their own pane."""
        del session_id
        return None

    async def at_work(self, session_id: object) -> bool | None:
        """No family-capable control here, so nothing is offered."""
        del session_id
        return None

    async def family_at_work(self, session_id: object) -> tuple[str, ...] | None:
        """No family-capable control here, so nothing is offered."""
        del session_id
        return None

    def compacts(self, profile_id: object) -> bool:
        """No agent here can be asked to compact, so nothing is offered."""
        del profile_id
        return False

    async def served_ask(self, session_id: object) -> AskReading:
        return AskReading(await self.pending_permission(session_id))

    async def waiting_ask(self, session_id: object, *, shown: object = None) -> AskReading:
        """What `pending_permission` and `pending_form` say: one place to model an ask."""
        pending = await self.pending_permission(session_id)
        question = None if pending is not None else await self.pending_form(session_id)
        return AskReading(pending, question=question)

    async def answer_ask(self, session_id: object, expected: object, answer: object) -> AskOutcome:
        taken = await self.answer_permission(
            session_id, expected.request_id, answer, expected=expected
        )
        return AskOutcome.ANSWERED if taken else AskOutcome.UNCONFIRMED

    async def waiting_form(self, session_id: object) -> AskReading:
        return AskReading(None, question=await self.pending_form(session_id))

    async def settle_form(self, session_id: object, expected: object, answer: object) -> AskOutcome:
        """What `answer_form` and `cancel_form` say: one place to model an answered form."""
        taken = await (
            self.cancel_form(session_id, expected.form_id, expected=expected)
            if answer is None
            else self.answer_form(session_id, expected.form_id, answer, expected=expected)
        )
        return AskOutcome.ANSWERED if taken else AskOutcome.UNCONFIRMED

    async def pending_form(self, session_id: object) -> None:
        del session_id
        return None

    async def queued(self, session_id: object) -> None:
        """No provider queue on this host: None is "cannot say", never "nothing waiting"."""
        del session_id
        return None

    async def owner_dialog(self, session_id: object) -> None:
        """No dialog only the owner can answer: a double draws no `waits on` line."""
        del session_id
        return None

    async def continuation_permissions(self, record: object) -> None:
        return None

    async def permission_state(self, session_id: object) -> None:
        """No state row: a session from before presets were applied on the daemon."""
        del session_id
        return None

    async def permission_change_refusal(self, session_id: object) -> None:
        """Nothing refuses a pick up front; a test about the refusal models it."""
        del session_id
        return None

    async def project_usage(self) -> tuple[()]:
        """No launch history, so the catalogue keeps the order it was built in."""
        return ()

    async def worktree_offered(self, project_id: object) -> bool:
        """No other session live on the project, so an agent press launches at once: asked
        before every launch since BL-116, as the render-time reads above are asked on every
        screen. A test about the offer models it."""
        del project_id
        return False


#: The `TuiContext` fields that are the surface's own rather than the backend's — the attach
#: route (DEC-039), the profile narrowing this surface applies, the capture parameter, and
#: the four console capabilities (DEC-040).
def _surface_fields() -> frozenset[str]:
    """Every `TuiContext` field that is not the backend, read off the dataclass.

    Hand-listed until Stage 4's Task 4.4 added `console_show_projects` and this set did not
    know about it -- so the new field went to `backend_for`, which refused it with a
    `TypeError` naming a helper the test had never mentioned. A list that has to be updated
    whenever a field is added is a list that will be out of date, and the failure it produces
    points away from the change that caused it.

    Derived instead. `TuiContext` is a frozen dataclass, so its own fields are the authority,
    and a field added tomorrow is sorted correctly the day it appears.
    """
    from dataclasses import fields

    from remote_agents.adapters.tui.context import TuiContext

    return frozenset(field.name for field in fields(TuiContext)) - {"backend"}


def tui_context_for(**arguments: object):
    """Build a `TuiContext`, sorting each argument into the backend or the surface.

    The twin of `backend_for`, for the several test helpers that take one flat `**overrides`
    dict and hand it straight to the constructor. Those cannot be rewritten mechanically the
    way a literal call can, and rewriting each by hand would put the same split in six
    places — where the seventh would get it subtly wrong.

    It names the split rather than hiding it: anything `TuiContext` declares is the surface's,
    everything else is a `Backend` field and goes through `backend_for`, so an unknown key
    fails loudly at `Backend(**...)` rather than being silently dropped. Deliberately no
    `launcher`/`creator` aliases — the point of Stage 3 is that those names are gone, and a
    compatibility shim here would keep them alive in the one place nobody looks.
    """
    from remote_agents.adapters.tui.context import TuiContext

    surface_fields = _surface_fields()
    surface = {name: value for name, value in arguments.items() if name in surface_fields}
    backend = {name: value for name, value in arguments.items() if name not in surface_fields}
    return TuiContext(backend=backend_for(**backend), **surface)  # type: ignore[arg-type]


CODEX_HOST = codex_switch()
"""Codex's switch for this computer as its vertical declares it: its title and its cautions."""


def host_spec(control: object, *, title: str = CODEX_HOST.title, **stated) -> HostRemoteControlSpec:
    """A declared switch over `control`, in Codex's words but for what the caller states."""
    return replace(
        CODEX_HOST,
        control=control,
        title=title,
        **{"launches_share_daemon": False, **stated},  # type: ignore[arg-type]
    )


def codex_host(control: object | None) -> dict[ProfileId, object]:
    """`Backend.host_remote_controls` holding `control` as Codex's switch, or empty for None.

    A double that declares no words of its own is given Codex's.
    """
    if control is None:
        return {}
    if not hasattr(control, "spec"):
        control.spec = CODEX_HOST  # type: ignore[attr-defined]
    return {ProfileId("codex"): control}


class FakeHostRemoteControl:
    """A scripted host-level Remote Control, for a test that cares about the toggle.

    Shaped like `application.host_remote_control.HostRemoteControlService` rather than like
    the port beneath it, because that is what `Backend.host_remote_controls` carries and what
    both surfaces drive. It keeps the service's two contracts that a surface can observe --
    a reading is returned rather than raised, and a repeated idempotency key is refused --
    so a surface test exercising the fake exercises the real shape.

    `connection` is settable per test, and `set_state` moves it, so a test can assert the
    round trip rather than only the call.
    """

    def __init__(
        self,
        connection: HostConnection = HostConnection.DISABLED,
        *,
        spec: HostRemoteControlSpec | None = None,
    ) -> None:
        self.spec = CODEX_HOST if spec is None else spec
        self.connection = connection
        self.server_name: str | None = "Paisleys-Blender"
        self.claimed: set[str] = set()
        self.calls: list[str] = []
        self.pairing_code = "ZZZZ-9999"
        #: How long the minted code has left. Settable, so a test can drive the expired arm.
        self.expires_in_minutes = 5
        self.fail_with: Exception | None = None
        #: How long a reading takes.
        self.slow = 0.0

    async def status(self):
        self.calls.append("status")
        await asyncio.sleep(self.slow)
        return HostRemoteControlStatus.observed(self.connection, server_name=self.server_name)

    async def set_state(self, command):
        self.calls.append(f"set_state:{command.desired_state.value}")
        self._claim(command.idempotency_key)
        if self.fail_with is not None:
            return HostRemoteControlStatus.observed(HostConnection.ERRORED, server_name=None)
        self.connection = (
            HostConnection.CONNECTED
            if command.desired_state is RemoteControlState.ACTIVE
            else HostConnection.DISABLED
        )
        return await self.status()

    async def pair(self, command):
        self.calls.append("pair")
        self._claim(command.idempotency_key)
        if self.fail_with is not None:
            raise self.fail_with
        # Relative, like a real code, and NOT a fixed instant. It was
        # `datetime(2026, 9, 3, 12, 0)`, which was comfortably in the future when it was
        # written and an hour in the past by the time the plan's full clean pass ran -- so a
        # test asserting the bot renders a deadline began failing for reasons that had
        # nothing to do with the bot. A fixture whose meaning depends on when you run it is a
        # fixture that will eventually be wrong.
        return PairingCode(
            code=self.pairing_code,
            expires_at=datetime.now(UTC) + timedelta(minutes=self.expires_in_minutes),
        )

    async def aclose(self) -> None:
        self.calls.append("aclose")

    def _claim(self, key: str) -> None:
        if key in self.claimed:
            raise DuplicateCommandError("host remote control callback was already handled")
        self.claimed.add(key)


class FakeStateEvents:
    """A `ports.state_events.StateEvents` a test can publish through.

    Shaped like `application.store_watch.StoreWatch` on the half a surface can observe -- a
    synchronous `subscribe` returning an idempotent `Unsubscribe` -- and nothing else. The real
    watcher's other half is a polling loop over file metadata, which a surface test has no
    business driving: what a screen's behaviour turns on is *an event arrived*, not how the
    watcher decided to send one.

    `publish` is the test's handle. It calls listeners the way the real one does, synchronously
    on the caller's stack, so a screen that awaited inside its listener would deadlock here
    exactly as it would in production.
    """

    def __init__(self) -> None:
        self.listeners: list[object] = []
        #: How many listeners ever attached, which `subscribe`/`unsubscribe` symmetry is
        #: asserted against -- a screen that subscribed twice per mount would otherwise look
        #: identical to one that subscribed once.
        self.subscriptions = 0

    def subscribe(self, listener: object):
        self.subscriptions += 1
        self.listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self.listeners:
                self.listeners.remove(listener)

        return unsubscribe

    def publish(self, at=None) -> None:
        """Fire one `StoreChanged` at every attached listener."""
        from datetime import UTC, datetime

        from remote_agents.ports.state_events import StoreChanged

        change = StoreChanged(at=at or datetime.now(UTC))
        for listener in tuple(self.listeners):
            listener(change)


def _pairing_identity() -> ServiceIdentity:
    return ServiceIdentity(
        verified=True,
        service_id="svc-1",
        version="2.5.1",
        pid=4242,
        url="http://127.0.0.1:49374",
    )


def fake_pairing_reading(
    state: PairingState = PairingState.SERVING,
    *,
    configured: ServiceConfiguration = ServiceConfiguration.ENABLED,
    availability: ServiceAvailability = ServiceAvailability.SERVING,
    route: RemoteRouteState = RemoteRouteState.NONE,
) -> PairingReading:
    return PairingReading(
        state,
        route is RemoteRouteState.CONFIGURED,
        configured=configured,
        availability=availability,
        route=route,
        identity=_pairing_identity() if availability is ServiceAvailability.SERVING else None,
    )


class FakeHostPairingService:
    """A scripted OpenCode host-pairing use case matching HostPairingService's surface."""

    def __init__(self, reading: PairingReading | None = None) -> None:
        self.current = reading or fake_pairing_reading()
        self.calls: list[object] = []
        self.claimed: set[str] = set()
        self.local_link = "http://127.0.0.1:49374/auth/connect/secret-local"
        self.remote_link = "https://relay.invalid/auth/connect/secret-remote"
        self.propose_refusals: dict[PairingAction, PairingFailure] = {}
        self.confirm_refusals: dict[PairingAction, PairingFailure] = {}
        self.cleanup = True
        self.impact = PairingImpact()

    async def reading(self) -> PairingReading:
        self.calls.append("reading")
        return self.current

    async def cleanup_ready(self) -> bool:
        return self.cleanup

    async def offered(self) -> tuple[PairingReading, tuple[PairingProposal, ...]]:
        """One reading and a proposal per offered action, as the real service draws a list."""
        self.calls.append("offered")
        reading = self.current
        return reading, tuple(
            self._proposal(action) for action in opencode_pairing_actions(reading)
        )

    async def propose(self, action: PairingAction) -> PairingProposal:
        self.calls.append(("propose", action))
        return self._proposal(action)

    def _proposal(self, action: PairingAction) -> PairingProposal:
        refusal = self.propose_refusals.get(action)
        if refusal is None and self.current.state is PairingState.DISABLED:
            if action in {
                PairingAction.START_SERVICE,
                PairingAction.PAIR_LOCAL,
                PairingAction.PAIR_REMOTE,
            }:
                refusal = PairingFailure.DISABLED_CONFIGURATION
        return PairingProposal(
            action=action,
            impact=self.impact,
            reading=self.current,
            allowed=refusal is None,
            refusal=refusal,
        )

    async def confirm(
        self,
        proposal: PairingProposal,
        *,
        idempotency_key: str,
        confirmed: bool,
    ) -> PairingOutcome:
        self.calls.append(("confirm", proposal.action, confirmed))
        if not confirmed:
            return PairingOutcome(
                proposal.action,
                self.current,
                refusal=PairingFailure.NOT_CONFIRMED,
            )
        if idempotency_key in self.claimed:
            raise DuplicateCommandError("host pairing callback was already handled")
        self.claimed.add(idempotency_key)
        refusal = self.confirm_refusals.get(proposal.action)
        if refusal is not None:
            return PairingOutcome(proposal.action, self.current, refusal=refusal)
        action = proposal.action
        if action in {PairingAction.PAIR_LOCAL, PairingAction.PAIR_REMOTE}:
            url = self.local_link if action is PairingAction.PAIR_LOCAL else self.remote_link
            if action is PairingAction.PAIR_REMOTE:
                self.current = fake_pairing_reading(route=RemoteRouteState.CONFIGURED)
            return PairingOutcome(action, self.current, link=PairingLink(url))
        if action is PairingAction.START_SERVICE:
            self.current = fake_pairing_reading()
        elif action is PairingAction.STOP_SERVICE:
            self.current = fake_pairing_reading(
                state=PairingState.STOPPED,
                availability=ServiceAvailability.STOPPED,
            )
        elif action is PairingAction.DISABLE_ROUTE:
            self.current = fake_pairing_reading()
        return PairingOutcome(action, self.current)
