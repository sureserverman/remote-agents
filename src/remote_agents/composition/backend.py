"""Compose the one Backend a process hands to its frontend, and its shared helpers."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from remote_agents.adapters.accounts.entered_keys import EnteredKeyFile
from remote_agents.adapters.agents.catalogue import ProfileConversationCatalogue
from remote_agents.adapters.agents.current_steps import FileCurrentSteps
from remote_agents.adapters.agents.hook_identity import FileHookRoster
from remote_agents.adapters.agents.mode_changes import FileModeChanges
from remote_agents.adapters.agents.registry import (
    ProfileUsageReaders,
    ask_answers,
    codex_daemon_guard,
    hooks_missing,
    last_answer_readers,
    launch_permissions,
    message_routes,
    profile_composers,
    profile_controls,
    profiles_bound_by_thread,
    profiles_conversation_roots,
    profiles_marked_unreported,
    profiles_named_by_payload,
    profiles_read_off_the_screen,
    profiles_telling_steps,
    profiles_that_roll_over,
    profiles_that_roll_over_with_a_note,
    program_of_process,
    program_table,
    provider_descriptors,
    read_cli_generation,
    remote_control_defaults,
    server_permissions,
    session_compacts,
    turn_interrupts,
    usage_readers,
)
from remote_agents.adapters.agents.session_telemetry import FileTelemetryRecords
from remote_agents.adapters.agents.thread_binding import (
    FileThreadBindings,
    UntrustedBinding,
    thread_of,
)
from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileTurnMarkers,
    UntrustedMark,
)
from remote_agents.adapters.git.checkout import GitCli
from remote_agents.adapters.projects.registry import load_registry
from remote_agents.adapters.projects.registry_writer import RegistryProjectRecorder
from remote_agents.adapters.projects.workspace import FilesystemProjectWorkspace
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.cli_generations import SQLiteCliGenerations
from remote_agents.adapters.sqlite.database import watched_paths
from remote_agents.adapters.sqlite.folder_bindings import SQLiteFolderBindings
from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.schedule_store import SQLiteScheduleStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
from remote_agents.adapters.tmux.control_pane import (
    PanelControlPane,
    TemporaryPaneSettings,
)
from remote_agents.adapters.workflow.roots import acceptable_root
from remote_agents.application.backend import Backend
from remote_agents.application.cli_generations import GenerationBinder
from remote_agents.application.conversations import ConversationService
from remote_agents.application.hook_roster import HookRosterPublisher
from remote_agents.application.host_remote_control import (
    HostPairingService,
    HostRemoteControlService,
    SharedServiceUse,
)
from remote_agents.application.last_answer import LastAnswers
from remote_agents.application.message_delivery import MessageDelivery
from remote_agents.application.model_defaults import ModelDefaultSettings, model_default
from remote_agents.application.pane_reconnect import PaneReconnect
from remote_agents.application.permission_apply import (
    PermissionFailureWatch,
    PresetInPlace,
    preset_owed,
)
from remote_agents.application.permission_presets import PermissionSettings, SessionPermissions
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_admin import ProjectCreationService
from remote_agents.application.project_catalog import CatalogProject, build_catalogue
from remote_agents.application.provider_settings import (
    RemoteControlDefaultSetting,
)
from remote_agents.application.reconcile import SessionLocks
from remote_agents.application.rollover_book import RolloverBook
from remote_agents.application.schedule_book import ScheduleBook
from remote_agents.application.schedule_times import host_zone
from remote_agents.application.services import SessionService
from remote_agents.application.session_folders import SessionFolders
from remote_agents.application.session_views import SessionGit
from remote_agents.application.store_watch import StoreWatch
from remote_agents.application.thread_binding import LIVE_STATES, UnboundWatch
from remote_agents.application.worktrees import WorktreeService
from remote_agents.composition.limit_accounts import account_limits_reader, limit_accounts
from remote_agents.composition.limits_source import (
    ConfigEarlyResetSetting,
    ConfigPermissionSetting,
    ConfigRemoteControlDefault,
    ConfigRestartResumeSetting,
    ConfigResumeSetting,
    ConfigRolloverSetting,
    limits_switch_from_config,
)
from remote_agents.config import read_model_default, write_config_key
from remote_agents.domain.model_defaults import ModelDefaultWay
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import ProfileCompatibility, closed_profiles
from remote_agents.ports.agent_activity import AgentActivity, BackgroundWork
from remote_agents.ports.agent_server import AgentServers
from remote_agents.ports.agent_usage import AgentLimits, AgentUsage, ContextWindow, UsageQuery
from remote_agents.ports.ask_answer import AskAnswerContext
from remote_agents.ports.current_step import CurrentSteps, CurrentWork
from remote_agents.ports.folder_bindings import FolderBindings
from remote_agents.ports.git_checkout import GitCheckout, GitError, GitSummary
from remote_agents.ports.live_permissions import LivePermissionsContext
from remote_agents.ports.message_route import MessageRouteContext
from remote_agents.ports.provider_descriptor import ProviderDescriptor
from remote_agents.ports.session_store import SessionStore
from remote_agents.ports.session_telemetry import TelemetryRecords
from remote_agents.ports.terminal import SessionFolderLookup
from remote_agents.ports.thread_binding import PendingBinding
from remote_agents.ports.turn_interrupt import (
    CONVERSATION_PENDING,
    UNPROVEN_CONVERSATION_PREFIX,
    UNTRUSTED_CONVERSATION_PREFIX,
    ConversationResolution,
    PresentConversation,
)
from remote_agents.ports.worktree_store import Worktree, WorktreeStore
from remote_agents.production import ProductionPaths

if TYPE_CHECKING:
    # Annotation only at module scope: `composition.tui` imports this module, so the runtime
    # import happens inside `compose_backend` instead.
    from remote_agents.composition.tui import LocalRuntime

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ProjectCatalogueSnapshot:
    """One consistent view of the projects a surface may currently offer."""

    catalogue: tuple[CatalogProject, ...]
    registry_error: str | None


class ProjectCatalogueProvider:
    """Re-read the registry so a new project needs no service restart.

    The path mapping is mutated in place rather than replaced, so every consumer holding
    it — the terminal and the provider conversation catalogues — observes one live view.
    """

    def __init__(self, registry_path: Path) -> None:
        self._registry_path = registry_path
        self._paths: dict[ProjectId, Path] = {}
        self._snapshot = ProjectCatalogueSnapshot((), None)
        # The bot and the rollover pass both refresh on worker threads: one at a time, or an
        # older reading published last removes the project a newer one just added.
        self._refreshing = threading.Lock()

    @property
    def paths(self) -> Mapping[ProjectId, Path]:
        """Return a live read-only view; only refresh may change the shared routing table."""
        return MappingProxyType(self._paths)

    @property
    def snapshot(self) -> ProjectCatalogueSnapshot:
        return self._snapshot

    def add_new_projects(self) -> ProjectCatalogueSnapshot:
        """`refresh` that removes nothing, for a caller who only wants what is new: the rollover
        pass. A transient failure to see a project must not end that project's rollovers."""
        with self._refreshing:
            return self._refresh(prune=False)

    def refresh(self) -> ProjectCatalogueSnapshot:
        """Rebuild the catalogue and path mapping from the current registry.

        A degraded registry read adds and never removes: it cannot say a project left, and a
        project missing from the mapping loses its rollovers."""
        with self._refreshing:
            return self._refresh(prune=True)

    def _refresh(self, *, prune: bool) -> ProjectCatalogueSnapshot:
        # The registry is the whole project list: a folder under the development root that is
        # not registered -- a worktree left beside its repository, a test's scratch folder -- is
        # not a project, and is neither listed nor launchable.
        registry = load_registry(self._registry_path)
        resolved: dict[ProjectId, Path] = {}
        offerable = []
        for project in registry.projects:
            canonical = _resolved_project_path(project.path)
            if canonical is None:
                _LOG.warning("skipping catalogued project whose directory is unreachable")
                continue
            resolved[ProjectId(_opaque_id(canonical))] = canonical
            offerable.append(project)
        registered = [project for project in registry.projects if project in offerable]
        catalogue = build_catalogue(registered, (), registry_error=registry.error)
        if registry.error is not None:
            _LOG.warning("project registry is degraded: %s", registry.error)
        self._publish(resolved, prune=prune and registry.error is None)
        self._snapshot = ProjectCatalogueSnapshot(catalogue, registry.error)
        return self._snapshot

    def _publish(self, resolved: dict[ProjectId, Path], *, prune: bool = True) -> None:
        """Apply the new mapping without ever hiding a project that survives the refresh.

        Consumers read the shared mapping without holding a lock, so clearing it first would
        expose a window where a valid launch resolves to nothing. Adding before removing means
        a surviving project is never absent; at worst a removed one lingers for an instant.
        """
        self._paths.update(resolved)
        if not prune:
            return
        for stale in [key for key in self._paths if key not in resolved]:
            del self._paths[stale]


@dataclass(frozen=True, slots=True)
class WorktreeParts:
    """The git boundary and the worktree rows session worktrees are built from (BL-116).

    Parts, not a use case: no frontend drives them, so they stay off `Backend` (ARCH-B3), the
    way `store` and `locks` do. Each composition root builds one pair per process (DEC-046) and
    passes it to `compose_backend`.
    """

    git: GitCheckout
    store: WorktreeStore
    folders: FolderBindings | None = None
    """Sessions bound to a folder outside their project (DEC-131), kept beside the worktree
    rows because every reader asking "which folder" asks both."""


def _binding_requester(
    descriptors: tuple[ProviderDescriptor, ...], activity_directory: Path
) -> Callable[[SessionId, ProfileId], None]:
    """What a launch calls before its pane starts: asks only for a provider that can bind."""
    bound = profiles_bound_by_thread(descriptors)
    bindings = FileThreadBindings(activity_directory)

    def request(session_id: SessionId, profile_id: ProfileId) -> None:
        if str(profile_id) in bound:
            bindings.request(str(session_id))

    return request


def generation_binder(connection, terminal, programs) -> GenerationBinder:
    """Bind each session of a profile that declares a program to the program its live pane was
    read to run (Stage 2), by the verticals' declarations (`ProviderDescriptor.program`).

    One per composition that launches or reconciles. Each keeps its own memory of which panes
    read as unverified; the binding itself is in the shared domain store.
    """
    return GenerationBinder(
        SQLiteCliGenerations(connection),
        terminal.live_process_id,
        read_cli_generation,
        programs=programs,
    )


def worktree_parts(connection) -> WorktreeParts:
    """One set over the domain connection, so a binding moves the store watcher (DEC-090)."""
    return WorktreeParts(
        git=GitCli(),
        store=SQLiteWorktreeStore(connection),
        folders=SQLiteFolderBindings(connection, accept=acceptable_root),
    )


def _resolved_project_path(path: Path) -> Path | None:
    """Skip a catalogued directory that has since been moved or removed."""
    try:
        return path.resolve(strict=True)
    except OSError:
        return None


def _narrow_profiles(
    compatibility: tuple[ProfileCompatibility, ...],
) -> tuple[ProfileAvailability, ...]:
    """Narrow the probe's record into the one type both surfaces read.

    `ProfileCompatibility.reason` carries two different facts in one field, and which one it
    is holding is decided by `available`: on a blocked profile it says why it is blocked, on
    an available one it says why no version is being shown. `probe_profiles` produces exactly
    those two plus the quiet case, so the split is total and this is the only place it needs
    to be made.

    `status` and `version` are deliberately not carried through. Neither surface renders
    them: the bot shows a label and one reason string, the local surface shows a label and a
    reason only where it refuses. The reader that does want them is `doctor`, and it does not
    take them from here -- `doctor --profiles` runs its own `probe_profiles` and hands
    the domain tuple straight to `profile_doctor`. Narrowing them away costs that reader
    nothing (DEC-002 -- a version is diagnosis, not a gate).
    """
    return tuple(
        ProfileAvailability(
            str(profile.profile_id),
            profile.available,
            blocked_reason=None if profile.available else profile.reason,
            note=profile.reason if profile.available else None,
        )
        for profile in compatibility
    )


_NEVER_RAN = frozenset({SessionState.STARTING, SessionState.UNTRUSTED, SessionState.FAILED})
"""A session becomes RUNNING when its agent is ready, and these have not been."""


def _usage_reader(
    store: SQLiteSessionStore,
    folder_for: SessionFolderLookup,
    readers: ProfileUsageReaders,
    *,
    screen_context: Callable[[SessionId], Awaitable[ContextWindow | None]] | None = None,
    on_screen: frozenset[str] = frozenset(),
    conversation_of: Callable[[SessionId], str | None] = lambda _session_id: None,
    held_by: Callable[[SessionRecord], str | None] = lambda record: record.resume_source_id,
) -> Callable[[SessionId], Awaitable[AgentUsage | None]]:
    """Bind the provider usage readers to the two things only the root knows.

    A session is a row; a provider conversation is a file in a directory named after a
    workspace. Turning the first into the second needs the store *and* the session's folder --
    its worktree when it has one, whose conversations are filed under that folder (BL-116) --
    and neither belongs on a screen builder — which is why `Backend.usage` is a bound callable in
    the shape of `capture` rather than a service the frontends resolve themselves.

    The provider read runs on a worker thread. It is a `stat` sweep of a directory and a tail
    read of one file — small, but a filesystem walk all the same, and the same rule
    `refresh_catalogue` states applies here: neither frontend may block its event loop on the
    disk during a render. The store lookup ahead of it is already `async` and stays on the
    loop, because that is how every other caller drives it and it is a single indexed row.

    A profile `on_screen` draws its context, and its agent may report it too. What the session
    used is only ever reported, and stands beside either. A read of a running
    session whose agent reported none costs one look at its pane. A look that finds no figures
    leaves the last ones standing with the time they were seen, in this process only and only for
    the conversation they were seen in: a new one starts on a screen that draws none, and the last
    one's are not its.
    """
    seen: dict[SessionId, tuple[str | None, ContextWindow]] = {}

    async def drawn(session_id: SessionId) -> AgentUsage:
        conversation = context = None
        try:
            # Named before the look: figures of the last conversation, looked at just before a
            # new one is named, are then kept under the last one and dropped by the next read.
            conversation = await asyncio.to_thread(conversation_of, session_id)
            context = None if screen_context is None else await screen_context(session_id)
        except Exception:
            _LOG.debug("a session's context could not be read off its pane", exc_info=True)
        if context is not None:
            seen[session_id] = (conversation, replace(context, seen_at=datetime.now(UTC)))
        kept = seen.get(session_id)
        if kept is None or kept[0] != conversation:
            seen.pop(session_id, None)
            return AgentUsage(awaits_screen=True)
        return AgentUsage(context=kept[1], observed_at=kept[1].seen_at)

    async def read(session_id: SessionId) -> AgentUsage | None:
        record = await store.get(session_id)
        if record is None:
            return None
        draws = str(record.profile_id) in on_screen and record.state is SessionState.RUNNING
        usage = await filed(record)
        if draws and (usage is None or usage.context is None):
            looked = await drawn(session_id)
            return looked if usage is None else replace(looked, spend=usage.spend)
        # What was seen before the agent reported is older, and does not come back after it.
        seen.pop(session_id, None)
        return usage

    async def filed(record: SessionRecord) -> AgentUsage | None:
        try:
            workspace = await folder_for(record.session_id, record.project_id)
        except KeyError:
            return None
        if workspace is None:
            return None
        held = await asyncio.to_thread(held_by, record)
        if held is None and record.state in _NEVER_RAN:
            # A reader with no conversation named takes the newest in the folder: another session's.
            return None
        query = UsageQuery(
            record.profile_id,
            workspace,
            record.created_at,
            held,
            session_id=str(record.session_id),
        )
        return await asyncio.to_thread(readers.read, query)

    return read


def build_held_conversation(
    activity_directory: Path, bound_by_thread: Collection[str]
) -> Callable[[SessionRecord], str | None]:
    """The conversation a session holds now: after `/clear` it is not the one it was started with.

    An agent's own hook names it with a mark. Where one daemon runs every pane's hooks a mark is
    placed by folder and time, and may be another pane's: there only the thread that the pane itself
    named counts (`build_conversation_resolution`).
    """
    marks = FileConversationMarks(activity_directory)

    def held_by(record: SessionRecord) -> str | None:
        session = str(record.session_id)
        try:
            if str(record.profile_id) in bound_by_thread:
                held = thread_of(activity_directory, session)
            else:
                held = marks.latest(session)
        except (OSError, UntrustedBinding):
            held = None
        return held or record.resume_source_id

    return held_by


def _unreported_reader(
    home: Path, descriptors: tuple[ProviderDescriptor, ...]
) -> Callable[[ProfileId], bool]:
    """Whether a session's agent has none of our hooks, for the profiles whose rows say so."""
    marked = profiles_marked_unreported(descriptors)

    def unreported(profile_id: ProfileId) -> bool:
        return str(profile_id) in marked and hooks_missing(str(profile_id), home, descriptors)

    return unreported


class _Pauses(Protocol):
    async def standing_pauses(self, session_ids: Sequence[str]) -> dict[str, AgentActivity]: ...


class _TurnStarts(Protocol):
    def started_at(self, session_id: str) -> datetime | None: ...


def paused_turns_reader(
    store: _Pauses, markers: _TurnStarts
) -> Callable[[Sequence[str]], Awaitable[dict[str, BackgroundWork | None]]]:
    """The sessions paused on their own work, with what runs.

    The row says the turn paused; the turn marker says whether one started since, which writes no
    row (DEC-104)."""

    async def read(session_ids: Sequence[str]) -> dict[str, BackgroundWork | None]:
        paused: dict[str, BackgroundWork | None] = {}
        for session_id, pause in (await store.standing_pauses(session_ids)).items():
            started = markers.started_at(session_id)
            if started is None or started <= pause.observed_at:
                paused[session_id] = pause.background
        return paused

    return read


def current_work_reader(
    store: SQLiteSessionStore,
    steps: CurrentSteps,
    turn_ended: Callable[[str], Awaitable[datetime | None]],
    telling: frozenset[str],
) -> Callable[[SessionId], Awaitable[CurrentWork | None]]:
    """What a running session's agent is doing now, for the agents that tell it.

    A file older than the session's last turn end is of a turn that is over, and whoever ended
    that turn did not remove it."""

    async def read(session_id: SessionId) -> CurrentWork | None:
        record = await store.get(session_id)
        if (
            record is None
            or record.state is not SessionState.RUNNING
            or str(record.profile_id) not in telling
        ):
            return None
        work = await asyncio.to_thread(steps.read, str(session_id))
        if work is None:
            return None
        ended = await turn_ended(str(session_id))
        return None if ended is not None and work.written_at <= ended else work

    return read


def last_active_reader(
    records: TelemetryRecords,
) -> Callable[[SessionId], Awaitable[datetime | None]]:
    """When a session's agent last said that it worked, from what its export left."""

    async def read(session_id: SessionId) -> datetime | None:
        told = await asyncio.to_thread(records.read, str(session_id))
        return None if told is None else told.at

    return read


def _usage_record_sweep(
    store: SQLiteSessionStore,
    readers: ProfileUsageReaders,
    *files: FileCurrentSteps | FileTelemetryRecords,
) -> Callable[[], Awaitable[None]]:
    """Keep the per-session usage records of every session that has not ENDED; drop the rest.

    Only ENDED, as `forget_marks` forgets conversation marks: an UNTRUSTED, STARTING or FAILED
    session is still listed and may still be read. A record whose session the store does not
    know is dropped too -- nothing will ever read it. The removal is a directory sweep, so it
    runs off the event loop. What an ended session was doing, and what its export said, is dropped
    by the same rule.
    """

    async def sweep() -> None:
        kept = frozenset(
            str(record.session_id)
            for record in await store.list()
            if record.state is not SessionState.ENDED
        )
        await asyncio.to_thread(readers.forget_except, kept)
        for file in files:
            await asyncio.to_thread(file.forget_except, kept)

    return sweep


_GIT_SUMMARY_SECONDS = 2.0
"""The whole read's bound: a render waits no longer for its git line than this."""

_GIT_MEASUREMENTS_AT_ONCE = 4
"""How many folders are measured at once, process-wide. Each measurement is several git
processes, and one that outlived its reader's budget still holds its slot until git ends."""


def _shares_server(servers: Mapping[str, AgentServers], record: SessionRecord) -> bool | None:
    """Whether this session runs on its provider's shared server; None without any server."""
    owner = servers.get(str(record.profile_id))
    return None if owner is None else owner.shares(record.session_id)


def _git_summary_reader(
    store: SQLiteSessionStore,
    folders: SessionFolders,
    worktrees: WorktreeStore,
    git: GitCheckout,
    *,
    budget: float = _GIT_SUMMARY_SECONDS,
) -> Callable[[SessionId], Awaitable[SessionGit | None]]:
    """Bind the git boundary to what only the root knows: a session's folder and its base.

    A session bound to a worktree is measured from where its branch and its base branch last
    met (`merge-base`), so a rebase or merge of the base into the worktree does not count the
    base's commits as the session's; with no base branch, from the commit it was cut from. Its
    unchanged copies are not dirt. Any other session is its shared folder against `HEAD` -- the
    whole checkout, every session's edits in it.

    **Bounded without waiting on git.** Each read waits at most `budget` and then answers None;
    the git calls it started are never cancelled from here, so a git the kernel cannot kill
    yet (a hung mount) costs this read nothing past the budget -- the adapter's own bounds end
    it -- and at most `_GIT_MEASUREMENTS_AT_ONCE` measurements run at once, a timed-out one
    still counted until it ends. **One read per folder at a time:** sessions sharing a
    checkout, read side by side, share one measurement rather than each starting the same five
    git processes.

    Read-only: git's read verbs and three store reads, nothing written (DEC-090).
    """
    measuring: dict[tuple[Path, str], asyncio.Task[GitSummary]] = {}
    at_once = asyncio.Semaphore(_GIT_MEASUREMENTS_AT_ONCE)

    async def locate(session_id: SessionId) -> tuple[Path, Worktree | None] | None:
        record = await store.get(session_id)
        if record is None:
            return None
        worktree = await worktrees.folder_for(session_id)
        folder = await folders.folder_for(session_id, record.project_id)
        return None if folder is None else (folder, worktree)

    async def summarise(folder: Path, worktree: Worktree | None) -> GitSummary:
        # The gate is around the work, not around a caller's wait: a read that stopped waiting
        # at its budget leaves this measurement running, and it still holds its slot.
        async with at_once:
            if worktree is None:
                return await git.diff_summary(folder, "HEAD")
            base = worktree.base_commit
            if worktree.base_branch is not None:
                try:
                    met = await git.merge_base(folder, "HEAD", f"refs/heads/{worktree.base_branch}")
                except GitError:
                    met = None  # the base branch is gone: measure from where it was cut
                base = met or base
            return await git.diff_summary(folder, base, worktree.copied)

    def finished(key: tuple[Path, str], task: asyncio.Task[GitSummary]) -> None:
        if measuring.get(key) is task:
            del measuring[key]
        if not task.cancelled():
            task.exception()  # retrieved: a failure is an answer of None, never a warning

    async def read(session_id: SessionId) -> SessionGit | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + budget
        try:
            located = await asyncio.wait_for(locate(session_id), budget)
        except Exception:
            return None
        if located is None:
            return None
        folder, worktree = located
        key = (folder, "HEAD" if worktree is None else str(worktree.path))
        task = measuring.get(key)
        if task is None:
            task = asyncio.ensure_future(summarise(folder, worktree))
            measuring[key] = task
            task.add_done_callback(partial(finished, key))
        done, _pending = await asyncio.wait({task}, timeout=max(0.0, deadline - loop.time()))
        if not done or task.cancelled() or task.exception() is not None:
            return None
        return SessionGit(task.result(), shared=worktree is None)

    return read


def _limits_reader(
    readers: ProfileUsageReaders,
) -> Callable[[], Awaitable[tuple[AgentLimits, ...]]]:
    """Bind the account-wide read, which needs nothing the root knows beyond the readers.

    That asymmetry with `_usage_reader` is the shape of the question rather than an oversight:
    a session read has to be turned into a workspace and a start instant before a provider's
    files can be searched, and an account read has nothing to turn -- every provider keeps its
    rate-limit figures in one place per host.

    Handed the same `ProfileUsageReaders` the session reader uses, so a host probes for
    provider files with one set of readers rather than two (DEC-046). Awaited through the
    readers' own async dispatch rather than by threading the whole sync one: a reader that
    answers over a connection is awaited in place, and each file-backed reader still goes to a
    worker thread for `_usage_reader`'s reason, and more so -- one of them sweeps every rollout
    in as many as `_ACCOUNT_ROLLOUT_DAYS` dated directories.
    """

    async def read() -> tuple[AgentLimits, ...]:
        return await readers.account_limits()

    return read


def build_routed_conversation(
    store: SessionStore, activity_directory: Path, connection: sqlite3.Connection
) -> PresentConversation:
    """The conversation a pane shows and has proven, for a pane on its agent's shared server."""
    resolve = build_conversation_resolution(store, activity_directory)
    permission_bindings = SQLitePermissionBindings(connection)

    async def routed_conversation(session_id: SessionId) -> str | None:
        # With no row its pane was started with flags, off the shared server: a turn started
        # there would run where the pane shows nothing of it.
        if await permission_bindings.state(session_id) is None:
            return None
        return (await resolve(session_id)).addressable

    return routed_conversation


def build_conversation_resolution(
    store: SessionStore, activity_directory: Path
) -> Callable[[SessionId], Awaitable[ConversationResolution]]:
    """Resolve the conversation a pane shows, from what the pane itself said.

    That is the thread its `!` line last named, else the one it resumed. A hook's mark is placed
    by folder and time, so it never names one: it only says that the pane may have moved, and
    then nothing is addressed until the pane has been asked (`thread_rebinding`).
    """
    bindings = FileThreadBindings(activity_directory)
    marks = FileConversationMarks(activity_directory)

    def read(session_id: str, resumed: str | None) -> ConversationResolution:
        # The state first: a proof is published before its question is closed, so an answered
        # question read here means the proof read next is the new one.
        state = bindings.state(session_id)
        proven = bindings.proven(session_id)
        thread = resumed if proven is None else proven.thread
        if state is PendingBinding.UNTRUSTED:
            return ConversationResolution(
                thread, refusal=f"{UNPROVEN_CONVERSATION_PREFIX}: its record cannot be trusted"
            )
        try:
            marks.latest_strict_entry(session_id)
        except UntrustedMark:
            return ConversationResolution(
                thread,
                refusal=f"{UNTRUSTED_CONVERSATION_PREFIX}: the mark is not a private regular file",
            )
        if thread is None:
            return ConversationResolution()
        if state is PendingBinding.GAVE_UP:
            return ConversationResolution(
                thread,
                refusal=f"{UNPROVEN_CONVERSATION_PREFIX}: its pane did not answer when asked",
            )
        if state.owed or bindings.marked_elsewhere(session_id, thread) is not None:
            return ConversationResolution(thread, pending=CONVERSATION_PENDING)
        return ConversationResolution(thread, proven_at=None if proven is None else proven.since)

    async def resolve(session_id: SessionId) -> ConversationResolution:
        record = await store.get(session_id)
        resumed = None if record is None else record.resume_source_id
        return await asyncio.to_thread(read, str(session_id), resumed)

    return resolve


class _ConfigModelDefaults:
    """One agent's stored model and effort defaults in the operator's `config.toml`."""

    def __init__(self, path: Path) -> None:
        self._path = path

    async def read(self, profile_id: ProfileId) -> tuple[str | None, str | None]:
        return await asyncio.to_thread(read_model_default, self._path, str(profile_id))

    async def write_model(self, profile_id: ProfileId, value: str) -> None:
        await asyncio.to_thread(write_config_key, self._path, "models", str(profile_id), value)

    async def write_effort(self, profile_id: ProfileId, value: str) -> None:
        await asyncio.to_thread(write_config_key, self._path, "efforts", str(profile_id), value)


def compose_backend(
    config,
    connection,
    paths: ProductionPaths,
    *,
    projects: ProjectCatalogueProvider | None = None,
    runtime: LocalRuntime | None = None,
    store: SQLiteSessionStore | None = None,
    locks: SessionLocks | None = None,
    hide_in_console: Callable[[SessionId], Awaitable[None]] | None = None,
    activity_feed: Callable[[], Awaitable[tuple[AgentActivity, ...]]] | None = None,
    worktrees: WorktreeParts | None = None,
) -> Backend:
    """Build the one backend a process hands to its frontend (ARCH-B1, ARCH-B2).

    Both compositions below are built from this. What used to be four call sites that
    happened to agree — `ProjectCatalogueProvider`, `_local_runtime`, `_conversation_service`,
    `_project_creator` — is now one function, so a capability added to one surface cannot
    silently miss the other.

    **The connection is the caller's, and this must never open one.** `serve` holds a single
    connection for the life of the process; a surface holds one only for the duration of a
    single store operation, which is the guarantee DEC-035 put in place of the old exec-away
    contract and the README states in those words. DEC-005's five concurrent writers are
    sound only because of that lease, so a backend that opened its own handle would not be a
    simplification — it would remove the thing making the writer count safe.

    **`projects` and `runtime` are parameters, not internals**, because the caller needs them
    anyway for the wiring this function deliberately does not do: the service needs the
    terminal and the gateway for its reconciler, approval watcher and console composer, and the
    surface needs the gateway for console hosting. Passing them in is what stops the profile
    probe — which shells out once per profile — from running twice in one process. Omitted,
    they are built here, which is what a test composing a bare backend wants.

    Passing `projects` in does **not** save a catalogue refresh — this always calls
    `refresh()`, deliberately, so the backend's snapshot is its own rather than whatever the
    caller last read. That is a filesystem walk, not a probe, and the asymmetry with
    `runtime` is intentional: do not "fix" the apparent double refresh by trusting the
    caller's snapshot.

    **`store` is a parameter for the same reason**: the service composition already builds
    one for its reconciler and approval watcher, and all three consumers are meant to be looking
    at the same store.

    **`worktrees` is a parameter for `store`'s reason**: the composition root builds one pair
    (`worktree_parts`) for the whole process, and every reader here gets that one pair rather
    than building its own: the session-folder lookup (pane cwd, usage, the histories) and
    the resume binding now; worktree creation, the cleanup pass and the git line as they are
    wired.

    **`activity_feed` is a parameter for a narrower reason:** the reader is bounded by
    `FEED_LIMIT`, which lives in the terminal package, and importing it here would make the
    service load the terminal library at composition time — the exact property
    `local_context`'s docstring promises it does not.
    """
    # Deferred: `composition.tui` imports this module for `compose_backend`, so the default
    # runtime is imported at call time rather than at module scope.
    from remote_agents.composition.tui import _local_runtime

    projects = projects or ProjectCatalogueProvider(config.registry_path)
    catalogue = projects.refresh().catalogue
    # The registry is the one per-provider capability source (ARCH-04). The ceiling reaches
    # Claude's reader only when the owner stated it (DEC-061 — a reader supplying its own
    # ceiling would be inventing one; passing the default unconditionally once rendered every
    # Claude row against this project's assumption, 68% shown for a context 340% full).
    #
    # **Built before the runtime, and handed to it.** The runtime needs one provider fact of
    # its own — which agents' folder-trust dialogs can be read — and folding that from a second
    # build would construct Claude's reader a second time, without the ceiling this one carries.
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
        agy_remote_control_lock=paths.agy_remote_control_lock_path,
    )
    # Which folder each session works in (BL-116), asked by the pane, the usage reader and the
    # histories alike, over the one set of worktree rows this process was handed.
    folders = SessionFolders(
        projects.paths,
        worktrees.store if worktrees is not None else None,
        worktrees.folders if worktrees is not None else None,
    )
    runtime = runtime or _local_runtime(
        config,
        paths,
        projects.paths,
        descriptors,
        folder_for=folders.folder_for,
        generation_of=SQLiteCliGenerations(connection).generation_of,
    )
    _bind_control_panes(descriptors, runtime, paths)
    registered = {str(descriptor.profile_id) for descriptor in descriptors}
    curated = {definition.executable for definition in closed_profiles()}
    if registered != curated:
        raise ValueError(
            f"provider registry names {sorted(registered)} but the curated set is "
            f"{sorted(curated)}; the two tables must agree"
        )
    # One set of provider readers for both usage capabilities (DEC-046): the session read
    # and the account read consult the same files, so composing two sets would double the
    # probing a host does and let the two drift about which providers exist. Folded from the
    # descriptors, so the registry — not a second table — decides who answers.
    provider_usage = usage_readers(descriptors)
    read_limits = _limits_reader(provider_usage)
    entered_keys = EnteredKeyFile(paths.account_keys_path)
    # One store and one lock set for the session use case and the host one, so a host toggle
    # in flight is counted by the same drain that finishes a stop (DEC-046). Built here
    # rather than defaulted inside each service, because two services defaulting
    # independently is two drains and neither one covers the other.
    backend_store = store if store is not None else SQLiteSessionStore(connection)
    backend_locks = locks if locks is not None else SessionLocks()
    # The roster a payload-identified hook names its session from (DEC-126). Written by both
    # processes before each of their launches, and by the service's activity pass.
    hook_roster = HookRosterPublisher(
        backend_store,
        folders.folder_for,
        profiles_named_by_payload(descriptors),
        FileHookRoster(paths.activity_directory),
        roots=profiles_conversation_roots(descriptors),
    )
    # One watcher per process, beside the one store and the one lock set and for the same
    # reason (DEC-046): every list in this process wants the same "the store moved" signal,
    # and two watchers would mean two `stat` pairs per second saying the same thing at
    # slightly different moments. It opens no connection -- that is the point of it -- so it
    # is built here from the paths rather than from `backend_store`.
    # One port per provider that declares a stored Remote Control default (ARCH-10), each read
    # by two callers for two purposes: the Settings rows draw and write it, and
    # `SessionService.launch` reads it to decide the argv. A second instance would be a second
    # reader of the same file, which is harmless today and is exactly the shape that lets a
    # cached read drift from a written one tomorrow.
    providers_own = remote_control_defaults(descriptors, paths.home)
    stored_defaults = {
        descriptor.profile_id: providers_own.get(descriptor.profile_id)
        or ConfigRemoteControlDefault(
            config.path or paths.config_path, descriptor.remote_control_default.config_key
        )
        for descriptor in descriptors
        if descriptor.remote_control_default is not None
    }
    # One guard for the machine's one daemon, held by the launches of whichever provider owns
    # host Remote Control and by that provider's toggles (BL-037). Which provider's launches
    # attach to a daemon its toggle restarts is the descriptor's to say, not a name here.
    daemon_guard = codex_daemon_guard(paths.codex_launch_lock_path)
    daemon_profiles = [
        descriptor.profile_id
        for descriptor in descriptors
        if descriptor.remote_control is not None and descriptor.remote_control.launches_share_daemon
    ]
    thread_hooks = profiles_bound_by_thread(descriptors)
    thread_bindings = FileThreadBindings(paths.activity_directory)
    marks = FileConversationMarks(paths.activity_directory)

    def conversation_of(session_id: SessionId) -> str | None:
        latest = marks.latest(str(session_id))
        if latest is not None:
            return latest
        try:
            return thread_of(paths.activity_directory, str(session_id))
        except (OSError, UntrustedBinding):
            return None

    resolve_conversation = build_conversation_resolution(backend_store, paths.activity_directory)

    async def present_conversation(session_id: SessionId) -> str | None:
        return (await resolve_conversation(session_id)).addressable

    routed_conversation = build_routed_conversation(
        backend_store, paths.activity_directory, connection
    )

    async def conversation_awaited(session_id: SessionId) -> str | None:
        return (await resolve_conversation(session_id)).pending

    server_map = {
        ProfileId(profile): servers for profile, servers in getattr(runtime, "servers", {}).items()
    }
    live_permissions = {}
    for descriptor in descriptors:
        factory = descriptor.live_permissions
        if factory is None:
            continue
        live_permissions[descriptor.profile_id] = factory(
            LivePermissionsContext(
                activity_directory=paths.activity_directory,
                pane=runtime.terminal,
                present_conversation=present_conversation,
                mode_changes=FileModeChanges(paths.mode_change_directory),
                servers=server_map,
            )
        )
    thread_addressed = frozenset(
        descriptor.profile_id
        for descriptor in descriptors
        if descriptor.thread_permissions is not None
    )
    permission_settings = PermissionSettings(
        ConfigPermissionSetting(config.path or paths.config_path),
        profiles={
            descriptor.profile_id: descriptor.permission_presets
            for descriptor in descriptors
            if descriptor.permission_presets is not None
        },
        names={descriptor.profile_id: descriptor.name for descriptor in descriptors},
        launch_only={**launch_permissions(descriptors), **server_permissions(descriptors)},
        limits={agent: rules.limits for agent, rules in server_permissions(descriptors).items()},
        live_permissions=live_permissions,
        thread_addressed=thread_addressed,
    )

    def binding_verified(record):
        hook = thread_hooks.get(str(record.profile_id))
        return thread_bindings.names(str(record.session_id), hook) if hook is not None else None

    controls = profile_controls(
        runtime.servers,
        runtime.executables,
        runtime.versions,
        paths.state_directory,
        runtime.environment,
        paths.home,
        paths.activity_directory,
        descriptors=descriptors,
    )
    for profile_id, control in controls.items():
        owner = runtime.servers.get(str(profile_id))
        if owner is not None:
            owner.set_work_probe(control.at_work)
    # The application boundary around the provider's host pairing: proposals, fresh
    # confirmation, claims and a lock shared with the process's drain. Wrapping once here is
    # what lets both surfaces drive one policy rather than reaching for the adapter directly.
    host_pairing = (
        None
        if runtime.pairing is None
        else HostPairingService(
            runtime.pairing,
            backend_store,
            backend_locks,
            use=SharedServiceUse(
                backend_store,
                runtime.servers,
                controls,
                catalogue=lambda: projects.snapshot.catalogue,
            ),
        )
    )

    # One book for the surfaces' rollover rows and the owner's stops, which cancel first (R10).
    rollover_book = RolloverBook(
        SQLiteRolloverStore(connection),
        rollable=profiles_that_roll_over(descriptors),
        note_rollable=profiles_that_roll_over_with_a_note(descriptors),
    )
    # The agents whose launch must know its default: those told on the launch line, and those
    # whose server must have the conversation before the default can be set on it.
    model_declarations = {
        descriptor.profile_id: descriptor.model_defaults
        for descriptor in descriptors
        if descriptor.model_defaults is not None
        and (
            descriptor.model_defaults.way is ModelDefaultWay.LAUNCH
            or descriptor.server_permissions is not None
        )
    }
    defaults_config = config.path or paths.config_path
    model_settings = ModelDefaultSettings(
        _ConfigModelDefaults(defaults_config),
        declarations={
            descriptor.profile_id: descriptor.model_defaults
            for descriptor in descriptors
            if descriptor.model_defaults is not None
        },
        names={descriptor.profile_id: descriptor.name for descriptor in descriptors},
    )

    async def stored_model_default(profile_id: ProfileId):
        declaration = model_declarations.get(profile_id)
        if declaration is None:
            return None
        model, effort = await asyncio.to_thread(
            read_model_default, defaults_config, str(profile_id)
        )
        return model_default(declaration, model, effort)

    # What a message, a compact and the last answer are aimed with: one rule for the conversation
    # a pane shows.
    route_context = MessageRouteContext(
        paths.activity_directory,
        routed_conversation,
        getattr(runtime, "servers", {}),
        lambda session_id: runtime.terminal.pane_title(session_id),
        lambda session_id: runtime.terminal.capture(session_id),
    )
    message_delivery = MessageDelivery(
        runtime.terminal,
        message_routes(route_context, descriptors),
        mode_changing=FileModeChanges(paths.mode_change_directory).held,
        preset_missing=PresetInPlace(
            SQLitePermissionBindings(connection),
            {
                str(descriptor.profile_id): descriptor.thread_permissions
                for descriptor in descriptors
                if descriptor.thread_permissions is not None
            },
            record_of=backend_store.get,
        ),
    )
    return Backend(
        permission_presets=permission_settings,
        model_defaults=model_settings,
        state_events=StoreWatch(watched_paths(paths.database_path)),
        sessions=SessionService(
            backend_store,
            runtime.terminal,
            project_paths=projects.paths,
            permissions=SessionPermissions(
                permission_settings,
                SQLitePermissionBindings(connection),
                backend_store,
                awaited=conversation_awaited,
                conversation_profiles=thread_addressed,
            ),
            locks=backend_locks,
            hide_in_console=hide_in_console,
            # Which launches a stored default governs is the declaring descriptor's profile,
            # not a name here: a profile id outside its own provider package is what
            # `test_a_provider_lives_in_one_package` refuses.
            remote_control_defaults=dict(stored_defaults),
            model_defaults=stored_model_default,
            daemon_guards=dict.fromkeys(daemon_profiles, daemon_guard),
            before_pane=hook_roster.publish,
            after_launch=generation_binder(
                connection, runtime.terminal, program_table(descriptors)
            ).bind_launched,
            # The same servers the launch used, so an answer reaches the session's own server
            # and a second owner never trusts a second record.
            control=controls,
            interrupts=turn_interrupts(
                runtime.terminal, paths.activity_directory, present_conversation, descriptors
            ),
            asks=ask_answers(
                AskAnswerContext(
                    paths.activity_directory,
                    present_conversation,
                    runtime.terminal,
                    SQLiteActivityStore(connection).newest,
                ),
                descriptors,
            ),
            compacts=session_compacts(route_context, descriptors),
            message_turn=message_delivery.turn_of,
            cancel_rollover=rollover_book.cancel_for_owner,
            binding_verified=binding_verified,
            request_binding=_binding_requester(descriptors, paths.activity_directory),
            worktrees=worktrees.store if worktrees is not None else None,
            folder_bindings=worktrees.folders if worktrees is not None else None,
            worktree_service=(
                None
                if worktrees is None
                else WorktreeService(
                    git=worktrees.git,
                    store=worktrees.store,
                    sessions=backend_store,
                    project_paths=projects.paths,
                    directory=paths.worktree_directory,
                    copy_for=config.worktree_copy_for,
                )
            ),
        ),
        pane_reconnect=PaneReconnect(backend_store, runtime.terminal, backend_locks, controls),
        message_delivery=message_delivery,
        last_answers=LastAnswers(backend_store, last_answer_readers(route_context, descriptors)),
        host_pairing=host_pairing,
        host_remote_controls=_host_remote_controls(
            descriptors, store=backend_store, locks=backend_locks, guard=daemon_guard
        ),
        # Each provider's declared settings, with their live ports, in registry order
        # (ARCH-10). Each limits port writes the same file its switch is read from:
        # `config.path` rather than `paths.config_path`, because `--config` can name another
        # file, and a row that wrote the default path would flip a switch the running process
        # never consults. The Remote Control ports are the very objects `SessionService` reads
        # at launch.
        limit_accounts=limit_accounts(config.path or paths.config_path, descriptors, entered_keys),
        remote_control_defaults={
            descriptor.profile_id: RemoteControlDefaultSetting(
                descriptor.profile_id,
                descriptor.remote_control_default,
                stored_defaults[descriptor.profile_id],
            )
            for descriptor in descriptors
            if descriptor.remote_control_default is not None
        },
        resume_after_limit=ConfigResumeSetting(config.path or paths.config_path),
        early_reset_notice=ConfigEarlyResetSetting(config.path or paths.config_path),
        auto_rollover=ConfigRolloverSetting(config.path or paths.config_path),
        resume_interrupted=ConfigRestartResumeSetting(config.path or paths.config_path),
        projects=_project_creator(config),
        conversations=_conversation_service(
            projects.paths,
            descriptors,
            worktree_folders=folders.worktree_folders,
            versions={result.profile_id: result.version for result in runtime.compatibility},
            installed={result.profile_id for result in runtime.compatibility if result.available},
        ),
        conversation_of=conversation_of,
        catalogue=catalogue,
        refresh_catalogue=lambda: projects.refresh().catalogue,
        registry_error=lambda: projects.snapshot.registry_error,
        # The one narrowing, for both surfaces. `ProfileCompatibility.reason` answers two
        # questions in one field -- why a profile is blocked, and why no version is shown --
        # so it is split here rather than at each surface, which is what let the two drift
        # and what took the local surface down on a probe that merely timed out.
        profiles=_narrow_profiles(runtime.compatibility),
        capture=runtime.terminal.capture,
        waiting_reason=runtime.terminal.waiting_reason,
        activity_feed=activity_feed,
        usage=_usage_reader(
            backend_store,
            folders.folder_for,
            provider_usage,
            screen_context=runtime.terminal.screen_context,
            on_screen=profiles_read_off_the_screen(descriptors),
            conversation_of=conversation_of,
            held_by=build_held_conversation(paths.activity_directory, thread_hooks),
        ),
        git_summary=(
            None
            if worktrees is None
            else _git_summary_reader(backend_store, folders, worktrees.store, worktrees.git)
        ),
        shared_server=partial(_shares_server, runtime.servers),
        limits=read_limits,
        account_limits=account_limits_reader(
            config.path or paths.config_path,
            descriptors,
            read_limits,
            entered_keys,
        ),
        close_usage_readers=provider_usage.aclose,
        forget_usage_records=_usage_record_sweep(
            backend_store,
            provider_usage,
            FileCurrentSteps(paths.activity_directory),
            FileTelemetryRecords(paths.activity_directory),
        ),
        # The feed's own store, on the same connection: one query answers a whole listing.
        last_words=SQLiteActivityStore(connection).last_words,
        paused_turns=paused_turns_reader(
            SQLiteActivityStore(connection), FileTurnMarkers(paths.activity_directory)
        ),
        current_work=current_work_reader(
            backend_store,
            FileCurrentSteps(paths.activity_directory),
            SQLiteActivityStore(connection).newest_turn_end,
            profiles_telling_steps(descriptors),
        ),
        last_active=last_active_reader(FileTelemetryRecords(paths.activity_directory)),
        mark_at=MappingProxyType(dict(config.mark_at)),
        activity_unreported=_unreported_reader(paths.home, descriptors),
        # Over the same connection as the session store: schedules are domain rows, so a change
        # wakes the store watcher on both surfaces (DEC-090). Which profiles exist, and whether
        # each can take a `/` command, is the send's own fold of the descriptors (DEC-070,
        # DEC-043): `profile_composers` is what the relay types through, so a schedule is
        # judged by the composer its send will read. Which projects exist is the live routing
        # table, mutated in place by every refresh, so a project added since start can be
        # scheduled. The zone is read per call, so a changed host zone is never stale here.
        schedules=ScheduleBook(
            SQLiteScheduleStore(connection),
            composers=_schedule_composers(descriptors),
            projects=lambda: tuple(projects.paths),
            zone=host_zone,
        ),
        # Over the same connection again: rollover rows are domain rows, so a request from
        # either surface wakes the store watcher on both (DEC-090), and the pass in `serve`
        # reads the same row the surface wrote. Which profiles roll over is the registry's
        # answer, the same one the pass is built with, so a surface offers Rollover now exactly
        # where the pass would act on it.
        unbound_watch=UnboundWatch(
            FileThreadBindings(paths.activity_directory),
            lambda: backend_store.list(LIVE_STATES),
            # As the bot's binder does: one notice for one cause, the permission one.
            told_elsewhere=partial(preset_owed, SQLitePermissionBindings(connection)),
        ),
        permission_failures=PermissionFailureWatch(
            SQLitePermissionBindings(connection),
            lambda: backend_store.list(LIVE_STATES),
        ),
        rollovers=rollover_book,
        max_label_length=config.max_label_length,
    )


def _schedule_composers(descriptors) -> dict[str, object]:
    """Every curated profile, with the composer its send reads, or None where it has none."""
    typed = profile_composers(descriptors)
    return {
        str(profile.profile_id): (
            typed[str(profile.profile_id)].composer if str(profile.profile_id) in typed else None
        )
        for profile in closed_profiles()
    }


def _bind_control_panes(descriptors, runtime, paths: ProductionPaths) -> None:
    """Bind each panel-driven host switch to the one pane adapter built from the runtime.

    A provider's descriptor is built before the runtime exists, so its switch declares a
    late-bound control. Here, where the terminal, gateway, executable and curated environment
    are all known, it gets the pane adapter: idle managed panes first, and one short-lived
    pane of its own on a private tmux server when none is open.
    """
    terminal = getattr(runtime, "terminal", None)
    gateway = getattr(runtime, "gateway", None)
    executables = getattr(runtime, "executables", {})
    environment = getattr(runtime, "environment", {})
    if terminal is None or gateway is None:
        return
    for descriptor in descriptors:
        decoration = descriptor.remote_control
        if decoration is None:
            continue
        bind = getattr(decoration.control, "bind_pane", None)
        if not callable(bind):
            continue
        executable = executables.get(descriptor.profile_id)
        if executable is None:
            continue
        temp_environment = dict(environment)
        if descriptor.program is not None:
            temp_environment.update(descriptor.program.environment)
        if temp_environment.get("TERM", "").strip().lower() in {"", "dumb", "unknown"}:
            temp_environment["TERM"] = "xterm-256color"
        folder = paths.state_directory / "remote-control"
        socket_suffix = sha256(str(descriptor.profile_id).encode()).hexdigest()[:8]
        pane = PanelControlPane(
            terminal=terminal,
            profile_id=descriptor.profile_id,
            descriptor=descriptor,
            temporary=TemporaryPaneSettings(
                socket_name=f"{gateway.socket_name}-control-{socket_suffix}",
                working_directory=folder / str(descriptor.profile_id),
                argv=(str(executable),),
                environment=temp_environment,
                program_of=program_of_process,
            ),
        )
        bind(
            pane,
            lock=folder / f"{descriptor.profile_id}.lock",
            reading=folder / f"{descriptor.profile_id}.reading",
        )


def _host_remote_controls(
    descriptors, *, store, locks, guard=None
) -> dict[ProfileId, HostRemoteControlService]:
    """One use case for each provider that declares a per-computer Remote Control.

    Folded from the descriptors for the reason `provider_usage` is (ARCH-04, DEC-046): the
    registry decides who answers, not a second table here that could disagree with it. Each has
    a lock of its own, since each switches a daemon of its own, and all share the one drain.
    """
    return {
        descriptor.profile_id: HostRemoteControlService(
            descriptor.remote_control,
            store,
            locks,
            guard=guard if descriptor.remote_control.launches_share_daemon else None,
        )
        for descriptor in descriptors
        if descriptor.remote_control is not None
    }


def _conversation_service(
    project_paths, descriptors, *, worktree_folders, installed, versions=None
) -> ConversationService:
    """The one conversation composition both surfaces use.

    Kept in a single function so the terminal cannot drift onto a different catalogue set
    than the service, which would let a conversation be resumable from one surface only.
    The per-provider sources come off the registry's descriptors (ARCH-04), so a provider
    that declares no session source simply contributes no catalogue entry. Nor does one that is
    not installed here: it could reopen nothing, and a project's history would say on every
    opening that it did not answer.
    """
    return ConversationService(
        ProfileConversationCatalogue(
            {
                descriptor.profile_id: descriptor.sessions(
                    project_paths,
                    worktree_folders,
                    version=(versions or {}).get(descriptor.profile_id),
                )
                for descriptor in descriptors
                if descriptor.sessions is not None and descriptor.profile_id in installed
            },
            loaded={
                descriptor.profile_id: descriptor.loaded_threads
                for descriptor in descriptors
                if descriptor.loaded_threads is not None
            },
        )
    )


def require_frontend_capabilities(descriptor, backend: Backend) -> Backend:
    """Check a frontend's capability claim against what this host actually wired.

    Failing here, at composition, is the claim's whole value: a surface handed a `Backend`
    whose claimed capability is `None` would compose cleanly and fail on first use, which is
    the drift `FrontendDescriptor.required_capabilities` exists to make impossible. An
    unknown field name is refused for the same reason — a claim nothing validates is a
    comment.
    """
    fields = Backend.__dataclass_fields__
    for name in descriptor.required_capabilities:
        if name not in fields:
            raise ValueError(
                f"frontend {descriptor.name!r} claims unknown Backend capability {name!r}"
            )
        if getattr(backend, name) is None:
            raise ValueError(
                f"frontend {descriptor.name!r} requires capability {name!r}, "
                "but this host wired None"
            )
    return backend


def _project_creator(config) -> ProjectCreationService:
    """Compose the one project-creation service every local surface shares."""
    return ProjectCreationService(
        FilesystemProjectWorkspace(config.dev_root),
        RegistryProjectRecorder(config.registry_path, config.dev_root),
    )


def _opaque_id(path: Path) -> str:
    return sha256(str(path.resolve(strict=False)).encode("utf-8")).hexdigest()[:24]
