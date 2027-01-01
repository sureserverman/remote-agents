"""Shared choices and use case for managed launch permissions."""

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING

from remote_agents.domain.models import ProfileId, SessionId, SessionRecord, SessionState
from remote_agents.domain.profiles import PermissionPreset, stricter
from remote_agents.ports.permission_bindings import PermissionBindings, PermissionState
from remote_agents.ports.permission_setting import PermissionSettingPort
from remote_agents.ports.session_store import SessionStore

if TYPE_CHECKING:
    from remote_agents.ports.live_permissions import LivePermissions

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PermissionChoice:
    value: PermissionPreset
    label: str
    description: str
    note: str | None = None


PERMISSION_CHOICES = (
    PermissionChoice(
        PermissionPreset.APPROVE_FOR_ME,
        "Approve for me",
        "Work in the project, with automatic approval review.",
    ),
    PermissionChoice(
        PermissionPreset.ASK,
        "Ask me",
        "Work in the project, with approval requests reviewed by you.",
    ),
    PermissionChoice(
        PermissionPreset.FULL_ACCESS,
        "Full access",
        "Run without sandboxing or approval prompts. Choose deliberately.",
    ),
    PermissionChoice(
        PermissionPreset.PROVIDER_DEFAULT,
        "Agent's own configuration",
        "Send no mode; the agent uses its own configuration.",
    ),
)
#: The full non-default choice set (OD-3). Each agent declares its own subset through its
#: `live_permissions` factory; the provider's own configuration is a launch choice only, because
#: it sends the server nothing, so there is nothing to change a live session to.
LIVE_CHOICES = tuple(
    choice for choice in PERMISSION_CHOICES if choice.value is not PermissionPreset.PROVIDER_DEFAULT
)
#: How long a live change waits for the service's apply pass to report.
CHANGE_WAIT_SECONDS = 10.0
_CHANGE_POLL_SECONDS = 0.5
PERMISSION_TITLE = "Launch permissions"
PERMISSION_EFFECT = (
    "Applies to future managed sessions. Existing sessions keep their launch preset."
)
PERMISSION_INHERIT_LABEL = "Current default"


def permission_label(value: PermissionPreset | None) -> str:
    """Name a requested launch choice without claiming observed native policy."""
    if value is None:
        return PERMISSION_INHERIT_LABEL
    return next(choice.label for choice in PERMISSION_CHOICES if choice.value == value)


def permission_word(value: PermissionPreset | None) -> str:
    """The choice in at most 24 cells, where the row has one line."""
    if value is PermissionPreset.PROVIDER_DEFAULT:
        return "agent's own"
    return permission_label(value)


@dataclass(frozen=True, slots=True)
class PermissionChange:
    """What a live change did. `reason` is owner-readable, holds no secret, and is None only
    when it changed."""

    changed: bool
    preset: PermissionPreset
    reason: str | None = None
    again: bool = False
    """The session was on record with `preset` already, and it was sent afresh."""


def permission_change_sentence(change: PermissionChange) -> str:
    """The one line both surfaces say after a live change (DEC-091)."""
    if change.changed:
        label = permission_label(change.preset)
        return f"{label} applied again" if change.again else f"now {label}"
    return f"not {'applied again' if change.again else 'changed'}: {change.reason}"


def permission_refusal_sentence(reason: str) -> str:
    """The one line both surfaces say when Permissions is opened on a session no pick can
    change (`SessionPermissions.refusal`), instead of offering modes it would refuse."""
    return f"cannot change permissions: {reason}"


class PermissionSettings:
    """Read on each use so independent control surfaces observe saved changes."""

    def __init__(
        self,
        setting: PermissionSettingPort,
        *,
        profiles: Mapping[ProfileId, tuple[PermissionPreset, ...]] | None = None,
        names: Mapping[ProfileId, str] | None = None,
        launch_only: Collection[ProfileId] = (),
        limits: Mapping[ProfileId, str] | None = None,
        live_permissions: Mapping[ProfileId, LivePermissions] | None = None,
        thread_addressed: Collection[ProfileId] = (),
    ) -> None:
        """`profiles` are the presets each agent takes and `names` what it is called. `launch_only`
        are the agents told at launch, whose running sessions cannot be changed. `limits` is what
        an agent's vertical says about its own choices. `live_permissions` are the agents' live
        appliers, whose declared choices must be among the agent's launch choices.
        `thread_addressed` are the live agents whose change is carried by a shared-thread
        applier, whose failure restores the earlier mode instead of holding the new request."""
        self._setting = setting
        self.profiles = MappingProxyType(dict(profiles or {}))
        self._names = dict(names or {})
        self._launch_only = frozenset(launch_only)
        self._limits = dict(limits or {})
        self._live_permissions = dict(live_permissions or {})
        self._thread_addressed = frozenset(thread_addressed)
        for profile_id, declaration in self._live_permissions.items():
            supported = self.profiles.get(profile_id, ())
            declared = tuple(declaration.choices)
            if PermissionPreset.PROVIDER_DEFAULT in declared or any(
                preset not in supported for preset in declared
            ):
                raise ValueError(
                    "a live permission choice must be one this agent offers at launch, and "
                    "never its own configuration"
                )

    def live_choices(self, profile_id: ProfileId) -> tuple[PermissionChoice, ...]:
        """The choices this agent declares for a running session, in the shared order. Empty when
        the agent declares none: a launch choice is never offered live by default. The
        declaration's note, when it has one, rides on each choice for both surfaces to show."""
        declaration = self._live_permissions.get(profile_id)
        if declaration is None:
            return ()
        declared = set(declaration.choices)
        return tuple(
            replace(choice, note=declaration.note)
            for choice in PERMISSION_CHOICES
            if choice.value in declared
        )

    def changes_live(self, profile_id: ProfileId) -> bool:
        """Whether a running session of this agent can be given another preset."""
        return bool(self.live_choices(profile_id))

    def restores_on_failure(self, profile_id: ProfileId) -> bool:
        """Whether a failed live change restores the earlier mode instead of keeping the new
        request for the pass to retry (a shared-thread applier's failure restores)."""
        return profile_id in self._thread_addressed

    @property
    def live_permission_appliers(self) -> Mapping[ProfileId, LivePermissions]:
        """The declared session-addressed appliers, keyed by profile id."""
        return MappingProxyType(self._live_permissions)

    def title(self, profile_id: ProfileId) -> str:
        """What both surfaces call one agent's row, such as "Codex launch permissions"."""
        return f"{self._name(profile_id)} {PERMISSION_TITLE.lower()}"

    def row(self, profile_id: ProfileId) -> str:
        """What the row is called under the heading Launch permissions: the agent alone."""
        return self._name(profile_id)

    def word(self, profile_id: ProfileId, value: PermissionPreset | None) -> str:
        """The value of that row: the preset, or "none" for an agent that takes none."""
        return permission_word(value) if profile_id in self.profiles else "none"

    def value_label(self, profile_id: ProfileId, value: PermissionPreset | None) -> str:
        """The preset a row shows, and the choices its agent has no equivalent for."""
        lacking = self._lacking(profile_id)
        return permission_label(value) + (f" (no {', '.join(lacking)})" if lacking else "")

    def choices(self, profile_id: ProfileId) -> tuple[PermissionChoice, ...]:
        """The choices this agent can be started with, in the shared order."""
        supported = self.profiles.get(profile_id, ())
        return tuple(choice for choice in PERMISSION_CHOICES if choice.value in supported)

    def lacks(self, profile_id: ProfileId) -> str | None:
        """What is not offered for this agent and what its choices do not do, or None."""
        lacking = self._lacking(profile_id)
        said = [f"{self._name(profile_id)} has no {' or '.join(lacking)}."] if lacking else []
        said += [self._limits[profile_id]] if profile_id in self._limits else []
        return " ".join(said) or None

    @property
    def unoffered(self) -> dict[ProfileId, str]:
        """Each named agent that takes no preset, and what both surfaces say of it."""
        return {
            profile_id: f"{name} has no permissions to choose here. "
            f"It {self._as_it_is(profile_id)}."
            for profile_id, name in self._names.items()
            if profile_id not in self.profiles
        }

    def _as_it_is(self, profile_id: ProfileId) -> str:
        return f"runs with the access {self._name(profile_id)} gives"

    def _lacking(self, profile_id: ProfileId) -> tuple[str, ...]:
        supported = self.profiles.get(profile_id, ())
        return tuple(c.label for c in PERMISSION_CHOICES if c.value not in supported)

    def _name(self, profile_id: ProfileId) -> str:
        return self._names.get(profile_id, str(profile_id))

    async def read(self, profile_id: ProfileId) -> PermissionPreset:
        return await self._setting.read(profile_id)

    async def set(self, profile_id: ProfileId, value: PermissionPreset | str) -> None:
        try:
            preset = PermissionPreset(value)
        except (TypeError, ValueError):
            raise ValueError("unknown permission preset") from None
        if preset not in self.profiles.get(profile_id, ()):
            raise ValueError("permission preset is unavailable for this provider")
        await self._setting.write(profile_id, preset)
        if await self._setting.read(profile_id) != preset:
            raise ValueError("could not save permission preset; reopen Settings and retry")


class SessionPermissions:
    """Resolve one launch choice; snapshots never track native in-pane changes."""

    def __init__(
        self,
        settings: PermissionSettings,
        bindings: PermissionBindings,
        sessions: SessionStore,
        *,
        awaited: Callable[[SessionId], Awaitable[str | None]] | None = None,
        conversation_profiles: Collection[ProfileId] = (),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`awaited` says what a session's conversation still waits for, asked only for the
        `conversation_profiles`: the agents whose permissions belong to a conversation."""
        self.settings = settings
        self.bindings = bindings
        self._sessions = sessions
        self._awaited = awaited
        self._conversation_profiles = frozenset(conversation_profiles)
        self._sleep = sleep
        self._clock = clock

    async def resolve(
        self,
        profile_id: ProfileId,
        override: PermissionPreset | None,
        inherit: SessionId | None,
    ) -> PermissionPreset | None:
        """Override, then the inherited session's snapshot, then the current default.

        A resume with no pick takes the current default, never the conversation's last
        preset: the owner's Settings choice is what a resume follows. A continuation inherits
        its predecessor's last confirmed mode, which a live change may have moved since launch
        and a failed one does not -- never a pick still in flight, which the owner may then be
        told did not take. So a successor started during a change that then succeeds is one mode
        behind it."""
        supported = self.settings.profiles.get(profile_id)
        if supported is None:
            if override is not None:
                raise ValueError("permission presets are unavailable for this provider")
            return None
        if override is not None:
            preset = PermissionPreset(override)
        elif inherit is not None:
            source = await self._sessions.get(inherit)
            if source is None or source.profile_id != profile_id:
                raise ValueError("permission source is missing or belongs to another provider")
            preset = await self._inherited(inherit, profile_id)
        else:
            preset = await self.settings.read(profile_id)
        if preset not in supported:
            raise ValueError("permission preset is unavailable for this provider")
        return preset

    async def _inherited(self, source: SessionId, profile_id: ProfileId) -> PermissionPreset:
        """The mode `source` was last confirmed on. With none ever confirmed, the stricter of
        what it was launched with and what it asks for now: either may be what its pane runs."""
        state = await self.bindings.state(source)
        if state is not None and state.confirmed is not None:
            return state.confirmed
        launched = await self.bindings.for_session(source)
        if launched is None:
            launched = await self.settings.read(profile_id)
        return launched if state is None else stricter(launched, state.requested)

    async def state(self, session_id: SessionId) -> PermissionState | None:
        """The stored state, with what its conversation waits for now."""
        state = await self.bindings.state(session_id)
        if state is None:
            return None
        record = await self._sessions.get(session_id)
        return replace(state, awaiting=None if record is None else await self._waits_for(record))

    async def _waits_for(self, record: SessionRecord) -> str | None:
        if self._awaited is None or record.profile_id not in self._conversation_profiles:
            return None
        return await self._awaited(record.session_id)

    async def refusal(self, session_id: SessionId) -> str | None:
        """Why no mode can be picked for this session at all, or None when a pick may change it.

        Asked by both surfaces before they offer the three modes, so a session that refuses
        every pick says so at once (close-out demo, 2026-11-14), and by `change` first, so a
        pick gets the same words (DEC-091). A refusal that depends on the pick itself (a mode
        still being applied, the mode it already has) is `change`'s alone.
        """
        record = await self._sessions.get(session_id)
        if record is None or record.state is SessionState.ENDED:
            return "the session has ended"
        if record.profile_id not in self.settings.profiles:
            return f"{record.display.agent_label} sessions have no permission presets"
        if not self.settings.changes_live(record.profile_id):
            return f"{record.display.agent_label} takes them only when it starts"
        if record.state is not SessionState.RUNNING:
            return "the session is not running"
        state = await self.bindings.state(session_id)
        if state is None:
            launched = await self.bindings.for_session(session_id)
            # A session-addressed live agent can take its first change even when it predates
            # live changes: the pass seeds a row and applies the pick. Its agent's own
            # configuration is no mode to return to, but a named live choice can start there.
            # A thread-addressed one (Codex) without a row was launched with flags, off its
            # shared daemon.
            if not self.settings.restores_on_failure(record.profile_id):
                return None
            flags = launched is not None and launched is not PermissionPreset.PROVIDER_DEFAULT
            return (
                "launched with flags" if flags else "launched before permissions could change"
            ) + "; relaunch to change permissions"
        if (
            state.requested is PermissionPreset.PROVIDER_DEFAULT
            and self.settings.restores_on_failure(record.profile_id)
        ):
            # OD-12 (Codex, thread-addressed): the daemon was never sent anything for it, and
            # nothing can be sent that means "the provider's own configuration" again, so a
            # failed change could not be undone. A session-addressed agent reads its pane or
            # sets its session rules and may move from its own configuration to a live choice.
            return "uses the agent's own configuration; relaunch with a mode to change it live"
        return await self._waits_for(record)

    async def change(self, session_id: SessionId, preset: PermissionPreset) -> PermissionChange:
        """Change a running session's preset: ask for it, and wait for the service's pass.

        The pass in `serve` applies it, so either surface can ask, from any process. On a
        failure, or no outcome within `CHANGE_WAIT_SECONDS`, the earlier preset is asked for
        again and applied afresh, and the reason is returned.
        """
        preset = PermissionPreset(preset)
        if preset not in {choice.value for choice in LIVE_CHOICES}:
            return PermissionChange(
                False, preset, f"{permission_label(preset)} is chosen at launch only"
            )
        reason = await self.refusal(session_id)
        if reason is not None:
            return PermissionChange(False, preset, reason)
        record = await self._sessions.get(session_id)
        if record is None:
            return PermissionChange(False, preset, "the session has ended")
        declared = {choice.value for choice in self.settings.live_choices(record.profile_id)}
        if preset not in declared:
            return PermissionChange(
                False,
                preset,
                f"{permission_label(preset)} is not offered for a running "
                f"{record.display.agent_label} session",
            )
        state = await self.bindings.state(session_id)
        if state is None:
            try:
                await self.bindings.seed_requested(session_id, preset)
            except LookupError:
                return PermissionChange(False, preset, "the session has ended")
            earlier = preset
        else:
            if (
                state.failure is None
                and state.requested is not PermissionPreset.PROVIDER_DEFAULT
                and state.applied is not state.requested
            ):
                # An apply is under way: the launch's own, or another surface's change. Changing
                # over it would make that request the one a failure restores, a preset nobody
                # saw confirmed. One change at a time: the earlier preset is then what was
                # applied.
                return PermissionChange(
                    False, preset, "its permissions are still being applied; try again shortly"
                )
            earlier = state.requested
            if earlier is preset and state.failure is None:
                # Already asked for and confirmed, but the mode may have been changed by hand in
                # the pane since. A thread-addressed agent (Codex) is not read (DEC-208), so the
                # preset is sent again; another is read first, and left alone when it shows it.
                if self.settings.restores_on_failure(record.profile_id):
                    return await self._apply_again(session_id, state)
                if await self._shows(record, preset):
                    return PermissionChange(
                        False, preset, f"it is already {permission_label(preset)}"
                    )
                # Changed by hand since, or not to be read: the pass reads it and applies it.
                await self.bindings.restore_requested(session_id, preset, replacing=preset)
            else:
                try:
                    # A re-pick of a mode whose apply failed clears the failure: the pass
                    # retries it.
                    await self.bindings.set_requested(session_id, preset)
                except LookupError:
                    return PermissionChange(False, preset, "the session has ended")
        try:
            return await self._await_outcome(
                session_id,
                preset,
                earlier,
                restores=self.settings.restores_on_failure(record.profile_id),
            )
        except asyncio.CancelledError:
            # The surface went away mid-wait (a restart, a closed console): undo the pick, so
            # nothing the owner was not told about is left asked for.
            if earlier is not preset:
                # Best effort: a store error here must not replace the cancellation.
                with contextlib.suppress(Exception):
                    await self.bindings.restore_requested(session_id, earlier, replacing=preset)
            raise

    async def _apply_again(self, session_id: SessionId, state: PermissionState) -> PermissionChange:
        """Have the confirmed preset of `state` sent afresh. One that does not take leaves the
        record as it was: a standing failure would hold automatic work over a mode it was on."""
        preset = state.requested
        applied_at = await self.bindings.applied_at(session_id)
        if not await self.bindings.ask_again(session_id, preset):
            return PermissionChange(False, preset, "another change replaced it", again=True)
        outcome = None
        try:
            outcome = replace(
                await self._await_outcome(session_id, preset, preset, restores=True), again=True
            )
            return outcome
        finally:
            # Also when the surface went away mid-wait.
            if (outcome is None or not outcome.changed) and state.daemon is not None:
                # Best effort: a store error here must not replace the answer or a cancellation.
                with contextlib.suppress(Exception):
                    await self.bindings.keep_confirmed(
                        session_id, preset, daemon=state.daemon, applied_at=applied_at
                    )

    async def _shows(self, record: SessionRecord, preset: PermissionPreset) -> bool:
        """Whether the session itself says it is on `preset`, read now."""
        applier = self.settings.live_permission_appliers.get(record.profile_id)
        if applier is None:
            return False
        try:
            return await applier.shows(record.session_id, preset) is True
        except Exception:
            _LOG.exception("the mode of %s could not be read", record.session_id)
            return False

    async def _await_outcome(
        self,
        session_id: SessionId,
        preset: PermissionPreset,
        earlier: PermissionPreset,
        *,
        restores: bool,
    ) -> PermissionChange:
        deadline = self._clock() + CHANGE_WAIT_SECONDS
        reason = "it was not applied in time"
        while self._clock() < deadline:
            await self._sleep(_CHANGE_POLL_SECONDS)
            state = await self.bindings.state(session_id)
            if state is None:
                return PermissionChange(False, preset, "the session has ended")
            if state.requested is not preset:
                if not restores and state.applied is state.requested:
                    # The change stopped halfway and the pass stepped it back.
                    now = permission_label(state.requested)
                    return PermissionChange(False, preset, f"it did not take; it is on {now} now")
                return PermissionChange(False, preset, "another change replaced it")
            if state.failure is not None:
                reason = state.failure
                if not restores:
                    # A session-addressed refusal is held: the request stays and the pass
                    # retries it, while the page shows why it has not been applied yet.
                    return PermissionChange(False, preset, reason)
                break
            if state.applied is preset:
                return PermissionChange(True, preset)
        if restores and earlier is not preset:
            if await self.bindings.restore_requested(session_id, earlier, replacing=preset):
                # The apply may still land late, so the pane is not promised the earlier mode;
                # the pass applies it again.
                reason = f"{reason}; {permission_label(earlier)} is being set again"
        return PermissionChange(False, preset, reason)
