"""Set each launched session's permission preset on its provider's shared server.

A preset is not a launch argument (`domain.profiles.PermissionPreset`): a provider whose threads
live on a shared server takes it after launch, through `ports.thread_permissions`. So a launch
records what it asked for (`PermissionBindings.state`), its pane comes up on the provider's own
default, and this pass applies the preset once the session's thread is known.

**Which thread.** The conversation the pane runs now: the id it was resumed from, the thread its
binding names (DEC-138), or, within DEC-202's two bounds, a trusted hook conversation mark. Never an
unbounded folder-or-time guess (DEC-128, DEC-134); the pass cannot even ask the server what is
loaded. A mark that cannot be trusted sets nothing and records why on the session's page.

**Which sessions.** Running ones that have a state row. A session with no row was launched with
flags by an older build and runs off the shared server, so nothing is applied to it. The
provider's own default asks for nothing and counts as applied.

**When it gives up.** One failure is retried on the next pass. A second is recorded with its
reason and stands: it is not tried again until the owner asks for a preset again or this run of
the service sees the server become a different one. A server that restarted has forgotten the
setting, so a changed server identity re-applies an applied preset once.

**A thread the server does not have yet is waited for.** A resumed pane is running before its
agent has loaded the conversation, and after a server restart every pane loads its thread
again. For `LOAD_GRACE_SECONDS` that refusal is tried again each pass and counts as nothing;
only after it is it a failure.

It is a pass in `serve`, like the binder it follows, because only `serve` acts on panes
unattended (DEC-115) and a restart finds the state rows and carries on.
"""

from __future__ import annotations

import asyncio
import logging
import os
import stat
import unicodedata
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Protocol

from remote_agents.application.model_defaults import ModelDefault
from remote_agents.application.permission_presets import permission_label
from remote_agents.application.thread_binding import LIVE_STATES
from remote_agents.domain.models import ProfileId, SessionId, SessionRecord, SessionState
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.rollover import RolloverKind
from remote_agents.ports.live_permissions import LivePermissions
from remote_agents.ports.model_default import (
    ModelDefaultOutcome,
    SessionModelDefaultApplier,
)
from remote_agents.ports.permission_bindings import PermissionBindings, PermissionState
from remote_agents.ports.rollover_store import Rollover
from remote_agents.ports.thread_permissions import ThreadPermissions, ThreadPermissionsError
from remote_agents.ports.turn_interrupt import (
    UNTRUSTED_CONVERSATION_PREFIX,
    ConversationResolution,
)

_LOG = logging.getLogger(__name__)

#: The least time between a failed apply and its one retry: one pass of `serve`. A caller
#: waiting on a session looks more often than that, and must not spend both tries at once.
RETRY_SECONDS = 3.0
#: How long a thread may be missing from the server before that is a failure. Longer than a
#: caller's patience, so a caller's work is held while the pass still waits for the thread.
LOAD_GRACE_SECONDS = 60.0
#: How long a caller about to type automatic work waits for a bound session's preset.
APPLY_PATIENCE_SECONDS = 30.0
#: How often such a caller looks again.
_WAIT_SECONDS = 1.0
_TRIES = 2

#: Said in the one notice a failed binding gets when a preset is owed (`preset_owed`), so it
#: carries what the binder's own notice would have said too.
UNBOUND_REASON = "its thread could not be bound, so its handoffs will refuse too"
NOT_IN_TIME_REASON = "its permissions were not applied in time"
ENDED_REASON = "the session has ended"
#: What a caller records when it did not type because of this: a key each surface words.
PERMISSIONS_HELD = "permissions"
_UNEXPECTED_REASON = "the apply failed unexpectedly"
MODEL_DEFAULT_FAILURE_PREFIX = "default model: "
"""Stored on the session's page when giving a new session its default model was refused."""


def _as_model_failure(reason: str) -> str:
    return f"{MODEL_DEFAULT_FAILURE_PREFIX}{reason}"


def is_model_default_failure(failure: str | None) -> bool:
    return failure is not None and failure.startswith(MODEL_DEFAULT_FAILURE_PREFIX)


@dataclass(frozen=True, slots=True)
class Readiness:
    """Whether automatic work may be typed into a session, and what stands in the way."""

    bound: bool = True
    """Its thread is bound, or it needs no binding. Unbound, its handoffs would refuse."""
    unapplied: str | None = None
    """Why its preset is not on the server, so the pane runs on the provider's own default.
    None when nothing is owed. Owner-readable, and holds no secret."""


READY = Readiness()


def permissions_notice(
    record: SessionRecord, project_name: str, reason: str, *, held: bool = False
) -> str:
    """The one sentence both surfaces say about a session whose preset was not applied
    (DEC-091). `reason` is the port's own: short, and holding no secret. `held` is a
    session-addressed live change that keeps its current mode for the next pass, rather than
    a session left on the agent's own configuration."""
    if held:
        return (
            f"{record.display.agent_label} in {project_name} #{record.display.sequence} "
            f"permissions change is held: {reason}. It keeps its current mode."
        )
    if is_model_default_failure(reason):
        detail = reason.removeprefix(MODEL_DEFAULT_FAILURE_PREFIX)
        return (
            f"{record.display.agent_label} in {project_name} #{record.display.sequence} could "
            f"not be given its default model: {detail}. It keeps the agent's own default model."
        )
    return (
        f"{record.display.agent_label} in {project_name} #{record.display.sequence} could not "
        f"be given its permissions: {reason}. It runs on the agent's own configuration, and "
        "nothing automatic is typed into it."
    )


def permission_state_line(
    launched_with: PermissionPreset | None,
    state: PermissionState | None,
    *,
    changes_live: bool = True,
    agent_label: str | None = None,
    retries_failure: bool = False,
) -> str | None:
    """What session inspection says about the preset on the server, on both surfaces, or None
    when there is nothing to say. `launched_with` is the launch snapshot. An agent told at launch
    (`changes_live` False) has no server to confirm anything and can only be changed in its pane.
    `agent_label` is the session's display name, which the held and failed sentences carry.
    `retries_failure` says a refusal is kept for the next pass (a session-addressed live
    change) instead of standing as a failure (a thread-addressed change restores instead)."""
    if not changes_live:
        return "change it in the pane"
    if state is None:
        # No state row: an agent told at launch has no server to confirm anything, and an agent
        # with no snapshot says nothing about its launch; otherwise the current choice is not
        # known until the first live change reads the pane or sets the rules.
        if launched_with is None or launched_with is PermissionPreset.PROVIDER_DEFAULT:
            return None
        return "not known until changed"
    if is_model_default_failure(state.failure):
        detail = state.failure.removeprefix(MODEL_DEFAULT_FAILURE_PREFIX)
        outcome = f"default model refused: {detail}"
        if (
            state.applied is state.requested
            and state.requested is not PermissionPreset.PROVIDER_DEFAULT
        ):
            outcome += "; permissions applied"
        if launched_with is not state.requested:
            return f"now {permission_label(state.requested)}; {outcome}"
        return outcome
    if state.failure is not None:
        if retries_failure:
            outcome = (
                f"{agent_label} permissions change is held: {state.failure}"
                if agent_label is not None
                else f"held: {state.failure}"
            )
        else:
            outcome = (
                f"{agent_label} permissions change failed: {state.failure}"
                if agent_label is not None
                else f"not applied: {state.failure}"
            )
        if state.failure.startswith(UNTRUSTED_CONVERSATION_PREFIX):
            outcome += "; act in the pane"
        if launched_with is not state.requested:
            return f"requested {permission_label(state.requested)}; {outcome}"
        return outcome
    if state.requested is PermissionPreset.PROVIDER_DEFAULT:
        # Nothing is sent for it, so nothing was confirmed: "applied" read as a check that
        # never ran (close-out demo, 2026-11-14).
        outcome = "nothing to apply"
    elif state.applied is state.requested:
        outcome = "applied"
    else:
        outcome = (
            f"{agent_label} permissions change is held"
            if agent_label is not None
            else "not applied yet"
        )
    if launched_with is not state.requested:
        # A live change moved it since launch, or no launch snapshot was stored: the launch
        # snapshot no longer says what it asks.
        return f"now {permission_label(state.requested)}; {outcome}"
    return outcome


def permission_inspection_fact(
    launched_with: PermissionPreset | None,
    state: PermissionState | None,
    *,
    changes_live: bool,
    agent_label: str,
    retries_failure: bool = False,
) -> str:
    """The sentence both surfaces show on a session's page about its permissions."""
    if launched_with is None:
        fact = "Launch permissions: not known until changed"
    else:
        fact = f"Launch permissions: {permission_label(launched_with)} (requested at launch)"
    applied = permission_state_line(
        launched_with,
        state,
        changes_live=changes_live,
        agent_label=agent_label,
        retries_failure=retries_failure,
    )
    if applied is None:
        return fact
    return f"{fact}; {applied}"


async def preset_owed(bindings: PermissionBindings, session_id: SessionId) -> bool:
    """Whether this session asks for a preset the server must be given.

    For such a session a binding that gave up is reported once, by the permission notice, so
    whoever would tell the unbound notice asks this first.
    """
    state = await bindings.state(session_id)
    return state is not None and state.requested is not PermissionPreset.PROVIDER_DEFAULT


class PermissionFailureWatch:
    """Which sessions' presets failed to apply since this surface last looked.

    The console is another process and is not told by the pass, so it reads the store, as
    `UnboundWatch` does. Its first look only learns what is already there. A session whose
    failure cleared and came back is news again.
    """

    def __init__(
        self,
        bindings: PermissionBindings,
        sessions: Callable[[], Awaitable[Sequence[SessionRecord]]],
    ) -> None:
        self._bindings = bindings
        self._sessions = sessions
        self._seen: set[str] | None = None

    async def newly_failed(self) -> tuple[tuple[SessionRecord, str], ...]:
        failed = []
        for record in await self._sessions():
            state = await self._bindings.state(record.session_id)
            if state is not None and state.failure is not None:
                failed.append((record, state.failure))
        keys = {str(record.session_id) for record, _ in failed}
        fresh = (
            ()
            if self._seen is None
            else tuple(pair for pair in failed if str(pair[0].session_id) not in self._seen)
        )
        self._seen = keys
        return fresh


class ApplyStep(Enum):
    """What one look at a session found."""

    APPLIED = "applied"
    """Nothing is owed: applied, or a session this pass never touches."""
    WAITING = "waiting"
    FAILED = "failed"
    """The failure was recorded on this look."""
    OVER = "over"
    """A failure recorded earlier stands."""


@dataclass(slots=True)
class _Attempt:
    requested: PermissionPreset
    failures: int = 0
    failed_at: datetime | None = None
    not_loaded_since: datetime | None = None
    """When the server first said it does not have the thread, while that is still waited out."""


def handoff_grant(rollover: Rollover, session_id: SessionId) -> tuple[Path, ...]:
    """The folder a rollover's successor may also write: its source's handoff folder, or none.

    The owner's ruling on BL-144 (2026-11-19, "Grant the handoff folder"): a successor whose
    handoff root is **another project** writes its acceptance there, so a sandboxed preset lets
    it write exactly `<source root>/.claude/handoffs`. A successor in the same checkout already
    writes it, and gets nothing. Only a workflow rollover carrying the handoff root to the
    successor (a version-2 target, as `--handoff-root` is typed) qualifies.
    """
    if rollover.successor_session_id != session_id or rollover.kind is not RolloverKind.WORKFLOW:
        return ()
    root, target = rollover.source_root, rollover.target
    if root is None or target is None or target.version != 2:
        return ()
    destination = target.destination.root
    if root == destination or root.is_relative_to(destination):
        return ()
    folder = root / ".claude" / "handoffs"
    return (folder,) if _real_handoff_folder(folder) else ()


def _real_handoff_folder(folder: Path) -> bool:
    """Whether `folder` is safe to grant: absolute, no `..`, no control or format character,
    and `.claude` and `handoffs` both real directories of this user, not links (Stage 3 gate).

    The predecessor can write its own checkout, so a `handoffs` it made a link would otherwise
    carry the grant to wherever the link points. A folder that fails gets no grant, and the
    session is still given its plain preset: one extra root never costs it its permissions.
    """
    text = str(folder)
    if (
        not folder.is_absolute()
        or ".." in folder.parts
        or any(unicodedata.category(ch).startswith("C") for ch in text)
    ):
        return False
    for path in (folder.parent, folder):
        try:
            found = os.lstat(path)
        except OSError:
            return False
        if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.getuid():
            return False
    return True


class _OpenRollovers(Protocol):
    async def open_rollovers(self) -> tuple[Rollover, ...]: ...


def handoff_grants(
    rollovers: _OpenRollovers,
) -> Callable[[SessionRecord], Awaitable[tuple[Path, ...]]]:
    """Each session's grant, read off the open rollover it is the successor of (BL-144).

    Read at each look, and the pass re-applies when the answer changes: a grant that appears
    after an apply without it is sent, and one whose rollover has ended is withdrawn by an
    apply without it, since the thread keeps what it was last sent. A service restart forgets
    what was sent, so a grant still open is sent once more, and one that ended while the
    service was down stays on the thread until its next apply (DEC-148).
    """

    async def grants(record: SessionRecord) -> tuple[Path, ...]:
        for rollover in await rollovers.open_rollovers():
            if rollover.successor_session_id == record.session_id:
                return handoff_grant(rollover, record.session_id)
        return ()

    return grants


class PermissionApplyPass:
    """One pass over running sessions that are owed a preset. Everything outside is handed in."""

    def __init__(
        self,
        bindings: PermissionBindings,
        *,
        sessions: Callable[[], Awaitable[Sequence[SessionRecord]]],
        appliers: Mapping[str, ThreadPermissions],
        thread_of: Callable[[str, str], str | None],
        live_appliers: Mapping[str, LivePermissions] | None = None,
        unbound: Callable[[str], bool] | None = None,
        bound: Callable[..., Awaitable[bool]] | None = None,
        notify: Callable[[SessionRecord, str], Awaitable[None]] | None = None,
        told_elsewhere: Callable[[SessionId], Awaitable[bool]] | None = None,
        writable_roots: Callable[[SessionRecord], Awaitable[tuple[Path, ...]]] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        resolve_conversation: (
            Callable[[SessionId], Awaitable[ConversationResolution]] | None
        ) = None,
        model_defaults: Callable[[ProfileId], Awaitable[ModelDefault | None]] | None = None,
        session_model_appliers: Mapping[str, SessionModelDefaultApplier] | None = None,
    ) -> None:
        """`appliers` maps each profile that takes a preset after launch to its port.

        `thread_of` names a fresh session's bound thread, given the session and its profile,
        and `unbound` says its binding gave up; both read files, so they run off the loop.
        `bound` is the binder's own wait. `notify` tells the owner about a failure that now
        stands, once, unless `told_elsewhere` says another report will name it (a rollover's).
        `resolve_conversation` resolves the conversation the pane runs now (a trusted mark
        within DEC-202's bounds, then the resumed id, then the binding); when it names a mark,
        a restart recognises an already-applied mark by `PermissionBindings.applied_at`.
        `model_defaults` resolves the stored default model and effort for a profile; a fresh
        session on a `told after launch` agent gets it once, after it is bound, by this pass.
        `session_model_appliers` are the providers whose default is applied by session id over
        their own server (OpenCode); thread-addressed providers apply it with `apply_model`.
        """
        self._bindings = bindings
        self._sessions = sessions
        self._appliers = dict(appliers)
        # A provider whose preset is applied to its thread keeps that path even when it also
        # declares live choices, so its session-addressed applier is not registered here.
        self._live_appliers = {
            profile: applier
            for profile, applier in (live_appliers or {}).items()
            if profile not in self._appliers
        }
        self._thread_of = thread_of
        self._unbound = unbound
        self._bound = bound
        self._notify = notify
        self._told_elsewhere = told_elsewhere
        #: Folders a session's sandboxed preset also lets it write (`handoff_grants`, BL-144).
        self._writable_roots = writable_roots
        #: The roots each session's last apply in this process carried. A grant that appears
        #: after an apply without it (the successor recorded after a background apply), or goes
        #: when its rollover ends, is owed a re-apply: the thread keeps what it was last sent.
        self._granted: dict[str, tuple[Path, ...]] = {}
        self._now = now
        self._sleep = sleep
        self._attempts: dict[str, _Attempt] = {}
        #: The server a standing failure was recorded under, None when it could not be read.
        self._failed_under: dict[str, str | None] = {}
        #: Session-addressed refusals that another pass cannot clear: requested preset and its
        #: reason. Cleared by a success or a new request.
        self._live_standing: dict[str, tuple[PermissionPreset, str]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        #: The thread each session was last successfully applied to in this process. A
        #: trusted mark that names another thread is applied there even while the state row
        #: still says the requested preset was applied.
        self._applied_threads: dict[str, str] = {}
        #: The present conversation resolver: trusted mark, then resumed id, then binding.
        self._resolve_conversation = resolve_conversation
        self._model_defaults = model_defaults
        self._session_model_appliers = dict(session_model_appliers or {})
        #: Sessions already given their default model in this run, and those whose default was
        #: refused (so a standing refusal is not tried again every pass).
        self._model_given: set[str] = set()
        self._model_failed: dict[str, str] = {}
        self._model_attempts: dict[str, _Attempt] = {}

    @property
    def tracked(self) -> frozenset[str]:
        """The sessions this pass holds anything in memory for."""
        return (
            frozenset(self._attempts)
            | frozenset(self._failed_under)
            | frozenset(self._live_standing)
            | frozenset(self._locks)
            | frozenset(self._granted)
            | frozenset(self._applied_threads)
            | frozenset(self._model_given)
            | frozenset(self._model_failed)
            | frozenset(self._model_attempts)
        )

    async def run_once(self) -> None:
        records = await self._sessions()
        # From a list that was read: an empty stand-in for a failed read would forget everyone.
        live = {str(record.session_id) for record in records}
        for key in self.tracked - live:
            self._attempts.pop(key, None)
            self._failed_under.pop(key, None)
            self._live_standing.pop(key, None)
            self._locks.pop(key, None)
            self._granted.pop(key, None)
            self._applied_threads.pop(key, None)
            self._model_given.discard(key)
            self._model_failed.pop(key, None)
            self._model_attempts.pop(key, None)
        for record in records:
            if record.state is not SessionState.RUNNING:
                continue
            profile = str(record.profile_id)
            if profile not in self._appliers and profile not in self._live_appliers:
                continue
            try:
                await self._look(record)
            except Exception:
                # One session's store or server trouble must not cost the others their preset.
                _LOG.exception("the permission pass could not look at %s", record.session_id)

    async def wait_ready(
        self, session_id: SessionId, profile_id: ProfileId | None = None, *, tell: bool = False
    ) -> Readiness:
        """Whether this session may be typed automatic work: bound, then applied. Bounded.

        The bound is the binder's own wait, then `APPLY_PATIENCE_SECONDS` of looking again, plus
        the time the applies themselves take: at most two, each under the port's own deadline.
        A resumed session is never asked for a binding: its thread is the one it resumed.
        `tell` is the binder's: whether it reports an unbound session itself.
        """
        record = await self._record(session_id)
        profile = profile_id if profile_id is not None else getattr(record, "profile_id", None)
        if profile is None:
            return Readiness(unapplied=ENDED_REASON)
        bound = True
        if self._bound is not None and (record is None or record.resume_source_id is None):
            try:
                bound = await self._bound(session_id, profile, tell=tell)
            except Exception:
                # Unbound is the safe reading of a wait that failed, and it says nothing about
                # permissions: a provider that takes no preset is still owed none.
                _LOG.exception("waiting for the binding of %s failed", session_id)
                bound = False
        if str(profile) not in self._appliers and str(profile) not in self._live_appliers:
            return Readiness(bound=bound)
        waited = 0.0
        while True:
            record = await self._record(session_id)
            if record is None or record.state not in LIVE_STATES:
                return Readiness(bound=bound, unapplied=ENDED_REASON)
            step = (
                await self._look(record)
                if record.state is SessionState.RUNNING
                else ApplyStep.WAITING
            )
            if step is ApplyStep.APPLIED:
                return Readiness(bound=bound)
            # Unbound, the binder has already waited: one look says whether a preset is owed.
            if step is not ApplyStep.WAITING or not bound or waited >= APPLY_PATIENCE_SECONDS:
                state = await self._bindings.state(session_id)
                failure = None if state is None else state.failure
                if is_model_default_failure(failure) and (
                    state is not None
                    and (
                        state.requested is PermissionPreset.PROVIDER_DEFAULT
                        or state.applied is state.requested
                    )
                ):
                    failure = None
                if step is ApplyStep.OVER and failure is None:
                    return Readiness(bound=bound)
                return Readiness(bound=bound, unapplied=failure or NOT_IN_TIME_REASON)
            await self._sleep(_WAIT_SECONDS)
            waited += _WAIT_SECONDS

    async def _record(self, session_id: SessionId) -> SessionRecord | None:
        return next(
            (seen for seen in await self._sessions() if seen.session_id == session_id), None
        )

    async def _look(self, record: SessionRecord) -> ApplyStep:
        """One look at a session, telling the owner when it found a failure that now stands."""
        step = await self._step(record)
        if step is ApplyStep.FAILED and self._notify is not None:
            try:
                elsewhere = self._told_elsewhere is not None and await self._told_elsewhere(
                    record.session_id
                )
                state = None if elsewhere else await self._bindings.state(record.session_id)
                if state is not None and state.failure is not None:
                    await self._notify(record, state.failure)
            except Exception:
                _LOG.exception("the permission notice for %s could not be sent", record.session_id)
        return step

    async def _step(self, record: SessionRecord) -> ApplyStep:
        profile = str(record.profile_id)
        if profile in self._live_appliers:
            return await self._live_step(record, self._live_appliers[profile])
        applier = self._appliers.get(profile)
        if applier is None:
            return ApplyStep.APPLIED
        key = str(record.session_id)
        async with self._locks.setdefault(key, asyncio.Lock()):
            state = await self._bindings.state(record.session_id)
            if state is None:
                return ApplyStep.APPLIED
            if is_model_default_failure(state.failure):
                self._model_failed[key] = state.failure.removeprefix(MODEL_DEFAULT_FAILURE_PREFIX)
            if state.requested is PermissionPreset.PROVIDER_DEFAULT:
                # Nothing is sent for this preset, but a conversation mark that cannot be
                # trusted still leaves the session's controls unoffered; the page must say so.
                resolution = await self._resolution(record)
                if resolution.refusal is not None:
                    if state.failure != resolution.refusal:
                        if not await self._bindings.mark_failed(
                            record.session_id,
                            resolution.refusal,
                            requested=state.requested,
                            daemon=None,
                        ):
                            return ApplyStep.WAITING
                    return ApplyStep.OVER
                if is_model_default_failure(state.failure):
                    return ApplyStep.OVER
                resolved = await self._owed_model_default(record, state, key)
                if resolved is not None:
                    thread = resolution.thread
                    if thread is None:
                        if self._unbound is None or not await asyncio.to_thread(self._unbound, key):
                            return ApplyStep.WAITING
                        return await self._fail_model_only(record.session_id, state, UNBOUND_REASON)
                    return await self._apply_thread_model(record, state, applier, thread, resolved)
                if state.failure is not None:
                    await self._bindings.mark_applied(record.session_id, state.requested, "")
                return ApplyStep.APPLIED
            identity = await self._identity(applier)
            roots = await self._roots(record)
            resolution = await self._resolution(record)
            if resolution.refusal is not None:
                return await self._fail(record.session_id, state, resolution.refusal, identity)
            thread = resolution.thread
            if state.failure is None:
                self._failed_under.pop(key, None)
                remembered = self._applied_threads.get(key)
                if resolution.from_mark and remembered is None and thread is not None:
                    # After a service restart the in-process memory is gone. A mark written
                    # before the last confirmed apply is the thread it covered; a newer one is
                    # a `/new` or `/resume` that needs the preset again.
                    recorded_at = await self._applied_at(record.session_id)
                    if (
                        recorded_at is not None
                        and resolution.marked_at is not None
                        and resolution.marked_at < recorded_at
                    ):
                        remembered = thread
                        self._applied_threads[key] = thread
                if (
                    state.applied is state.requested
                    and identity in (None, state.daemon)
                    and roots == self._granted.get(key, ())
                    and (
                        not resolution.from_mark
                        or (remembered is not None and remembered == thread)
                    )
                ):
                    self._attempts.pop(key, None)
                    if resolution.from_mark and thread is not None:
                        self._applied_threads[key] = thread
                    resolved = await self._owed_model_default(record, state, key)
                    if resolved is not None and thread is not None:
                        return await self._apply_thread_model(
                            record, state, applier, thread, resolved
                        )
                    return ApplyStep.APPLIED
            elif state.failure.startswith(UNTRUSTED_CONVERSATION_PREFIX):
                # A refusal is re-checked each pass: once its bounds hold again, apply afresh.
                self._failed_under.pop(key, None)
                self._applied_threads.pop(key, None)
            elif key not in self._failed_under:
                # Recorded by an earlier run of the service, which told the owner then. It
                # stands, unless it names the server it happened under and that server is gone:
                # a service and daemon restarted together (a reboot) see only the new one, so
                # remembering the current identity here would never try again (release review).
                if state.daemon is None or identity is None or identity == state.daemon:
                    # The failure's own daemon when this look could not read one, so a daemon
                    # that was only starting is not taken for a new one next time.
                    self._failed_under[key] = identity if identity is not None else state.daemon
                    return ApplyStep.OVER
            elif identity is None or identity == self._failed_under[key]:
                return ApplyStep.OVER
            if thread is None:
                # Not bound yet, or never asked to be. A launch that writes a state row asks
                # for a binding too, so a session that waits here for ever is one whose launch
                # was interrupted between the two, and its pane never came up.
                if self._unbound is None or not await asyncio.to_thread(self._unbound, key):
                    return ApplyStep.WAITING
                return await self._fail(record.session_id, state, UNBOUND_REASON, identity)
            attempt = self._attempts.get(key)
            if attempt is None or attempt.requested is not state.requested:
                attempt = self._attempts[key] = _Attempt(state.requested)
            if attempt.failed_at is not None:
                since = (self._now() - attempt.failed_at).total_seconds()
                if since < 0:
                    # The clock stepped back: the gap starts again, and is never waited twice.
                    attempt.failed_at = self._now()
                    return ApplyStep.WAITING
                if since < RETRY_SECONDS:
                    return ApplyStep.WAITING
            try:
                await applier.apply(thread, state.requested, writable_roots=roots)
            except ThreadPermissionsError as error:
                reason = error.reason
                if error.not_loaded:
                    now = self._now()
                    attempt.not_loaded_since = attempt.not_loaded_since or now
                    waited = (now - attempt.not_loaded_since).total_seconds()
                    if 0 <= waited < LOAD_GRACE_SECONDS:
                        # Not a try: the pane is still loading its thread. Looked at again
                        # after the same gap as a retry.
                        attempt.failed_at = now
                        return ApplyStep.WAITING
                    return await self._fail(record.session_id, state, reason, identity)
                attempt.not_loaded_since = None
            except Exception:
                # Not the port's error, so not its vetted reason: the text stays in the log.
                _LOG.exception("applying permissions to %s failed unexpectedly", key)
                reason = _UNEXPECTED_REASON
            else:
                self._attempts.pop(key, None)
                self._failed_under.pop(key, None)
                self._granted[key] = roots
                if not await self._bindings.mark_applied(
                    record.session_id, state.requested, identity or ""
                ):
                    # Another preset was asked for during the apply: that one is owed now.
                    return ApplyStep.WAITING
                self._applied_threads[key] = thread
                resolved = await self._owed_model_default(record, state, key)
                if resolved is not None:
                    return await self._apply_thread_model(record, state, applier, thread, resolved)
                return ApplyStep.APPLIED
            attempt.failures += 1
            attempt.failed_at = self._now()
            if attempt.failures < _TRIES:
                return ApplyStep.WAITING
            return await self._fail(record.session_id, state, reason, identity)

    async def _applied_at(self, session_id: SessionId) -> datetime | None:
        lookup = getattr(self._bindings, "applied_at", None)
        if lookup is None:
            return None
        try:
            return await lookup(session_id)
        except Exception:
            _LOG.exception("the last apply time of %s could not be read", session_id)
            return None

    async def _resolution(self, record: SessionRecord) -> ConversationResolution:
        if self._resolve_conversation is not None:
            return await self._resolve_conversation(record.session_id)
        thread = record.resume_source_id
        if thread is None:
            thread = await asyncio.to_thread(
                self._thread_of, str(record.session_id), str(record.profile_id)
            )
        return ConversationResolution(thread=thread)

    async def _roots(self, record: SessionRecord) -> tuple[Path, ...]:
        """The session's grant, or none. A read that fails grants nothing: the narrower policy,
        and the one every session had before BL-144's ruling."""
        if self._writable_roots is None:
            return ()
        try:
            return tuple(await self._writable_roots(record))
        except Exception:
            _LOG.exception("the writable roots of %s could not be read", record.session_id)
            return ()

    async def _owed_model_default(
        self, record: SessionRecord, state: PermissionState, key: str
    ) -> ModelDefault | None:
        """The stored default model and effort this fresh session is still owed, or None.

        A resumed conversation keeps the model it had, and a session already given its default
        (persisted as `model_decided`) is never given it again, even across a service restart.
        """
        if self._model_defaults is None or record.resume_source_id is not None:
            return None
        if (
            state.model_decided
            or key in self._model_given
            or key in self._model_failed
            or is_model_default_failure(state.failure)
        ):
            return None
        attempt = self._model_attempts.get(key)
        if attempt is not None and attempt.requested is state.requested:
            if attempt.failed_at is not None:
                since = (self._now() - attempt.failed_at).total_seconds()
                if 0 <= since < RETRY_SECONDS:
                    return None
        try:
            resolved = await self._model_defaults(record.profile_id)
        except Exception:
            _LOG.exception("reading the default model for %s failed", record.profile_id)
            return None
        if resolved is None or resolved.adds_nothing:
            if await self._bindings.mark_model_decided(
                record.session_id, requested=state.requested
            ):
                self._model_given.add(key)
            return None
        return resolved

    async def _apply_thread_model(
        self,
        record: SessionRecord,
        state: PermissionState,
        applier: ThreadPermissions,
        thread: str,
        resolved: ModelDefault,
    ) -> ApplyStep:
        key = str(record.session_id)
        attempt = self._model_attempts.get(key)
        if attempt is None or attempt.requested is not state.requested:
            attempt = self._model_attempts[key] = _Attempt(state.requested)
        if attempt.failed_at is not None:
            since = (self._now() - attempt.failed_at).total_seconds()
            if since < 0:
                attempt.failed_at = self._now()
                return ApplyStep.WAITING
            if since < RETRY_SECONDS:
                return ApplyStep.WAITING
        try:
            await applier.apply_model(thread, resolved.model or "", resolved.effort)
        except ThreadPermissionsError as error:
            if error.not_loaded:
                now = self._now()
                attempt.not_loaded_since = attempt.not_loaded_since or now
                waited = (now - attempt.not_loaded_since).total_seconds()
                if 0 <= waited < LOAD_GRACE_SECONDS:
                    attempt.failed_at = now
                    return ApplyStep.WAITING
            reason = error.reason
        except Exception:
            _LOG.exception("applying the default model to %s failed unexpectedly", key)
            reason = _UNEXPECTED_REASON
        else:
            self._model_attempts.pop(key, None)
            if not await self._bindings.mark_model_applied(
                record.session_id, requested=state.requested
            ):
                return ApplyStep.WAITING
            self._model_given.add(key)
            return ApplyStep.APPLIED
        attempt.failures += 1
        attempt.failed_at = self._now()
        if attempt.failures < _TRIES:
            return ApplyStep.WAITING
        self._model_attempts.pop(key, None)
        return await self._fail_model_only(record.session_id, state, reason)

    async def _fail_model_only(
        self, session_id: SessionId, state: PermissionState, reason: str
    ) -> ApplyStep:
        key = str(session_id)
        if not await self._bindings.mark_model_failed(
            session_id, _as_model_failure(reason), requested=state.requested
        ):
            return ApplyStep.WAITING
        self._model_failed[key] = reason
        return ApplyStep.OVER

    async def _apply_session_model(
        self,
        record: SessionRecord,
        state: PermissionState,
        applier: SessionModelDefaultApplier,
        resolved: ModelDefault,
    ) -> ApplyStep:
        key = str(record.session_id)
        attempt = self._model_attempts.get(key)
        if attempt is None or attempt.requested is not state.requested:
            attempt = self._model_attempts[key] = _Attempt(state.requested)
        if attempt.failed_at is not None:
            since = (self._now() - attempt.failed_at).total_seconds()
            if since < 0:
                attempt.failed_at = self._now()
                return ApplyStep.WAITING
            if since < RETRY_SECONDS:
                return ApplyStep.WAITING
        try:
            outcome = await applier.set_model_default(
                record.session_id, resolved.model or "", resolved.effort
            )
        except Exception:
            _LOG.exception("applying the default model to %s failed unexpectedly", key)
            outcome = ModelDefaultOutcome.refused(_UNEXPECTED_REASON, retryable=True)
        if outcome.awaits_conversation:
            # Not a try, and nothing to hold work for: the first prompt may be what creates it.
            # The model stays owed, and each pass looks again.
            self._model_attempts.pop(key, None)
            return ApplyStep.APPLIED
        if outcome.applied:
            self._model_attempts.pop(key, None)
            if not await self._bindings.mark_model_applied(
                record.session_id, requested=state.requested
            ):
                return ApplyStep.WAITING
            self._model_given.add(key)
            return ApplyStep.APPLIED
        reason = outcome.reason or _UNEXPECTED_REASON
        if outcome.retryable:
            attempt.failures += 1
            attempt.failed_at = self._now()
            if attempt.failures < _TRIES:
                return ApplyStep.WAITING
        self._model_attempts.pop(key, None)
        return await self._fail_model_only(record.session_id, state, reason)

    async def _fail(
        self, session_id: SessionId, state: PermissionState, reason: str, identity: str | None
    ) -> ApplyStep:
        """Record a failure that stands. News only when none stood before.

        `state` was read before the apply, which can run for seconds. A preset asked for since
        then does not inherit this failure: nothing is recorded and the next look starts over.
        """
        key = str(session_id)
        self._attempts.pop(key, None)
        if (state.failure, state.daemon) != (reason, identity) and not (
            await self._bindings.mark_failed(
                session_id, reason, requested=state.requested, daemon=identity
            )
        ):
            self._failed_under.pop(key, None)
            return ApplyStep.WAITING
        self._failed_under[key] = identity
        if is_model_default_failure(reason):
            self._model_failed[key] = reason.removeprefix(MODEL_DEFAULT_FAILURE_PREFIX)
            return ApplyStep.OVER
        return ApplyStep.FAILED if state.failure is None else ApplyStep.OVER

    async def _live_step(self, record: SessionRecord, applier: LivePermissions) -> ApplyStep:
        """Apply a session-addressed change once and store its result.

        A retryable refusal is recorded so the session's page says it is held, and is retried
        on the next pass: a busy pane, a dialog or an unreachable server clears of its own. A
        refusal marked not retryable stands for that request until the owner picks again.
        """
        key = str(record.session_id)
        profile = str(record.profile_id)
        model_applier = self._session_model_appliers.get(profile)
        async with self._locks.setdefault(key, asyncio.Lock()):
            state = await self._bindings.state(record.session_id)
            if state is None:
                return ApplyStep.APPLIED
            if is_model_default_failure(state.failure):
                self._model_failed[key] = state.failure.removeprefix(MODEL_DEFAULT_FAILURE_PREFIX)
                return ApplyStep.OVER
            resolved = (
                await self._owed_model_default(record, state, key)
                if model_applier is not None
                else None
            )
            if state.requested is PermissionPreset.PROVIDER_DEFAULT:
                if resolved is not None and model_applier is not None:
                    return await self._apply_session_model(record, state, model_applier, resolved)
                return ApplyStep.APPLIED
            if state.failure is None and state.applied is state.requested:
                self._attempts.pop(key, None)
                self._live_standing.pop(key, None)
                if resolved is not None and model_applier is not None:
                    return await self._apply_session_model(record, state, model_applier, resolved)
                return ApplyStep.APPLIED
            standing = self._live_standing.get(key)
            if standing == (state.requested, state.failure):
                return ApplyStep.OVER
            previous_failure = state.failure
            retryable = True
            try:
                outcome = await applier.apply(record.session_id, state.requested)
                changed, reason = outcome.changed, outcome.reason
                retryable = outcome.retryable
            except Exception:
                _LOG.exception("applying permissions to %s failed unexpectedly", key)
                changed, reason = False, _UNEXPECTED_REASON
            if changed:
                self._attempts.pop(key, None)
                self._live_standing.pop(key, None)
                if not await self._bindings.mark_applied(record.session_id, state.requested, ""):
                    return ApplyStep.WAITING
                if resolved is not None and model_applier is not None:
                    return await self._apply_session_model(record, state, model_applier, resolved)
                return ApplyStep.APPLIED
            reason = reason or _UNEXPECTED_REASON
            if not retryable:
                self._live_standing[key] = (state.requested, reason)
            if previous_failure == reason:
                return ApplyStep.OVER
            if not await self._bindings.mark_failed(
                record.session_id, reason, requested=state.requested
            ):
                return ApplyStep.WAITING
            return ApplyStep.FAILED

    @staticmethod
    async def _identity(applier: ThreadPermissions) -> str | None:
        try:
            return await applier.server_identity()
        except Exception:
            _LOG.exception("the server identity could not be read")
            return None
