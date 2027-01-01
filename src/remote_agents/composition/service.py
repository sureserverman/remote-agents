"""Compose the serving loop: the owner channels plus their record-keeping companions."""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    contextmanager,
    nullcontext,
)
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

from remote_agents import __version__
from remote_agents.adapters.agents.ask_notes import FileAskNotes
from remote_agents.adapters.agents.current_steps import FileCurrentSteps
from remote_agents.adapters.agents.evidence_files import FileEvidence, add_screens
from remote_agents.adapters.agents.hook_identity import thread_created_at
from remote_agents.adapters.agents.mode_changes import FileModeChanges
from remote_agents.adapters.agents.registry import (
    SharedServerContainment,
    adopt_templates,
    ask_cards,
    hooks_missing,
    opencode_server_containment,
    profile_controls,
    profile_limit_screens,
    profile_reported_kinds,
    profile_resume_checks,
    profiles_answering_their_own_asks,
    profiles_bound_by_thread,
    profiles_busy_outside_a_turn,
    profiles_keeping_a_draft,
    profiles_that_roll_over_with_a_note,
    profiles_waking_unseen,
    profiles_watched_by_title,
    profiles_with_finished_events,
    program_table,
    provider_descriptors,
    standing_cards,
    telemetry_readers,
    thread_watches,
)
from remote_agents.adapters.agents.reported_roots import FileReportedRoots
from remote_agents.adapters.agents.session_telemetry import FileTelemetryRecords, take_events
from remote_agents.adapters.agents.thread_binding import (
    FileThreadBindings,
)
from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileFinishedTurns,
    FileStartedMarks,
    FileTurnMarkers,
)
from remote_agents.adapters.git.checkout import GitCli
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.cli_generations import SQLiteCliGenerations
from remote_agents.adapters.sqlite.interrupted_resumes import SQLiteInterruptedResumes
from remote_agents.adapters.sqlite.limit_stop_store import SQLiteLimitStopStore
from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.schedule_store import SQLiteScheduleStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
from remote_agents.adapters.telemetry.receiver import TelemetryReceiver
from remote_agents.adapters.tmux.profiles import bind_thread_line
from remote_agents.adapters.tmux.runtime import TmuxTerminal
from remote_agents.adapters.tmux.screen_check import (
    JsonScreenCheckLedger,
    TmuxScreenChecker,
    installed_agents,
)
from remote_agents.adapters.workflow.destinations import (
    destination_branch,
    destination_branch_creatable,
    destination_repository,
)
from remote_agents.adapters.workflow.handoff_envelopes import FileHandoffEnvelopes
from remote_agents.adapters.workflow.handoff_notes import FileHandoffNotes
from remote_agents.adapters.workflow.roots import acceptable_root, handoff_root
from remote_agents.application.activity import (
    TITLE_DRAWN_SECONDS,
    WAKE_FOLLOWS_SECONDS,
    CodexApprovalWatcher,
    NotedAsks,
    SelfAnsweredAsks,
    UnseenWakes,
    drain_activity,
    settling,
)
from remote_agents.application.backend import (
    CLOSE_TIMEOUT_SECONDS,
    DRAIN_TIMEOUT_SECONDS,
    Backend,
)
from remote_agents.application.codex_watch import CodexWatchPass, Heard
from remote_agents.application.commands import ResumeCommand
from remote_agents.application.host_remote_control import HostRemoteControlService
from remote_agents.application.interrupted_resume import (
    InterruptedResumePass,
    RestartSnapshot,
    ResumeReport,
    SessionAtRestart,
    may_be_interrupted,
    resume_checks,
)
from remote_agents.application.limit_lifts import LimitLiftWatcher
from remote_agents.application.limit_resume import LimitResume, prune_outcomes
from remote_agents.application.limit_stops import (
    LimitScreenWatcher,
    LimitStopClassifier,
    limit_reset_reader,
)
from remote_agents.application.message_delivery import MessageDelivery
from remote_agents.application.model_defaults import (
    ModelDefault,
    model_default,
)
from remote_agents.application.owner_channel import (
    BindingNotice,
    ChannelWatch,
    OwnerChannel,
    OwnerChannels,
    PermissionNotice,
    RelayNotice,
    RestartNotice,
    ScreenCheckResolved,
)
from remote_agents.application.permission_apply import (
    RETRY_SECONDS,
    PermissionApplyPass,
    Readiness,
    handoff_grants,
    preset_owed,
)
from remote_agents.application.prompt_relay import PromptRelay
from remote_agents.application.reconcile import ReconciliationService, SessionLocks
from remote_agents.application.resume_flow import restart_resumable
from remote_agents.application.rollover import RolloverPass, RolloverReport
from remote_agents.application.rollover_destinations import RolloverDestinations
from remote_agents.application.schedule_times import host_zone
from remote_agents.application.schedules import SchedulePass, limit_stopped_in, still_working_in
from remote_agents.application.screen_checks import ScreenCheckPass
from remote_agents.application.services import ResumeOutcome, SessionService
from remote_agents.application.session_actions import notifiable
from remote_agents.application.session_folders import SessionFolders, live_folder
from remote_agents.application.session_views import CATALOGUE_GAP_RETRY_SECONDS
from remote_agents.application.thread_binding import LIVE_STATES, ThreadBinder
from remote_agents.application.thread_rebinding import ConversationProver
from remote_agents.application.worktree_cleanup import WorktreeCleanupPass
from remote_agents.application.worktrees import main_checkout
from remote_agents.composition.backend import (
    ProjectCatalogueProvider,
    build_conversation_resolution,
    build_routed_conversation,
    compose_backend,
    generation_binder,
    worktree_parts,
)
from remote_agents.composition.limit_accounts import rollover_limits
from remote_agents.composition.limits_source import limits_switch_from_config
from remote_agents.composition.tui import (
    _console_composer,
    _local_runtime,
    _resolve_profile_executable,
)
from remote_agents.config import (
    AppConfig,
    read_auto_rollover,
    read_model_default,
    read_resume_after_limit,
    read_resume_interrupted,
)
from remote_agents.domain.conversations import ProfileResumeCapability, ProviderConversationId
from remote_agents.domain.model_defaults import ModelDefaultWay
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.rollover import RolloverKind, RolloverState
from remote_agents.ports.agent_activity import (
    FEED_ONLY,
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
)
from remote_agents.ports.agent_control import PendingPermission, TurnRunning, guarded_send
from remote_agents.ports.agent_usage import AgentLimits
from remote_agents.ports.ask_spool import acknowledge_helper_asks, waiting_ask
from remote_agents.ports.folder_bindings import FolderBindings
from remote_agents.ports.git_checkout import GitCheckout
from remote_agents.ports.interrupted_resumes import RESUMING, InterruptedResumes
from remote_agents.ports.limit_stop_outcomes import LimitStop, LimitStopOutcomes, UndatedStop
from remote_agents.ports.live_permissions import LivePermissions
from remote_agents.ports.message_relay import MessageRelay, RelayOutcome, RelayResult
from remote_agents.ports.mode_changes import ModeChanges
from remote_agents.ports.model_default import SessionModelDefaultApplier
from remote_agents.ports.provider_descriptor import ProviderDescriptor
from remote_agents.ports.reported_roots import ReportedRoots
from remote_agents.ports.rollover_store import limit_hold
from remote_agents.ports.session_store import SessionStore
from remote_agents.ports.session_telemetry import ReadTelemetryEvent
from remote_agents.ports.state_events import StoreChanged
from remote_agents.ports.terminal import PromptDelivery, PromptReason
from remote_agents.ports.thread_binding import PendingBinding, ThreadBindings
from remote_agents.ports.thread_watch import ThreadWatchContext
from remote_agents.ports.tmux_server import SOCKET_NAME
from remote_agents.ports.turn_markers import ConversationMarks, StartedMarks, TurnMarkers
from remote_agents.ports.worktree_store import Worktree, WorktreeStore
from remote_agents.production import ProductionPaths

_LOG = logging.getLogger(__name__)

#: The activity pass's period when a caller names none. `bootstrap` passes the configured
#: `limits.activity_poll_seconds`, whose own default is this same 30.
_ACTIVITY_POLL_SECONDS = 30.0
#: How often an undecided limit stop is asked whether it lifted. The activity pass's clock: a
#: lift is acted on within half a minute of its reset's grace minute, and a pass with no running
#: session stopped by a limit is a session listing plus one indexed seek per running session.
_LIMIT_STOP_POLL_SECONDS = 30.0

#: How often due schedules are looked for. A schedule fires up to this late, well inside the
#: fifteen minutes a fire may still start (`schedules.MISSED_GRACE`).
_SCHEDULE_POLL_SECONDS = 30.0

#: How often finished limit-stop outcomes older than `OUTCOME_RETENTION` are pruned (BL-111).
#: Daily, because the retention is ninety days; the first pass waits a minute after start so it
#: never competes with the start-up passes.
_PRUNE_POLL_SECONDS = 86400.0
_PRUNE_FIRST_DELAY_SECONDS = 60.0
#: How often envelopes and open rollovers are walked (DEC-115). The schedules' clock: a `ready`
#: is acted on within half a minute of the gate that wrote it, and every patience the pass
#: counts (ten minutes for an idle pane, thirty for an adoption) is many ticks long.
_ROLLOVER_POLL_SECONDS = 30.0
#: A fresh pane's composer comes up in seconds, and the handoff template waits on what this finds.
_THREAD_BINDING_POLL_SECONDS = 3.0
#: How soon a new session is listened to on its agent's server, and an ended one left.
_THREAD_WATCH_POLL_SECONDS = 5.0
#: The same beat as the binding it follows, and the spacing the pass keeps between its two tries.
_PERMISSION_APPLY_POLL_SECONDS = RETRY_SECONDS
#: When the screen check first runs, and how often after. Two minutes leaves the start's own
#: launches and nudges their head start; an hour finds an agent update on the day it lands
#: (Codex updated under a running service on 2026-12-04), and a pass over unchanged versions
#: costs three `--version` calls.
_SCREEN_CHECK_FIRST_SECONDS = 120.0
_SCREEN_CHECK_POLL_SECONDS = 3600.0
#: How often `serve` looks for a session worktree it may remove (BL-116). Nothing waits on a
#: removal: a merged, ended folder that stays a minute longer costs disk, never work.
_WORKTREE_POLL_SECONDS = 60.0
#: Short, because a command the server forks before the move is charged to the old cgroup.
_CONTAINMENT_POLL_SECONDS = 5.0

_RESTART_NOTICE_POLL_SECONDS = 1.0
"""How often the held restart notice is retried: the bot attaches moments after the pass."""

_RESTART_STOP_GRACE_SECONDS = 5.0
"""How long shutdown waits, after the drain, for the restart pass to record its stop."""
#: Bounds one limit-stop pass (a limits read, the session and outcome reads, a Telegram edit or
#: delete per lifted stop), so one wedged call costs a pass rather than every later lift.
_LIMIT_STOP_PASS_TIMEOUT_SECONDS = 20.0

#: Bounds one pass's limit-stop classification (a limits read, one session lookup per stop), so a
#: wedged reader delays this pass's delivery by at most this long; the stops then go window-blind.
_CLASSIFY_TIMEOUT_SECONDS = 12.0
#: How often a waiting message is re-checked while its session's turn may have ended with no
#: "finished" event to say so (BL-108): an Esc fires no hook, and a turn a limit killed fires
#: none on Codex. The owner accepted 2-3 s. A tick takes no capture unless a marked or
#: just-finished session has a message waiting; its only reads are the marker listing and, for
#: each such session, one lookup of its waiting message.
_FAST_CHECK_SECONDS = 2.5
#: How often a helper's waiting question is acknowledged, on its own clock so the 3 s ack window
#: never depends on a slow relay retry or the 30 s activity pass.
_HELPER_ACK_POLL_SECONDS = 1.0
#: How long after a "finished" activity a waiting message whose retry still queued it (busy, or
#: a dialog) is re-checked. Claude draws "(running Stop hooks...)" until every Stop hook has run,
#: and ours is one of them, so a retry on its record can land while that is still on screen:
#: measured 2026-09-24, the screen turned idle 0-60 ms after the record appeared, with the
#: owner's other Stop hooks taking longer on a busier host. Its Stop has already removed the
#: marker, so without this the message would wait for another turn.
_JUST_FINISHED_SECONDS = 15.0

#: How long a session whose turn paused for its own background work must stay quiet before the
#: owner's waiting message is typed into it, and before a rollover takes that turn as ended. It
#: finishes nothing: "finished" is told by the agent alone.
_PAUSED_QUIET_SECONDS = 120.0


@dataclass(slots=True)
class PausedTurn:
    """A pause whose quiet spell still runs."""

    observed_at: datetime
    quiet_since: float
    """Monotonic, and started again while the session waits on an answer."""


@dataclass(frozen=True, slots=True)
class ServiceComposition:
    """The owner channels plus what the service needs to keep records honest beside them."""

    channels: OwnerChannels
    """Every owner channel wired into this `serve` (ARCH-08). The loop runs them, tells them
    each pass's news through `notice`, hands them each activity pass's observations through
    `deliver`, redraws them on a store change, clocks their watches, and calls `flush` where it
    used to resend one notifier's held notices. Empty is a composition that tells nobody, and
    whose `serve` returns at once: `OwnerChannels.run` has nothing to wait on."""
    terminal: TmuxTerminal
    reconciler: ReconciliationService
    approval_watcher: CodexApprovalWatcher | None = None
    """None only in compositions that do not wire pane watching, which today means tests.

    Production always supplies one -- `compose_service` builds it unconditionally -- and it
    simply has nothing to do on a pass where no Codex session is running. The field is optional
    so that every composition predating it still constructs.

    Renamed on 2026-08-30, when the pane-digest watch it was named for was retired along with
    the `quiet` activity kind. `ServiceComposition` is constructed positionally in places, so
    the field name is what a reader consults to find out what this service observes; keeping the
    old one would have gone on describing a mechanism that had been deleted.
    """

    activity_directory: Path | None = None
    """Where the agent hooks spool what they reported, or None when nothing spools.

    The second of the two activity sources, and the reason the periodic pass runs even for a
    composition with no approval watcher: a host running only Claude sessions has no pane
    anything here can observe -- `HOOK_EXCLUSIVE` and `UNOBSERVED` are both skipped -- and a
    spool full of what those sessions reported.
    """

    activity_store: SQLiteActivityStore | None = None
    """Where every observation becomes durable before delivery, or None to skip recording.

    The local feed's source (migration 9), never a delivery ledger — DEC-026's in-memory
    notifier state is unchanged. Recorded *before* `deliver` so the feed shows what was
    observed even when Telegram refuses the send; a failed append costs the feed one row
    and never costs the phone its notification.
    """

    prompt_relay: MessageRelay | None = None
    """The relay whose waiting messages a "finished" activity retries (DEC-099), or None.

    None where no relay is wired -- every composition but the bot's -- which is why it defaults
    and sits at the end.
    """

    turn_markers: TurnMarkers | None = None
    """Which sessions' hooks said a turn started (DEC-104), for the fast check, or None where no
    relay is wired."""

    wakes_unseen: Callable[[str], Awaitable[bool]] | None = None
    """Whether a session goes on by itself after a turn's end, for an agent whose wake no hook tells
    (`application.activity.UnseenWakes`), or None where nothing looks."""

    paused_turns: dict[str, PausedTurn] = field(default_factory=dict, repr=False, compare=False)
    """The sessions paused on their own work whose waiting message is not due yet. In memory only:
    a restart leaves the message for the session's next finish, and the pause itself is a row."""

    relay_rechecks: dict[str, float] = field(default_factory=dict, repr=False, compare=False)
    """Sessions whose retry on a "finished" activity still queued (busy or a dialog), by when
    (monotonic), for the fast check's just-finished window. Mutable state on a frozen
    composition, deliberately: it is shared by the activity pass that fills it and the fast
    check that drains it.

    It protects nothing by itself. A new turn the owner starts inside the window is kept from
    being typed into by the retry's own capture, which reads that turn's fresh marker (its
    `UserPromptSubmit` fired before it started) and refuses as busy."""

    activity_wake: asyncio.Event = field(default_factory=asyncio.Event, repr=False, compare=False)
    """Set by the fast check for an unmarked session with a waiting message and a spool record
    of its own, so the activity pass drains it now instead of at the next 30 s interval (BL-185).
    The fast check itself types nothing for such a session, because its screen alone cannot say
    a streaming answer is still running."""

    codex_watch: CodexWatchPass | None = None
    """Hears turns and waits from the server of an agent that declares a `thread_watch`, or None
    where nothing wires it: then its hooks and its pane's title are the only sources."""

    activity_wakes: set[str] = field(default_factory=set, repr=False, compare=False)
    """Spool file names whose wake was already set, so one unread file wakes the pass once
    rather than on every fast tick (BL-185). Mutable on a frozen composition, like
    `relay_rechecks`."""

    helper_ask_wakes: dict[str, str] = field(default_factory=dict, repr=False, compare=False)
    """A helper ask file's name -> the ask token whose wake was already set. A helper asking
    again under the same asker name has a new token, so the pass wakes for the new question."""

    limit_screen_watcher: LimitScreenWatcher | None = None
    """The pass that reads a limit stop off the pane of an agent that reports none, or None.

    None where nothing wires it -- every composition but the bot's -- and then Codex
    stops go unobserved, exactly as they did before it existed.
    """

    limit_evidence: Callable[[], Awaitable[None]] | None = None
    """Puts the redacted screen beside what a hook kept of an unmeasured limit (BL-112), or None
    where nothing wires it. It reports nothing: such a stop is not declared."""

    limit_lift_watcher: LimitLiftWatcher | None = None
    """The pass that notices a limit stop has lifted and retires its line, or None.

    None where nothing wires it -- every composition but the bot's -- and then a stop's line
    stays until later news retires it, exactly as before it existed.
    """

    self_answered_asks: SelfAnsweredAsks | None = None
    """What drops a reported ask its agent answered itself (DEC-213), or None to tell them all."""

    limit_classifier: LimitStopClassifier | None = None
    """What gives each limit stop the window that stopped it before it is recorded, or None.

    None in compositions that wire no limits read -- every one but the bot's -- where a limit
    stop is recorded and delivered as it arrived, window-blind, exactly as before it existed.
    """

    schedule_pass: SchedulePass | None = None
    """The pass that fires due schedules (DEC-114), or None where nothing fires them.

    The bot's composition only. The local surface manages schedules and never fires one, so a
    schedule can be fired by one process alone.
    """

    rollover_pass: RolloverPass | None = None
    """The pass that turns a workflow's handoff into a successor (DEC-115), or None.

    The bot's composition only, as `schedule_pass` is: the local surface asks for a rollover by
    writing a row, and only this process launches, types or stops for one, so the pass's
    in-memory view and the panes it acts on never belong to two processes (DEC-030).
    """

    thread_binder: ThreadBinder | None = None
    conversation_prover: ConversationProver | None = None
    """Runs right after `thread_binder`, on its clock: the two never type into one pane at once."""
    """The pass that binds a fresh session's thread, or None. The bot's composition only, as
    `rollover_pass` is: one process types into panes unattended, whichever process launched."""

    permission_apply: PermissionApplyPass | None = None
    """The pass that sets a launched session's permission preset on its provider's shared
    server, or None. The bot's composition only, as `thread_binder` is: whichever process
    launched, `serve` applies."""

    worktree_cleanup: WorktreeCleanupPass | None = None
    """The pass that removes a merged, ended, unreferenced session worktree (BL-116), or None.

    The bot's composition only, as `rollover_pass` is: the TUI never runs it, so one process
    per host removes folders, and its claims are given back by that process alone.
    """

    opencode_containment: SharedServerContainment | None = None
    """The pass that keeps OpenCode's shared server and its commands in a capped scope, or None.

    Linux with `busctl` only. One process per host moves it, so the bot's composition only."""

    screen_check_pass: ScreenCheckPass | None = None
    """The pass that checks each new agent version's screens in a throwaway home, or None.

    The bot's composition only: it tells the owner on Telegram, and one process per host is
    enough to start agents for it."""

    limit_stop_outcomes: LimitStopOutcomes | None = None
    """What became of each limit stop, pruned once a day after `OUTCOME_RETENTION`, or None."""

    drain: Callable[[], Awaitable[None]] | None = None
    """Closes the mutation gate and waits for operations in flight: the one `SessionLocks`
    the bot's services share (DEC-046), so the drain counts every operation. None in
    compositions that wire no lock set, which today means tests."""

    live_session: Callable[[str], Awaitable[bool]] | None = None
    """Whether an observation's session is one the feed may still record news about (DEC-031).

    The feed's table and the bot answer one question about a session that has ended: neither
    tells the owner something new happened in it. None records every observation, which today
    means tests.
    """

    hook_roster: Callable[[], Awaitable[None]] | None = None
    """Rewrites the hook rosters before each activity drain (DEC-126), so a session that ended
    leaves them. None in compositions with no payload-identified hook, which today means tests."""

    restart_resume: RestartResume | None = None
    """The startup pass that resumes what a lost tmux server interrupted (DEC-127), or None.

    The bot's composition only, as `rollover_pass` is: one process launches unattended."""

    backend: Backend | None = None
    """The one `Backend` this process composed (DEC-046), for what the loop itself reads off
    it: the store watcher it subscribes to, and the helpers it closes and sweeps. None in
    compositions that wire none, which today means tests."""

    telemetry: TelemetryReceiver | None = None
    """What hears the events an agent exports about itself, or None without `[telemetry] port`."""


@dataclass(frozen=True)
class RestartResume:
    """What `serve` needs to resume, at startup, the sessions a lost tmux server interrupted."""

    snapshot: Callable[[], Awaitable[RestartSnapshot | None]]
    """Read before the first reconcile, while the lost records still read as they did. Never raises:
    None when the records themselves could not be read."""
    enabled: Callable[[], Awaitable[bool]]
    """The Settings switch, read toward off (`read_resume_interrupted(when_unsure=False)`)."""
    resume: InterruptedResumePass
    forget_marks: Callable[[], Awaitable[None]]
    """Forget the conversation marks of every ENDED session, so they do not pile up; a live or
    FAILED session, and one an earlier start left `resuming`, keeps its mark for a later resume."""
    notify: Callable[[tuple[ResumeReport, ...], int], Awaitable[None]] | None = None
    """Tell the owner once: the reports, and how many sessions could not be judged."""
    exclusive: Callable[[], AbstractContextManager[bool]] = lambda: nullcontext(True)
    """Held for the whole pass; False when another process holds it, and then this one resumes
    nothing. Two `serve` processes on one store would otherwise each launch, and each overwrite
    the other's outcome."""


def build_restart_resume(
    *,
    store: SessionStore,
    terminal: object,
    turn_markers: TurnMarkers,
    conversation_marks: ConversationMarks,
    started_marks: StartedMarks,
    rollovers: SQLiteRolloverStore,
    capabilities: Callable[[], Awaitable[tuple[ProfileResumeCapability, ...]]],
    outcomes: InterruptedResumes,
    resume: Callable[[ResumeCommand], Awaitable[ResumeOutcome]],
    folder_of: Callable[[SessionId], Awaitable[Worktree | None]],
    bound_folder_of: Callable[[SessionId], Awaitable[Path | None]] | None = None,
    confirm: Callable[[SessionRecord, ProviderConversationId, Path | None], Awaitable[bool]]
    | None = None,
    enabled: Callable[[], Awaitable[bool]],
    notify: Callable[[tuple[ResumeReport, ...], int], Awaitable[None]] | None,
    stopping: Callable[[], bool],
    lock_path: Path | None = None,
    ready: Callable[[SessionId], Awaitable[Readiness]] | None = None,
    working: Callable[[SessionId], Awaitable[bool | None]] | None = None,
    owned_profiles: frozenset[str] = frozenset(),
    delivery: MessageDelivery | None = None,
    bindings: ThreadBindings | None = None,
    bound_by_thread: Collection[str] = (),
) -> RestartResume:
    """The restart resume pass over the bot's stores and terminal (DEC-127)."""
    if delivery is None:
        delivery = MessageDelivery(terminal)  # type: ignore[arg-type]

    def proven_thread(record: SessionRecord, pending: bool) -> str | None:
        """What the record's pane is proven to hold: the thread its line named, else the one it
        was resumed in (DEC-207). None where the mark is all there is."""
        if bindings is None or str(record.profile_id) not in bound_by_thread:
            return None
        named = bindings.proven(str(record.session_id))
        if named is not None:
            return named.thread
        # The proof of a pending session is gone, and its mark holds what the first start judged.
        return None if pending else record.resume_source_id

    def may_have_moved_on(session: str, thread: str) -> bool:
        """Whether the pane had yet to answer for a conversation other than `thread`: its question
        is owed or went unanswered, or a hook named another one since (DEC-207)."""
        assert bindings is not None  # it named the thread
        return (
            bindings.state(session) is not PendingBinding.NONE
            or bindings.marked_elsewhere(session, thread) is not None
        )

    async def snapshot() -> RestartSnapshot | None:
        try:
            records = tuple(await store.list())
        except Exception:
            _LOG.exception("the sessions could not be read for the restart resume pass")
            return None
        known = True
        started: datetime | None = None
        listed: set[str] = set()
        marks: dict[str, str] = {}
        markers: frozenset[str] = frozenset()
        handed: list = []
        resumable: frozenset[ProfileId] = frozenset()
        pending: frozenset[str] = frozenset()
        proven: dict[str, str] = {}
        doubted: set[str] = set()
        try:
            # Unreadable is not empty: listed as empty, every session would be skipped for good
            # (`no-conversation`) or resumed without its nudge. Read before the server, so the
            # notice's unchecked count can still tell which FAILED records took a turn.
            if not (turn_markers.listable() and conversation_marks.listable()):
                raise RuntimeError("the turn markers or conversation marks cannot be listed")
            markers = frozenset(turn_markers.sessions())
            for session in conversation_marks.sessions():
                mark = conversation_marks.latest(session)
                if mark is not None:
                    marks[session] = mark
            # Raises on anything but an absent server: then nothing is resumed on a guess.
            started = await terminal.server_started_at()  # type: ignore[attr-defined]
            listed = {
                str(observation.session_id)
                for observation in await terminal.managed_observations()  # type: ignore[attr-defined]
            }
            pending = frozenset(
                session
                for session, outcome in (await outcomes.outcomes()).items()
                if outcome == RESUMING
            )
            for record in records:
                session = str(record.session_id)
                if record.state is SessionState.ENDED and session not in pending:
                    continue
                if (thread := proven_thread(record, session in pending)) is not None:
                    proven[session] = thread
                    if may_have_moved_on(session, thread):
                        doubted.add(session)
            for record in records:
                # A pending session is ENDED by now, and may have handed off since it was first
                # judged: its rollover is read on the retry too.
                if may_be_interrupted(record, marks) or str(record.session_id) in pending:
                    latest = await rollovers.latest_for(record.session_id)
                    if latest is not None:
                        handed.append(latest)
            resumable = frozenset(
                capability.profile_id
                for capability in await capabilities()
                if restart_resumable(capability)
            )
        except Exception:
            _LOG.exception("what a restart interrupted could not be read; nothing is resumed")
            known = False
        return RestartSnapshot(
            sessions=tuple(
                SessionAtRestart(record, str(record.session_id) in listed) for record in records
            ),
            server_started_at=started,
            server_known=known,
            turn_marker_sessions=markers,
            conversation_marks=marks,
            rollovers=tuple(handed),
            resumable_profiles=resumable,
            pending=pending,
            proven_conversations=proven,
            doubted=frozenset(doubted),
        )

    async def forget_marks() -> None:
        # Only ENDED, never merely not RUNNING: an UNTRUSTED or STARTING session is live, and
        # FAILED can still be promoted; their marks are what a later resume would need.
        kept = {
            str(record.session_id)
            for record in await store.list()
            if record.state is not SessionState.ENDED
        }
        pending = {
            session
            for session, outcome in (await outcomes.outcomes()).items()
            if outcome == RESUMING
        }
        for session in conversation_marks.sessions():
            if session not in kept and session not in pending:
                conversation_marks.forget(session)
        for session in started_marks.sessions():
            if session not in kept and session not in pending:
                started_marks.forget(session)

    def keep(session: str, conversation: str, doubted: bool) -> None:
        conversation_marks.record(session, conversation)
        if doubted:
            # The marker asks for the nudge, at the next start too.
            turn_markers.end(session)

    async def key_claimed(key: str) -> bool:
        return await store.idempotency_key_claimed(key)  # type: ignore[attr-defined]

    async def send(session_id: SessionId, text: str) -> PromptDelivery:
        return await delivery.send(session_id, text)

    return RestartResume(
        snapshot=snapshot,
        enabled=enabled,
        resume=InterruptedResumePass(
            outcomes,
            resume=resume,
            folder_of=folder_of,
            bound_folder_of=bound_folder_of,
            confirm=confirm,
            key_claimed=key_claimed,
            send=send,
            ready=ready,
            working=working,
            owned_profiles=owned_profiles,
            keep=keep,
            stopping=stopping,
            now=lambda: datetime.now(UTC),
        ),
        forget_marks=forget_marks,
        notify=notify,
        exclusive=(
            (lambda: nullcontext(True)) if lock_path is None else partial(_held_alone, lock_path)
        ),
    )


@contextmanager
def _held_alone(path: Path) -> Iterator[bool]:
    """An exclusive, non-blocking `flock` on `path`: True while held here, False when another
    process holds it. Released when the descriptor closes, a crash included."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(descriptor)


async def _serve_with_reconciliation(
    composition: ServiceComposition,
    interval: float,
    activity_interval: float = _ACTIVITY_POLL_SECONDS,
    limit_stop_interval: float = _LIMIT_STOP_POLL_SECONDS,
    worktree_interval: float = _WORKTREE_POLL_SECONDS,
) -> None:
    """Run the owner channels while keeping durable records agreeing with observed panes.

    A launch that raises after its record is saved leaves that record STARTING, which no
    owner action can resolve, so reconciliation runs once before polling and periodically
    beside it. It never interrupts the service: a reconciliation that fails is logged and
    the pass is skipped, because a service that stops polling is worse than one whose
    records are briefly stale.

    A channel's `run` returning is a normal stop, not a failure: the bot's long-poll returns on
    SIGTERM, and the drain and the cancels below follow from it.

    Refuses a composition with no owner channel, before any pass starts: `serve` ends when its
    channels' `run` does, and with none it would end at once, run nothing and exit cleanly -- a
    stop systemd leaves stopped, with nothing in the journal to say why.
    """
    if not composition.channels.channels:
        raise ValueError(
            "serve has no owner channel wired, so nothing would keep it running; "
            "wire one through compose_service(channels=...)"
        )
    # Rank before the first screen can be drawn. The composition hands the catalogue over in
    # registry order and the ranking is applied on refresh, so without this every start and
    # restart served an unranked Launch, Resume and search until the owner happened to press
    # Refresh — the common case, and the first thing an acceptance run looks at. It lives here
    # rather than inside the long-poll runner because `main` lets a test substitute the runner,
    # which makes this line reachable by a test; the runner is not.
    await composition.channels.refresh_catalogue()
    # Before the first reconcile, which ends every record whose pane a lost server took with it
    # (DEC-127): after it, nothing says which of them were running.
    restart = await _restart_snapshot(composition)
    await _reconcile_quietly(composition)
    # Beside polling, not before it: the launches and the nudges' patience can take minutes,
    # and the bot must answer meanwhile -- and only once polling runs can a stop signal drain
    # the pass. The worktree cleanup alone waits for it (DEC-124): a resumed session must be
    # bound to its worktree before anything may judge that folder unreferenced.
    if composition.telemetry is not None:
        # Before the restart's launches: a launch exports only to a service that listens.
        await composition.telemetry.start()
    resuming = asyncio.create_task(_resume_after_restart(composition, restart))
    periodic = [resuming, asyncio.create_task(_reconcile_periodically(composition, interval))]
    if composition.restart_resume is not None and composition.channels.channels:
        periodic.append(asyncio.create_task(_flush_restart_notice(composition, resuming)))
    # Once, and beside polling too: a press in the console can hold the change lock meanwhile.
    periodic.append(asyncio.create_task(_end_leftover_controls(composition)))
    if composition.approval_watcher is not None or composition.activity_directory is not None:
        # A separate task rather than another step inside the reconciliation pass: the two
        # answer different questions on different clocks, and a pane-title read that hangs must
        # not stop records being reconciled. Nothing is polled before the service is serving,
        # unlike reconciliation -- a first pass at start-up could only establish a baseline
        # nothing may report from, since `CodexApprovalWatcher` treats a marker already present
        # on its first successful title read as a restart baseline rather than as news.
        #
        # Either source is reason enough to run it. A host serving only Claude sessions has no
        # pane anything can observe and a spool full of what those sessions reported, and gating
        # the whole pass on the watcher would have delivered none of it.
        periodic.append(
            asyncio.create_task(_watch_activity_periodically(composition, activity_interval))
        )
    if composition.activity_directory is not None:
        # A helper hook waits only 3 s for the service's acknowledgement; on its own 1 s clock
        # it never waits on the relay's retry work or the fast-check tick.
        periodic.append(
            asyncio.create_task(
                _acknowledge_helper_asks_periodically(composition, _HELPER_ACK_POLL_SECONDS)
            )
        )
    if composition.prompt_relay is not None:
        # Its own clock, a fast one, for what a 30 s pass cannot see soon enough: a turn the
        # owner interrupted (no hook fires) and one whose "finished" landed before its screen
        # caught up. Idle unless a marked or just-finished session has a message waiting.
        periodic.append(
            asyncio.create_task(_check_waiting_turns_periodically(composition, _FAST_CHECK_SECONDS))
        )
    for watch in composition.channels.watches():
        # A pass a channel owns -- the bot's trust question (DEC-047), its early-reset news
        # (DEC-097) -- on its own task and clock, for the reason the activity watch has one: a
        # pass that hangs must not stop records being reconciled. Each runs from its first
        # tick; whatever baseline it keeps is its own.
        periodic.append(asyncio.create_task(_tick_watch_periodically(watch)))
    if composition.schedule_pass is not None:
        # Its own task and clock, like the watchers: a pass that raises costs one tick.
        periodic.append(
            asyncio.create_task(_fire_schedules_periodically(composition, _SCHEDULE_POLL_SECONDS))
        )
    if composition.thread_binder is not None:
        periodic.append(
            asyncio.create_task(
                _bind_threads_periodically(composition, _THREAD_BINDING_POLL_SECONDS)
            )
        )
    if composition.codex_watch is not None:
        periodic.append(
            asyncio.create_task(
                _listen_to_threads_periodically(composition, _THREAD_WATCH_POLL_SECONDS)
            )
        )
    if composition.permission_apply is not None:
        periodic.append(
            asyncio.create_task(
                _apply_permissions_periodically(composition, _PERMISSION_APPLY_POLL_SECONDS)
            )
        )
    if composition.rollover_pass is not None:
        # Its own task and clock, like the schedule pass beside it: a pass that raises costs
        # one tick, and every step is taken again from what is persisted.
        periodic.append(
            asyncio.create_task(_roll_over_periodically(composition, _ROLLOVER_POLL_SECONDS))
        )
    if composition.limit_lift_watcher is not None:
        # Its own task and clock, on the same terms as the others: a pass that hangs or raises
        # costs this watch one tick and nothing else.
        periodic.append(
            asyncio.create_task(_watch_limit_stops_periodically(composition, limit_stop_interval))
        )
    if composition.limit_stop_outcomes is not None:
        periodic.append(asyncio.create_task(_prune_limit_stop_outcomes_periodically(composition)))
    if composition.worktree_cleanup is not None:
        # Its own task and clock, like the rollover pass: a pass that raises costs one tick.
        periodic.append(
            asyncio.create_task(
                _watch_worktrees_periodically(composition, worktree_interval, after=resuming)
            )
        )
    if composition.opencode_containment is not None:
        periodic.append(
            asyncio.create_task(
                _contain_opencode_periodically(composition, _CONTAINMENT_POLL_SECONDS)
            )
        )
    if composition.screen_check_pass is not None:
        # Its own task and clock: a check runs real agents for up to a minute or two, and that
        # must never hold up anything else.
        periodic.append(
            asyncio.create_task(
                _check_screens_periodically(
                    composition, _SCREEN_CHECK_FIRST_SECONDS, _SCREEN_CHECK_POLL_SECONDS
                )
            )
        )
    # Not another periodic task, and the difference is the point: the loops above each poll
    # something on a clock of their own, while this *subscribes* to a watcher that already
    # polls. Subscribing is what starts it (`StoreWatch.subscribe`), so there is no task to
    # create here and none to cancel -- detaching stops it.
    detach = _redraw_sessions_on_store_changes(composition)
    try:
        await composition.channels.run()
    finally:
        if detach is not None:
            detach()
        try:
            # Drain first (BL-130). The passes enter the same gate, so cancelling them first
            # would cut a launch they started off part-way, and a drain after that would find
            # nothing left to wait for. A pass that wakes during the drain meets the shut gate
            # and leaves its schedule due, or its rollover where it stands, for the next start.
            await _drain_operations(composition)
        finally:
            # Still reached if `serve` is itself cancelled mid-drain: the passes and the two
            # helper children are reclaimed either way. Every other task first, with no turn of
            # the loop between the drain and their cancel, so none wakes on the shut gate.
            others = [task for task in periodic if task is not resuming]
            for task in others:
                task.cancel()
            await asyncio.gather(*others, return_exceptions=True)
            # Then the restart pass, which reads the shut gate and stops: a moment lets its
            # nudges record `stopping` rather than leave an intent read later as unconfirmed.
            if not resuming.done():
                await asyncio.wait({resuming}, timeout=_RESTART_STOP_GRACE_SECONDS)
            resuming.cancel()
            await asyncio.gather(resuming, return_exceptions=True)
            if composition.telemetry is not None:
                await composition.telemetry.stop()
            await _close_host_remote_controls(composition)
            await _close_usage_readers(composition)


def _redraw_sessions_on_store_changes(composition: ServiceComposition):
    """Have the channels follow the store, if this composition wired a watcher.

    The listener schedules and returns. `StateEvents.subscribe` is synchronous by contract and
    the watcher calls its listeners on its own polling task, so awaiting a channel's redraw
    inside one would stall the watcher for a network round trip -- on the task whose whole job
    is noticing things promptly. `OwnerChannels.store_changed` logs a channel's failure, so the
    scheduled task never raises.

    A host that wired no watcher gets exactly the behaviour it had before one existed: a page is
    drawn on a press. That is why the absence is answered with `None` rather than an error -- it
    is a composition that opted out, not one that is broken.
    """
    backend = composition.backend
    events = None if backend is None else backend.state_events
    if events is None:
        return None

    def redraw(change: StoreChanged) -> None:
        # Unread: `StoreChanged` carries a time and nothing else, because the watcher reads
        # file metadata and cannot say what moved. Each channel re-reads what it draws.
        del change
        asyncio.create_task(composition.channels.store_changed())

    return events.subscribe(redraw)


async def _drain_operations(composition: ServiceComposition) -> None:
    """Let operations already in flight finish, within `DRAIN_TIMEOUT_SECONDS`.

    A timeout is one warning and shutdown goes on: the gate stays shut, so nothing new starts,
    and an operation still running is cancelled with its pass a moment later -- exactly what
    every shutdown did before the drain existed.
    """
    if composition.drain is None:
        return
    try:
        await asyncio.wait_for(composition.drain(), timeout=DRAIN_TIMEOUT_SECONDS)
    except TimeoutError:
        _LOG.warning(
            "operations were still in flight after the %ss shutdown drain; stopping anyway",
            DRAIN_TIMEOUT_SECONDS,
        )


async def _end_leftover_controls(composition: ServiceComposition) -> None:
    """End what a service killed during a Remote Control press left running (BL-209). One switch
    that fails costs neither the others nor the service."""
    if composition.backend is None:
        return
    for profile_id, control in composition.backend.host_remote_controls.items():
        try:
            if await control.end_leftover():
                _LOG.warning("ended a Remote Control pane that an earlier run left: %s", profile_id)
        except Exception as error:  # noqa: BLE001 -- tidying up may not stop the service
            _LOG.warning(
                "could not look for a Remote Control pane left by an earlier run: %s",
                type(error).__name__,
            )


async def _close_host_remote_controls(composition: ServiceComposition) -> None:
    """Reclaim the provider helpers the host toggles may have started, and never raise here.

    Codex's Remote Control adapter keeps one `codex app-server proxy` child from the first
    status read onward. One per process, so this is orderly shutdown rather than a leak --
    but shutdown is exactly where an unreclaimed child becomes someone's stray process.

    Swallowed because a failure to tidy up must not be the last thing a clean shutdown does. All
    at once, so that one that hangs neither leaves the next unreclaimed nor adds its wait to the
    unit's stop budget, which counts this step as one `CLOSE_TIMEOUT_SECONDS`.
    """
    backend = composition.backend
    if backend is None:
        return
    # Direct attribute access, not `getattr(..., None)`: `Backend` is a frozen slots
    # dataclass, so a renamed field is a loud AttributeError everywhere else in this
    # codebase. Swallowing it here would convert that into a silent `return` that leaves the
    # child unreclaimed with no signal at all -- the exact failure this function prevents.
    await asyncio.gather(*map(_close_host_remote_control, backend.host_remote_controls.values()))


async def _close_host_remote_control(control: HostRemoteControlService) -> None:
    try:
        # Bounded, because this runs in a `finally` on the way out. `aclose()` closes a
        # subprocess, and an unbounded await would make `systemctl stop` hang until
        # TimeoutStopSec, which then kills only the main process and orphans that very child.
        await asyncio.wait_for(control.aclose(), timeout=CLOSE_TIMEOUT_SECONDS)
    except TimeoutError:
        _LOG.warning("host remote control did not close within %ss", CLOSE_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 -- tidying up may not turn a clean stop into a crash
        _LOG.debug("host remote control did not close cleanly", exc_info=True)


async def _close_usage_readers(composition: ServiceComposition) -> None:
    """Reclaim the app-server child the account-limits read may have started; never raise.

    The same shape as `_close_host_remote_controls`, for the same reason: Codex's account
    reader keeps one `codex app-server` child from the first limits read onward (sub-plan 01),
    and shutdown is where an unreclaimed child becomes a stray process. Bounded and swallowed
    on the same grounds, and reached through the declared field rather than a probe.
    """
    backend = composition.backend
    if backend is None:
        return
    close = backend.close_usage_readers
    if close is None:
        return
    try:
        await asyncio.wait_for(close(), timeout=CLOSE_TIMEOUT_SECONDS)
    except TimeoutError:
        _LOG.warning("usage readers did not close within %ss", CLOSE_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 -- tidying up may not turn a clean stop into a crash
        _LOG.debug("usage readers did not close cleanly", exc_info=True)


async def _flush_channels(composition: ServiceComposition) -> None:
    """Have every channel resend what it holds -- never raising into the loop that asked."""
    try:
        await composition.channels.flush()
    except Exception:
        _LOG.exception("the owner channels could not be flushed")


async def _tick_watch_periodically(watch: ChannelWatch) -> None:
    """Tick a channel's own pass on its clock -- and never raise into the serving loop.

    One pass, logged. A trust question that could not be asked this time is asked next time,
    and a limits baseline survives a tick lost to a failing reader; a loop that dies takes
    every later tick with it."""
    while True:
        await asyncio.sleep(watch.interval)
        try:
            await watch.tick()
        except Exception:
            _LOG.exception("the %s watch could not complete a pass; it will be retried", watch.name)


async def _watch_limit_stops_periodically(composition: ServiceComposition, interval: float) -> None:
    """Ask each undecided limit stop whether it lifted, on a clock of its own -- never raising."""
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.wait_for(
                composition.limit_lift_watcher.pass_once(),
                timeout=_LIMIT_STOP_PASS_TIMEOUT_SECONDS,
            )
        except Exception:
            # One pass, logged. Without a nudge the outcome is written only once a stop was acted
            # on, so a pass lost here is asked again thirty seconds later. A nudge runs shielded
            # from this bound and finishes -- record and line -- after a pass is cancelled.
            _LOG.exception("the limit-stop watch could not complete a pass")


async def _prune_limit_stop_outcomes_periodically(
    composition: ServiceComposition,
    interval: float = _PRUNE_POLL_SECONDS,
    first_delay: float = _PRUNE_FIRST_DELAY_SECONDS,
) -> None:
    """Prune finished limit-stop outcomes once a day -- never raising."""
    await asyncio.sleep(first_delay)
    while True:
        await _prune_limit_stop_outcomes_once(composition)
        await asyncio.sleep(interval)


async def _prune_limit_stop_outcomes_once(composition: ServiceComposition) -> None:
    """One prune, logged. A pass that raises costs a day, and nothing the rows guard is lost."""
    try:
        pruned = await prune_outcomes(composition.limit_stop_outcomes, now=datetime.now(UTC))
    except Exception:
        _LOG.exception("the limit-stop outcome prune could not complete")
        return
    if pruned:
        _LOG.info("pruned %d limit-stop outcome(s) older than the retention", pruned)


async def _fire_schedules_periodically(composition: ServiceComposition, interval: float) -> None:
    """Fire due schedules on a clock of their own, and resend a held notice -- never raising."""
    while True:
        await asyncio.sleep(interval)
        try:
            await composition.schedule_pass.run()
        except Exception:
            # One pass, logged. A schedule a pass could not reach stays due and is fired, or
            # reported missed, on a later one.
            _LOG.exception("the schedule pass failed; it will be retried")
        await _flush_channels(composition)


async def _apply_permissions_periodically(composition: ServiceComposition, interval: float) -> None:
    """Apply presets that sessions are owed, on a clock of their own -- never raising."""
    while True:
        await asyncio.sleep(interval)
        try:
            await composition.permission_apply.run_once()
        except Exception:
            _LOG.exception("the permission pass failed; it will be retried")


async def _check_screens_periodically(
    composition: ServiceComposition, first: float, interval: float
) -> None:
    """Check new agent versions' screens `first` seconds in, then every `interval` -- never
    raising into the serving loop.

    A check runs in a thread, which cancelling this task cannot stop: the pass is told to end it
    at its next poll, so the stop does not wait out a minute-long check and SIGKILL skip its
    clean-up (the unit's stop budget is 30 s)."""
    await asyncio.sleep(first)
    while True:
        try:
            await composition.screen_check_pass.run_once()
        except asyncio.CancelledError:
            composition.screen_check_pass.cancel()
            raise
        except Exception:
            _LOG.exception("the screen-check pass failed; it will be retried")
        await _flush_channels(composition)
        await asyncio.sleep(interval)


async def _contain_opencode_periodically(composition: ServiceComposition, interval: float) -> None:
    """Keep OpenCode's shared server in its capped scope, on a clock of its own -- never raising."""
    while True:
        try:
            roots = await composition.terminal.managed_process_roots(
                composition.opencode_containment.profile_id
            )
            await composition.opencode_containment.run_once(managed_roots=roots)
        except Exception:
            _LOG.exception("the OpenCode containment pass failed; it will be retried")
        await asyncio.sleep(interval)


async def _listen_to_threads_periodically(composition: ServiceComposition, interval: float) -> None:
    """Keep one listener for each session its agent's server tells of, and none once it ends."""
    watch = composition.codex_watch
    try:
        while True:
            try:
                await watch.run_once()
            except Exception:
                _LOG.exception("looking for sessions to listen to failed; it will be retried")
            await asyncio.sleep(interval)
    finally:
        await watch.close()


async def _bind_threads_periodically(composition: ServiceComposition, interval: float) -> None:
    """Look for sessions wanting a binding, on a clock of their own -- never raising."""
    while True:
        await asyncio.sleep(interval)
        try:
            await composition.thread_binder.run_once()
        except Exception:
            _LOG.exception("the thread-binding pass failed; it will be retried")
        if composition.conversation_prover is not None:
            try:
                await composition.conversation_prover.run_once()
            except Exception:
                _LOG.exception("the conversation pass failed; it will be retried")
        await _flush_channels(composition)


async def _roll_over_periodically(composition: ServiceComposition, interval: float) -> None:
    """Walk envelopes and open rollovers on a clock of their own -- never raising."""
    while True:
        await asyncio.sleep(interval)
        try:
            await composition.rollover_pass.run_once()
        except Exception:
            # One pass, logged. Each state was persisted before its action, so the next pass
            # takes up exactly where this one stopped.
            _LOG.exception("the rollover pass failed; it will be retried")
        await _flush_channels(composition)


async def _watch_worktrees_periodically(
    composition: ServiceComposition, interval: float, *, after: asyncio.Task | None = None
) -> None:
    """Remove the session worktrees every guard lets go, on a clock of their own -- never raising.

    Each removal runs inside the shared operation gate the pass was built with, so the drain at
    shutdown waits for one under way, and a pass that wakes after the gate shut removes nothing."""
    if after is not None:
        # Not before the restart resume pass has returned (DEC-124).
        await asyncio.wait({after})
    while True:
        await asyncio.sleep(interval)
        try:
            await composition.worktree_cleanup.pass_once()
        except Exception:
            # One pass, logged. Every guard is asked afresh on the next one.
            _LOG.exception("the worktree cleanup pass failed; it will be retried")


def build_worktree_cleanup(
    *,
    connection,
    git: GitCheckout,
    worktrees: WorktreeStore,
    sessions: SessionStore,
    project_paths: Mapping[ProjectId, Path],
    operation: Callable[[], AbstractAsyncContextManager[object]],
) -> WorktreeCleanupPass:
    """The worktree cleanup pass `serve` runs, and only `serve` (BL-116; built here, beside the
    loop that runs it, as the rollover pass is). It asks the same git boundary and rows the
    launches use (DEC-046), reads open rollovers from the domain store, and removes each folder
    inside `operation` -- the shared gate the drain shuts. `project_paths` is the live routing
    table, read per removal, so a project moved since its worktree was cut is asked afresh."""
    return WorktreeCleanupPass(
        git=git,
        store=worktrees,
        sessions=sessions,
        rollovers=SQLiteRolloverStore(connection),
        resumes=SQLiteInterruptedResumes(connection),
        repository=partial(main_checkout, git, project_paths),
        operation=operation,
    )


def build_worktree_listing(
    *, connection, project_paths: Mapping[ProjectId, Path]
) -> Callable[[], Awaitable[tuple[tuple[str, str, str], ...]]]:
    """`doctor`'s read of every kept session worktree and why (BL-116): the cleanup pass's own
    guards, asked over a read-only connection, handed back as its `kept` listing alone -- so
    the one process that may remove folders is still `serve`."""
    git = GitCli()
    return WorktreeCleanupPass(
        git=git,
        store=SQLiteWorktreeStore(connection),
        sessions=SQLiteSessionStore(connection),
        rollovers=SQLiteRolloverStore(connection),
        resumes=SQLiteInterruptedResumes(connection),
        repository=partial(main_checkout, git, project_paths),
    ).kept


#: A session in another state gets nothing from the pass, so an unknown project there costs no read.
_PASS_ACTS_ON = frozenset(
    {
        SessionState.STARTING,
        SessionState.RUNNING,
        SessionState.UNTRUSTED,
        SessionState.STOP_REQUESTED,
    }
)

#: A read past this leaves the pass to its stops and rollovers; a hung mount must not hold them.
CATALOGUE_READ_TIMEOUT_SECONDS = 30.0


class CatalogueGap:
    """Re-read the projects when a live session or a destination names one not read yet.

    The pass reads envelopes under each project's folder, so a project made since the last read
    and launched from the console, another process, would be watched only once the bot happened
    to open a picker. Each cause re-reads at most once per `retry_seconds`, as the surfaces' own
    gap does. A failed or slow read is logged and the pass goes on.
    """

    def __init__(
        self,
        known: Mapping[ProjectId, Path],
        refresh: Callable[[], object],
        clock: Callable[[], float] = time.monotonic,
        *,
        retry_seconds: float = CATALOGUE_GAP_RETRY_SECONDS,
        read_timeout: float = CATALOGUE_READ_TIMEOUT_SECONDS,
    ) -> None:
        self._known = known
        self._refresh = refresh
        self._clock = clock
        self._retry_seconds = retry_seconds
        self._read_timeout = read_timeout
        self._read_at: float | None = None
        self._running: asyncio.Future[object] | None = None
        self._read_timed_out = False
        self._destinations_read_at: dict[Path, float] = {}

    async def _read(self) -> None:
        """One owned daemon worker; a stuck mount cannot hold the loop or process shutdown."""
        if self._running is not None and not self._running.done():
            return
        loop = asyncio.get_running_loop()
        running = loop.create_future()
        self._running = running
        self._read_timed_out = False
        # Read errors are logged by the worker even after this await timed out. Consume the
        # future's exception too, including when nobody will await this completed read again.
        running.add_done_callback(lambda done: None if done.cancelled() else done.exception())

        def publish(value: object, error: Exception | None) -> None:
            if running.done():
                return
            if error is None:
                running.set_result(value)
            else:
                running.set_exception(error)

        def read() -> None:
            value, error = None, None
            try:
                value = self._refresh()
            except Exception as failure:
                error = failure
                _LOG.exception("the project catalogue could not be re-read for a rollover")
            try:
                loop.call_soon_threadsafe(publish, value, error)
            except RuntimeError:
                # The loop has closed. The worker owns no executor that shutdown must join;
                # its result is no longer needed, and any failure was already logged above.
                pass

        threading.Thread(target=read, name="ra-catalogue-refresh", daemon=True).start()
        done, _ = await asyncio.wait((running,), timeout=self._read_timeout)
        if not done:
            self._read_timed_out = True
            _LOG.warning("the project catalogue read timed out; its one worker remains active")

    async def close(self, records: Iterable[SessionRecord]) -> None:
        if all(
            record.state not in _PASS_ACTS_ON or record.project_id in self._known
            for record in records
        ):
            self._read_at = None
            return
        now = self._clock()
        if self._read_at is not None and now - self._read_at < self._retry_seconds:
            return
        self._read_at = now
        await self._read()

    async def read_for(self, root: Path) -> None:
        """A destination not found: read once for it, however many passes meet the same `ready`."""
        now = self._clock()
        last = self._destinations_read_at.get(root)
        if last is not None and now - last < self._retry_seconds:
            return
        self._destinations_read_at = {
            seen: at
            for seen, at in self._destinations_read_at.items()
            if now - at < self._retry_seconds
        }
        self._destinations_read_at[root] = now
        await self._read()


def reported_by_its_rollover(rollovers) -> Callable[[SessionId], Awaitable[bool]]:
    """Whether a rollover will report this session's trouble itself, so no other notice does.

    Only one that has yet to ask about its successor: it asks once, just before it types the
    template, and fails by name on the answer. A rollover already adopting never asks again,
    so trouble that comes later (a daemon that restarted) is told like any other session's.
    """

    async def will_report(session_id: SessionId) -> bool:
        return any(
            rollover.successor_session_id == session_id
            and rollover.state is RolloverState.SUCCESSOR_STARTING
            for rollover in await rollovers.open_rollovers()
        )

    return will_report


def resumed_by_its_rollover(
    rollovers, enabled: Callable[[], Awaitable[bool]]
) -> Callable[[LimitStop], Awaitable[bool]]:
    """Whether a rollover types its own message into this stopped session after the lift
    (DEC-172 as amended), so the lift pass does not type "carry on" beside it.

    Only the successor of a rollover still adopting, and only for a stop its second typing is
    still to follow or has followed: the pass types after a limit hold it noted, once per hold. A
    stop it never held for, one after that typing, or one it will not type after because an
    earlier typing may have landed, is nudged like any other session's; left to
    the rollover, nothing would restart it.

    And its predecessor from the moment its handoff is taken, held or not: resumed at the lift, it
    would work the plan beside its successor. While it still writes that handoff, only the nudge
    restarts it. With the switch off a workflow rollover is not
    walked, so it types nothing. A store that cannot be read raises: no answer."""

    async def resumes(stop: LimitStop) -> bool:
        for rollover in await rollovers.open_rollovers():
            its_successor = str(rollover.successor_session_id) == stop.session_id
            its_predecessor = str(rollover.predecessor_session_id) == stop.session_id
            if not (
                (its_successor and rollover.state is RolloverState.ADOPTING)
                or (its_predecessor and rollover.state is not RolloverState.REQUESTED)
            ):
                continue
            if rollover.kind is not RolloverKind.NOTE and not await enabled():
                return False
            if its_predecessor:
                return True
            hold = limit_hold(await rollovers.events(rollover.id))
            return (
                hold is not None
                and not hold.unsure
                and (hold.outcome_at is None or hold.outcome_at >= stop.stopped_at)
            )
        return False

    return resumes


def build_thread_binder(
    *,
    store: SessionStore,
    terminal: TmuxTerminal,
    descriptors: tuple[ProviderDescriptor, ...],
    activity_directory: Path,
    connection,
    notify: Callable[[SessionRecord], Awaitable[None]] | None = None,
    turn_running: TurnRunning | None = None,
) -> ThreadBinder:
    """The binding pass `serve` runs, and only `serve` (DEC-115)."""
    by_rollover = reported_by_its_rollover(SQLiteRolloverStore(connection))
    permissions = SQLitePermissionBindings(connection)

    async def sessions_seen() -> Sequence[SessionRecord]:
        return await store.list(LIVE_STATES)

    async def told_elsewhere(session_id: SessionId) -> bool:
        # A rollover still to ask about it reports it; and where a preset is owed, the
        # permission pass records the same cause and its one notice says both.
        return await by_rollover(session_id) or await preset_owed(permissions, session_id)

    return ThreadBinder(
        FileThreadBindings(activity_directory),
        sessions=sessions_seen,
        hooks=profiles_bound_by_thread(descriptors),
        # A `!` line typed with nobody at the keys: only while its server says no turn runs.
        send_line=guarded_send(terminal.send_binding_line, turn_running, terminal.pane_idle),
        line_for=lambda session, nonce: bind_thread_line(activity_directory, session, nonce),
        notify=notify,
        told_elsewhere=told_elsewhere,
    )


def build_conversation_prover(
    binder: ThreadBinder,
    *,
    store: SessionStore,
    terminal: TmuxTerminal,
    descriptors: tuple[ProviderDescriptor, ...],
    activity_directory: Path,
    connection,
    folder_for: Callable[[SessionId, ProjectId], Awaitable[Path | None]],
    notify: Callable[[SessionRecord], Awaitable[None]] | None = None,
) -> ConversationProver:
    """The pass beside the binder, for a pane whose conversation changed since it was bound."""
    by_rollover = reported_by_its_rollover(SQLiteRolloverStore(connection))
    permissions = SQLitePermissionBindings(connection)

    async def sessions_seen() -> Sequence[SessionRecord]:
        return await store.list(LIVE_STATES)

    async def folder_of(record: SessionRecord) -> Path | None:
        folder = await folder_for(record.session_id, record.project_id)
        return None if folder is None else await asyncio.to_thread(Path(folder).resolve)

    async def told_elsewhere(session_id: SessionId) -> bool:
        return await by_rollover(session_id) or await preset_owed(permissions, session_id)

    return ConversationProver(
        FileThreadBindings(activity_directory),
        sessions=sessions_seen,
        hooks=profiles_bound_by_thread(descriptors),
        servers={
            str(descriptor.profile_id): descriptor.loaded_threads
            for descriptor in descriptors
            if descriptor.loaded_threads is not None
        },
        folder_of=folder_of,
        created_at=thread_created_at,
        # The binder's own door and line: there is one way to type a `!` line into a pane.
        send_line=binder.send_line,
        line_for=binder.line_for,
        idle=terminal.pane_idle,
        reconsider=binder.reconsider,
        notify=notify,
        told_elsewhere=told_elsewhere,
    )


def build_permission_apply_pass(
    *,
    store: SessionStore,
    descriptors: tuple[ProviderDescriptor, ...],
    activity_directory: Path,
    connection,
    binder: ThreadBinder | None = None,
    notify: Callable[[SessionRecord, str], Awaitable[None]] | None = None,
    live_appliers: Mapping[str, LivePermissions] | None = None,
    model_defaults: Callable[[ProfileId], Awaitable[ModelDefault | None]] | None = None,
    session_model_appliers: Mapping[str, SessionModelDefaultApplier] | None = None,
    mode_changes: ModeChanges | None = None,
    mode_change_over: Callable[[SessionId], None] | None = None,
) -> PermissionApplyPass:
    """The permission pass `serve` runs beside the binder, and only `serve` (DEC-115)."""
    bindings = FileThreadBindings(activity_directory)

    async def sessions_seen() -> Sequence[SessionRecord]:
        return await store.list(LIVE_STATES)

    def gave_up(session_id: str) -> bool:
        return bindings.state(session_id) in (PendingBinding.GAVE_UP, PendingBinding.UNTRUSTED)

    return PermissionApplyPass(
        SQLitePermissionBindings(connection),
        sessions=sessions_seen,
        appliers={
            str(descriptor.profile_id): descriptor.thread_permissions
            for descriptor in descriptors
            if descriptor.thread_permissions is not None
        },
        live_appliers=live_appliers,
        unbound=gave_up,
        bound=None if binder is None else binder.wait_bound,
        notify=notify,
        # Its rollover ends `permissions-failed` or `binding-failed` and reports that itself.
        told_elsewhere=reported_by_its_rollover(SQLiteRolloverStore(connection)),
        # A cross-project successor may also write its source's handoff folder (BL-144).
        writable_roots=handoff_grants(SQLiteRolloverStore(connection)),
        resolve_conversation=build_conversation_resolution(store, activity_directory),
        model_defaults=model_defaults,
        session_model_appliers=session_model_appliers,
        mode_changes=mode_changes,
        mode_change_over=mode_change_over,
        record_of=store.get,
    )


def _binding_alone(
    binder: ThreadBinder | None,
) -> Callable[[SessionId, ProfileId], Awaitable[Readiness]] | None:
    """A binder's answer as a readiness, for a composition with no permission pass."""
    if binder is None:
        return None

    async def ready(session_id: SessionId, profile_id: ProfileId) -> Readiness:
        return Readiness(bound=await binder.wait_bound(session_id, profile_id))

    return ready


def build_rollover_pass(
    *,
    connection,
    sessions: SessionService,
    terminal: TmuxTerminal,
    binder: ThreadBinder | None = None,
    ready: Callable[[SessionId, ProfileId], Awaitable[Readiness]] | None = None,
    enabled: Callable[[], Awaitable[bool]],
    project_paths: Mapping[ProjectId, Path],
    adopt_templates: Mapping[ProfileId | str, str],
    note_rollable: frozenset[ProfileId] = frozenset(),
    notify: Callable[[RolloverReport], Awaitable[None]] | None = None,
    operation: Callable[[], AbstractAsyncContextManager[object]] = nullcontext,
    worktrees: WorktreeStore | None = None,
    reported: ReportedRoots | None = None,
    folders: FolderBindings | None = None,
    refresh_projects: Callable[[], object] | None = None,
    store: SQLiteSessionStore | None = None,
    limit_reset: Callable[[ProfileId, SessionId | None], Awaitable[datetime | UndatedStop | None]]
    | None = None,
    limit_lifted_at: Callable[[str], Awaitable[datetime | None]] | None = None,
    delivery: MessageDelivery | None = None,
) -> RolloverPass:
    """The rollover pass `serve` runs, and only `serve` (DEC-115, DEC-015/070: built here,
    beside the loop that runs it, so no other composition has one to run).

    Rows go in the domain store, so both surfaces redraw on a move (DEC-090). Launch and stop
    are the one session service's, so the pass takes the same locks every other caller does;
    typing is the terminal's guarded send (DEC-099). Envelopes are read under each project's
    git top level, where the planning plugin writes them; a project in no checkout has no root
    of its own, so its sessions roll over only from a root their writer reported.
    `project_paths` is the live routing table, read per pass.

    A session bound to a worktree reads its envelopes under that worktree's top level instead
    (BL-116): `worktrees` answers every binding in one read per pass. A worktree that is gone
    has no root of its own, so its sessions are not rolled over -- never read under the main
    checkout -- unless the session's writer reported a root.

    A session whose handoff writer reported another root reads its envelopes there (DEC-131):
    `reported` answers through `reported_roots_reader`. A session bound to a folder outside its
    project (`folders`, a successor started there) has that folder as its default root while it
    is still a git top level this user owns, and no root once it is not.
    """

    if delivery is None:
        delivery = MessageDelivery(terminal)
    rollovers = SQLiteRolloverStore(connection)
    gap = None if refresh_projects is None else CatalogueGap(project_paths, refresh_projects)

    async def sessions_seen() -> tuple[SessionRecord, ...]:
        records = tuple(await sessions.list_sessions())
        # With the switch off the pass acts on no workflow rollover, so it has no reason to walk
        # the disk; a note rollover, walked whatever the switch says, starts where its session
        # works and needs no catalogue.
        if gap is not None and await enabled():
            await gap.close(records)
        return records

    async def held_sessions() -> tuple[SessionId, ...]:
        named: list[SessionId] = []
        for rollover in await rollovers.open_rollovers():
            named.append(rollover.predecessor_session_id)
            if rollover.successor_session_id is not None:
                named.append(rollover.successor_session_id)
        return tuple(named)

    async def worktree_roots() -> dict[SessionId, Path | None]:
        by_path: dict[Path, Path | None] = {}
        roots: dict[SessionId, Path | None] = {}
        bound = {} if worktrees is None else await worktrees.bound_folders()
        for session_id, worktree in bound.items():
            if worktree.path not in by_path:
                folder = live_folder(worktree)
                # The worktree's own top level, which holds its `.git` file, or none: never a
                # walk up past it, which could reach any repository above the state folder.
                is_checkout = folder is not None and (folder / ".git").exists()
                by_path[worktree.path] = folder if is_checkout else None
            roots[session_id] = by_path[worktree.path]
        if folders is not None:
            for session_id, folder in (await folders.bound_folders()).items():
                roots.setdefault(session_id, acceptable_root(str(folder)))
        return roots

    return RolloverPass(
        rollovers,
        FileHandoffEnvelopes(),
        adopt_templates=adopt_templates,
        # The owner's "Rollover with a note" (BL-119): which profiles may, and their notes.
        note_rollable=note_rollable,
        notes=FileHandoffNotes(),
        # The note's folder is where the session works (DEC-147 as amended).
        working_folder=SessionFolders(project_paths, worktrees, folders).folder_for,
        finished_turn=_finished_turn(SQLiteActivityStore(connection)),
        sessions=sessions_seen,
        handoff_root=lambda project: handoff_root(project_paths.get(project)),
        worktree_roots=worktree_roots,
        reported_roots=(
            None
            if reported is None
            else reported_roots_reader(reported, sessions.list_sessions, held_sessions)
        ),
        enabled=enabled,
        idle=terminal.pane_idle,
        # The predecessor's own Stop hook after `ready` decides over a busy-reading screen (R8).
        turn_ends=_turn_ends(SQLiteActivityStore(connection)),
        idle_after_turn=terminal.pane_idle_after_turn,
        # A provider's own control outweighs an idle-looking screen (BL-166).
        turn_running=sessions.working,
        # What a not-idle verdict saw is kept on the rollover it fails (R12).
        look=terminal.pane_look,
        limit_reset=limit_reset,
        limit_lifted_at=limit_lifted_at,
        # A successor up on a dialog only the owner may answer is held, not typed (BL-146).
        owner_dialog=terminal.owner_dialog,
        launch=sessions.launch,
        # Typed into the successor only while its server says no turn runs (BL-166).
        send=guarded_send(delivery.send, sessions.working, terminal.pane_idle),
        ready=ready if ready is not None else _binding_alone(binder),
        graceful_stop=sessions.graceful_stop,
        # Only failures are told (DEC-031); the notifier decides which, and words them.
        notify=notify,
        operation=operation,
        resolve_destination=RolloverDestinations(
            project_paths,
            destination_branch,
            worktrees,
            refresh=None if gap is None else gap.read_for,
            repository_of=destination_repository,
            branch_creatable=destination_branch_creatable,
        ).resolve,
        resolve_legacy_destination=RolloverDestinations(
            project_paths, destination_branch, worktrees, repository_of=destination_repository
        ).resolve_legacy,
        # The composition's one session store where it hands it over; a second over the same
        # connection otherwise, which holds nothing but that connection.
        handoff_versions=(
            store if store is not None else SQLiteSessionStore(connection)
        ).handoff_versions,
        continuation_permissions=sessions.continuation_permissions,
    )


def _finished_turn(
    activity: SQLiteActivityStore,
) -> Callable[[SessionId, datetime], Awaitable[bool]]:
    """The feed's answer to "did this session finish a turn since?", keyed as the pass keys."""

    async def finished(session_id: SessionId, since: datetime) -> bool:
        return await activity.finished_turn_since(
            str(session_id), since, quiet_before=_quiet_before()
        )

    return finished


def _turn_ends(
    activity: SQLiteActivityStore,
) -> Callable[[SessionId], Awaitable[datetime | None]]:
    """When the session's agent last reported a finished turn, keyed as the pass keys (R8)."""

    async def ended(session_id: SessionId) -> datetime | None:
        return await activity.newest_finished_turn(str(session_id), quiet_before=_quiet_before())

    return ended


def _quiet_before() -> datetime:
    """How old a pause must be for a rollover to take its turn as ended."""
    return datetime.now(UTC) - timedelta(seconds=_PAUSED_QUIET_SECONDS)


def reported_roots_reader(
    reported: ReportedRoots,
    sessions: Callable[[], Awaitable[Sequence[SessionRecord]]],
    held: Callable[[], Awaitable[Iterable[SessionId]]],
) -> Callable[[], Awaitable[dict[SessionId, Path]]]:
    """Each listed session's reported root, read once per pass (DEC-131).

    Only what the store's acceptance rule passes is answered, so a root that stopped being a
    git top level this user owns reads as no report and the session keeps its default root.
    A session no longer listed, or ENDED, has its report forgotten, as `forget_marks` forgets
    conversation marks: only ENDED, since an UNTRUSTED or STARTING session is live -- and
    never while an open rollover names it (`held`). A stopped predecessor is ENDED before its
    rollover finishes, and the successor's `accepted`, the envelopes' clean-up and the request's
    withdrawal are all read under its root until then. A report is a file, not a row, so this
    runs whether or not the rollover switch is on.
    """

    async def read() -> dict[SessionId, Path]:
        named = set(await held())
        kept = {
            str(record.session_id): record.session_id
            for record in await sessions()
            if record.state is not SessionState.ENDED or record.session_id in named
        }
        roots: dict[SessionId, Path] = {}
        for session in reported.sessions():
            if session not in kept:
                reported.forget(session)
                continue
            root = reported.latest(session)
            if root is not None:
                roots[kept[session]] = root
        return roots

    return read


def live_session_check(store: SessionStore) -> Callable[[str], Awaitable[bool]]:
    """`notifiable`'s answer for a session id, read from the store at the moment it is asked.

    The same predicate the bot drops a notification by, so the feed and the phone agree about
    which sessions can still have news. An id the store does not know is not live.
    """

    async def live(session_id: str) -> bool:
        try:
            key = SessionId.parse(session_id)
        except ValueError:
            return False
        record = await store.get(key)
        return record is not None and notifiable(record.state)

    return live


def telemetry_receiver(
    port: int,
    paths: ProductionPaths,
    store: SessionStore,
    readers: Mapping[ProfileId, ReadTelemetryEvent],
) -> TelemetryReceiver:
    """What hears the events of live sessions, and keeps the little they say beside the spool."""

    async def reader_for(session_id: str) -> ReadTelemetryEvent | None:
        try:
            record = await store.get(SessionId.parse(session_id))
        except ValueError:
            return None
        if record is None or not notifiable(record.state):
            return None
        return readers.get(record.profile_id)

    return TelemetryReceiver(
        port,
        key_path=paths.telemetry_key_path,
        port_path=paths.telemetry_port_path,
        reader_for=reader_for,
        heard=partial(
            take_events,
            FileTelemetryRecords(paths.activity_directory),
            FileCurrentSteps(paths.activity_directory),
        ),
    )


async def _watch_activity_periodically(composition: ServiceComposition, interval: float) -> None:
    # The roster first, not one interval later: the hooks trust whatever roster is on disk, and
    # one left by a long stop or a downgrade names sessions that ended and lacks any launched
    # since (DEC-126). Publishing is not polling, so the watcher's restart baseline is untouched.
    await _publish_hook_roster(composition)
    while True:
        watcher = composition.approval_watcher
        soon = watcher is not None and watcher.undecided()
        wait = min(interval, TITLE_DRAWN_SECONDS) if soon else interval
        try:
            await asyncio.wait_for(composition.activity_wake.wait(), timeout=wait)
        except TimeoutError:
            pass
        composition.activity_wake.clear()
        await _watch_activity_once(composition)


async def _follow_pauses(
    composition: ServiceComposition,
    activities: Sequence[AgentActivity],
    now: float | None = None,
    waiting: Collection[str] = frozenset(),
    later: Collection[str] = frozenset(),
) -> tuple[list[AgentActivity], tuple[str, ...]]:
    """This pass's activities, and the paused sessions whose waiting message is now due.

    A pause passes as it is: it is stored and told at once, and no time makes it a finish. Only
    two things finish a paused session. One is a later turn that ends with nothing running, an
    ordinary `COMPLETED`. The other is the end of the work itself (`ends_pause`), for an agent that
    does not wake: it passes while the pause stands, with the paused turn's words where it has none
    of its own, and is dropped when the session is not paused or a turn has started since. A turn
    that failed ends a pause the same way, as `INTERRUPTED` and without those words.

    An end that lists nothing is still no finish when other work ended during that turn: the agent
    wakes again at once. The pause then stands, and that wake's own end is judged in its turn.

    The waiting message is due after `_PAUSED_QUIET_SECONDS` in which the session did nothing else.
    A session in `waiting` is not quiet: a subagent's question outlives the main turn. The two
    minutes start again when it is answered. One in `later` still has activities to follow in this
    pass, so its message is not judged yet.
    """
    moment = time.monotonic() if now is None else now
    held = composition.paused_turns
    passing: list[AgentActivity] = []
    #: What this pass says of each session's pause, which the store does not hold yet.
    pauses: dict[str, AgentActivity | None] = {}
    for index, activity in enumerate(activities):
        session_id = activity.session_id
        if activity.kind is ActivityKind.COMPLETED and not activity.ends_pause:
            pause = (
                pauses[session_id]
                if session_id in pauses
                else await _stored_pause(composition, session_id)
            )
            if pause is not None and (
                any(_ends_later(each, activity) for each in activities[index + 1 :])
                or await _woken_again(composition, activity)
            ):
                held.pop(session_id, None)
                continue
        if activity.ends_pause:
            pause = (
                pauses[session_id]
                if session_id in pauses
                else await _stored_pause(composition, session_id)
            )
            if pause is None or _turn_started_since(composition, session_id, pause.observed_at):
                continue
            if activity.detail is None and activity.kind is ActivityKind.COMPLETED:
                activity = replace(activity, detail=pause.detail)
        if activity.kind is ActivityKind.PAUSED:
            held[session_id] = PausedTurn(activity.observed_at, moment)
            pauses[session_id] = activity
        elif activity.kind not in FEED_ONLY:
            held.pop(session_id, None)
            if activity.kind is not ActivityKind.NEEDS_ANSWER:
                pauses[session_id] = None
        passing.append(activity)
    due: list[str] = []
    for session_id, turn in list(held.items()):
        if _turn_started_since(composition, session_id, turn.observed_at):
            del held[session_id]
        elif session_id in later:
            continue
        elif session_id in waiting:
            turn.quiet_since = moment
        elif moment - turn.quiet_since >= _PAUSED_QUIET_SECONDS:
            del held[session_id]
            due.append(session_id)
    return passing, tuple(due)


def _ends_later(later: AgentActivity, activity: AgentActivity) -> bool:
    """Whether `later` is an end of a later turn of the same session."""
    return later.session_id == activity.session_id and (
        later.kind in (ActivityKind.PAUSED, ActivityKind.INTERRUPTED)
        or (later.kind is ActivityKind.COMPLETED and not later.ends_pause)
    )


async def _woken_again(composition: ServiceComposition, end: AgentActivity) -> bool:
    """Whether the agent started another turn by itself at this end of a paused session's turn.

    A turn that started later than a wake does is the owner's, and the finish before it is told."""
    markers = composition.turn_markers
    started = markers.started_at(end.session_id) if markers is not None else None
    if started is not None and started > end.observed_at:
        return (started - end.observed_at).total_seconds() < WAKE_FOLLOWS_SECONDS
    look = composition.wakes_unseen
    return look is not None and await look(end.session_id)


async def _settling_ends(composition: ServiceComposition, activity_directory: Path) -> list[str]:
    """The paused sessions whose newest report waits until a wake would have come after it.

    The reports stay on disk, and the next pass comes as soon as they can be judged. Never those of
    a session whose server is listened to: Codex does not wake by itself, and `CodexWatchPass.take`
    relies on their being read."""
    watch = composition.codex_watch
    left: list[str] = []
    try:
        for session in await asyncio.to_thread(settling, activity_directory):
            if watch is not None and watch.follows(session):
                continue
            if await _stored_pause(composition, session) is not None:
                left.append(session)
    except Exception:
        _LOG.exception("could not tell which turn ends are too young; they are read now")
        return []
    if left:
        asyncio.get_running_loop().call_later(WAKE_FOLLOWS_SECONDS, composition.activity_wake.set)
    return left


async def _stored_pause(composition: ServiceComposition, session_id: str) -> AgentActivity | None:
    store = composition.activity_store
    return None if store is None else await store.standing_pause(session_id)


def _turn_started_since(composition: ServiceComposition, session_id: str, moment: datetime) -> bool:
    markers = composition.turn_markers
    started = markers.started_at(session_id) if markers is not None else None
    return started is not None and started > moment


async def _publish_hook_roster(composition: ServiceComposition) -> None:
    """Rewrite the hook rosters from the store -- guarded: a roster that cannot be written costs
    hooks, never the activity pass."""
    if composition.hook_roster is None:
        return
    try:
        await composition.hook_roster()
    except Exception:
        _LOG.exception("publishing the hook roster failed")


async def _watch_activity_once(composition: ServiceComposition) -> None:
    """One pass over both activity sources, delivered — and never raising.

    This loop runs beside the one that serves the owner, so a failure anywhere in it is logged
    and costs one pass. The two sources are gathered into one list on purpose: they answer the
    same question about different profiles, and an observation is owed the same weight
    regardless of which of them noticed.

    Gathering them is also what lets the notifier group by session across both. Codex is a
    hybrid source: a permission the provider reported in this same pass wins over the title
    edge, so the sources can meet in a pass without producing a fact and a guess about the same
    wait. One `deliver` call per source looks equivalent but quietly reintroduces two messages
    per session per pass.

    **Each source is guarded separately, and that is not tidiness.** `poll()` commits its own
    edge state as a side effect of deciding a marker just appeared -- it records the marker as
    seen before the activity reaches anyone, and re-arms only when the title clears again.
    Under one shared `try`, a drain that raised after a successful poll discarded that already
    committed observation, and that approval was then never reportable at all. The failure is
    invisible: nothing is lost that anything counts, and the owner simply never hears about an
    agent waiting on them.

    `deliver` is called even when both sources yielded nothing, because it also drains the
    retry queue an earlier pass may have left behind; returning early on an empty list would
    strand a backlog for as long as nothing new happened.

    The drain is a synchronous directory walk that unlinks what it reads, so it goes to a
    thread: this coroutine shares its event loop with Telegram long-polling and pane captures,
    and a spool with a backlog would otherwise stall both.
    """
    # Before the drain, so a session that ended since the last pass names nobody from here on.
    await _publish_hook_roster(composition)
    activities: list[AgentActivity] = []
    watch = composition.codex_watch
    heard: Heard = ()
    if watch is not None:
        # Before the drain: the hook's report of a request is on disk before the request is heard.
        try:
            heard = watch.take()
        except Exception:
            _LOG.exception("reading what a session's server told failed")
    if composition.activity_directory is not None:
        try:
            activities.extend(
                await asyncio.to_thread(
                    drain_activity,
                    composition.activity_directory,
                    await _settling_ends(composition, composition.activity_directory),
                )
            )
        except Exception:
            _LOG.exception("draining the activity spool failed")
    to_look_at: list[AgentActivity] = []
    if composition.self_answered_asks is not None:
        activities, to_look_at = await composition.self_answered_asks.apart(activities)
    if watch is not None:
        try:
            activities = await watch.told_once(heard, activities)
        except Exception:
            _LOG.exception("telling what a session's server told failed")
    asks: tuple[AgentActivity, ...] = ()
    if composition.approval_watcher is not None:
        try:
            reported_needs_answer_session_ids = tuple(
                dict.fromkeys(
                    activity.session_id
                    for activity in activities
                    if activity.confidence is ActivityConfidence.REPORTED
                    and activity.kind is ActivityKind.NEEDS_ANSWER
                )
            )
            composition.approval_watcher.mark_needs_answer_reported(
                reported_needs_answer_session_ids
            )
            if watch is not None:
                composition.approval_watcher.mark_wait_told(watch.asked(heard))
            asks = await composition.approval_watcher.poll()
        except Exception:
            _LOG.exception("the approval watch failed")
    if watch is not None:
        try:
            asks = tuple(await watch.unexplained(asks))
        except Exception:
            _LOG.exception("could not tell a title's wait from one its server names; it is told")
    due: tuple[str, ...] = ()
    waiting: Collection[str] = ()
    try:
        if composition.approval_watcher is not None:
            waiting = composition.approval_watcher.waiting()
        activities, due = await _follow_pauses(
            composition,
            activities,
            waiting=waiting,
            later={activity.session_id for activity in to_look_at},
        )
    except Exception:
        _LOG.exception("following paused turns failed; they are delivered as they arrived")
    activities.extend(asks)
    if composition.limit_evidence is not None:
        try:
            await composition.limit_evidence()
        except Exception:
            _LOG.exception("keeping the screen of a usage limit failed")
    if composition.limit_screen_watcher is not None:
        try:
            activities.extend(await composition.limit_screen_watcher.poll())
        except Exception:
            _LOG.exception("the limit-screen watch failed")
    await _record_and_tell(composition, activities, due)
    if composition.self_answered_asks is None:
        return
    # Last, for the look waits: what it is not about is recorded and told by now, so a service
    # stopped here loses only what these sessions reported. With nothing to look at it may still
    # find a question that waited behind another.
    activities, due = await composition.self_answered_asks.dropped(to_look_at), ()
    if not activities and not to_look_at:
        return
    try:
        activities, due = await _follow_pauses(composition, activities, waiting=waiting)
    except Exception:
        _LOG.exception("following paused turns failed; they are delivered as they arrived")
    await _record_and_tell(composition, activities, due)


async def _record_and_tell(
    composition: ServiceComposition, activities: list[AgentActivity], due: Sequence[str]
) -> None:
    """Record these activities, deliver them, and send on the messages that waited for them."""
    if composition.limit_classifier is not None:
        try:
            activities = await asyncio.wait_for(
                composition.limit_classifier.classified(activities),
                timeout=_CLASSIFY_TIMEOUT_SECONDS,
            )
        except Exception:
            _LOG.exception("classifying limit stops failed; they are delivered as they arrived")
    if composition.activity_store is not None:
        for activity in activities:
            if composition.live_session is not None:
                try:
                    if not await composition.live_session(activity.session_id):
                        continue
                except Exception:
                    _LOG.exception("could not tell whether a session is live; recording anyway")
            try:
                await composition.activity_store.append(activity)
            except Exception:
                _LOG.exception("recording an activity observation failed; delivery continues")
    try:
        await composition.channels.deliver([a for a in activities if a.kind not in FEED_ONLY])
    except Exception:
        _LOG.exception("delivering activity notifications failed")
    await _retry_waiting_messages(composition, activities, due)


async def _retry_waiting_messages(
    composition: ServiceComposition, activities: list[AgentActivity], due: Sequence[str] = ()
) -> None:
    """Deliver each finished session's waiting message, then drop those of ended sessions.

    A COMPLETED activity retries -- the one "finished" event (Claude and Codex `Stop`, OpenCode
    `session.idle`, Grok `Stop`, Pi `agent_settled`) -- and so does a pause that stayed quiet
    (`due`); a session waiting on an answer is exactly the one not to type into.
    The relay checks the pane again before typing (DEC-099), so a retry that finds it still busy
    leaves the message waiting for the next one. Guarded per session, like every step here: one
    failure costs that session one pass.
    """
    relay = composition.prompt_relay
    if relay is None:
        return
    await _flush_channels(composition)
    finished = dict.fromkeys(
        (*(one.session_id for one in activities if one.kind is ActivityKind.COMPLETED), *due)
    )
    for session_id in finished:
        # Asked before the retry, so a retry that raises can be judged against it: most finished
        # sessions have nothing waiting, and a raise there is no drop.
        try:
            waited = relay.pending(SessionId.parse(session_id)) is not None
        except Exception:
            waited = False
        try:
            result = await relay.retry(SessionId.parse(session_id))
        except Exception:
            _LOG.exception("delivering a waiting message to %s failed", session_id)
            if waited:
                await _announce_if_dropped(composition, session_id)
            continue
        if result is not None and result.outcome is RelayOutcome.QUEUED:
            composition.relay_rechecks[session_id] = time.monotonic()
        if result is not None:
            await _announce_relayed(composition, session_id, result)
    try:
        await relay.sweep()
    except Exception:
        _LOG.exception("sweeping waiting messages failed")


async def _announce_if_dropped(composition: ServiceComposition, session_id: str) -> None:
    """After a retry that raised, tell the owner if their message is gone (BL-107).

    Called only for a session that had a message waiting before the retry. `PromptRelay.retry`
    settles a message it may have typed before re-raising, so the message is gone and nobody
    was told. A retry that raised before it claimed anything leaves the message waiting, and
    that is not news. So the queue is asked, not the exception: only a message no longer
    pending is reported, as one that may have been typed.
    """
    relay = composition.prompt_relay
    if relay is None:
        return
    try:
        if relay.pending(SessionId.parse(session_id)) is not None:
            return
        await composition.channels.notice(
            RelayNotice(session_id, RelayResult(RelayOutcome.REFUSED))
        )
    except Exception:
        _LOG.exception("reporting a dropped waiting message for %s failed", session_id)


async def _announce_relayed(
    composition: ServiceComposition, session_id: str, result: RelayResult
) -> None:
    """Tell the owner's channels what became of a waiting message -- never raising."""
    try:
        await composition.channels.notice(RelayNotice(session_id, result))
    except Exception:
        _LOG.exception("announcing a waiting message's delivery failed")


async def _check_waiting_turns_periodically(
    composition: ServiceComposition, interval: float
) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await _check_waiting_turns_once(composition)
        except Exception:
            _LOG.exception("the waiting-message fast check failed")


async def _check_waiting_turns_once(
    composition: ServiceComposition, now: float | None = None
) -> None:
    """Retry the waiting message of each marked or just-finished session (BL-108, DEC-104).

    A marked session's turn may have ended with no hook: the retry's own capture, under the key
    lock, reads the marker and the screen, and types only on an idle composer with the turn
    shown over. A session with no marker is left for its "finished" event, because the screen
    alone reads Claude's streaming answer as idle. A just-finished one is retried until its
    screen catches up with its Stop. A result that is still QUEUED is said to nobody: the owner
    was told it was queued, and a tick that changes nothing must not message them again.

    A helper's waiting question is acknowledged here first and its activity pass woken once, so
    it reaches the notice without waiting for the long activity interval (BL-181).

    An unmarked session with a message waiting and a spool file of its own wakes the activity
    pass instead of retrying here (BL-185): its "finished" event has arrived and is waiting to
    be drained, and that pass is the one place it may be acted on. Its file name is remembered
    so a record that stays unread wakes the pass once, not on every tick.
    """
    await _acknowledge_helper_asks_once(composition)
    relay = composition.prompt_relay
    if relay is None:
        return
    moment = time.monotonic() if now is None else now
    rechecks = composition.relay_rechecks
    for session_id, since in list(rechecks.items()):
        if moment - since > _JUST_FINISHED_SECONDS:
            del rechecks[session_id]
    marked = composition.turn_markers.sessions() if composition.turn_markers is not None else ()
    # A snapshot of both, deliberately: the loop pops from `rechecks` as it goes.
    for session_id in dict.fromkeys((*marked, *rechecks)):
        try:
            session = SessionId.parse(session_id)
        except ValueError:
            continue
        try:
            if relay.pending(session) is None:
                rechecks.pop(session_id, None)
                continue
            result = await relay.retry(session)
        except Exception:
            _LOG.exception("re-checking a waiting message for %s failed", session_id)
            await _announce_if_dropped(composition, session_id)
            continue
        if result is not None and result.reason is PromptReason.PRESET_PENDING:
            # No "finished" event follows the preset's return, so it is looked for until it is
            # back or has failed.
            rechecks[session_id] = moment
        if result is None or result.outcome is RelayOutcome.QUEUED:
            continue
        rechecks.pop(session_id, None)
        await _announce_relayed(composition, session_id, result)
    await _wake_activity_for_waiting_sessions(composition, relay, set(marked))


async def _acknowledge_helper_asks_periodically(
    composition: ServiceComposition, interval: float
) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await _acknowledge_helper_asks_once(composition)
        except Exception:
            _LOG.exception("acknowledging helper asks failed")


async def _acknowledge_helper_asks_once(composition: ServiceComposition) -> None:
    """Acknowledge each live helper's ask and wake the activity pass once for it (BL-181).

    One that no channel can show whole is not acknowledged, so that the pane asks; the owner is
    told of it all the same.

    A wake is remembered by the ask file's name and the ask's own token: a helper asking again
    under the same asker name writes the same file name with a new token, and that new question
    wakes the pass again.
    """
    spool = getattr(composition, "activity_directory", None)
    if spool is None:
        return
    try:
        asks = acknowledge_helper_asks(
            spool,
            lambda tool, text: composition.channels.can_answer(
                PendingPermission("", tool, text, asker="a helper")
            ),
        )
    except Exception:
        _LOG.exception("acknowledging helper asks failed")
        return
    wake = getattr(composition, "activity_wake", None)
    woken = getattr(composition, "helper_ask_wakes", None)
    if wake is None or woken is None:
        return
    live: dict[str, str] = {}
    for path in asks:
        asked = waiting_ask(path)
        if asked is None:
            continue
        try:
            live[str(path.relative_to(spool))] = asked[0]
        except ValueError:
            continue
    for name in [name for name in woken if name not in live]:
        del woken[name]
    for name, token in live.items():
        if woken.get(name) == token:
            continue
        woken[name] = token
        wake.set()


async def _wake_activity_for_waiting_sessions(
    composition: ServiceComposition,
    relay: MessageRelay,
    marked: set[str],
) -> None:
    """Wake the activity pass for each unmarked session with a waiting message and a spool file.

    Only a session's own file counts: another session's record cannot be its "finished" event.
    """
    spool = getattr(composition, "activity_directory", None)
    wake = getattr(composition, "activity_wake", None)
    woken = getattr(composition, "activity_wakes", None)
    if spool is None or wake is None or woken is None:
        return
    try:
        waiting = relay.waiting_sessions()
    except Exception:
        _LOG.exception("reading waiting sessions for the activity wake failed")
        return
    for name in [name for name in woken if not (spool / name).exists()]:
        woken.discard(name)
    for session in waiting:
        key = str(session)
        if key in marked:
            continue
        try:
            files = sorted(spool.glob(f"{key}-*.json"))
        except OSError:
            continue
        fresh = [path.name for path in files if path.name not in woken]
        if fresh:
            woken.update(fresh)
            wake.set()


async def _restart_snapshot(composition: ServiceComposition) -> RestartSnapshot | None:
    if composition.restart_resume is None:
        return None
    try:
        return await composition.restart_resume.snapshot()
    except Exception:
        _LOG.exception("the restart snapshot could not be taken")
        return None


async def _resume_after_restart(
    composition: ServiceComposition, snapshot: RestartSnapshot | None
) -> None:
    """Run the restart resume pass once, if the switch is on, and tell the owner -- never raising.

    With the switch off the snapshot is discarded and nothing is written."""
    restart = composition.restart_resume
    if restart is None or snapshot is None:
        return
    try:
        if not await restart.enabled():
            return
    except Exception:
        _LOG.exception("the restart resume switch could not be read; nothing is resumed")
        return
    try:
        holder = restart.exclusive()
        mine = holder.__enter__()
    except Exception:
        _LOG.exception("the restart resume lock could not be taken; nothing is resumed")
        return
    try:
        if not mine:
            _LOG.warning("another serve holds the restart resume pass; this one resumes nothing")
            return
        await _resume_held(restart, snapshot)
    finally:
        holder.__exit__(None, None, None)


async def _resume_held(restart: RestartResume, snapshot: RestartSnapshot) -> None:
    unchecked = 0
    reports: tuple[ResumeReport, ...] = ()
    if snapshot.server_known:
        try:
            reports = await restart.resume.run(snapshot)
        except Exception:
            # Every decision was written before the first launch; the next start resumes from
            # there -- and keeps the marks it will need, so the sweep is skipped.
            _LOG.exception("the restart resume pass failed")
            return
    else:
        unchecked = sum(
            1
            for session in snapshot.sessions
            if may_be_interrupted(session.record, snapshot.conversation_marks)
            and not session.pane_listed
        )
    try:
        await restart.forget_marks()
    except Exception:
        _LOG.exception("the conversation marks could not be swept")
    if restart.notify is not None and (reports or unchecked):
        try:
            await restart.notify(reports, unchecked)
        except Exception:
            _LOG.exception("the restart notice could not be handed on")


async def _flush_restart_notice(composition: ServiceComposition, pass_: asyncio.Task) -> None:
    """Flush the channels every second while the restart pass runs, and after it while any
    channel still holds a notice that gives up on its own (`OwnerChannel.holding`).

    The notice is handed over while a channel may not be attached yet (the bot attaches moments
    after the pass starts), or while a flood hold is in force, so the channels hold it. Done
    once the pass has returned and nothing is held."""
    while not pass_.done() or composition.channels.holding():
        await asyncio.sleep(_RESTART_NOTICE_POLL_SECONDS)
        await _flush_channels(composition)


async def _reconcile_periodically(composition: ServiceComposition, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        await _reconcile_quietly(composition)


async def _reconcile_quietly(composition: ServiceComposition) -> None:
    live: set[SessionId] | None = None
    try:
        observations = await composition.terminal.managed_observations()
        await composition.reconciler.reconcile(observations)
        live = {observation.session_id for observation in observations if observation.live}
    except Exception:
        _LOG.exception("reconciliation pass failed")
        # `live` stays None: a failed inventory is not an empty one, and the sweep below must
        # not read it as "every server is an orphan".
    # A server whose session is gone out of band -- a crash, a failed stop -- is stopped here,
    # after the pass that decides which sessions are live. Read from the same observations,
    # and after them: a launch's own server starts before its pane exists, and only the grace
    # period inside the sweep tells those apart.
    try:
        await composition.terminal.sweep_servers(live)
    except Exception:
        _LOG.exception("sweeping the agent servers failed")
    await _forget_usage_records(composition)


async def _forget_usage_records(composition: ServiceComposition) -> None:
    """After a pass that may have ended sessions, drop their per-session usage records.

    DEC-146: the status-line hop's context record goes with its session. Reached through the
    backend's declared field, as `_close_usage_readers` is, and never raises into the loop.
    """
    backend = composition.backend
    if backend is None:
        return
    forget = backend.forget_usage_records
    if forget is None:
        return
    try:
        await forget()
    except Exception:
        _LOG.exception("the ended sessions' usage records could not be swept")


@dataclass(frozen=True, slots=True)
class EngineParts:
    """What a channel builder may read: the engine's one build of each, shared (ARCH-08)."""

    config: AppConfig
    paths: ProductionPaths
    descriptors: Sequence[ProviderDescriptor]
    backend: Backend
    terminal: TmuxTerminal
    store: SQLiteSessionStore
    relay: PromptRelay
    connection: sqlite3.Connection
    ui_connection: sqlite3.Connection


async def _no_limits() -> tuple[AgentLimits, ...]:
    """The limits read of a backend that has none: every stop lifts on its schedule alone."""
    return ()


def compose_service(
    config,
    connection,
    paths: ProductionPaths,
    *,
    ui_connection,
    channels: Sequence[Callable[[EngineParts], OwnerChannel]],
) -> ServiceComposition:
    """Compose `serve`: the engine's parts, every owner channel built from them, every pass.

    `connection` is the domain store — sessions, their events, their activity, and the
    idempotency claims that cross processes. `ui_connection` is what the channels write about
    themselves: callback tokens, the live view's anchor, standing and trust notifications, and
    the relay's queue (DEC-090).

    They are separate because `StoreWatch` fingerprints a file. While the bot's stores held the
    domain connection, minting a keyboard changed the watched bytes, the watcher published a
    change, and the open sessions page redrew — republishing its own change about thirty times a
    minute until Telegram flood-banned the bot. Keyword-only and required, because a default
    here would silently restore exactly that.

    Each builder in `channels` is handed the same `EngineParts` (one `Backend`, DEC-046) and
    returns its channel. The engine imports no frontend (ARCH-08): a channel is wired here by
    the caller's builder, never named by this module.
    """
    builders = tuple(channels)
    projects = ProjectCatalogueProvider(config.registry_path)
    # **One build of the descriptors for this whole composition**, with the owner's stated
    # ceiling, threaded into everything that folds them. Built here rather than left to each
    # caller because a descriptor constructs its vertical's collaborators — Claude's usage
    # reader among them — so three unthreaded folds meant three throwaway readers carrying this
    # project's assumed context window instead of the owner's number (DEC-061). `compose_backend`
    # makes the same build for the same reason; the gate evaluator found that fixing it there
    # left both production paths untouched, because each hands `compose_backend` a runtime it
    # had already built.
    descriptors = provider_descriptors(
        claude_context_window=(
            config.claude_context_window if config.claude_context_window_stated else None
        ),
        claude_context_window_stated=config.claude_context_window_stated,
        claude_limits_path=paths.claude_limits_path,
        claude_context_directory=paths.claude_context_directory,
        # The file the config was loaded from, not `paths.config_path`: `--config` can name
        # another, and the switch must be read back from the one the owner is editing.
        limits_switch_for=limits_switch_from_config(config.path or paths.config_path),
        claude_home=paths.home,
        # The Cursor CLI's own login, read only when the owner switched Cursor's limits on.
        cursor_home=paths.home,
        opencode_home=paths.home,
        pi_home=paths.home,
        activity_directory=paths.activity_directory,
        agy_home=paths.home,
    )
    # One git boundary and one set of worktree rows for this process (DEC-046), handed to
    # `compose_backend` so every later reader in this process gets this pair, not its own.
    # Built before the runtime because the terminal asks it where each pane starts.
    worktrees = worktree_parts(connection)
    runtime = _local_runtime(
        config,
        paths,
        projects.paths,
        descriptors,
        folder_for=SessionFolders(projects.paths, worktrees.store, worktrees.folders).folder_for,
        # The service manages the production server whatever `$TMUX` it inherited (DEC-144).
        socket_name=SOCKET_NAME,
        generation_of=SQLiteCliGenerations(connection).generation_of,
    )
    terminal = runtime.terminal
    store = SQLiteSessionStore(connection)
    # One lock map, shared by the two objects that write session state. See the note on the
    # ReconciliationService below: this single binding is the fix, and two instances here
    # would look identical and repair nothing.
    locks = SessionLocks()
    # **The bot arranges the console too, for one operation only: stepping it aside before a
    # stop destroys a pane.** Without this the owner stopping a displayed session from their
    # phone left the agent's pane to be killed *inside* the console window, so the console sat
    # a pane short — sessions and feed stretched across the whole width — until its next
    # reload put the projects surface back, up to ten seconds later.
    #
    # This is the half of DEC-005 that is answered rather than accepted. Its premise was one
    # writer over the panes by construction, and what made a second one safe is
    # `console_lock`: both composers are built by `_console_composer`, so both name the same
    # lock file, and neither decides from a reading the other is about to invalidate. The bot
    # never *builds* a console — nothing here calls `ensure` — and `hide` degrades to nothing
    # on a host with no console at all, which is every host that has not run `remote-agents`.
    console = _console_composer(runtime.gateway, paths.home)
    # The one backend this process hands its channels (ARCH-B1, DEC-046). `locks` and the console
    # hide are the service's own wiring and go in here; the reconciler and approval watcher
    # below are not the frontend's to drive and stay outside it (ARCH-B3).
    # Each channel builder checks the capabilities its own frontend claims against it.
    backend = compose_backend(
        config,
        connection,
        paths,
        projects=projects,
        runtime=runtime,
        # The same store the reconciler and approval watcher below are given. Inert today --
        # SQLiteSessionStore holds only its connection -- but two instances where there was one
        # stops being inert the moment it gains a cache or a statement pool, and this
        # composition is the one place all three consumers are meant to agree.
        store=store,
        locks=locks,
        hide_in_console=console.hide,
        worktrees=worktrees,
    )
    # Every message this service sends, the owner's and its own, goes through this one chooser.
    delivery = backend.message_delivery
    finishing = profiles_with_finished_events(descriptors)
    busy_outside_a_turn = profiles_busy_outside_a_turn(descriptors)
    # The markers the agents' hooks write into the spool (BL-108, DEC-104): the relay's sweep
    # ends those of sessions that are gone, and the service's fast check reads which to re-check.
    turn_markers = FileTurnMarkers(paths.activity_directory)
    ask_notes = FileAskNotes(paths.activity_directory)
    relay = PromptRelay(
        terminal,
        SQLiteQueuedPromptStore(ui_connection),
        store,
        # Asked per message: with none of our hooks in its settings an agent reports no "finished".
        queues_for=lambda profile: (
            str(profile) in finishing and not hooks_missing(str(profile), paths.home, descriptors)
        ),
        busy_outside_a_turn=lambda profile: str(profile) in busy_outside_a_turn,
        turn_markers=turn_markers,
        stuck=backend.pane_reconnect.stale,
        delivery=delivery,
        turn_running=None if backend.sessions is None else backend.sessions.working,
    )
    parts = EngineParts(
        config=config,
        paths=paths,
        descriptors=descriptors,
        backend=backend,
        terminal=terminal,
        store=store,
        relay=relay,
        connection=connection,
        ui_connection=ui_connection,
    )
    # The owner's channels (ARCH-08), each built from the parts above by its own builder: every
    # pass below tells them its news through `notice`, and the serve loop resends what they
    # hold through `flush`.
    channels = OwnerChannels(tuple(build(parts) for build in builders))
    limit_stops = SQLiteLimitStopStore(connection)
    # Beside the rollover pass that waits on it. Runs whether or not rollover is switched on: a
    # handoff the owner asks for by hand needs the binding as much.
    thread_binder = build_thread_binder(
        connection=connection,
        store=store,
        terminal=terminal,
        descriptors=descriptors,
        activity_directory=paths.activity_directory,
        notify=lambda record: channels.notice(BindingNotice(record)),
        turn_running=None if backend.sessions is None else backend.sessions.working,
    )
    session_folders = SessionFolders(projects.paths, worktrees.store, worktrees.folders)
    conversation_prover = build_conversation_prover(
        thread_binder,
        connection=connection,
        store=store,
        terminal=terminal,
        descriptors=descriptors,
        activity_directory=paths.activity_directory,
        folder_for=session_folders.folder_for,
        notify=lambda record: channels.notice(BindingNotice(record)),
    )
    # Beside the binder it follows: a preset is applied to a thread the binder has named, and
    # automatic work waits on both.
    defaults_config = config.path or paths.config_path
    after_launch = {
        descriptor.profile_id: descriptor.model_defaults
        for descriptor in descriptors
        if descriptor.model_defaults is not None
        and descriptor.model_defaults.way is ModelDefaultWay.AFTER_LAUNCH
    }

    async def stored_model_default(profile_id: ProfileId) -> ModelDefault | None:
        declaration = after_launch.get(profile_id)
        if declaration is None:
            return None
        model, effort = await asyncio.to_thread(
            read_model_default, defaults_config, str(profile_id)
        )
        return model_default(declaration, model, effort)

    control_map = profile_controls(
        runtime.servers,
        runtime.executables,
        runtime.versions,
        paths.state_directory,
        runtime.environment,
        paths.home,
        paths.activity_directory,
        descriptors=descriptors,
    )
    session_model_appliers = {
        str(profile_id): control
        for profile_id, control in control_map.items()
        if hasattr(control, "set_model_default")
    }
    relay_rechecks: dict[str, float] = {}

    def mode_change_over(session_id: SessionId) -> None:
        # A message that waited for the change goes out on the relay's next fast check.
        relay_rechecks[str(session_id)] = time.monotonic()

    permission_apply = build_permission_apply_pass(
        connection=connection,
        store=store,
        descriptors=descriptors,
        activity_directory=paths.activity_directory,
        binder=thread_binder,
        notify=lambda record, reason: channels.notice(PermissionNotice(record, reason)),
        live_appliers=(
            {}
            if backend.permission_presets is None
            else {
                str(profile_id): applier
                for profile_id, applier in (
                    backend.permission_presets.live_permission_appliers.items()
                )
            }
        ),
        model_defaults=stored_model_default,
        session_model_appliers=session_model_appliers,
        mode_changes=FileModeChanges(paths.mode_change_directory),
        mode_change_over=mode_change_over,
    )
    # The fire pass (DEC-114): launches through the one session use case, types through the
    # terminal's guarded send, and tells the owner through the channels. Wired only where the
    # backend manages schedules, which `compose_backend` always does in production.
    schedule_pass = (
        None
        if backend.schedules is None or backend.sessions is None
        else SchedulePass(
            SQLiteScheduleStore(connection),
            launch=backend.sessions.launch,
            # Typed only while its server says no turn runs (BL-166).
            send=guarded_send(delivery.send, backend.sessions.working, terminal.pane_idle),
            # Before its prompt: a first turn running for minutes could not be bound until it
            # ended, and a handoff inside that turn would refuse. And its permissions first:
            # the prompt is not typed into a session running on its provider's default (OD-2).
            ready=lambda session_id, profile_id: permission_apply.wait_ready(
                session_id, profile_id, tell=True
            ),
            limit_stopped=limit_stopped_in(store, limit_stops),
            working=still_working_in(store, turn_markers),
            notify=channels.notice,
            zone=host_zone,
        )
    )
    activity_wake = asyncio.Event()
    return ServiceComposition(
        channels,
        terminal,
        # Readiness is wired in deliberately: without it, reconciliation promotes any
        # FAILED session with a live pane to RUNNING, including one stopped dead on a
        # trust dialog it cannot answer. Observed in the wild 2026-08-14.
        #
        # The locks are shared with the SessionService above, and that sharing is the whole
        # fix for the InvalidTransition crashes: the reconciler runs on a timer beside the
        # service and writes `record_event` directly, so without a lock in common it would
        # overwrite the state of a session whose graceful stop is between its own two writes.
        # Constructing two SessionLocks here would type-check, run, and fix nothing.
        ReconciliationService(
            store,
            confirm_ready=terminal.confirm_ready,
            locks=locks,
            # A live `cursor-agent` pane with no generation yet is read after a restart.
            after_pass=generation_binder(connection, terminal, program_table(descriptors)).recover,
        ),
        # The profiles whose licence declares a pane-title watch beside the hook (DEC-063).
        CodexApprovalWatcher(
            store,
            terminal.pane_title,
            watched_profiles=profiles_watched_by_title(descriptors),
            # And those whose hook notes the calls it may ask about, read off the pane as well.
            noted=NotedAsks(
                ask_cards(descriptors),
                ask_notes.latest,
                terminal.styled_screen,
                ask_notes.sweep,
            ),
        ),
        paths.activity_directory,
        SQLiteActivityStore(connection),
        prompt_relay=relay,
        drain=locks.drain,
        turn_markers=turn_markers,
        activity_wake=activity_wake,
        codex_watch=CodexWatchPass(
            store,
            thread_watches(
                ThreadWatchContext(
                    build_routed_conversation(store, paths.activity_directory, connection)
                ),
                descriptors,
            ),
            FileFinishedTurns(paths.activity_directory).first,
            activity_wake.set,
            FileCurrentSteps(paths.activity_directory),
        ),
        telemetry=(
            None
            if config.telemetry_port is None
            else telemetry_receiver(
                config.telemetry_port, paths, store, telemetry_readers(descriptors)
            )
        ),
        hook_roster=backend.sessions.announce_sessions,
        live_session=live_session_check(store),
        wakes_unseen=UnseenWakes(store, profiles_waking_unseen(descriptors), terminal.shows_a_turn),
        self_answered_asks=SelfAnsweredAsks(
            store,
            profiles_answering_their_own_asks(descriptors),
            terminal.asks_nothing,
            cards=standing_cards(descriptors),
            screen=terminal.screen,
        ),
        # The limits read both surfaces share, and each vertical's own limit sentence: a limit
        # stop is given the window that stopped it before it is recorded or delivered.
        limit_classifier=(
            None
            if backend.limits is None
            else LimitStopClassifier(store, backend.limits, profile_limit_screens(descriptors))
        ),
        limit_evidence=partial(
            add_screens, FileEvidence(paths.activity_directory), terminal.limit_evidence_screen
        ),
        # Codex reports no limit event, so its stop is read off the pane.
        limit_screen_watcher=LimitScreenWatcher(
            store,
            terminal.capture,
            profile_limit_screens(descriptors),
            reported=profile_reported_kinds(descriptors),
            # A stop already up at the first pass after a restart is reported when the record
            # has not seen it: its newest recorded stop says something else.
            history=SQLiteActivityStore(connection),
        ),
        # A stop whose limit lifted has its line retired from the channels' messages, once. The same
        # shared limits read as the classifier; without one, stops lift on their schedule only.
        limit_lift_watcher=LimitLiftWatcher(
            store,
            limit_stops,
            backend.limits if backend.limits is not None else _no_limits,
            lambda stop: channels.retire_line(
                str(stop.session_id), ActivityKind.LIMIT_REACHED, observed_at=stop.stopped_at
            ),
            # And, with the Settings switch on (its default), one nudge typed into the lifted
            # session through the terminal's guarded send -- never the owner's relay queue.
            resume=LimitResume(
                send=guarded_send(
                    delivery.send,
                    None if backend.sessions is None else backend.sessions.working,
                    terminal.pane_idle,
                ),
                # A daemon that restarted while the session sat stopped has forgotten its
                # preset; it is applied again before the session is told to carry on.
                ready=permission_apply.wait_ready,
                enabled=_resume_switch(
                    backend.resume_after_limit, config.path or paths.config_path
                ),
                settled=lambda stop: channels.line_settled(
                    str(stop.session_id), ActivityKind.LIMIT_REACHED, observed_at=stop.stopped_at
                ),
                amend=lambda stop, reason: channels.retire_line(
                    str(stop.session_id),
                    ActivityKind.LIMIT_REACHED,
                    observed_at=stop.stopped_at,
                    note=reason,
                ),
            ),
            # A stop that keeps the owner's draft is retired at its lift, never nudged. No
            # profile declares one now (BL-112).
            retire_only=profiles_keeping_a_draft(descriptors),
            # A successor its rollover types to again after the lift gets no "carry on".
            resumed_elsewhere=resumed_by_its_rollover(
                SQLiteRolloverStore(connection),
                _rollover_switch(config.path or paths.config_path),
            ),
        ),
        schedule_pass=schedule_pass,
        # The same outcome rows the lift watcher writes, pruned daily by the service (BL-111).
        limit_stop_outcomes=limit_stops,
        # The rollover pass (DEC-115), built beside the loop that runs it. Wired only where the
        # backend has sessions, the switch and the rollover rows, which production always does;
        # the switch, read afresh each pass, keeps workflow rollovers idle until the owner turns
        # it on. A note rollover is walked whatever it says: the owner's press asked for it.
        thread_binder=thread_binder,
        conversation_prover=conversation_prover,
        # The screen check (2026-12-06): each new agent version is started in a throwaway home
        # with no login and its screens read; the alert is the bot's own notice.
        opencode_containment=opencode_server_containment(paths.home, paths.state_directory),
        screen_check_pass=ScreenCheckPass(
            descriptors=descriptors,
            installed=partial(
                installed_agents,
                lambda executable: _resolve_profile_executable(executable, paths.home),
            ),
            checker=TmuxScreenChecker(paths.state_directory / "screen-checks"),
            ledger=JsonScreenCheckLedger(paths.state_directory / "screen-checks.json"),
            own_version=__version__,
            notify=channels.notice,
            resolve=lambda profile: channels.notice(ScreenCheckResolved(profile)),
        ),
        permission_apply=permission_apply,
        relay_rechecks=relay_rechecks,
        rollover_pass=(
            None
            if backend.sessions is None
            or backend.auto_rollover is None
            or backend.rollovers is None
            else build_rollover_pass(
                connection=connection,
                sessions=backend.sessions,
                terminal=terminal,
                binder=thread_binder,
                ready=permission_apply.wait_ready,
                enabled=_rollover_switch(config.path or paths.config_path),
                project_paths=projects.paths,
                adopt_templates=adopt_templates(descriptors),
                note_rollable=profiles_that_roll_over_with_a_note(descriptors),
                notify=channels.notice,
                # The same gate `drain` shuts (DEC-046), held across each persist-and-act.
                operation=locks.operation,
                worktrees=worktrees.store,
                folders=worktrees.folders,
                # What `remote-agents session-id` recorded, by the same rule it wrote with.
                reported=FileReportedRoots(paths.activity_directory, accept=acceptable_root),
                refresh_projects=projects.add_new_projects,
                store=store,
                delivery=delivery,
                # A spent usage limit holds the launch and the adoption wait until it lifts
                # (R7): the shared limits read, and each session's undecided limit stop.
                limit_reset=limit_reset_reader(
                    rollover_limits(descriptors, backend.account_limits), limit_stops
                ),
                # A hold ends ahead of its reset only on the lift pass's own verdict (DEC-118).
                limit_lifted_at=limit_stops.last_lifted_at,
            )
        ),
        # The worktree cleanup (BL-116), here and nowhere else: `serve` alone removes folders,
        # through the same git boundary and rows the launches use, inside the gate `drain`
        # shuts (DEC-046).
        worktree_cleanup=build_worktree_cleanup(
            connection=connection,
            git=worktrees.git,
            worktrees=worktrees.store,
            sessions=store,
            project_paths=projects.paths,
            operation=locks.operation,
        ),
        # The restart resume pass (DEC-127), run once by `serve` as a task beside polling: it
        # reads what a lost tmux server interrupted before the first reconcile ends it, resumes
        # through the one session use case, and nudges through the terminal's guarded send.
        restart_resume=(
            None
            if backend.sessions is None or backend.conversations is None
            else build_restart_resume(
                delivery=delivery,
                store=store,
                terminal=terminal,
                turn_markers=turn_markers,
                conversation_marks=FileConversationMarks(paths.activity_directory),
                started_marks=FileStartedMarks(paths.activity_directory),
                bindings=FileThreadBindings(paths.activity_directory),
                bound_by_thread=profiles_bound_by_thread(descriptors),
                rollovers=SQLiteRolloverStore(connection),
                capabilities=backend.conversations.capabilities,
                outcomes=SQLiteInterruptedResumes(connection),
                resume=backend.sessions.resume,
                folder_of=worktrees.store.folder_for,
                bound_folder_of=(
                    None if worktrees.folders is None else worktrees.folders.folder_for
                ),
                # A turn that survived the pane is not nudged: the provider's own server says
                # it is still running, and only the provider can say (repair 2.3).
                working=backend.sessions.working,
                owned_profiles=frozenset(runtime.servers),
                # Grok reopens only an id its own record holds for that folder (Task 4.2).
                confirm=resume_checks(
                    profile_resume_checks(descriptors),
                    SessionFolders(projects.paths, worktrees.store, worktrees.folders).folder_for,
                ),
                enabled=_restart_resume_switch(config.path or paths.config_path),
                notify=lambda reports, unchecked: channels.notice(
                    RestartNotice(reports, unchecked)
                ),
                stopping=lambda: locks.draining,
                # The nudge waits for the resumed session's permissions (OD-2).
                ready=permission_apply.wait_ready,
                # Beside the store both processes share, so a second `serve` resumes nothing.
                lock_path=config.database_path.with_name("restart-resume.lock"),
            )
        ),
        backend=backend,
    )


def _restart_resume_switch(path: Path) -> Callable[[], Awaitable[bool]]:
    """The service's read of the restart switch: fresh, and off on any doubt -- it launches."""

    async def read() -> bool:
        return await asyncio.to_thread(read_resume_interrupted, path, when_unsure=False)

    return read


def _rollover_switch(path: Path) -> Callable[[], Awaitable[bool]]:
    """The service's read of the rollover switch: fresh, and off on any doubt -- it launches."""

    async def read() -> bool:
        return await asyncio.to_thread(read_auto_rollover, path)

    return read


def _resume_switch(setting: object | None, path: Path) -> Callable[[], Awaitable[bool]]:
    """The service's read of the resume switch: fresh, and off on any doubt.

    Not the Settings row's read. That one draws the default for a file it cannot read; this one
    decides whether the service types into a pane, so a half-edited file reads as off
    (`read_resume_after_limit(when_unsure=False)`). A composition that wired no switch is off.
    """
    if setting is None:

        async def off() -> bool:
            return False

        return off

    async def read() -> bool:
        return await asyncio.to_thread(read_resume_after_limit, path, when_unsure=False)

    return read
