"""The one backend both frontends drive.

Before this, `bootstrap` composed the Telegram service and the local surface separately:
two `SessionService` instances over the same SQLite file, two catalogue providers, two
profile probes, sharing only the helper functions that built their parts. Nothing was wrong
with either composition — what was wrong was that there were two, and that only one of them
was typed. `PrivateBotBoundary` declared its half `launcher: object | None` and reached into
it by name (`getattr(self.launcher, "rename", None)` and four siblings), so a capability the
composition root failed to wire produced no error anywhere: just a row that quietly stopped
being offered, on one surface, until somebody noticed.

`Backend` is what both receive instead, and being a real type is most of the point.

**Composed once per process, not once.** The two processes hold their database handles
differently and must keep doing so: the service keeps one long-lived connection, while a
surface's handle exists only for the duration of a single store operation
(`LeasedConnection`), which is the guarantee DEC-035 replaced the old exec-away contract
with and the README states in those words. So `compose_backend` takes the connection it is
given rather than opening one, and the strategy stays the caller's (ARCH-B2). DEC-005 —
corrected 2026-08-20 to as many as five concurrent writers — is sound only because of that
lease, so collapsing the two would not be a tidy-up; it would remove the thing that makes
the writer count safe.

**Application, domain and ports only** (ARCH-B1). `application/` may not import an adapter
(ARCH-02, DEC-015), and `check_imports.py` enforces it, but the rule is easy to break here
in particular: the natural instinct when adding a field is to type it against whichever
frontend consumes it. That is not hypothetical — `bootstrap.LocalRuntime` used to be typed
against `adapters.telegram.wizard.ProfileAvailability` and handed it to the local surface,
which converted it back. `profiles` below is what that instinct cost, and what replaced it:
one `application/` type both surfaces read.

**What is deliberately absent.** Anything only one surface has: the reconciler and
`SessionLocks` (the service's, composed at the root per DEC-030), console hosting and
`attach_argv` (the surface's, per DEC-040 and DEC-039). Both processes do wire
`hide_in_console`, from their own composers — the surface's builds and arranges the console,
the bot's is hide-only and never calls `ensure` — and that is wired into `SessionService`
at composition time rather than being a field here.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from remote_agents.application.permission_presets import PermissionChange, PermissionSettings
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.session_views import SessionGit
from remote_agents.domain.models import MAX_LABEL_LENGTH, ProfileId, SessionId, SessionRecord
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.agent_activity import AgentActivity, BackgroundWork
from remote_agents.ports.agent_usage import AgentLimits, AgentUsage

if TYPE_CHECKING:
    # Under TYPE_CHECKING, and `from __future__ import annotations` above, so a field's real
    # type costs nothing at run time: `SessionService` alone imports the whole port graph,
    # and every test double that builds a partial `Backend` would load it.
    # `tests/architecture/test_backend_fields_name_their_types.py` pins that this module
    # loads nothing more than it did before its fields were typed.
    from remote_agents.application.conversations import ConversationService
    from remote_agents.application.host_remote_control import (
        HostPairingService,
        HostRemoteControlService,
    )
    from remote_agents.application.last_answer import LastAnswers
    from remote_agents.application.limit_accounts import LimitAccountSetting
    from remote_agents.application.message_delivery import MessageDelivery
    from remote_agents.application.model_defaults import ModelDefaultSettings
    from remote_agents.application.pane_reconnect import PaneReconnect
    from remote_agents.application.permission_apply import PermissionFailureWatch
    from remote_agents.application.project_admin import ProjectCreationService
    from remote_agents.application.provider_settings import (
        RemoteControlDefaultSetting,
    )
    from remote_agents.application.rollover_book import RolloverBook
    from remote_agents.application.schedule_book import ScheduleBook
    from remote_agents.application.services import SessionService
    from remote_agents.application.thread_binding import UnboundWatch
    from remote_agents.ports.current_step import CurrentWork
    from remote_agents.ports.early_reset_setting import EarlyResetSettingPort
    from remote_agents.ports.limit_account import AccountId, AccountLimits
    from remote_agents.ports.restart_resume_setting import RestartResumeSettingPort
    from remote_agents.ports.resume_setting import ResumeSettingPort
    from remote_agents.ports.rollover_setting import RolloverSettingPort
    from remote_agents.ports.state_events import StateEvents

#: How long either surface waits, on its way out, for `Backend.close_usage_readers` (and the
#: service for its host-control close). One number for both, so the two shutdown budgets
#: cannot drift apart: a close that hangs must not keep a pane or `systemctl stop` waiting.
CLOSE_TIMEOUT_SECONDS = 5.0

#: How long `serve` waits on its way out for operations already in flight to finish
#: (`SessionLocks.drain`, BL-130) before it cancels its passes. With the two closes after it,
#: the whole budget stays inside the supervisor's 30 s stop timeout, pinned by
#: `test_the_shutdown_budget_fits_the_stop_timeout`.
DRAIN_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class Backend:
    """The sealed set of use cases a frontend may drive, and nothing besides."""

    sessions: SessionService | None = None
    """The session lifecycle use case.

    Its class is imported under `TYPE_CHECKING` only, like every class this module names
    for an annotation alone: the annotation tells a frontend author what to call, and costs
    nothing at run time.

    **Optional because the bot's existing contract needs it to be, and only the bot's.**
    `PrivateBotBoundary` answers "that is unavailable" rather than failing to start, at
    thirteen guarded entry points, and it has always done so. (The figure predates this type
    and no test asserts it; a sweep for `backend.<field> is None` in `service.py` returns 20
    sites, handlers and internal predicates together. Read it as "many, everywhere", which is
    the part that matters here.) This type records what a
    process wired, so it has to be able to record one that wired nothing — otherwise typing
    the seam would change behaviour on the hosts relying on that absence, which is the one
    thing this refactor may not do.

    **The local surface is the other case, and it is enforced rather than assumed.**
    `TuiContext` declared `launcher: SessionService` as a required field and has no `is
    None` guard anywhere; making it optional here would have made a forgotten wiring die in
    the dashboard's mount worker instead of at construction. `TuiContext.__post_init__`
    therefore refuses a backend missing `sessions` or `projects`. Two frontends, two
    contracts, both now stated somewhere a reader can find them.

    That optionality is *not* how the composition root is held to wiring it. Nothing
    reaches for a capability by name any more, so a forgotten field is a named `None` on a
    declared type rather than a `getattr` returning quietly, and
    `test_compose_backend_builds_one_backend_from_the_real_helpers` asserts every real
    composition carries one. The absence is representable; it is not permitted in
    production and a test says so.
    """

    permission_presets: PermissionSettings | None = None
    """The persisted launch default shared by both control surfaces."""

    model_defaults: ModelDefaultSettings | None = None
    """Each agent's stored default model and effort, and the changes both surfaces make."""

    projects: ProjectCreationService | None = None
    """Project creation (`application.project_admin.ProjectCreationService`).

    Optional for the reason `sessions` is, and independently of it: forty-nine boundaries
    in the suite carry a session use case and no project creation, because a host that
    cannot register a project must not advertise Add Project. `help_command` is where that
    composition describes itself.
    """

    conversations: ConversationService | None = None
    """Resume catalogue and resolution, or None on a host that offers no resume."""

    conversation_of: Callable[[SessionId], str | None] | None = None
    """The provider conversation a session is in now: the one its agent's hook last named, else
    the one it was bound to, else None. A project's history leaves these out: they are open."""

    catalogue: tuple[CatalogProject, ...] = ()
    """The catalogue snapshot this process started with."""

    refresh_catalogue: Callable[[], tuple[CatalogProject, ...]] | None = None
    """Re-scan the registry and dev root. A read of the filesystem, so both frontends run
    it off the event loop; neither may call it from a render."""

    registry_error: Callable[[], str | None] | None = None
    """Why the last registry read failed (`RegistryResult.error`), or None when it was read.
    Reads the last snapshot only, so a render may call it."""

    profiles: tuple[ProfileAvailability, ...] = ()
    """Installed-agent availability, narrowed once for both surfaces.

    `compose_backend` is the only place the domain's `ProfileCompatibility` becomes this, so
    a profile is probed once per process and narrowed once per process. That was not true
    until sub-plan 4: the bot was handed `LocalRuntime.profiles` and the local surface
    re-narrowed `LocalRuntime.profiles` again, so profiles were the one capability composed
    twice and free to diverge — the single exception to the promise the rest of this type
    makes.

    Merging the two narrowings needed a type that could hold what both surfaces meant, which
    is why it waited for its own stage. `ProfileCompatibility.reason` answers two questions
    at once — why a profile is blocked, and why no version is being shown — and the local
    surface's old type read any reason as blocking, so a version probe that merely timed out
    took it down. `ProfileAvailability` splits that field, and each surface reads the part it
    means: the local surface's launch list reads `blocked_reason` alone, and the bot's renders no
    reason at all, filtering on `available`. DEC-043 — the decision is shared, the sentence stays
    the surface's.
    """

    capture: Callable[[SessionId], Awaitable[str]] | None = None
    """Read a session's pane. None on a host that offers no inspect affordance."""

    activity_feed: Callable[[], Awaitable[tuple[AgentActivity, ...]]] | None = None
    """A bounded newest-first read of the durable activity table — a reader, never a
    drainer: consuming the spool would starve the phone's notifications (DEC-031/DEC-034)."""

    usage: Callable[[SessionId], Awaitable[AgentUsage | None]] | None = None
    """Read one session's context window and rate-limit windows from its provider's own files.

    A bound reader like `capture` rather than a service, and for the same reason: what it needs
    to do its job — where each project lives on disk, when a session started, which provider
    conversation a resumed session named — is composition-time knowledge, and threading it
    through a frontend would put filesystem layout on a screen builder's desk for no gain.

    Optional in the sense every capability here is: a host that wired no reader shows no usage
    line, and both surfaces guard on it. Distinct from the reader *returning* `None`, which
    means this session's conversation could not be matched — that is an answer, and the bot
    renders it as one.
    """

    waiting_reason: Callable[[SessionId], Awaitable[str | None]] | None = None
    """What one session's pane asks the owner now, or `None` for no question.

    Read off the live pane, so an answered question is gone at the next read. A host that wired
    no reader leaves a session that asks reading `running`."""

    git_summary: Callable[[SessionId], Awaitable[SessionGit | None]] | None = None
    """Read one session's git state live, for its detail line and row token (BL-117).

    Bound like `usage`, and for its reason: which folder a session works in -- its worktree, or
    the project's shared checkout -- and which base a worktree is measured against are
    composition-time knowledge. Bounded at two seconds, and `None` on any failure, a folder
    outside git included: the surfaces then render no line. Never stored (DEC-090)."""

    shared_server: Callable[[SessionRecord], bool | None] | None = None
    """Whether one session's agent server is the provider's shared one, which a paired phone can
    reach: False for a private one, None for a session that has no server."""

    limits: Callable[[], Awaitable[tuple[AgentLimits, ...]]] | None = None
    """Read every installed agent's account-wide rate-limit windows. Takes no session.

    The argumentless signature is the whole distinction from `usage` above, and it is the
    point rather than a convenience: both providers that publish a rate-limit window publish
    it for the *account*, so a window rendered inside a session's detail reads as that
    session's spend and is not. A capability that could only be reached by naming a session
    would keep that confusion available to every caller.

    Bound like `usage` and `capture`, and sharing `usage`'s provider readers rather than
    constructing a second set (DEC-046 — composed once per process). The read runs on
    `asyncio.to_thread` for the reason `_usage_reader`'s does: it is a directory sweep and a
    tail read, and neither frontend may block its event loop on the disk during a render.
    """

    account_limits: Callable[[], Awaitable[tuple[AccountLimits, ...]]] | None = None
    """Read every account's limits, keyed by account: what a surface draws (DEC-200).

    `limits` above stays keyed by profile, for the limit stops and lifts of an agent's own plan.
    """

    close_usage_readers: Callable[[], Awaitable[None]] | None = None
    """Reclaim what the usage readers hold open — today, Codex's `app-server` child.

    A declared capability rather than something a surface discovers, for the reason
    `host_remote_controls`' close is reached through a field: a host may wire readers that
    own nothing, and both surfaces must be able to see that they did. Each surface calls it
    on its own way out — the service in the `finally` that reclaims the host control, the
    terminal as its app unmounts — bounded there, because an unbounded await on the way out
    is a hang that orphans the very child it was reclaiming.
    """

    last_words: Callable[[Sequence[str]], Awaitable[Mapping[str, str]]] | None = None
    """Each session's newest finished-turn words its agent reported, for many sessions at once.

    The feed's own store answers it in one query for a whole listing (BL-122), and both
    surfaces draw it through `session_views.agent_said` as `agent said: ...`. `None` draws no
    such line anywhere.
    """

    paused_turns: (
        Callable[[Sequence[str]], Awaitable[Mapping[str, BackgroundWork | None]]] | None
    ) = None
    """The sessions whose turn is over while their own work still runs, with how much runs.

    One read for a whole listing; a session that is not paused is absent. Both surfaces draw it
    through `session_views.paused_lines`. `None` draws no session as paused.
    """

    current_work: Callable[[SessionId], Awaitable[CurrentWork | None]] | None = None
    """What a running session's agent is doing now, and how far its plan is, from the agent's own
    events. None for a session that says nothing. Shown on its page and kept nowhere.
    """

    last_active: Callable[[SessionId], Awaitable[datetime | None]] | None = None
    """When a session's agent last said that it worked, for one that exports its events, or None.
    Both surfaces draw it through `session_views.active_lines`.
    """

    mark_at: Mapping[str, int] = field(default_factory=dict)
    """`[rollover] mark_at`: each profile's context percentage at which a running row is marked
    `context N% - roll over?` (BL-119), as the config states it. Both surfaces read it here, so
    they mark the same rows; empty marks none.
    """

    activity_unreported: Callable[[ProfileId], bool] | None = None
    """Whether nothing reports what a session of this profile does, because the agent's settings
    hold none of this project's hooks. Both surfaces ask it per row; `None` marks no row.
    """

    forget_usage_records: Callable[[], Awaitable[None]] | None = None
    """Drop the records a usage reader keeps per managed session, for every session that ended.

    Today the Claude context figures the status-line hop records (DEC-146). Called by the
    service after each reconciliation pass, the step that ends a session whose pane has gone;
    a surface that runs no reconciliation never calls it. `None` keeps nothing to drop.
    """

    pane_reconnect: PaneReconnect | None = None
    """Reopening a stuck pane (`application.pane_reconnect.PaneReconnect`), or `None`.

    Its own field rather than a `sessions` method: it needs the provider's own answer about a
    waiting request, which only an agent with a server can give.
    """

    message_delivery: MessageDelivery | None = None
    """The one way a message reaches an agent (`application.message_delivery`), or `None`.

    Built with the backend because an agent's route addresses the conversation and the server the
    backend's other controls address. The service's senders take it from here. A surface asks it
    which way a message goes (`session_views.message_line`), and sends an owner's message through
    its relay, which holds one for a working session, never through this.
    """

    last_answers: LastAnswers | None = None
    """An agent's last finished answer, read when the owner asks and kept nowhere
    (`application.last_answer`), or `None`. An agent it does not read shows its pane instead.
    """

    host_pairing: HostPairingService | None = None
    """A provider's host-level pairing, or `None`: the use case over its `ports.host_pairing`
    boundary, which adds freshness, claims and confirmation.

    OpenCode's Remote Control is a machine-wide service whose one-time link reaches every
    session it serves; it is a second subject of the same kind as the host toggle above and is
    deliberately a field of its own rather than a second owner of that one, which refuses two.
    """
    host_remote_controls: Mapping[ProfileId, HostRemoteControlService] = field(default_factory=dict)
    """Each provider's per-computer Remote Control as its vertical declares it, keyed by profile
    id in registry order (DEC-167).

    The subject is the *machine*, not a session or a project. More than one agent may own a
    switch, each its own. Empty is a host whose providers declare none: a surface draws no row.
    """

    limit_accounts: Mapping[AccountId, LimitAccountSetting] = field(default_factory=dict)
    """Each account whose limits are shown, in the order it is drawn, with its switch and the
    port over its value where it has one (DEC-200).

    Both Settings screens draw one row per account with a switch, so a new one gets its row on
    both surfaces with no frontend edit. Empty, not `None`, is a host that wired none.
    """

    remote_control_defaults: Mapping[ProfileId, RemoteControlDefaultSetting] = field(
        default_factory=dict
    )
    """Each provider's stored Remote Control default, with its row's title and the port over
    it, keyed by profile id in registry order (ARCH-10). Claude and Antigravity today."""

    resume_after_limit: ResumeSettingPort | None = None
    """Whether a limit-stopped session is sent one nudge after its lift, a `ports.resume_setting`.

    A switch in the operator's `config.toml`, like the declared limits switches, that decides
    what this service does, on by default. Optional for the same reason, and its absence renders
    unavailable from `is None` (DEC-061/067).
    """

    early_reset_notice: EarlyResetSettingPort | None = None
    """Whether an early limits reset is told and for how long, a `ports.early_reset_setting`.

    `resume_after_limit`'s sibling: a choice in the operator's `config.toml` (off, 1 hour, 6
    hours), an hour by default. The limits watch reads it on every pass. Optional for the same
    reason, and its absence renders unavailable from `is None` (DEC-061/067).
    """

    auto_rollover: RolloverSettingPort | None = None
    """Whether a session is rolled over when its workflow hands off, a `ports.rollover_setting`.

    `resume_after_limit`'s sibling: a switch in the operator's `config.toml` that decides what
    this service does, off by default (DEC-115). The rollover pass reads it on every run.
    Optional for the same reason, and its absence renders unavailable from `is None`
    (DEC-061/067).
    """

    resume_interrupted: RestartResumeSettingPort | None = None
    """Whether interrupted sessions are resumed after a restart, a `ports.restart_resume_setting`.

    `auto_rollover`'s sibling: a switch in the operator's `config.toml` that decides what this
    service does, on by default. The startup pass reads the file itself rather than this
    field. Optional for the same reason, and its absence renders unavailable from `is None`
    (DEC-061/067).
    """

    state_events: StateEvents | None = None
    """The store-change source (`application.store_watch.StoreWatch`), a `ports.state_events`.

    Optional for a reason of its own: a frontend
    that does not subscribe is not broken, it is a frontend on its timers. Both surfaces treat
    an absent watcher as "fall back to the interval", so a composition that wires nothing
    behaves exactly as this project did before the watcher existed -- which is what makes the
    subscription an improvement rather than a new way for a list to stop updating.
    """

    schedules: ScheduleBook | None = None
    """Scheduled sessions (`application.schedule_book.ScheduleBook`): add, list, pause, resume
    and delete -- what both surfaces manage them through. Firing them is the service's alone,
    and is not reached through this field. Optional for the reason the rest are."""

    rollovers: RolloverBook | None = None
    """Workflow rollovers (`application.rollover_book.RolloverBook`): ask for one, cancel a
    request, and read the open ones and each session's lineage -- what both surfaces show and
    offer through (DEC-115). Acting on one is the service's pass alone, and is not reached
    through this field. Optional for the reason the rest are."""

    unbound_watch: UnboundWatch | None = None
    """Which sessions gave up their thread binding (`application.thread_binding.UnboundWatch`):
    how the console, another process, learns what the binding pass told the bot. Optional for the
    reason the rest are."""

    permission_failures: PermissionFailureWatch | None = None
    """Which sessions' permission presets failed to apply
    (`application.permission_apply.PermissionFailureWatch`): how the console, another process,
    learns what the permission pass told the bot. Optional for the reason `unbound_watch` is."""

    max_label_length: int = MAX_LABEL_LENGTH
    """The host's configured bound, clamped by `config` to 1..40 and never looser than the
    domain's.

    The default is the domain constant rather than a copy of its value. Production never
    reaches it -- `compose_backend` always passes `config.max_label_length` -- so the two
    agreeing was coincidence rather than a rule, and a change to the domain ceiling would
    have moved one and not the other.
    """

    def __post_init__(self) -> None:
        if self.max_label_length < 1:
            raise ValueError("label length bound must be positive")

    async def change_session_permissions(
        self, session_id: SessionId, preset: PermissionPreset
    ) -> PermissionChange:
        """Change a running session's permissions, for both surfaces: one action, one pick
        (DEC-033). The outcome is said with `permission_change_sentence`."""
        if self.sessions is None:
            return PermissionChange(
                False, PermissionPreset(preset), "permission presets are unavailable"
            )
        return await self.sessions.change_session_permissions(session_id, preset)
