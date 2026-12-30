"""Application use cases driven only by typed ports and domain rules."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum
from hashlib import sha256
from pathlib import Path
from uuid import uuid4, uuid5

from remote_agents.application.ask_answers import AskAnswering, AskOutcome, AskReading
from remote_agents.application.commands import (
    LAUNCH_WAIT_SECONDS,
    AnswerHookReviewCommand,
    AnswerTrustCommand,
    CleanupCommand,
    DeclineTrustCommand,
    ForceStopCommand,
    GracefulStopCommand,
    InspectQuery,
    LaunchCommand,
    RemoteControlCommand,
    ResumeCommand,
)
from remote_agents.application.errors import (
    DuplicateCommandError,
    SessionNotFoundError,
    StopNotPermittedError,
)
from remote_agents.application.model_defaults import ModelDefault
from remote_agents.application.permission_presets import PermissionChange, SessionPermissions
from remote_agents.application.reconcile import SessionLocks
from remote_agents.application.session_actions import (
    CLEANUP,
    FORCE,
    GRACEFUL_TIMEOUT,
    UNKNOWN_SESSION,
    InterruptOutcome,
    available_actions,
    pane_is_attachable,
)
from remote_agents.application.session_folders import FreshTarget, SessionFolders, live_folder
from remote_agents.application.session_form import MAX_ANSWER_CHARS, answerable_form
from remote_agents.application.session_queue import (
    QueueEntry,
    QueueMutation,
    QueueReceipt,
    replacement_refusal,
)
from remote_agents.application.worktrees import WorktreeCreateFailed, WorktreeService
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import RemoteControlDefault, RemoteControlState
from remote_agents.domain.rollover import OWNER_FRESH
from remote_agents.domain.state_machine import LifecycleEvent, transition
from remote_agents.domain.trust import TrustState
from remote_agents.ports.agent_control import (
    AgentControl,
    PendingForm,
    PendingPermission,
    PermissionAnswer,
)
from remote_agents.ports.agent_server import ServerHold
from remote_agents.ports.ask_answer import AskAnswers
from remote_agents.ports.folder_bindings import FolderBindings
from remote_agents.ports.hook_review import HookAnswer, HookReview
from remote_agents.ports.host_remote_control import DaemonGuard
from remote_agents.ports.permission_bindings import PermissionState
from remote_agents.ports.remote_control_default import RemoteControlDefaultPort
from remote_agents.ports.session_compact import CompactOutcome, CompactResult, SessionCompact
from remote_agents.ports.session_store import (
    FreshOrigin,
    LaunchClaimTaken,
    ProjectUsage,
    SessionStore,
)
from remote_agents.ports.terminal import (
    AGENT_ASKING,
    COMPOSER_HOLDS_TEXT,
    FOLDER_UNAVAILABLE,
    GENERATION_UNVERIFIED,
    INVALID_INTENT,
    KEYS_BUSY,
    NOT_AWAITING_TRUST,
    NOT_IDLE,
    SERVER_UNAVAILABLE,
    TERMINAL_NOT_LIVE,
    TURN_RUNNING,
    WORKTREE_REMOVED,
    TerminalObservation,
    TerminalPort,
    TrustAnswer,
)
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.turn_interrupt import TurnInterrupt
from remote_agents.ports.worktree_store import WorktreeStore, WorktreeUnavailable

_LOG = logging.getLogger(__name__)


def _missing(path: Path) -> bool:
    """Whether nothing is at `path`, not even a link. Only "not found" counts: a path that
    cannot be read (permissions, a stale mount) raises `OSError`, which every Fresh surface
    reports, rather than being taken for gone and replaced by the project folder."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    return False


#: How long a stop will wait for the console to step out of the way before destroying anyway.
#: Short on purpose, and for DEC-030's reason applied to a different caller: a console that has
#: not answered in this long is wedged, and waiting on it is how a display takes a stop with it.
#: The cost of giving up early is a dead pane left in the console's slot, which the next sync
#: clears; the cost of waiting is an agent that cannot be stopped.
#:
#: Abandoning is not killing: `wait_for` cancels the await, and the tmux subprocess underneath
#: is left to finish on its own — so a swap begun before the timeout may still land after the
#: destructive call. Accepted on DEC-030's precedent, which makes the same trade for the same
#: slow-`communicate` hazard (bounded at 30 s per call only since v0.70.5); the console is
#: presentation, and a late exchange leaves a misplaced pane the next sync clears rather than
#: anything a session depends on.
_CONSOLE_HIDE_TIMEOUT_SECONDS = 2.0

#: What each non-preserving graceful stop is recorded as in the durable history (DEC-022).
#: Enumerated rather than "`unknown_session`, else a timeout", because the two are different
#: claims about the same field and an `else` makes the weaker one a silent default. The
#: exhaustiveness of this mapping rests on `TmuxRuntime.graceful_stop` emitting exactly these
#: details, a fact living in another file — `tests/unit/application/test_session_actions.py`
#: sweeps that method's returns for the wording table, and a new detail must land here too.
_STOP_EVENTS: dict[str, LifecycleEvent] = {
    UNKNOWN_SESSION: LifecycleEvent.GRACEFUL_STOP_NEVER_SENT,
    # Not sent either, and the pane is still running: its composer held text the stop's Enter
    # would have submitted as a prompt, or another sender held its keys (DEC-099, BL-056).
    COMPOSER_HOLDS_TEXT: LifecycleEvent.GRACEFUL_STOP_NEVER_SENT,
    KEYS_BUSY: LifecycleEvent.GRACEFUL_STOP_NEVER_SENT,
    # Not sent: a dialog was up, and the stop's `Enter` would have answered it (BL-055).
    AGENT_ASKING: LifecycleEvent.GRACEFUL_STOP_NEVER_SENT,
    # Not sent: the rollover's stop goes only onto an idle composer, and this one was not.
    NOT_IDLE: LifecycleEvent.GRACEFUL_STOP_NEVER_SENT,
    # Not sent: which program the pane runs is unverified, or Grok Build was not idle.
    GENERATION_UNVERIFIED: LifecycleEvent.GRACEFUL_STOP_NEVER_SENT,
    TURN_RUNNING: LifecycleEvent.GRACEFUL_STOP_NEVER_SENT,
    GRACEFUL_TIMEOUT: LifecycleEvent.GRACEFUL_STOP_TIMED_OUT,
}


#: The terminal's answers that mean it started nothing: no pane exists (adapters/tmux/runtime.py
#: returns these only before `gateway.launch`).
_BEFORE_ANY_PANE = frozenset(
    {INVALID_INTENT, WORKTREE_REMOVED, FOLDER_UNAVAILABLE, SERVER_UNAVAILABLE}
)


class _Bound(Enum):
    """What binding a new session to a worktree, or to a folder outside its project, came to."""

    BOUND = "bound"
    GONE = "gone"
    FAULT = "fault"
    REFUSED = "refused"
    """A folder outside the project the acceptance rule refused (DEC-131): not a worktree, so
    never worded as a removed one."""


@dataclass(frozen=True, slots=True)
class ResumeOutcome:
    """A resume's record, and whether this call is what created it.

    `created` cannot be derived from `record`. A conversation already bound to a RUNNING
    session and a resume that has just come up both answer RUNNING, so a surface reading only
    the record has no way to tell "I started this" from "this already existed and I started
    nothing" — and both surfaces reported the second as "Session resumed".

    It is a separate field rather than a sentinel state because the honest answer is about
    *this call*, not about the session: the same record is a correct "created" answer to the
    call that made it and a correct "already attached" answer to every call after.
    """

    record: SessionRecord
    created: bool
    worktree_removed: bool = False
    """The terminal refused before any pane existed: the session's worktree is gone
    (`WORKTREE_REMOVED`). The record is FAILED either way, and a surface that read only the
    record would point the owner at a pane that was never made."""
    folder_unavailable: bool = False
    pane_unavailable: bool = False
    """An existing resume binding has no verified reachable pane; preserved without replacement."""
    server_hold: ServerHold | None = None
    """Why no agent server was given, so no pane was started; None when that is not the reason."""


@dataclass(frozen=True, slots=True)
class LaunchOutcome:
    """A launch's record, and whether this launch carried the Remote Control flag.

    `remote_control` cannot be derived from `record`, for exactly the reason `created` above
    cannot: a `claude` pane started connected and one started plain are both RUNNING, and the
    record has no field that differs. So a surface reading only the record can say what
    happened to the session but not what it asked the agent for.

    It is the answer this call produced rather than a state anything stores. The value came
    from a file the owner may edit a second later, so a surface that re-read it to word its
    own reply could print *with Remote Control* over a launch that carried nothing -- which is
    the shape of disagreement this whole stage exists to remove (DEC-053's rationale, applied
    to a sentence instead of a settings file).
    """

    record: SessionRecord
    remote_control: bool
    worktree_removed: bool = False
    """As `ResumeOutcome.worktree_removed`."""
    worktree_failed: str | None = None
    """A worktree launch whose worktree could not be made: git's one-line reason. The session
    is FAILED and no pane was started (BL-116)."""
    folder_unavailable: bool = False
    """The selected folder was refused before any pane was started."""
    server_hold: ServerHold | None = None
    """As `ResumeOutcome.server_hold`."""
    refusal: str | None = None
    """The code a launch was refused with before any pane started (`folder_unavailable`,
    `worktree_removed`, `worktree_failed`, `invalid_intent`, `server_unavailable`), also stored
    as its STARTUP_ERROR event's `error_code`; None when a pane was started (R12)."""


#: The states a fresh capture of the pane can still change the answer for, and **only** those.
#:
#: The two members are the two states whose answer a re-read is the *only* source of: a FAILED
#: launch whose pane recovered, and an UNTRUSTED one whose dialog was answered at the keyboard
#: where nothing reports it back (DEC-047).
#:
#: **RUNNING is deliberately absent.** This method is on the *list-rendering* path
#: (`session_views.listed_sessions`), which both surfaces call on every render, so walking
#: RUNNING would cost one tmux capture per *live* session on every listing. It would also gain
#: nothing: since DEC-081 a re-read can clear `untrusted` but never set it, so a RUNNING record
#: has no answer a capture could change. (Walking it was tried once, for the correction DEC-081
#: later retired, and caught at a gate by a strict double in
#: `tests/integration/sqlite/test_session_rename.py`.)
_READINESS_REREAD = frozenset({SessionState.FAILED, SessionState.UNTRUSTED})


#: A worktree launch whose worktree git could not make (BL-116): the code its event and
#: outcome carry, git's own reason staying on `LaunchOutcome.worktree_failed`.
WORKTREE_FAILED = "worktree_failed"


def _refusal_of(observation: TerminalObservation) -> str | None:
    """The terminal's refusal code, when it started no pane; None otherwise. Only the known
    codes, so nothing a capture said reaches the event row."""
    if observation.live or observation.detail not in _BEFORE_ANY_PANE:
        return None
    return observation.detail


def _event_for_launch(observation: TerminalObservation) -> LifecycleEvent:
    """What a finished launch or resume observation means for the record.

    `awaiting_trust` is read before `live`, and the order is the whole point: a trust-blocked
    pane is deliberately live -- the process really is up -- so a branch that asked about
    liveness first would record READY for an agent that has not run a thing.
    """
    if observation.awaiting_trust:
        return LifecycleEvent.TRUST_REQUIRED
    return LifecycleEvent.READY if observation.live else LifecycleEvent.STARTUP_ERROR


def _event_for_recheck(
    state: SessionState, observation: TerminalObservation
) -> LifecycleEvent | None:
    """What a re-read capture means for a record already in `state`, or None to leave it.

    None is the common answer and the safe one: a pane that has not changed its mind is not
    an event, and writing one anyway is how a durable history fills with repetitions of a
    single fact.

    Total over `SessionState`, though `refresh_readiness` only ever hands it the two members
    of `_READINESS_REREAD`. Its answers for every other state are therefore unreachable today
    and are kept rather than narrowed: they are what makes the answer correct if that set
    widens, and a partial function here would fail by returning the wrong event rather than by
    raising.
    """
    if observation.awaiting_trust:
        # A pane read may clear `untrusted` and may no longer set it (DEC-081): only a launch
        # or resume settle records it. `None` rather than falling through, because a pane
        # showing a dialog is not thereby evidence that the agent is ready.
        return None
    if not observation.live:
        if state is SessionState.UNTRUSTED and observation.detail == TERMINAL_NOT_LIVE:
            # The same repair `ReconciliationService` makes for a dead pane, made here too --
            # because the local surface's composition (`composition/tui.py`) builds no
            # reconciler at all. Without this, an agent that quit at its own trust dialog left
            # a record that only the daemon could ever clear, and the console kept itself
            # stepped aside for that dead session indefinitely (UNTRUSTED is displayable, so
            # `sync` reads it as still worth showing). Two fixes that were each right on their
            # own composed into a strand on the one composition that had only one of them.
            #
            # Gated on the detail rather than on `live` alone: a recheck answers `live=False`
            # for a *slow* agent too, and demoting one of those would fail a launch that was
            # about to succeed.
            return LifecycleEvent.STARTUP_ERROR
        return None
    return None if state is SessionState.RUNNING else LifecycleEvent.READY


class FreshCleanupRequired(ValueError):
    """The old process exited, but its preserved pane still requires cleanup."""


class SessionService:
    """Typed operations whose liveness authority is always TerminalPort."""

    def __init__(
        self,
        store: SessionStore,
        terminal: TerminalPort,
        *,
        locks: SessionLocks | None = None,
        hide_in_console: Callable[[SessionId], Awaitable[None]] | None = None,
        remote_control_defaults: Mapping[ProfileId, RemoteControlDefaultPort] | None = None,
        model_defaults: Callable[[ProfileId], Awaitable[ModelDefault | None]] | None = None,
        daemon_guards: Mapping[ProfileId, DaemonGuard] | None = None,
        worktrees: WorktreeStore | None = None,
        worktree_service: WorktreeService | None = None,
        before_pane: Callable[[], Awaitable[None]] | None = None,
        request_binding: Callable[[SessionId, ProfileId], None] | None = None,
        binding_verified: Callable[[SessionRecord], bool | None] | None = None,
        folder_bindings: FolderBindings | None = None,
        permissions: SessionPermissions | None = None,
        project_paths: Mapping[ProjectId, Path] | None = None,
        after_launch: Callable[[SessionId, ProfileId], Awaitable[object]] | None = None,
        control: Mapping[ProfileId, AgentControl] | None = None,
        interrupts: Mapping[ProfileId, TurnInterrupt] | None = None,
        cancel_rollover: Callable[[SessionId, str], Awaitable[bool]] | None = None,
        asks: Mapping[ProfileId, AskAnswers] | None = None,
        compacts: Mapping[ProfileId, SessionCompact] | None = None,
    ) -> None:
        self._store = store
        # Which agents can be asked to compact from outside their pane, and how.
        self._compacts = dict(compacts or {})
        # Ends the session's open rollover, naming the owner, before Fresh launches or finds
        # its replacement and again before it closes the original (R10,
        # `RolloverBook.cancel_for_owner`). The owner's Stop and Force stop cancel in
        # `stops.dispatch_stop`, where the result says so. None with no rollovers.
        self._cancel_rollover = cancel_rollover
        # Which profiles' asks can be read and answered over their own server. Absent for every
        # agent that only draws a question in its pane, which is why a surface offers an answer
        # only where this mapping has an entry.
        self._control = dict(control or {})
        # How a turn is ended for an agent with no such server control: over its own daemon, or
        # with one key. Apart from `_control`, whose presence also means asks can be answered and
        # `working` is known without the screen.
        self._interrupts = dict(interrupts or {})
        # Asked once a launch reports its pane up, before the launch's own event is recorded,
        # so the record a launch answers with already names what the pane runs (the CLI
        # generation binder). A failure costs that answer, never the launch.
        self._after_launch = after_launch
        self._permissions = permissions
        self._project_paths = project_paths
        # Sessions bound to a folder outside their project (DEC-131): a launch naming a folder
        # binds it before its pane starts, and a successor carries it on. None in a composition
        # that keeps none, where a launch naming a folder is refused.
        self._folder_bindings = folder_bindings
        self._before_pane = before_pane
        # Asked before the pane starts, so only a session that asked is ever typed its binding
        # line. Only a launch asks: a resumed conversation already has its exact id.
        self._request_binding = request_binding
        self._binding_verified = binding_verified
        # Makes a worktree launch's own branch and folder, and says when one is offered
        # (BL-116). None in a composition that makes none: nothing is then offered, and a
        # worktree launch fails by name rather than starting in the shared folder.
        self._worktree_service = worktree_service
        # The session worktree rows: a resume of a conversation found in a worktree binds its
        # new session there before the pane starts (BL-116). None in a composition that keeps
        # no worktree rows, which can then resume nothing found in one.
        self._worktrees = worktrees
        self._terminal = terminal
        self._locks = locks or SessionLocks()
        # The one rule for a permission ask, over the server controls and over the agents that
        # only take an answer to one (`asks`).
        self._asking = AskAnswering(store, self._locks, self._control, dict(asks or {}))
        # Optional, on DEC-007's widening pattern: a host that wires nothing keeps the
        # destruction contract exactly as it was. Wired, it is called immediately before a
        # pane is destroyed, so the console is never asked to lose a pane standing in its own
        # window — which under the swap model is where a displayed agent lives.
        self._hide_in_console = hide_in_console
        # Which profiles have a stored Remote Control default, and the port holding each.
        #
        # **A mapping supplied by the composition root, not a profile id named here.** Which
        # agent a provider's settings file governs is provider knowledge; this module may not
        # hold it (ARCH-02), and the root is the one place allowed to know both the profile
        # and the adapter (DEC-070). A profile absent from the mapping is one whose launches
        # never carry the flag -- which is the honest answer for an agent whose remote control
        # is a different mechanism entirely, as Codex's daemon enrollment is.
        self._remote_control_defaults = dict(remote_control_defaults or {})
        # Read per launch, never held at construction: the Settings surfaces write the
        # config file while this service lives. None is a composition with no stored model
        # defaults, which launches every agent exactly as it did before this plan.
        self._model_defaults = model_defaults
        # Which profiles share the daemon whose Remote Control can restart under them, and the
        # guard each takes (BL-037). Supplied by the root for `remote_control_defaults`'s
        # reason. A profile absent from it never waits on a Remote Control change.
        self._daemon_guards = dict(daemon_guards or {})

    async def _bind_worktree(self, session_id: SessionId, folder: Path) -> _Bound:
        """Bind a new session to a worktree before its pane starts.

        `GONE` for a folder removed or claimed for removal since it was chosen, and for a
        composition with no worktree rows; `FAULT` when the store could not be read or written.
        Neither is ever answered by starting the session in the project folder instead
        (`WORKTREE_REMOVED`)."""
        if self._worktrees is None:
            return _Bound.GONE
        try:
            await self._worktrees.bind(session_id, folder)
        except WorktreeUnavailable:
            return _Bound.GONE
        except Exception:
            _LOG.exception("session %s could not be bound to its worktree", session_id)
            return _Bound.FAULT
        return _Bound.BOUND

    async def _bind_folder(self, session_id: SessionId, folder: Path) -> _Bound:
        """Bind a new session to a folder outside its project before its pane starts (DEC-131).

        `REFUSED` when the acceptance rule refuses the folder -- no longer a git top level this
        user owns, or gone -- and for a composition that keeps no folder bindings; `FAULT` when
        the store could not be written. Neither is answered by starting in the project folder.
        """
        if self._folder_bindings is None:
            return _Bound.REFUSED
        try:
            bound = await self._folder_bindings.bind(session_id, folder)
        except Exception:
            _LOG.exception("session %s could not be bound to its folder", session_id)
            return _Bound.FAULT
        return _Bound.BOUND if bound else _Bound.REFUSED

    def _own_root(self, project_id: ProjectId, folder: Path) -> bool:
        """Whether `folder` is the project's own root, where a regular session starts.

        Such a launch writes no outside binding: sessions of another project may have bound
        the same folder, and a folder two projects share is neither offered, resumed nor
        accepted by Fresh (R1, WF-CONT-003)."""
        own = None if self._project_paths is None else self._project_paths.get(project_id)
        return own is not None and os.path.realpath(own) == os.path.realpath(folder)

    async def _release_folder(self, session_id: SessionId) -> None:
        """Drop the outside binding of a launch that ended before any pane (R1). Never raises:
        a row left behind costs a later launch into that folder, never this refusal."""
        if self._folder_bindings is None:
            return
        try:
            await self._folder_bindings.release(session_id)
        except Exception:
            _LOG.exception("the folder binding of refused launch %s was not released", session_id)

    async def _bind_launch_folder(
        self, session_id: SessionId, project_id: ProjectId, folder: Path
    ) -> _Bound:
        if self._own_root(project_id, folder):
            return _Bound.BOUND
        # Reusing a destination worktree must hold its cleanup binding as well as its cwd.
        # Otherwise cleanup could remove it once its previous session ends.
        if self._worktrees is not None:
            try:
                matches = [
                    w
                    for w in await self._worktrees.live_for_project(project_id)
                    if w.path.resolve() == folder.resolve()
                ]
            except Exception:
                _LOG.exception("destination worktree bindings could not be read")
                return _Bound.FAULT
            if len(matches) > 1:
                return _Bound.REFUSED
            if matches:
                if live_folder(matches[0]) is None:
                    return _Bound.GONE
                return await self._bind_worktree(session_id, matches[0].path)
        return await self._bind_folder(session_id, folder)

    async def _bind_resume_folder(
        self, session_id: SessionId, project_id: ProjectId, folder: Path
    ) -> _Bound:
        """A selection may reopen only a folder recorded for this project.

        Worktree rows retain their cleanup claim; outside rows retain their original
        session's project association, including legacy records. Never infer ownership
        from a supplied path or silently bind another project's worktree.
        """
        if self._own_root(project_id, folder):
            # A legacy own-root row offered it: the project's root needs no binding (R1).
            return _Bound.BOUND
        try:
            if self._worktrees is not None:
                for worktree in await self._worktrees.live_for_project(project_id):
                    if worktree.path == folder:
                        if live_folder(worktree) is None or (
                            self._folder_bindings is not None
                            and not self._folder_bindings.available(folder)
                        ):
                            return _Bound.GONE
                        return await self._bind_worktree(session_id, folder)
            if self._folder_bindings is not None:
                recorded = await self._folder_bindings.for_project(project_id)
                if folder in recorded:
                    if not self._folder_bindings.available(folder):
                        return _Bound.REFUSED
                    return await self._bind_folder(session_id, folder)
                if folder in (await self._folder_bindings.bound_folders()).values():
                    return _Bound.REFUSED
        except Exception:
            _LOG.exception("resume folder ownership could not be checked")
            return _Bound.FAULT
        return _Bound.GONE

    async def _reuse_folder(
        self, session_id: SessionId, project_id: ProjectId, of: SessionId | None
    ) -> _Bound:
        """Bind a new session to the worktree `of` works in, or to the folder outside its
        project `of` is bound to (DEC-131), if it has either.

        `BOUND` when there is nothing to reuse -- no session named, no rows, `of` is a
        regular session, or its folder is this project's own root (`_own_root`) -- and when
        the binding was made; otherwise as `_bind_worktree` or
        `_bind_folder`.
        """
        if of is None:
            return _Bound.BOUND
        try:
            worktree = None if self._worktrees is None else await self._worktrees.folder_for(of)
            folder = (
                None
                if worktree is not None or self._folder_bindings is None
                else await self._folder_bindings.folder_for(of)
            )
        except Exception:
            _LOG.exception("the folder of %s could not be read for its successor", of)
            return _Bound.FAULT
        if worktree is not None:
            if live_folder(worktree) is None:
                return _Bound.GONE
            return await self._bind_worktree(session_id, worktree.path)
        if folder is not None and not self._own_root(project_id, folder):
            return await self._bind_folder(session_id, folder)
        return _Bound.BOUND

    async def worktree_offered(self, project_id: ProjectId) -> bool:
        """Whether a launch on this project offers its own worktree: another session is live
        on it, and it is the top of a git repository. Never raises."""
        if self._worktree_service is None:
            return False
        return await self._worktree_service.offered(project_id)

    async def _make_worktree(self, session_id: SessionId, project_id: ProjectId) -> str | None:
        """Make the session's worktree; answer None when made, else the owner-facing reason."""
        if self._worktree_service is None:
            return "worktrees are not available here"
        try:
            await self._worktree_service.create(session_id, project_id)
        except WorktreeCreateFailed as error:
            return str(error)
        except Exception:
            # `create` undoes and answers by name; anything else is a bug, and must still end
            # the launch FAILED rather than leave its record STARTING.
            _LOG.exception("worktree for %s not created", session_id)
            return "the worktree could not be made"
        return None

    def _daemon_guard(
        self, profile_id: ProfileId, wait: float
    ) -> contextlib.AbstractAsyncContextManager[None]:
        """The guard this profile's launches hold until their pane is past its daemon handshake.

        Held around the terminal call, whose settle waits for the handshake for exactly these
        agents, so a Remote Control change cannot restart the daemon under a TUI that would
        exit (`docs/acceptance-2026-10-codex-enable-race.md`). Raises
        `CodexRemoteControlBusy` once `wait` has passed.
        """
        guard = self._daemon_guards.get(profile_id)
        return contextlib.nullcontext() if guard is None else guard.hold(wait, alone=False)

    async def gone_folder(self, source: SessionRecord) -> Path | None:
        """The folder `source` was saved to work in -- its worktree, or its folder outside the
        project -- when that folder no longer exists; None while it does, or when it has none.

        A worktree counts as gone once it is recorded removed, or its path is missing. A
        folder that is still there under its name, even swapped for a link, is not gone: it
        is refused, never replaced by the project folder."""
        worktree = (
            None if self._worktrees is None else await self._worktrees.folder_for(source.session_id)
        )
        if worktree is not None:
            path = worktree.path
            return path if worktree.removed_at is not None or _missing(path) else None
        folder = (
            None
            if self._folder_bindings is None
            else await self._folder_bindings.folder_for(source.session_id)
        )
        return folder if folder is not None and _missing(folder) else None

    async def fresh_target(self, source: SessionRecord) -> FreshTarget:
        """The folder a fresh session opens in, and the saved folder that is gone, read once.

        Refuses a moved project root. When the saved folder is gone (`gone_folder`), the
        verified project folder: a fresh conversation carries nothing of the old one, so it
        does not need the old folder, and refusing would block Fresh on that session for good.
        Resume still refuses. Both facts come from the one gone check, so a folder removed
        during the press cannot be named as gone beside a folder it was opened in (BL-166)."""
        registered = (
            None if self._project_paths is None else self._project_paths.get(source.project_id)
        )
        saved = await self._store.project_root_for(source.session_id)
        if registered is None or saved is None or registered.resolve(strict=True) != saved:
            raise ValueError("Cannot verify the original project folder.")
        gone = await self.gone_folder(source)
        if gone is not None:
            return FreshTarget(saved, gone)
        folder = await SessionFolders(
            self._project_paths, self._worktrees, self._folder_bindings
        ).folder_for(source.session_id, source.project_id)
        if folder is None or not folder.is_dir():
            raise ValueError("The original working folder is unavailable.")
        # A folder another project's sessions also bound is still refused (DEC-168): the
        # session works there, but a fresh conversation is not offered in it.
        if (
            self._folder_bindings is not None
            and await self._folder_bindings.folder_for(source.session_id) == folder
            and folder not in await self._folder_bindings.for_project(source.project_id)
        ):
            raise ValueError("The original working folder is unavailable.")
        return FreshTarget(folder.resolve(strict=True))

    async def fresh_folder(self, source: SessionRecord) -> Path:
        """`fresh_target`'s folder, for a check that needs only where the session works."""
        return (await self.fresh_target(source)).folder

    async def _verify_fresh_source(self, source: SessionRecord) -> None:
        observed = await self._terminal.inspect(source.session_id)
        if (
            source.state is not SessionState.RUNNING
            or observed is None
            or not observed.live
            or observed.session_id != source.session_id
            or not pane_is_attachable(observed, source)
        ):
            raise ValueError("Cannot verify the original running session and its owner.")

        if not await self._terminal.pane_idle(source.session_id):
            raise ValueError("The original needs an idle, empty composer.")

    async def fresh_source(self, source: SessionId) -> SessionRecord:
        return await self._require_session(source)

    async def latest_fresh_replacement(self, source: SessionId) -> SessionRecord | None:
        successor = await self._store.latest_fresh_replacement(source)
        return await self._store.get(successor) if successor else None

    async def fresh_ready(self, successor: SessionId) -> bool:
        current = await self._require_session(successor)
        return current.state is SessionState.RUNNING and await self._terminal.pane_idle(successor)

    async def fresh_origin(self, successor: SessionId) -> FreshOrigin | None:
        return await self._store.fresh_origin(successor)

    async def close_fresh_predecessor(
        self, source: SessionRecord, successor: SessionRecord, folder: Path
    ) -> None:
        """Close only the confirmed source after verifying both durable bindings again."""
        async with self._locks.operation(), self._locks.for_session(source.session_id):
            origin = await self.fresh_origin(successor.session_id)
            if origin is None or origin.source != source.session_id:
                raise ValueError("The replacement identity does not match the confirmed source.")
            original = await self._require_session(source.session_id)
            if original.closed:
                return
            if origin.folder != folder:
                raise ValueError("The confirmed working folder changed.")
            if source.session_id == successor.session_id or (
                source.project_id,
                source.profile_id,
            ) != (
                successor.project_id,
                successor.profile_id,
            ):
                raise ValueError("The replacement identity does not match the source.")
            if (
                await self.fresh_folder(source) != folder
                or await self.fresh_folder(successor) != folder
            ):
                raise ValueError("The working folder changed.")
            if (
                await self.continuation_permissions(source) != origin.permissions
                or await self.continuation_permissions(successor) != origin.permissions
            ):
                raise ValueError("The permissions of the replacement differ.")
            if original.state is SessionState.PRESERVED:
                raise FreshCleanupRequired(
                    "The original exited. Select it in Sessions for cleanup."
                )
            await self._verify_fresh_source(original)
            current = await self._require_session(successor.session_id)
            replacement_pane = await self._terminal.inspect(current.session_id)
            if (
                replacement_pane is None
                or replacement_pane.session_id != current.session_id
                or not replacement_pane.live
                or not pane_is_attachable(replacement_pane, current)
            ):
                raise ValueError("The replacement pane is no longer available.")
            if current.state is not SessionState.RUNNING or not await self._terminal.pane_idle(
                current.session_id
            ):
                raise ValueError("The replacement needs an idle, empty composer.")
            # Again at the close: a `ready` read since the replacement started opened one.
            await self._owner_cancels_rollover(source.session_id, OWNER_FRESH)
            try:
                observed = await self._graceful_stop_locked(
                    GracefulStopCommand(source.session_id, source.profile_id, only_if_idle=True)
                )
            except Exception as error:
                if (await self._require_session(source.session_id)).state is SessionState.PRESERVED:
                    raise FreshCleanupRequired(
                        "The original exited. Select it in Sessions for cleanup."
                    ) from error
                raise
            if not observed.preserved:
                raise ValueError("Graceful close did not finish.")

    async def fresh_successor(
        self, predecessor: SessionId, folder: Path, *, confirmed: FreshOrigin | None = None
    ) -> SessionRecord:
        """Open one empty conversation for this source, reusing its folder and permissions.

        Derive the replacement ID before the launch. Two console panes confirming the same
        source share the durable launch claim, and a retry can find the same replacement
        even after the console exits. An ended replacement can be replaced on another try.
        """
        source = await self._require_session(predecessor)
        await self._verify_fresh_source(source)
        # Before any replacement, new or found again: an open rollover would start a second
        # successor beside it (R10).
        await self._owner_cancels_rollover(source.session_id, OWNER_FRESH)
        if await self.fresh_folder(source) != folder:
            raise ValueError("The original working folder has changed.")
        origin = FreshOrigin(predecessor, folder, await self.continuation_permissions(source))
        if confirmed is not None and origin != confirmed:
            raise ValueError("The source permissions or working folder changed. Confirm again.")
        replacement = SessionId(uuid5(predecessor.value, "fresh-session"))
        while existing := await self._store.get(replacement):
            saved = await self.fresh_origin(replacement)
            if saved is None and existing.state not in {SessionState.ENDED, SessionState.FAILED}:
                # F6 launches made before the origin table have a deterministic key
                # and a launch claim. Rebind only after validating the existing pair.
                if (
                    not await self._store.idempotency_key_claimed(f"fresh-session:{replacement}")
                    or await self.gone_folder(existing) is not None
                    or existing.project_id != source.project_id
                    or existing.profile_id != source.profile_id
                    or await self.fresh_folder(existing) != folder
                    or await self.continuation_permissions(existing) != origin.permissions
                ):
                    raise ValueError("Cannot verify the existing replacement.")
                await self._store.bind_legacy_fresh(replacement, origin)
            if existing.state is SessionState.FAILED:
                observed = await self._terminal.inspect(existing.session_id)
                live = observed is not None and observed.live
            else:
                live = existing.state is not SessionState.ENDED
            if live:
                # Only a replacement still in use is held to the origin confirmed now. A spent
                # one is skipped whatever origin it recorded, or a source whose permissions
                # changed after its replacement ended could never be given another.
                if saved is not None and saved != origin:
                    raise ValueError(
                        f"Replacement #{existing.display.sequence} has a different confirmed "
                        "source, folder or permissions."
                    )
                return existing
            replacement = SessionId(uuid5(replacement.value, "fresh-session"))
        command = LaunchCommand(
            source.project_id,
            source.profile_id,
            f"fresh-session:{replacement}",
            # A source whose folder is gone gets the project folder (`fresh_folder`), so its
            # successor reuses nothing: reusing would refuse the launch as the folder's gone.
            reuse_folder_of=None if await self.gone_folder(source) is not None else predecessor,
            inherit_permissions_of=predecessor,
        )
        try:
            return (await self._launch(command, replacement, fresh_origin=origin)).record
        except (DuplicateCommandError, LaunchClaimTaken):
            existing = await self._store.get(replacement)
            if existing is None:
                raise ValueError("A fresh launch was already claimed. Check Sessions.") from None
            return existing

    async def launch(self, command: LaunchCommand) -> LaunchOutcome:
        return await self._launch(command, SessionId.new())

    async def _launch(
        self,
        command: LaunchCommand,
        session_id: SessionId,
        *,
        fresh_origin: FreshOrigin | None = None,
    ) -> LaunchOutcome:
        # Before the key is claimed and the record saved, so a refusal leaves nothing behind
        # and the owner's next press is a real attempt. Taken holding no other lock; the
        # Remote Control side takes no session lock, so nothing under it waits on this.
        async with (
            self._daemon_guard(command.profile_id, command.guard_wait),
            self._locks.operation(),
        ):
            preset = await self._resolve_permissions(
                command.profile_id,
                command.permissions,
                command.inherit_permissions_of,
            )
            model_default = None
            if self._model_defaults is not None:
                try:
                    model_default = await self._model_defaults(command.profile_id)
                except ValueError as error:
                    raise ValueError(f"the stored default model is not valid: {error}") from error
            if fresh_origin is not None:
                if fresh_origin.permissions != preset:
                    raise ValueError("The confirmed permissions changed.")
                await self._verify_fresh_source(await self._require_session(fresh_origin.source))
            elif not await self._store.claim_idempotency_key(command.idempotency_key):
                raise DuplicateCommandError("launch callback was already handled")
            sequence = await self._store.next_sequence(command.project_id, command.profile_id)
            record = SessionRecord(
                session_id,
                command.project_id,
                command.profile_id,
                SessionDisplayIdentity(
                    str(command.project_id),
                    str(command.profile_id),
                    command.mode,
                    sequence,
                    command.label,
                ),
                SessionState.STARTING,
                datetime.now(UTC),
            )
            await self._save_with_permissions(
                record, preset, fresh_origin=fresh_origin, launch_claim=command.idempotency_key
            )
            # From here the session id exists, so the per-session lock can be taken -- and
            # must be. `ReconciliationService.session_is_busy` answers "is a caller mid-flight
            # on this session", and it can only answer from a held lock. Without this, a
            # launch is invisible to it for its whole duration: the reconciler falls back to
            # the settle window, and a launch slower than that window (a cold agent CLI) is
            # reconciled to FAILED underneath itself. The launch's own `record_event` then
            # runs `transition(FAILED, STARTUP_ERROR)`, which is not in the matrix, and raises
            # the same InvalidTransition class this stage exists to close. Found by the Stage
            # 4 gate review; the stop half was fixed first because that is the half production
            # actually hit, a stop being routinely slower than the window and a launch rarely.
            async with self._locks.for_session(session_id):
                if command.mode == "worktree":
                    # After the record, so the binding has a session to name; before the
                    # pane, which then starts in the folder `SessionFolders` answers.
                    failed = await self._make_worktree(session_id, command.project_id)
                    if failed is not None:
                        return LaunchOutcome(
                            await self._store.record_event(
                                session_id, LifecycleEvent.STARTUP_ERROR, error_code=WORKTREE_FAILED
                            ),
                            False,
                            worktree_failed=failed,
                            refusal=WORKTREE_FAILED,
                        )
                bound = (
                    await self._bind_launch_folder(session_id, command.project_id, command.folder)
                    if command.folder is not None
                    else await self._reuse_folder(
                        session_id, command.project_id, command.reuse_folder_of
                    )
                )
                if fresh_origin is not None and bound is _Bound.BOUND:
                    try:
                        confirmed_folder = await self.fresh_folder(record)
                    except (ValueError, KeyError, OSError):
                        confirmed_folder = None
                    if confirmed_folder != fresh_origin.folder:
                        bound = _Bound.REFUSED
                if bound is not _Bound.BOUND:
                    # A binding a fresh launch made before its folder check refused it goes too.
                    await self._release_folder(session_id)
                    # A folder read that failed refuses as the runtime's own unreadable folder does.
                    refusal = WORKTREE_REMOVED if bound is _Bound.GONE else FOLDER_UNAVAILABLE
                    return LaunchOutcome(
                        await self._store.record_event(
                            session_id, LifecycleEvent.STARTUP_ERROR, error_code=refusal
                        ),
                        False,
                        worktree_removed=bound is _Bound.GONE,
                        folder_unavailable=bound is _Bound.REFUSED,
                        refusal=refusal,
                    )
                remote_control = await self._remote_control_at_launch(command.profile_id)
                await self.announce_sessions()
                if self._request_binding is not None:
                    try:
                        await asyncio.to_thread(
                            self._request_binding, session_id, command.profile_id
                        )
                    except Exception:
                        # A failure costs this session's handoffs, never its launch.
                        _LOG.exception("could not ask a binding for %s", session_id)
                observation = await self._terminal.launch(
                    session_id,
                    command.project_id,
                    command.profile_id,
                    remote_control=remote_control,
                    **({"permissions": preset} if preset is not None else {}),
                    **(
                        {"model": model_default.model}
                        if model_default is not None and model_default.model is not None
                        else {}
                    ),
                    **(
                        {"effort": model_default.effort}
                        if model_default is not None and model_default.effort is not None
                        else {}
                    ),
                )
                if observation.live and self._after_launch is not None:
                    try:
                        await self._after_launch(session_id, command.profile_id)
                    except Exception:
                        _LOG.exception("could not read what %s runs", session_id)
                if (
                    command.mode == "worktree"
                    and observation.detail in _BEFORE_ANY_PANE
                    and self._worktree_service is not None
                ):
                    # Nothing ran in the worktree it made, so it goes with the refusal (BL-116).
                    try:
                        left = await self._worktree_service.discard(session_id)
                    except Exception:
                        _LOG.exception("worktree of refused launch %s not discarded", session_id)
                    else:
                        if left:
                            _LOG.warning("refused launch %s left behind: %s", session_id, left)
                if observation.detail in _BEFORE_ANY_PANE and not observation.live:
                    # Nothing ran in its folder, so the binding goes with the refusal (R1).
                    await self._release_folder(session_id)
                refusal = _refusal_of(observation)
                event = _event_for_launch(observation)
                return LaunchOutcome(
                    await (
                        self._store.record_event(session_id, event, error_code=refusal)
                        if refusal is not None
                        else self._store.record_event(session_id, event)
                    ),
                    remote_control,
                    worktree_removed=observation.detail == WORKTREE_REMOVED,
                    folder_unavailable=observation.detail == FOLDER_UNAVAILABLE,
                    server_hold=observation.server_hold,
                    refusal=refusal,
                )

    async def announce_sessions(self) -> None:
        """Tell whoever must know which sessions are live before an agent can speak (DEC-126).

        Today that is the hook roster: a provider whose hooks run in a shared daemon names its
        session from the payload against the roster, and its first hook can fire seconds after
        the pane starts. So it runs before every pane, and the service's activity pass calls it
        too, so a session that ended leaves the roster. A failure costs early hooks, never a
        launch.
        """
        if self._before_pane is None:
            return
        try:
            await self._before_pane()
        except Exception:
            _LOG.exception("could not publish which sessions are live")

    async def _remote_control_at_launch(self, profile_id: ProfileId) -> bool:
        """Whether this launch or resume is to start connected, read now rather than remembered.

        **Read per launch, deliberately.** This service is built once and lives for the life
        of the process, while the Settings row that writes the value is pressed whenever the
        owner likes. A value captured at construction would take effect at the next restart,
        which the owner would report as the toggle doing nothing.

        **`is ON`, never `== ON`, and never a truthiness test.** `RemoteControlDefault` is a
        `StrEnum`, so `== "on"` is true for a bare string and every member is truthy -- which
        would make `PROVIDER_DEFAULT` pass the flag. Claude's third state is not an *off*; it is
        "whatever Claude decides", and the flag overrides the file rather than deferring to it
        (`docs/acceptance-2026-09-11-surface-refresh.md` section 8 part C), so only an explicit
        `ON` may produce a `True` here. This stage has already paid for one `==` where `is` was
        required, in Stage 3's no-op guard.
        """
        port = self._remote_control_defaults.get(profile_id)
        if port is None:
            return False
        try:
            return await port.read() is RemoteControlDefault.ON
        except Exception:
            # What cannot be read opens nothing, and never costs the launch.
            _LOG.warning("%s's Remote Control default could not be read; off", profile_id)
            return False

    async def resume(self, command: ResumeCommand) -> ResumeOutcome:
        """Create one managed identity for a server-resolved provider conversation."""
        async with (
            self._daemon_guard(command.profile_id, command.guard_wait),
            self._locks.operation(),
        ):
            async with self._locks.for_conversation(
                command.profile_id, command.conversation.provider_conversation_id
            ):
                return await self._resume_locked(command)

    async def _resume_locked(self, command: ResumeCommand) -> ResumeOutcome:
        """Create or return a durable resume identity while its conversation lock is held.

        Returns **what it did**, not only what it found. A surface cannot recover that from
        the record: an already-bound RUNNING session and a resume that has just succeeded are
        the same state, so a caller branching on `record.state` alone reported "Session
        resumed" over a live session it had not touched. That was invisible for a stage
        because every state the earlier tests covered — PRESERVED, ENDED, STOP_REQUESTED,
        ORPHANED — happens to be one a *new* resume never returns, so the ambiguous pair was
        exactly the pair nothing exercised.
        """
        source_id = command.conversation.provider_conversation_id.value
        existing = await self._store.get_by_resume_source(command.profile_id, source_id)
        if existing is not None:
            # A durable binding still owns the conversation after a lost server or an
            # uncertain inventory read. Preserve it, but do not hand the owner an attach
            # command until the pane is verified. This deliberately does not reclassify
            # server loss, end a record, or launch a replacement (DEC-127 / BL-136).
            try:
                observed = await self._terminal.inspect(existing.session_id)
            except Exception:
                _LOG.exception("the existing resume pane could not be verified")
                observed = None
            available = pane_is_attachable(observed, existing)
            return ResumeOutcome(existing, created=False, pane_unavailable=not available)
        preset = await self._resolve_permissions(
            command.profile_id,
            command.permissions,
            command.inherit_permissions_of,
        )
        if not await self._store.claim_idempotency_key(command.idempotency_key):
            raise DuplicateCommandError("resume callback was already handled")
        session_id = SessionId.new()
        sequence = await self._store.next_sequence(command.project_id, command.profile_id)
        record = SessionRecord(
            session_id,
            command.project_id,
            command.profile_id,
            SessionDisplayIdentity(
                str(command.project_id),
                str(command.profile_id),
                "resumed",
                sequence,
                command.label,
            ),
            SessionState.STARTING,
            datetime.now(UTC),
            command.conversation.summary.profile_id,
            source_id,
        )
        await self._save_with_permissions(record, preset)
        # The same shape as `launch`, and owed for the same reason: the id exists from here,
        # so the per-session lock is what makes this resume visible to
        # `ReconciliationService.session_is_busy` for its whole duration.
        async with self._locks.for_session(session_id):
            folder = command.conversation.folder
            root = command.conversation.project_root
            inherited_root_missing = False
            if command.inherit_permissions_of is not None and self._project_paths is not None:
                source = await self._store.get(command.inherit_permissions_of)
                root = await self._store.project_root_for(command.inherit_permissions_of)
                inherited_root_missing = (
                    root is None or source is None or source.project_id != command.project_id
                )
            registered = (
                None if self._project_paths is None else self._project_paths.get(command.project_id)
            )
            if (
                inherited_root_missing
                or (
                    self._project_paths is not None
                    and (registered is None or not registered.is_dir())
                )
                or (root is not None and (registered is None or registered.resolve() != root))
            ):
                bound = _Bound.REFUSED
            else:
                bound = (
                    _Bound.BOUND
                    if folder is None
                    else await self._bind_resume_folder(session_id, command.project_id, folder)
                )
            if bound is not _Bound.BOUND:
                # Refused before any pane existed: the record stays FAILED, but lets go of the
                # conversation, so the next press is a real attempt rather than this record
                # handed back (`get_by_resume_source`) for good.
                await self._release_folder(session_id)
                await self._store.record_event(
                    session_id,
                    LifecycleEvent.STARTUP_ERROR,
                    error_code=WORKTREE_REMOVED if bound is _Bound.GONE else FOLDER_UNAVAILABLE,
                )
                return ResumeOutcome(
                    await self._store.release_resume_source(session_id),
                    created=True,
                    folder_unavailable=bound is _Bound.REFUSED,
                    worktree_removed=bound is _Bound.GONE,
                )
            remote_control = await self._remote_control_at_launch(command.profile_id)
            await self.announce_sessions()
            observation = await self._terminal.resume(
                session_id,
                command.project_id,
                command.profile_id,
                command.conversation.provider_conversation_id,
                **({"remote_control": True} if remote_control else {}),
                **({"permissions": preset} if preset is not None else {}),
            )
            if observation.live and self._after_launch is not None:
                # A resumed pane is a new process too, and is typed into by the same rule.
                try:
                    await self._after_launch(session_id, command.profile_id)
                except Exception:
                    _LOG.exception("could not read what %s runs", session_id)
            refusal = _refusal_of(observation)
            event = _event_for_launch(observation)
            record = await (
                self._store.record_event(session_id, event, error_code=refusal)
                if refusal is not None
                else self._store.record_event(session_id, event)
            )
            if observation.detail in _BEFORE_ANY_PANE:
                # Refused before a pane existed, as the bind refusal above is: let go of the
                # conversation, or every later press hands back this record. Not after the
                # terminal started anything -- a pane may be there to recover. Its folder
                # binding goes too, as a refused launch's does (R1).
                await self._release_folder(session_id)
                record = await self._store.release_resume_source(session_id)
            return ResumeOutcome(
                record,
                created=True,
                worktree_removed=observation.detail == WORKTREE_REMOVED,
                folder_unavailable=observation.detail == FOLDER_UNAVAILABLE,
                server_hold=observation.server_hold,
            )

    async def _resolve_permissions(
        self,
        profile_id: ProfileId,
        override: PermissionPreset | None,
        inherit: SessionId | None,
    ) -> PermissionPreset | None:
        if self._permissions is None:
            if override is not None:
                raise ValueError("permission presets are unavailable")
            return None
        return await self._permissions.resolve(profile_id, override, inherit)

    async def _save_with_permissions(
        self,
        record: SessionRecord,
        preset: PermissionPreset | None,
        *,
        fresh_origin: FreshOrigin | None = None,
        launch_claim: str | None = None,
    ) -> None:
        options = {}
        if fresh_origin is not None:
            options.update(fresh_origin=fresh_origin, launch_claim=launch_claim)
        if preset is not None:
            options["permissions"] = preset
            if not self._permissions.settings.changes_live(record.profile_id):
                options["permissions_owed"] = False
        if self._project_paths is not None:
            root = self._project_paths.get(record.project_id)
            if root is not None:
                options["project_root"] = root.resolve()
        # Root, preset and session are one transaction; an interrupted save cannot
        # publish a resumable session without its immutable registered-root provenance.
        await self._store.save(record, **options)

    async def continuation_permissions(self, record: SessionRecord) -> PermissionPreset | None:
        """Resolve the preset now so a durable continuation can freeze it before launch."""
        return await self._resolve_permissions(record.profile_id, None, record.session_id)

    async def permission_preset(self, session_id: SessionId) -> PermissionPreset | None:
        return (
            None
            if self._permissions is None
            else await self._permissions.bindings.for_session(session_id)
        )

    async def change_session_permissions(
        self, session_id: SessionId, preset: PermissionPreset
    ) -> PermissionChange:
        if self._permissions is None:
            return PermissionChange(
                False, PermissionPreset(preset), "permission presets are unavailable"
            )
        return await self._permissions.change(session_id, preset)

    async def permission_change_refusal(self, session_id: SessionId) -> str | None:
        """Why no pick can change this session's permissions, or None (asked before the
        surfaces offer the modes)."""
        if self._permissions is None:
            return "permission presets are unavailable"
        return await self._permissions.refusal(session_id)

    async def permission_state(self, session_id: SessionId) -> PermissionState | None:
        """What the session asked for and what its daemon confirmed; None for a session
        launched before presets were applied on the daemon."""
        return None if self._permissions is None else await self._permissions.state(session_id)

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        return tuple(await self._store.list())

    async def refresh_readiness(self) -> tuple[SessionRecord, ...]:
        """Re-read the panes of every record a fresh capture could still correct.

        It used to walk FAILED alone, because promotion was the only repair it could make.
        There are three now, and they are all the same question asked of one capture:

        * a **FAILED** launch whose pane is working is promoted, as before;
        * an **UNTRUSTED** record whose dialog has gone is promoted, which is the only way
          this service can ever learn that the owner answered it at the keyboard. DEC-047
          puts that answer in the pane the console displays, and nothing reports it here.

        UNTRUSTED is also re-read to *stay* UNTRUSTED, and deliberately writes nothing when
        it does: an unanswered question is not news on every pass.

        A pane showing the dialog never *moves* a record here, from any state: only a launch
        or resume settle records `untrusted` (DEC-081). See `_READINESS_REREAD`.
        """
        async with self._locks.operation():
            records = tuple(await self._store.list())
            for record in records:
                if record.state not in _READINESS_REREAD:
                    continue
                async with self._locks.for_session(record.session_id):
                    current = await self._require_session(record.session_id)
                    if current.state not in _READINESS_REREAD:
                        continue
                    observation = await self._terminal.confirm_ready(
                        current.session_id, current.profile_id
                    )
                    event = _event_for_recheck(current.state, observation)
                    if event is not None:
                        await self._store.record_event(current.session_id, event)
            return tuple(await self._store.list())

    async def rename(self, session_id: SessionId, label: str | None) -> SessionRecord:
        """Name a running session, or clear its name. Metadata only — nothing is signalled.

        Under the session lock like every other mutation of a record, so a rename cannot
        interleave with a stop walking the same row to ENDED. It deliberately does not check
        the state: naming an ended session is harmless and the list still shows it until
        reconciliation removes it, so refusing would be a rule with nothing behind it.
        """
        async with self._locks.for_session(session_id):
            await self._require_session(session_id)
            return await self._store.set_label(session_id, label)

    async def project_usage(self) -> Sequence[ProjectUsage]:
        """Per-project launch history, for ordering the pickers by what is actually used.

        A pass-through to the store rather than a computation: the ranking is a pure function
        the caller applies, and putting the decay here would tie the order to whoever asked
        instead of to the screen being drawn.
        """
        return await self._store.project_usage()

    async def inspect(self, query: InspectQuery) -> TerminalObservation | None:
        return await self._terminal.inspect(query.session_id)

    async def copy_attach(self, session_id: SessionId) -> str | None:
        """Return a copyable command only after current record and terminal ownership agree.

        A **preserved** pane qualifies alongside a live one (DEC-021), and it is the terminal
        that decides which command that earns — read-only for preserved. This layer's job is
        unchanged and is the half that matters here: the ownership check. A pane whose project
        or profile disagrees with the record is refused whether it is live or preserved, so
        widening liveness does not widen *whose* pane may be handed over.
        """
        record = await self._require_session(session_id)
        observation = await self._terminal.inspect(session_id)
        if not pane_is_attachable(observation, record):
            return None
        return await self._terminal.copy_attach(session_id)

    async def set_remote_control(self, command: RemoteControlCommand) -> RemoteControlState:
        """Execute a profile-owned state transition only once for an exact Claude session."""
        async with self._locks.operation(), self._locks.for_session(command.session_id):
            record = await self._require_session(command.session_id)
            if record.profile_id != ProfileId("claude"):
                raise ValueError("remote control is available only for Claude")
            if not await self._store.claim_idempotency_key(command.idempotency_key):
                raise DuplicateCommandError("remote control callback was already handled")
            observed = await self._terminal.remote_control(
                command.session_id, command.desired_state
            )
            # Persisted so the next confirmation can name a direction when the pane reads
            # nothing. Inside the session lock, after the pane has answered, and never before:
            # recording the *desired* state would claim an outcome the terminal had not
            # reported yet. A refused press raises `RemoteControlRefused` above and so never
            # reaches this line -- the pane was left as it was, and so is the record (BL-109).
            await self._store.set_remote_control_state(command.session_id, observed)
            return observed

    async def remote_control_state(self, session_id: SessionId) -> RemoteControlState:
        """Read what this session's pane says about Remote Control, sending nothing.

        Read-only and unlocked, exactly like `trust_state` below and for the same reason: it
        answers a question about a pane right now, and a surface rendering a confirmation
        must not be able to queue ahead of a stop the owner is trying to issue. There is no
        profile check here — the terminal's own guard answers UNKNOWN for anything that is
        not a live Claude pane, and a second opinion in this layer would be a third place the
        rule is written (DEC-001). `set_remote_control` below still re-checks it, because
        that one types.
        """
        return await self._terminal.remote_control_state(session_id)

    async def trust_state(self, session_id: SessionId) -> TrustState:
        """Read whether this session's pane is waiting on the folder-trust question.

        Read-only and unlocked, like the other read paths: it answers a question about a
        pane right now, and holding the operation lock to do so would let a surface
        rendering a list block a stop the owner is trying to issue.
        """
        return await self._terminal.trust_state(session_id)

    async def owner_dialog(self, session_id: SessionId) -> str | None:
        """The name of a dialog only the owner may answer on this session's pane, or None.

        Read-only and unlocked, like `trust_state` above, and for its reason. The surfaces say
        `waits on <it> - answer it in its pane` and offer nothing to press (BL-146).
        """
        return await self._terminal.owner_dialog(session_id)

    async def verified_thread_binding(self, record: SessionRecord) -> bool | None:
        if self._binding_verified is None:
            return None
        return await asyncio.to_thread(self._binding_verified, record)

    async def hook_review(self, session_id: SessionId) -> HookReview | None:
        record = await self._require_session(session_id)
        if record.state not in (
            SessionState.STARTING,
            SessionState.UNTRUSTED,
            SessionState.RUNNING,
        ):
            return None
        if not pane_is_attachable(await self._terminal.inspect(session_id), record):
            return None
        return await self._terminal.hook_review(session_id)

    async def answer_hook_review(self, command: AnswerHookReviewCommand) -> HookAnswer:
        async with self._locks.operation(), self._locks.for_session(command.session_id):
            review = await self.hook_review(command.session_id)
            if review is None or review.identity != command.identity:
                return HookAnswer.CHANGED
            record = await self._require_session(command.session_id)
            async with self._daemon_guard(record.profile_id, LAUNCH_WAIT_SECONDS):
                if not await self._store.claim_idempotency_key(command.idempotency_key):
                    raise DuplicateCommandError("hook review callback was already handled")
                return await self._terminal.answer_hook_review(
                    command.session_id, command.identity, trust=command.trust
                )

    async def answer_trust(self, command: AnswerTrustCommand) -> TrustAnswer:
        """Answer the folder-trust question once, for a session whose dialog can be read.

        **The profile check moved down rather than away.** It used to be a membership test
        here against a hand-written frozenset that named Claude, and the error it raised said
        "only for Claude" — which stopped being true the day the verticals began declaring
        their own dialogs. The authority is now the terminal's injected mapping: it holds a
        dialog for exactly the profiles that can be read, so a session whose agent asks
        nothing gets a `TrustAnswer` carrying `observed=UNKNOWN` from `answer_trust`, with
        `pressed=False`, and no key goes near the pane. That is one
        authority instead of two agreeing, which is what the old constant's own comment said
        it existed to achieve and could not, being a copy.

        **What comes back is a `TrustAnswer`, not a bare state**, and this layer is a
        pass-through for it: whether a key was sent is the terminal's fact to report and the
        surface's to render, and inventing a policy for it here would put a third opinion
        between the two things that actually know (DEC-001).

        The *pane* half is re-checked one layer further down for the same reason it always
        was: only the terminal can see whether the dialog is still on screen.
        """
        async with self._locks.operation(), self._locks.for_session(command.session_id):
            record = await self._require_session(command.session_id)
            if record.state is not SessionState.UNTRUSTED:
                # **The stale button.** A token minted while the session was blocked outlives
                # the screen that drew it: the owner can answer the dialog at the keyboard, the
                # record moves on, and the old button is still in the chat. Without this, the
                # press reaches a session doing real work and the terminal's pane re-read is
                # the only thing left between it and a keypress — and that re-read cannot tell
                # a drawn dialog from a file that quotes one (DEC-080). Asked here rather than
                # on the surface that rendered it, because it is lifecycle policy and every
                # caller owes it.
                raise ValueError("that session is not waiting to be trusted")
            # Answering starts the agent's daemon handshake, and a Remote Control change inside
            # it exits the pane (3 of 3 measured). The terminal waits for the handshake after
            # the press, so the guard is held across the whole answer. Taken before the claim
            # for `launch`'s reason; the session lock held here is one the Remote Control side
            # never takes.
            async with self._daemon_guard(record.profile_id, LAUNCH_WAIT_SECONDS):
                if not await self._store.claim_idempotency_key(command.idempotency_key):
                    raise DuplicateCommandError("trust callback was already handled")
                return await self._terminal.answer_trust(command.session_id)

    async def decline_trust(self, command: DeclineTrustCommand) -> SessionRecord:
        """Answer the folder-trust question with *no*, and end the session (DEC-078).

        **Not the only unconfirmed ending on this control plane** — DEC-018 already leaves
        graceful stop and cleanup unconfirmed on both surfaces, and both end sessions. What is
        new is narrower: an unconfirmed ending from a state whose stop policy otherwise offers
        **force alone**, so it is the first press that ends a session where the owner's only
        alternative was a confirmed one. The three things that make that safe are all here
        rather than at the surface that offers it.

        `transition` is asked before anything is sent, so a record that is not UNTRUSTED is
        refused by the matrix rather than by a second opinion this method would have to keep
        in step. That refusal is DEC-078's whole bound: the argument for skipping the
        confirmation is that an untrusted session holds no work, and it stops being true the
        moment this reaches any other state.

        The idempotency key is claimed before the terminal is touched, because the effect is
        destructive and a replayed press must not repeat it (DEC-011).

        The console is stood down first, exactly as a force stop does — the agent being
        declined may be the pane the console is displaying, and a session that ends while
        displayed leaves the surface parked in a window that is about to disappear.

        What the *terminal* does with the decline differs by profile and is its business, not
        this layer's: an answerable profile is told no in its own dialog, and one whose dialog
        this project will not type into has its pane killed. Both are the owner's *no* having
        happened, which is why one event covers both.
        """
        async with self._locks.operation(), self._locks.for_session(command.session_id):
            record = await self._require_session(command.session_id)
            transition(record.state, LifecycleEvent.TRUST_DECLINED)
            if not await self._store.claim_idempotency_key(command.idempotency_key):
                raise DuplicateCommandError("decline callback was already handled")
            try:
                observation = await self._terminal.decline_trust(command.session_id)
            except Exception:
                # The token for this press is already spent and nothing has been recorded, so
                # the record stays UNTRUSTED and this exact button can no longer act on it.
                # Said out loud rather than swallowed: the alternative is a session that
                # silently stops answering the only affordance offered for it. A fresh render
                # mints a fresh token, and the confirmed force stop is still there.
                _LOG.exception("declining trust failed after its token was claimed")
                raise
            if observation.detail == NOT_AWAITING_TRUST:
                # **The stale-record case, and the reason this method cannot rely on the
                # matrix alone.** `record.state` said UNTRUSTED, and that reading can lag the
                # pane: the dialog may have been answered at the keyboard or from the other
                # surface, and nothing reports that back -- only a later observation notices.
                # So the terminal is the authority on whether the question is still being
                # asked, and it has just said no.
                #
                # DEC-078 buys an unconfirmed ending for a session that holds no work. This
                # one holds work, so the press is refused rather than escalated: ending it
                # takes the confirmed force stop, like any other running session.
                raise StopNotPermittedError(
                    "the folder-trust question cannot be read on this session's screen: it has "
                    "been answered already, or its pane is too small to show it. Nothing here "
                    "will end the session without confirming"
                )
            # **After the terminal, not before it -- which is `graceful_stop`'s placement and
            # not `force_stop`'s, and the difference is whether the call can fail without
            # ending the session.** `force_stop` stands the console down first because
            # DEC-017 makes it end the record either way, so there is no path where it moved
            # the surface for nothing. This method has exactly such a path: the stale-record
            # refusal above, which is the case DEC-078 is built around -- the store says
            # UNTRUSTED and the agent is editing files. Standing down first would kick the
            # owner's console off a live pane for a decline that was refused.
            #
            # The cost of the later placement is a brief window where the console displays a
            # pane that has just gone, and it is the window `ConsoleComposer._restore_stale_
            # display` exists to close -- it notices on the next sessions reload and puts the
            # projects surface back. Paying a recoverable arrangement lag beats moving the
            # surface for something that did not happen.
            await self._leave_the_console(command.session_id)
            return await self._store.record_event(command.session_id, LifecycleEvent.TRUST_DECLINED)

    async def graceful_stop(self, command: GracefulStopCommand) -> TerminalObservation:
        """Stop the agent on its own terms and remove its pane in the same operation.

        A stop the owner asked for ends the session: PRESERVED is passed through so the
        recorded history still says the pane exited before it was removed, but the owner
        is not asked to close it in a second confirmed step. The cost is deliberate — the
        pane's output stops being capturable here, so nothing can be inspected after a
        graceful stop. A pane that dies on its own still lands in PRESERVED and stays
        there (RECONCILED_PANE_DEAD), which is the path that keeps output to read.

        The returned observation describes the *stop*, not what survives it: `preserved`
        means the profile's own exit sequence worked, and remains the way a caller tells
        a clean exit from `graceful_timeout`. On timeout nothing is removed and the
        session returns to RUNNING, so force stop stays a separately chosen action.

        A cleanup that fails raises with the session left in PRESERVED, where Clean up is
        still offered — a stop reported as complete over a pane still holding a terminal
        would be the worse answer.
        """
        async with self._locks.operation(), self._locks.for_session(command.session_id):
            return await self._graceful_stop_locked(command)

    async def _graceful_stop_locked(self, command: GracefulStopCommand) -> TerminalObservation:
        record = await self._require_session(command.session_id)
        transition(record.state, LifecycleEvent.GRACEFUL_STOP_REQUESTED)
        await self._store.record_event(command.session_id, LifecycleEvent.GRACEFUL_STOP_REQUESTED)
        if command.only_if_idle:
            observation = await self._terminal.graceful_stop(
                command.session_id,
                command.profile_id,
                only_if_idle=True,
                turn_ended_at=command.turn_ended_at,
                answer_exit_tasks=command.answer_exit_tasks,
            )
        else:
            observation = await self._terminal.graceful_stop(command.session_id, command.profile_id)
        if not observation.preserved:
            # Two causes, two events (DEC-022). `unknown_session` means the terminal never
            # matched the session to a live pane it owns, so no exit sequence left this
            # host and nothing was waited for; recording a timeout for it made the durable
            # history assert something that did not happen.
            #
            # A detail neither branch knows falls back to the timeout — which is what this
            # method recorded for every cause before DEC-022, so the fallback introduces no
            # claim that was not already being made — but it says so out loud.
            #
            # **`stop_failure` resolves the same unknown the other way, and the difference
            # is not an inconsistency.** There, the choice is between "a failure" and "a
            # success", and an unknown plainly belongs on the failure side. Here both
            # answers are equally specific *claims* about what happened — one asserts a
            # wait, the other asserts that nothing left the host — so there is no
            # conservative side to fall to, and picking either silently would be inventing
            # evidence. Hence the warning: the fallback keeps the pre-DEC-022 behaviour and
            # the log is what makes a new cause somebody's problem instead of nobody's.
            event = _STOP_EVENTS.get(observation.detail)
            if event is None:
                _LOG.warning(
                    "graceful stop reported %r, which is not a cause this records an event "
                    "for; logging it as a timeout, which may overstate what happened",
                    observation.detail,
                )
                event = LifecycleEvent.GRACEFUL_STOP_TIMED_OUT
            await self._store.record_event(command.session_id, event)
            return observation
        await self._store.record_event(command.session_id, LifecycleEvent.PANE_EXITED)
        await self._leave_the_console(command.session_id)
        left = await self._terminal.cleanup(command.session_id)
        await self._store.record_event(command.session_id, LifecycleEvent.CLEANUP_CONFIRMED)
        return replace(observation, detail=left) if left else observation

    async def cleanup(self, command: CleanupCommand) -> str:
        """Discard a preserved pane, refusing any state the policy does not offer it from.

        The policy check is not redundant with the `transition` below, and the gap it covers
        long predates DEC-020: `CLEANUP_CONFIRMED` is domain-legal from RUNNING and
        STOP_REQUESTED, while `available_actions` offers cleanup **only** from PRESERVED. So
        for two states the matrix would happily walk a live session to ENDED and ask the
        terminal to kill its tmux session, on an action no surface offers and no confirmation
        guards. Both surfaces gate on `available_actions` before calling, so this was not
        reachable by an owner — it was simply undefended at the layer that owns the action.

        Found by the Stage 4 gate's adversarial pass, which noticed that the sibling guard in
        `force_stop` had been justified by the claim that no such gap existed.
        """
        async with self._locks.operation(), self._locks.for_session(command.session_id):
            record = await self._require_session(command.session_id)
            if CLEANUP not in available_actions(record.state, record.orphan_provenance):
                raise StopNotPermittedError(
                    f"cleanup is not offered for a session in {record.state.value}: it "
                    "discards a preserved pane, and there is none to discard here"
                )
            transition(record.state, LifecycleEvent.CLEANUP_CONFIRMED)
            # The third destructive path, and the one the first draft of this task missed.
            # It removes a pane through the same call `graceful_stop` uses, and it is offered
            # from PRESERVED — a state whose pane is still shown (DEC-021/DEC-039), and which
            # Sub-plan 3 will let the owner display. "Every stop path" has to include the one
            # that only discards.
            await self._leave_the_console(command.session_id)
            left = await self._terminal.cleanup(command.session_id)
            await self._store.record_event(command.session_id, LifecycleEvent.CLEANUP_CONFIRMED)
            return left

    async def force_stop(self, command: ForceStopCommand) -> TerminalObservation:
        """End the session, and hand back what the terminal actually observed.

        **`VERIFIED_FORCE_STOP` is written whether or not a kill happened, and the event name
        overstates the one case where it did not.** When no managed pane matches, the terminal
        reports `ownership_lost` and kills nothing — and this still records the event, so the
        record reaches ENDED and the row clears. That is DEC-017, chosen deliberately: a row
        the owner cannot clear is a worse failure than an over-confident message, and failing
        closed would strand the destroyed-outside-the-app case with no way to retire it.

        DEC-017's accepted cost 1 is exactly this line. The durable history cannot distinguish
        a kill that happened from one that did not; only the **returned observation** carries
        that, which is why this method returns it rather than `None`, and why both surfaces
        read it through `session_actions.force_stop_failure`. Anyone reconstructing
        what happened from `session_events` alone will over-read this event, and there is no
        fix for that short of reopening the decision.

        Stated here because this is where a reader chasing the audit log lands. The sibling
        `graceful_stop` above splits its two causes into two events (DEC-022) — a contrast that
        otherwise invites the inference that force has only one cause. It has two; they are
        just not distinguishable *here*.
        """
        async with self._locks.operation(), self._locks.for_session(command.session_id):
            record = await self._require_session(command.session_id)
            # Defence in depth for the one refusal the matrix below cannot make. Availability
            # has always narrowed the domain on `SessionState` alone, so until DEC-020 every
            # stop the policy refused the domain refused too and this line would have been
            # dead. DEC-020 branches on a *record field*, and `transition` is a pure function
            # of state — so from here on the policy is the only thing standing between a
            # caller and a kill on a muddled-evidence ORPHANED record. That is a guard worth
            # having at the layer that owns the destructive action, not only at the two
            # surfaces that happen to call it.
            #
            # Asked through `available_actions` rather than restated: one authority on what
            # may be stopped (DEC-001), so this cannot drift away from what the surfaces
            # render. Scoped to ORPHANED so every other state keeps failing exactly as it
            # did, through the matrix, with the exception its callers already expect.
            if record.state is SessionState.ORPHANED and FORCE not in available_actions(
                record.state, record.orphan_provenance
            ):
                raise StopNotPermittedError(
                    "a force stop is not offered for this session: its pane evidence was "
                    "ambiguous, so nothing here identifies what would be killed"
                )
            transition(record.state, LifecycleEvent.VERIFIED_FORCE_STOP)
            await self._leave_the_console(command.session_id)
            observation = await self._terminal.force_stop(command.session_id)
            await self._store.record_event(command.session_id, LifecycleEvent.VERIFIED_FORCE_STOP)
            return observation

    async def _owner_cancels_rollover(self, session_id: SessionId, why: str) -> None:
        if self._cancel_rollover is not None:
            await self._cancel_rollover(session_id, why)

    async def _leave_the_console(self, session_id: SessionId) -> None:
        """Put the projects surface back if this session is the one being displayed.

        Immediately before the destructive call, and never at the top of a stop: a graceful
        stop that times out leaves the session running, and hiding it then would pull the
        agent out of view for a stop that did not happen.

        **Failure is swallowed here, not only in the composer.** This is the method that must
        not raise: a stop that failed because a *display* could not be rearranged is precisely
        the coupling DEC-006 forbids, and a broken console is supposed to cost the owner the
        arrangement and nothing else. The composer already degrades; this is the belt to that
        braces, placed where the lifecycle guarantee lives rather than where the presentation
        one does.

        **And the wait is bounded, which is the half that swallowing exceptions does not
        cover.** `AsyncTmuxRunner.run` bounds each call only at 30 s (since v0.70.5; with no
        timeout before, the hazard DEC-030 names), so a wedged tmux server makes a console
        round trip block for that long rather than fail. A long await here sits between
        `VERIFIED_FORCE_STOP` and the kill: the force stop on a runaway agent would be held
        up, the per-session lock would stay held, and every other composer operation
        would queue behind the same `_links` lock. "Degrades to nothing" has to mean *within
        a bounded time*, or a display that merely stops answering takes a stop with it.
        """
        if self._hide_in_console is None:
            return
        try:
            await asyncio.wait_for(
                self._hide_in_console(session_id), timeout=_CONSOLE_HIDE_TIMEOUT_SECONDS
            )
        except TimeoutError:
            _LOG.warning(
                "the console did not answer within %ss; stopping without rearranging it",
                _CONSOLE_HIDE_TIMEOUT_SECONDS,
            )
        except Exception:
            _LOG.exception("the console could not be rearranged before the stop; stopping anyway")

    async def working(self, session_id: SessionId) -> bool | None:
        """Whether this session's work is still running, when its provider can be asked."""
        record = await self._store.get(session_id)
        if record is None:
            return None
        control = self._control.get(record.profile_id)
        if control is None:
            # A pane-only agent's turn ends with its pane: there is no work outside it, and
            # `False` is knowledge rather than uncertainty. `None` is reserved for a provider
            # that has such a server and could not answer.
            return False
        try:
            return await control.working(session_id)
        except Exception:
            _LOG.exception("reading whether %s has work running failed", session_id)
            return None

    async def at_work(self, session_id: SessionId) -> bool | None:
        """Whether this session or a subagent of it is running, when its control declares it.

        None for a session whose agent does not declare `interrupts_subagents`, or whose state
        is not RUNNING, and for a failed read: a surface offers Interrupt all only on True.
        """
        record = await self._store.get(session_id)
        if record is None or record.state is not SessionState.RUNNING:
            return None
        control = self._control.get(record.profile_id)
        if control is None or not getattr(control, "interrupts_subagents", False):
            return None
        try:
            return await control.at_work(session_id)
        except Exception:
            _LOG.exception("reading whether %s has family work running failed", session_id)
            return None

    async def family_at_work(self, session_id: SessionId) -> tuple[str, ...] | None:
        """The working conversations of this session's family, when its control declares it.

        The surface draws an Interrupt all row from this and passes it back as `expected` on
        the press, so a press drawn for another family is refused. None when undeclared, not
        RUNNING or unreadable; an empty tuple is known idle.
        """
        record = await self._store.get(session_id)
        if record is None or record.state is not SessionState.RUNNING:
            return None
        control = self._control.get(record.profile_id)
        if control is None or not getattr(control, "interrupts_subagents", False):
            return None
        try:
            found = await control.family_at_work(session_id)
        except Exception:
            _LOG.exception("reading whether %s has family work running failed", session_id)
            return None
        return None if found is None else tuple(found)

    async def _pane_state_for_interrupt(self, session_id: SessionId) -> str | None:
        """The pane state an interrupt must see: `busy`, and never a dialog (BL-180)."""
        try:
            look = await self._terminal.pane_look(session_id)
        except Exception:
            _LOG.exception("looking at %s for an interrupt failed", session_id)
            return None
        return None if look is None else look.state

    async def running_turn(self, session_id: SessionId) -> datetime | None:
        """When the turn an interrupt would end started, or None when there is nothing to end.

        None too for an agent that declares no interrupt, and when the read failed: a surface
        offers no interrupt it cannot aim (DEC-191). An agent told over its own server is held
        to the screen too: the pane must read busy and not show a dialog.
        """
        record = await self._store.get(session_id)
        if record is None or record.state is not SessionState.RUNNING:
            return None
        control = self._control.get(record.profile_id)
        interrupts = self._interrupts.get(record.profile_id)
        try:
            if control is not None:
                if await control.working(session_id) is not True:
                    return None
                return await control.turn_started_at(session_id)
            if interrupts is None:
                return None
            if (
                interrupts is not self._terminal
                and await self._pane_state_for_interrupt(session_id) != "busy"
            ):
                return None
            return await interrupts.running_turn(session_id)
        except ThreadPermissionsError as error:
            # Asked on every draw of the session, and a server that is not running is ordinary.
            _LOG.warning("the running turn of %s could not be read: %s", session_id, error)
            return None
        except Exception:
            _LOG.exception("reading the running turn of %s failed", session_id)
            return None

    async def interrupt(
        self, session_id: SessionId, *, expected_started_at: datetime | None = None
    ) -> InterruptOutcome:
        """Stop the turn that is running now, under this session's lock.

        The turn is **re-checked at press time**: the row was drawn from an earlier read, and
        the question this asks is whether a turn is running *now*. `working` is `True` only
        when the provider answered that it is; `False` is the turn having ended already, and
        `None` is no answer at all, which offers nothing to interrupt.

        One call follows the check and nothing is retried. **The turn is bound by its start
        time**, read from the marker its own hooks write or from the agent's server: every agent
        has one, and a press that finds a different one (or none) is refused as stale rather than
        interrupting whatever started next. The row itself is only drawn when that identity
        exists.
        """
        async with self._locks.for_session(session_id):
            record = await self._store.get(session_id)
            if record is None or record.state is not SessionState.RUNNING:
                return InterruptOutcome.NOT_RUNNING
            control = self._control.get(record.profile_id)
            if control is None:
                return await self._interrupt_without_control(record, expected_started_at)
            try:
                working = await control.working(session_id)
            except Exception:
                _LOG.exception("reading whether %s has a running turn failed", session_id)
                return InterruptOutcome.UNKNOWN
            if working is False:
                return InterruptOutcome.ALREADY_DONE
            if working is not True:
                return InterruptOutcome.UNKNOWN
            try:
                started = await control.turn_started_at(session_id)
            except Exception:
                _LOG.exception("reading when the turn on %s started failed", session_id)
                return InterruptOutcome.UNKNOWN
            if expected_started_at is None or started is None or started != expected_started_at:
                return InterruptOutcome.STALE
            try:
                confirmed = await control.interrupt(session_id)
            except Exception:
                _LOG.exception("interrupting the turn on %s failed", session_id)
                return InterruptOutcome.UNKNOWN
            return InterruptOutcome.INTERRUPTED if confirmed else InterruptOutcome.UNAVAILABLE

    async def interrupt_all(
        self, session_id: SessionId, *, expected: tuple[str, ...] | None = None
    ) -> int | None:
        """End this session's turn and every running subagent, returning how many were ended.

        None when the session is not RUNNING, its agent does not declare `interrupts_subagents`,
        the family changed from the one drawn for the press, or the end was not confirmed; 0
        when nothing was running.
        """
        async with self._locks.for_session(session_id):
            record = await self._store.get(session_id)
            if record is None or record.state is not SessionState.RUNNING:
                return None
            control = self._control.get(record.profile_id)
            if control is None or not getattr(control, "interrupts_subagents", False):
                return None
            try:
                if expected is not None:
                    current = await control.family_at_work(session_id)
                    if current is None:
                        return None
                    if set(current) != set(expected):
                        if current == () and expected:
                            return 0  # drawn family ended before the press; nothing was running
                        return None
                return await control.interrupt_all(session_id)
            except Exception:
                _LOG.exception("interrupting the family of %s failed", session_id)
                return None

    def compacts(self, profile_id: ProfileId) -> bool:
        """Whether this agent can be asked to compact its conversation from outside its pane."""
        return profile_id in self._compacts

    async def compact(self, session_id: SessionId) -> CompactResult | None:
        """Ask the session's agent once to compact its conversation, under this session's lock.

        None when the session no longer runs. Whether it is idle, and which conversation its pane
        shows, is looked at by the agent's own adapter right before it asks (DEC-219).
        """
        async with self._locks.for_session(session_id):
            record = await self._store.get(session_id)
            if record is None or record.state is not SessionState.RUNNING:
                return None
            asked = self._compacts.get(record.profile_id)
            if asked is None:
                return CompactResult.unavailable("not_offered")
            try:
                result = await asked.compact(session_id)
            except Exception:
                # How far it came is not known.
                _LOG.exception("compacting %s failed", session_id)
                return CompactResult(CompactOutcome.UNCONFIRMED)
            if result.reason is not None:
                _LOG.info("%s was not compacted: %s", session_id, result.reason)
            return result

    async def _interrupt_without_control(
        self, record: SessionRecord, expected: datetime | None
    ) -> InterruptOutcome:
        """The same press for an agent of `_interrupts`, which re-checks the turn itself: with a
        key, the look and the key have to share one hold of the pane's lock. A pane busy with a
        dialog, or not busy, holds the interrupt as the keyed paths do."""
        interrupts = self._interrupts.get(record.profile_id)
        if interrupts is None:
            return InterruptOutcome.UNAVAILABLE
        if expected is None:
            return InterruptOutcome.STALE
        if interrupts is not self._terminal:
            state = await self._pane_state_for_interrupt(record.session_id)
            if state == "dialog":
                return InterruptOutcome.ASKING
            if state is None or state == "unknown":
                return InterruptOutcome.UNKNOWN
            if state != "busy":
                return InterruptOutcome.ALREADY_DONE
        try:
            return await interrupts.interrupt_turn(record.session_id, expected)
        except Exception:
            _LOG.exception("interrupting the turn on %s failed", record.session_id)
            return InterruptOutcome.UNKNOWN

    async def queued(self, session_id: SessionId) -> tuple[QueueEntry, ...] | None:
        """The provider's inbox for this session, or None when there is none to read.

        `()` and `None` are different answers and both surfaces draw them differently: the
        first says nothing is waiting, the second says the queue could not be read.
        """
        record = await self._store.get(session_id)
        if record is None or record.state is not SessionState.RUNNING:
            return ()
        control = self._control.get(record.profile_id)
        if control is None:
            return None
        try:
            items = await control.queued(session_id)
        except Exception:
            _LOG.exception("reading the provider queue for %s failed", session_id)
            return None
        if items is None:
            return None
        return tuple(
            QueueEntry(item_id=item.item_id, delivery=item.delivery, text=item.text)
            for item in items
        )

    async def cancel_queued(self, session_id: SessionId, entry: QueueEntry) -> QueueReceipt:
        """Cancel one provider item this surface showed, under the session lock.

        The item is re-read first: a queued prompt can be *delivered* at the end of a turn
        between the render and the press, and the honest outcome there is that it had already
        gone. The identity, the delivery and the text must all still match what was shown, and
        only then is the delete issued.
        """
        async with self._locks.for_session(session_id):
            current, receipt = await self._match_queued(session_id, entry)
            if current is None:
                return receipt
            control = await self._running_control(session_id)
            if control is None:
                return QueueReceipt(QueueMutation.UNAVAILABLE)
            try:
                removed = await control.cancel_queued(session_id, entry.item_id)
            except Exception:
                _LOG.exception("cancelling a queued prompt on %s failed", session_id)
                removed = None
            if not removed or not getattr(control, "affirmative_cancellation", True):
                return await self._uncertain_cancel(session_id, entry, removed)
            return QueueReceipt(QueueMutation.CANCELLED)

    async def _uncertain_cancel(
        self, session_id: SessionId, entry: QueueEntry, removed: bool | None
    ) -> QueueReceipt:
        """Check presence once, without retrying or assigning a cause to an absence."""
        if removed is None:
            reason = "The cancellation received no reliable reply."
        elif not removed:
            reason = "The provider refused cancellation."
        else:
            reason = "The provider cannot distinguish cancellation from delivery."
        try:
            current = (
                await self.queued(session_id) if await self._running_control(session_id) else None
            )
        except Exception:
            current = None
        if current is None:
            presence = "The queue could not be checked."
        elif any(item.item_id == entry.item_id for item in current):
            presence = "The item was still listed at the last check."
        else:
            presence = "The item was no longer listed at the last check."
        return QueueReceipt(QueueMutation.UNCERTAIN, f"{reason} {presence}")

    async def replace_queued(
        self, session_id: SessionId, entry: QueueEntry, text: str
    ) -> QueueReceipt:
        """Remove one observed item, then hold its replacement — exactly once.

        The provider has no atomic replace, so this is two steps and both are reported. The
        removal is confirmed by a second read before anything is enqueued; if that read still
        shows the item, nothing is sent and the caller keeps its text. A refusal from the
        provider's own send rules is answered before anything is removed, so a bad replacement
        cannot cost the owner the message that was already waiting.
        """
        refusal = replacement_refusal(text)
        if refusal is not None:
            return QueueReceipt(QueueMutation.REFUSED, refusal)
        if not entry.replaceable:
            # Steer delivers into the running turn; this project has not qualified that act.
            return QueueReceipt(
                QueueMutation.NOT_ATTEMPTED,
                "That message is delivered mid-turn and cannot be replaced here.",
            )
        async with self._locks.for_session(session_id):
            current, receipt = await self._match_queued(session_id, entry)
            if current is None:
                return receipt
            control = await self._running_control(session_id)
            if control is None:
                return QueueReceipt(QueueMutation.UNAVAILABLE)
            if not getattr(control, "affirmative_cancellation", True):
                return QueueReceipt(
                    QueueMutation.UNCERTAIN,
                    "the replacement was withheld because OpenCode cannot confirm a "
                    "cancellation rather than a delivery. Your text is kept; send it to the "
                    "session manually if you still want it.",
                )
            # **Nothing is removed while a turn is running.** The provider has no atomic
            # replace: delivery only happens at a turn boundary, so "no turn is running" is
            # the one condition under which a removal cannot be a delivery in progress.
            try:
                working = await control.working(session_id)
            except Exception:
                _LOG.exception("reading whether %s has a turn running failed", session_id)
                return QueueReceipt(QueueMutation.UNKNOWN)
            if working is not False:
                return QueueReceipt(
                    QueueMutation.NOT_ATTEMPTED,
                    "the agent is working, so a delivered message could not be told from a "
                    "cancelled one. Nothing was changed.",
                )
            try:
                removed = await control.cancel_queued(session_id, entry.item_id)
            except Exception:
                _LOG.exception("removing the queued prompt on %s failed", session_id)
                removed = None
            if not removed:
                return await self._uncertain_cancel(session_id, entry, removed)
            if not await self._removal_confirmed(session_id, entry.item_id):
                return QueueReceipt(QueueMutation.NOT_ATTEMPTED)
            try:
                held = await control.enqueue(
                    session_id,
                    text,
                    token=uuid4().hex,
                    delivery=entry.delivery,
                )
            except Exception:
                _LOG.exception("holding the replacement prompt on %s failed", session_id)
                return QueueReceipt(QueueMutation.REMOVED_NOT_REPLACED)
            if not held:
                return QueueReceipt(QueueMutation.REMOVED_NOT_REPLACED)
            return QueueReceipt(QueueMutation.REPLACED)

    async def _match_queued(
        self, session_id: SessionId, entry: QueueEntry
    ) -> tuple[QueueEntry | None, QueueReceipt]:
        """The item as it is now, or the receipt saying why it is not the one that was shown."""
        if await self._running_control(session_id) is None:
            return None, QueueReceipt(QueueMutation.UNAVAILABLE)
        current = await self.queued(session_id)
        if current is None:
            return None, QueueReceipt(QueueMutation.UNKNOWN)
        for item in current:
            if item.item_id == entry.item_id:
                if item.delivery == entry.delivery and item.text == entry.text:
                    return item, QueueReceipt(QueueMutation.CANCELLED)
                return None, QueueReceipt(QueueMutation.CHANGED)
        return None, QueueReceipt(QueueMutation.GONE)

    async def _removal_confirmed(self, session_id: SessionId, item_id: str) -> bool:
        """Whether a fresh read no longer shows the item. An unreadable queue is not a yes."""
        current = await self.queued(session_id)
        if current is None:
            return False
        return all(item.item_id != item_id for item in current)

    async def _running_control(self, session_id: SessionId):
        record = await self._store.get(session_id)
        if record is None or record.state is not SessionState.RUNNING:
            return None
        return self._control.get(record.profile_id)

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        """The permission request this session is blocked on, when its provider can be asked.

        Read at call time, never cached: the ask exists while the agent waits, and a surface
        that asked a moment ago may be showing a request that has since been answered.
        """
        control = await self._running_control(session_id)
        if control is None:
            return None
        try:
            return await control.pending_permission(session_id)
        except Exception:
            _LOG.exception("reading the pending permission for %s failed", session_id)
            return None

    async def answer_permission(
        self,
        session_id: SessionId,
        request_id: str,
        answer: PermissionAnswer,
        *,
        expected: PendingPermission | None = None,
    ) -> bool:
        if expected is None or request_id != expected.request_id:
            return False
        return await self.answer_ask(session_id, expected, answer) is AskOutcome.ANSWERED

    async def waiting_ask(self, session_id: SessionId) -> AskReading:
        """The permission ask this session waits on, for any agent that takes an answer from
        outside its pane. `pending_permission` knows only those answered over their own server,
        and is what the console asks: it shows the pane the others are answered in."""
        return await self._asking.read(session_id)

    async def answer_ask(
        self, session_id: SessionId, expected: PendingPermission, answer: PermissionAnswer
    ) -> AskOutcome:
        """The owner's one answer to the ask they were shown."""
        return await self._asking.answer(session_id, expected, answer)

    async def pending_form(self, session_id: SessionId) -> PendingForm | None:
        """The form this session is blocked on, when its provider can be asked."""
        control = await self._running_control(session_id)
        if control is None:
            return None
        try:
            return await control.pending_form(session_id)
        except Exception:
            _LOG.exception("reading the pending form for %s failed", session_id)
            return None

    async def answer_form(
        self,
        session_id: SessionId,
        form_id: str,
        answer: dict[str, str],
        *,
        expected: PendingForm | None = None,
    ) -> bool:
        if (
            expected is None
            or expected.form_id != form_id
            or not answerable_form(expected)
            or set(answer) != {field.key for field in expected.fields}
        ):
            return False
        for field in expected.fields:
            value = answer[field.key]
            if not isinstance(value, str) or (
                value not in {option.value for option in field.options}
                and not (field.custom and value.strip() and len(value) <= MAX_ANSWER_CHARS)
            ):
                return False
        return await self._settle_ask(session_id, expected, dict(answer))

    async def cancel_form(
        self, session_id: SessionId, form_id: str, *, expected: PendingForm | None = None
    ) -> bool:
        if expected is None or expected.form_id != form_id:
            return False
        return await self._settle_ask(session_id, expected, None)

    async def _settle_ask(
        self, session_id: SessionId, expected: PendingForm, answer: dict[str, str] | None
    ) -> bool:
        """Serialize decisions, claim sibling choices together and never retry a lost reply."""
        async with self._locks.for_session(session_id):
            control = await self._running_control(session_id)
            if control is None:
                return False
            try:
                pending = await control.pending_form(session_id)
                if pending != expected or not expected.generation:
                    return False
                identity = expected.form_id
                # Store an opaque claim only. Both frontends and every sibling decision
                # share it, even if the provider times out after accepting a reply.
                key = sha256(repr((False, expected.generation, identity)).encode()).hexdigest()
                if not await self._store.claim_idempotency_key("ask:" + key):
                    return False
                if answer is None:
                    return await control.cancel_form(session_id, identity, expected=expected)
                return await control.answer_form(session_id, identity, answer, expected=expected)
            except Exception:
                _LOG.warning("Could not confirm the decision for %s", session_id)
                return False

    async def _require_session(self, session_id: SessionId) -> SessionRecord:
        record = await self._store.get(session_id)
        if record is None:
            raise SessionNotFoundError(str(session_id))
        return record
