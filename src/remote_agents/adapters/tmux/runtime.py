"""Concrete dedicated-socket terminal adapter with bounded startup readiness."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from remote_agents.adapters.tmux.codec import attach_command
from remote_agents.adapters.tmux.composer import (
    DraftReader,
    PaneState,
    classify,
    composer_draft,
    dialog_on_screen,
    enter_refusal,
    idle_by_agent_word,
    in_shell_mode,
    main_area,
    marker_is_young,
    owner_dialog,
    prompt_refusal,
    shell_line_refusal,
    shows,
    stale_shell_line,
    transcript_above_box,
    turn_ended,
)
from remote_agents.adapters.tmux.composer import unstyled as _plain
from remote_agents.adapters.tmux.gateway import (
    KeysInterrupted,
    PromptPartway,
    TmuxGateway,
    TmuxRunner,
)
from remote_agents.adapters.tmux.key_lock import KeysBusy
from remote_agents.adapters.tmux.remote_control import (
    REMOTE_CONTROL_DISCONNECT_KEYS,
    REMOTE_CONTROL_DISMISS_MENU_KEYS,
    REMOTE_CONTROL_ENABLE_KEYS,
    REMOTE_CONTROL_OPEN_MENU_KEYS,
    classify_remote_control_capture,
    remote_control_menu_is_open,
    remote_control_was_enabled,
)
from remote_agents.adapters.tmux.trust import (
    classify_trust_capture,
    plan_trust_keys,
    trust_cursor_on,
)
from remote_agents.domain.cli_generation import (
    CliGeneration,
    ProgramTable,
    declared_programs,
)
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import (
    LaunchPermissions,
    PermissionPreset,
    ProfileError,
    model_launch_arguments,
)
from remote_agents.domain.remote_control import RemoteControlState
from remote_agents.domain.trust import TrustState
from remote_agents.ports.agent_server import AgentServerAddress, AgentServers, ServerHold
from remote_agents.ports.agent_usage import ContextWindow
from remote_agents.ports.hook_review import HookAnswer, HookReview
from remote_agents.ports.message_inbox import MessageInboxes
from remote_agents.ports.mode_changes import ModeChanges
from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.prompt_rules import pre_paste_refusal, prompt_text, text_refusal
from remote_agents.ports.provider_descriptor import ExitTasks, ProviderDescriptor, TrustDialog
from remote_agents.ports.server_permissions import ServerPermissions
from remote_agents.ports.session_identity import MESSAGE_INBOX_VARIABLE
from remote_agents.ports.session_telemetry import SessionTelemetryLaunch
from remote_agents.ports.terminal import (
    AGENT_ASKING,
    COMPOSER_HOLDS_TEXT,
    FOLDER_UNAVAILABLE,
    GENERATION_UNVERIFIED,
    GRACEFUL_TIMEOUT,
    KEYS_BUSY,
    NOT_AWAITING_TRUST,
    NOT_IDLE,
    OWNERSHIP_LOST,
    OWNERSHIP_LOST_TURN_MAY_CONTINUE,
    SERVER_UNAVAILABLE,
    TERMINAL_NOT_LIVE,
    TURN_MAY_CONTINUE,
    TURN_RUNNING,
    UNKNOWN_SESSION,
    WORKTREE_REMOVED,
    PaneLook,
    PromptDelivery,
    PromptOutcome,
    PromptReason,
    RemoteControlRefusal,
    RemoteControlRefused,
    SessionFolderLookup,
    TerminalObservation,
    TerminalTargetMissing,
    TrustAnswer,
    screen_excerpt,
)
from remote_agents.ports.turn_interrupt import InterruptKey, InterruptOutcome
from remote_agents.ports.turn_markers import ConversationMarks, StartedMarks, TurnMarkers

_LOG = logging.getLogger(__name__)

#: Kills everything before the cursor, which sits at the end of a line just pasted. Not `C-c`: on
#: an empty composer that starts quitting the agent.
_CLEAR_DRAFT_KEYS = ("C-u",)


def _holds_only_this_line(capture: str, descriptor: ProviderDescriptor, line: str) -> bool:
    """Whether the composer holds what is left of this line and nothing an owner wrote.

    The line's tail, because a line that lost its start is the case being cleaned up. No dialog,
    and shell mode or a draft that is that tail, each read off the same capture.
    """
    if dialog_on_screen(capture, descriptor):
        return False
    if in_shell_mode(capture, descriptor):
        return shell_line_refusal(capture, descriptor, line) is None
    draft = "".join((composer_draft(capture, descriptor) or "").split())
    return bool(draft) and "".join(line.split()).endswith(draft)


_REMOTE_CONTROL_ENABLE_WAIT_SECONDS = 3
_REMOTE_CONTROL_MENU_WAIT_SECONDS = 1
_REMOTE_CONTROL_DISABLE_WAIT_SECONDS = 2
# What a refused Remote Control press tells the owner, by the screen that refused it (BL-109).
# IDLE never refuses; anything unlisted is a screen this adapter does not recognise.
_REMOTE_CONTROL_REFUSAL_FOR: dict[PaneState, RemoteControlRefusal] = {
    PaneState.BUSY: RemoteControlRefusal.BUSY,
    PaneState.DIALOG: RemoteControlRefusal.ASKING,
    PaneState.COMPOSING: RemoteControlRefusal.COMPOSING,
}
# The dialog clears in one redraw; this is the pump's time to repaint, not the agent's time
# to think. Shorter than every remote-control wait above because nothing is being started --
# a keypress is being acknowledged.
_TRUST_ANSWER_WAIT_SECONDS = 1
_EXIT_TASKS_LOOK_SECONDS = 0.25
"""How often a rollover's stop looks for the exit's background-work question (R9) while it
waits for the pane to end: a capture each time, so not on every 10 ms poll."""
# How long a declined agent is given to exit on its own before its pane is killed. Longer than
# the answer wait above because this one is waiting for a *process* to finish, not for a pump
# to repaint -- an agent told "no" runs its own shutdown. Bounded because the owner asked for
# the session to be gone: an agent that takes the keys and stays is not a reason to leave a
# pane behind.
_TRUST_DECLINE_WAIT_SECONDS = 3


@dataclass(frozen=True, slots=True)
class TerminalWaits:
    """How long this terminal waits for a pane to catch up, injectable for the same reason
    `startup_timeout` already is.

    **These were module constants, and that cost real wall-clock in the test suite.** Every
    test crossing a wait path paid it: the two decline tests in
    `tests/contract/adapters/tmux/test_resume_readiness.py` took 3.01s each, which is
    `decline` below, spent sleeping. A test had no lever to pull -- unlike `startup_timeout`,
    which tests have always passed as `0.2`. The inconsistency was the defect: the same class
    of number, one injectable and five not.

    The defaults are the measured production values and are unchanged, so a caller that does
    not care is unaffected. What each one is waiting *for* is recorded on its field rather
    than lost: they are deliberately different numbers, and a single knob would flatten
    "time for a pump to repaint" into "time for a process to exit".
    """

    remote_control_enable: float = float(_REMOTE_CONTROL_ENABLE_WAIT_SECONDS)
    """A daemon being started and a pairing round-trip, not a redraw."""

    remote_control_menu: float = float(_REMOTE_CONTROL_MENU_WAIT_SECONDS)
    """One menu drawing itself."""

    remote_control_disable: float = float(_REMOTE_CONTROL_DISABLE_WAIT_SECONDS)
    """A daemon being told to stop."""

    trust_answer: float = float(_TRUST_ANSWER_WAIT_SECONDS)
    """The dialog clearing in one redraw -- the pump's time to repaint, not the agent's to think."""

    trust_cursor: float = 2.0
    """A trust dialog's cursor arriving on the chosen answer after the movement keys. Claude
    draws the dialog before it takes keys, so a movement sent at once can be lost (measured on
    the 2026-10-05 live run): past this, nothing is confirmed and a later press plans again."""

    trust_hold: float = 0.5
    """How long to wait with the cursor on the chosen answer before the last look and `Enter`.
    Claude 2.1.316 takes a `Down`, then puts the cursor back on "No, exit" by itself about 130 ms
    later, once, while it finishes starting (5 of 5 on one host, 2026-11-01). A re-read alone cannot
    close that: an `Enter` sent just after the reset answers no and takes the agent down, as a live
    drill did. This is under 4 times that one measurement, so a host that resets later than this is
    still exposed. The wait holds no lock; the last look is what decides."""

    decline: float = float(_TRUST_DECLINE_WAIT_SECONDS)
    """A declined agent running its own shutdown before its pane is killed."""

    prompt_settle: float = 0.5
    """A paste or an `Enter` being drawn before the pane is read again -- one redraw."""

    prompt_bound: float = 20.0
    """The whole of one relayed delivery, every tmux call in it included. The bot handles one
    update at a time, so a tmux call that never returned would otherwise freeze it."""

    cut_off_settle: float = 0.3
    """Between an interrupted turn's line and the look that ends its marker: a message queued in
    Claude 2.1.356 started in that time, under the same marker."""

    interrupt: float = 5.0
    """A turn being aborted before a stop's own keys. Codex 0.158.0 drew its interrupted line and
    dropped its title spinner within 1.5 s; a turn still running after this is stopped anyway."""

    handshake: float = 5.0
    """An agent finishing its daemon handshake after it looked ready, for a profile that
    declares `handshake_marker`. Codex 0.162.1 drew its footer 0.7-0.9 s after its banner over
    five launches (`docs/acceptance-2026-10-codex-enable-race.md`). Past this the launch is
    reported as it was: a footer that never matches costs this much, not a failed launch."""


#: What a caller that has no opinion gets, so the production path names nothing.
_DEFAULT_WAITS = TerminalWaits()


#: How long one tmux call may take before it is killed and reported as failed. A healthy call
#: returns in milliseconds. On 2026-11-19 (v0.70.3) a stop's `send-keys /exit` went to a pane in
#: view-mode and waited on a search prompt for 3.5 hours, holding the service's operation lock:
#: the bot answered nothing and no rollover ran until the call was killed by hand. Killing it made
#: the stop fail as unconfirmed and freed the locks, which is what this bound now does by itself.
#: v0.70.4 removed that cause; this covers the ones not yet found.
TMUX_CALL_TIMEOUT_SECONDS = 30.0


class AsyncTmuxRunner(TmuxRunner):
    """Run only prevalidated tmux argument vectors without a shell, each within a time bound."""

    def __init__(self, timeout: float = TMUX_CALL_TIMEOUT_SECONDS) -> None:
        self._timeout = timeout

    async def run(self, *argv: str) -> str:
        return await self._exec(argv, None)

    async def feed(self, data: str, *argv: str) -> str:
        return await self._exec(argv, data.encode("utf-8"))

    async def _exec(self, argv: tuple[str, ...], stdin: bytes | None) -> str:
        process = await asyncio.create_subprocess_exec(
            *argv,
            # `run` keeps its old behaviour (stdin inherited); only `feed` opens a pipe.
            stdin=asyncio.subprocess.PIPE if stdin is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(stdin), self._timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            # A RuntimeError, as any failed tmux call is, so every caller's failure path takes it.
            # Only the verb is named: targets and keys are no business of a log line.
            verb = argv[3] if len(argv) > 3 and argv[1] in ("-L", "-S") else " ".join(argv[1:2])
            raise RuntimeError(f"tmux command timed out after {self._timeout:g}s: {verb}") from None
        except asyncio.CancelledError:
            # A caller's time bound ran out (the prompt relay bounds every call it makes): the
            # tmux process must not outlive the call that was waiting for it.
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            raise
        if process.returncode:
            raise RuntimeError(
                f"tmux command failed: {stderr.decode('utf-8', errors='replace').strip()}"
            )
        return stdout.decode("utf-8", errors="replace")


def _count(pattern: str, capture: str) -> int:
    """How many lines of the screen match `pattern`, its styling left out."""
    return len(re.findall(pattern, _plain(capture), re.MULTILINE))


@dataclass(frozen=True, slots=True)
class LaunchProfile:
    """Already-curated argv and environment for one adapter-resolved profile."""

    executable: str
    argv: tuple[str, ...]
    environment: dict[str, str]
    readiness_marker: str | None
    """Text proving the agent finished starting, or None when its pane must prove it.

    A marker is a banner the agent prints once on a fresh start. A resumed agent redraws
    a restored conversation into the alternate screen buffer instead, so the banner is in
    neither the viewport nor the scrollback and no marker can ever match. Those profiles
    pass None and are judged by the pane, which is honest evidence here: an agent that
    fails to start exits, and an exited agent leaves a dead pane. Why a resume gets no
    started-mark check either is said where the rule lives, in `build_resume_profile`.
    """
    graceful_keys: tuple[str, ...] = ("C-c",)
    readiness_blockers: tuple[str, ...] = ()
    trust_settle_seconds: float = 0.0
    """How long after the readiness marker a trust dialog may still arrive, for this agent.

    Zero for every agent whose banner and dialog cannot be reordered: the first capture
    showing the marker is then the answer, and waiting longer only makes a clean launch
    slower. It is non-zero only where an agent is known to print its readiness marker
    *before* the question -- where a launch that returned on the marker would report a ready
    agent that is about to stop on a dialog.

    A window, not a delay: the launch still returns as soon as a blocker appears inside it,
    and returns the ready observation the moment it closes.
    """
    handshake_marker: re.Pattern[str] | None = None
    """Text the agent draws only once its shared daemon has answered, or None when it has none.

    Codex draws its banner and prompt before its daemon is up, and a daemon restart inside the
    handshake that follows exits the TUI (BL-037). Where this is set, a launch, a resume and a
    trust answer each wait for it, so the daemon guard held around them covers the window."""

    def __post_init__(self) -> None:
        if (
            not Path(self.executable).is_absolute()
            or not self.argv
            or self.argv[0] != self.executable
            or self.readiness_marker == ""
        ):
            raise ValueError("profile executable and argv must be fixed and absolute")

    def shows_ready(self, capture: str) -> bool:
        """Whether this capture carries the banner proving the agent started (or none is asked)."""
        return self.readiness_marker is None or self.readiness_marker in capture


_FOOTER_LINES = 4
"""How many of a pane's last lines may hold a `handshake_marker`. Codex draws its footer last or
second to last, under at most a hint line and a warning."""

_HANDSHAKE_POLL_SECONDS = 0.1
"""Between handshake reads: two tmux calls each, against a footer drawn about 0.7 s after the
banner, so a tighter poll only spends processes."""


_STILL_SECONDS = 20.0
"""How long a marked session's transcript must stand still, unbusy, to count as its turn over
(DEC-104) when no end line says so. Twenty seconds against a streaming answer that redraws many
times a second: long enough that a stalled stream is not mistaken for an ended one, short enough
that a message queued after an Esc and a `/clear` is not held until the next turn."""


def _project_folder(project_paths: Mapping[ProjectId, Path]) -> SessionFolderLookup:
    """The lookup for a terminal composed without one: every session is regular."""

    async def folder_for(_session_id: SessionId, project_id: ProjectId) -> Path | None:
        return project_paths[project_id]

    return folder_for


class TmuxTerminal:
    """Resolve typed IDs locally, then report tmux observation rather than database liveness."""

    def __init__(
        self,
        gateway: TmuxGateway,
        project_paths: Mapping[ProjectId, Path],
        profiles: dict[ProfileId, LaunchProfile],
        *,
        startup_timeout: float,
        profile_factories: (
            dict[
                ProfileId,
                Callable[[SessionId, bool, AgentServerAddress | None], LaunchProfile],
            ]
            | None
        ) = None,
        resume_profile_factories: (
            dict[
                ProfileId,
                Callable[
                    [SessionId, ProviderConversationId, AgentServerAddress | None], LaunchProfile
                ],
            ]
            | None
        ) = None,
        servers: Mapping[str, AgentServers] | None = None,
        trust_dialogs: Mapping[str, TrustDialog] | None = None,
        composers: Mapping[str, ProviderDescriptor] | None = None,
        waits: TerminalWaits | None = None,
        turn_markers: TurnMarkers | None = None,
        started_marks: StartedMarks | None = None,
        conversation_marks: ConversationMarks | None = None,
        mode_changes: ModeChanges | None = None,
        clock: Callable[[], float] = time.monotonic,
        folder_for: SessionFolderLookup | None = None,
        generation_of: Callable[[SessionId], Awaitable[CliGeneration | None]] | None = None,
        programs: ProgramTable | None = None,
        launch_permissions: Mapping[ProfileId, LaunchPermissions] | None = None,
        connected_resumes: Mapping[ProfileId, tuple[str, ...]] | None = None,
        server_permissions: Mapping[ProfileId, ServerPermissions] | None = None,
        message_inboxes: Mapping[ProfileId, MessageInboxes] | None = None,
        telemetry: Mapping[ProfileId, SessionTelemetryLaunch] | None = None,
    ) -> None:
        # Which program each profile's panes must be verified to run: the verticals'
        # declarations, folded by the registry and handed down like `composers`. None reads the
        # table a composition root declared, and raises if none has (`ProgramsUndeclared`): an
        # empty table would type into a pane nobody verified (BL-151).
        self._programs = declared_programs() if programs is None else programs
        # Which program a pane was verified to run, for a profile that declares one: an
        # unverified pane gets no controls (`ProgramTable.controls_key`). None leaves every
        # such pane unverified (BL-151); any other profile reads with its own controls either
        # way. Every production composition passes one.
        self._generation_of = generation_of
        # Which profiles can be asked the folder-trust question, and the dialog to read each
        # one with. **Injected, not imported**: this is an adapter, the answer is a provider
        # fact, and an adapter that imported a provider package would be the exact dependency
        # `tests/architecture/check_imports.py` refuses (DEC-070's shape -- the composition
        # root is the one place allowed to know both). A profile absent from this mapping is
        # a profile this terminal will not read a dialog for and will not press a key into.
        #
        # It replaces `domain.trust.TRUST_ANSWERABLE`, a hand-written frozenset naming claude
        # and claude-remote, which was a second place to remember whenever a vertical learned
        # to declare its dialog -- and was the whole reason the owner saw one button where the
        # ask said two.
        self._trust_dialogs = dict(trust_dialogs or {})
        # The agents that may be typed into, by profile, and how each draws its composer
        # (DEC-099). Injected like `trust_dialogs`, for its reason: this adapter must not import
        # the provider packages.
        self._composers = dict(composers or {})
        # Which sessions' agents said, through their own hooks, that a turn started (DEC-104). Read
        # with the capture the relay judges by, under the same key-lock hold. None reads the
        # screen alone, as before the marker existed.
        self._turn_markers = turn_markers
        # The agent's own word that it came up, for a pane whose banner never reached the screen
        # (DEC-135). None reads the screen alone. A missing mark never fails a session.
        self._started_marks = started_marks
        self._conversation_marks = conversation_marks
        # Which panes' permission modes are being changed. Read under the key lock, before
        # anything is typed. None is a terminal whose agents' modes are never changed.
        self._mode_changes = mode_changes
        # Per session, the transcript last judged under a marker and since when (on `clock`), so
        # a marked turn whose screen has stood still long enough can be seen to be over.
        self._clock = clock
        self._still: dict[str, tuple[str, float]] = {}
        self._waits = waits or _DEFAULT_WAITS
        self._gateway = gateway
        # Where each session's pane starts: the application's session-folder lookup, which
        # answers a worktree for a bound session (BL-116). Production always passes it. A
        # terminal composed without one (the tests, which keep no worktree rows) has only
        # regular sessions, whose folder is the project's.
        self._folder_for = folder_for or _project_folder(project_paths)
        self._profiles = profiles
        #: How each agent that takes a preset at launch is told it, from the verticals.
        self._launch_permissions = dict(launch_permissions or {})
        self._connected_resumes = dict(connected_resumes or {})
        #: The same for an agent told on its server, before its pane opens.
        self._server_permissions = dict(server_permissions or {})
        #: Where an agent that takes messages from files has its sessions' inboxes.
        self._message_inboxes = dict(message_inboxes or {})
        #: What an agent that exports its own events is launched with, while the service listens.
        self._telemetry = dict(telemetry or {})
        #: Called with the session being started and whether to use the agent's
        #: remote-control argv, so the second argv is resolved where the first one is.
        self._profile_factories = profile_factories or {}
        self._resume_profile_factories = resume_profile_factories or {}
        self._startup_timeout = startup_timeout
        self.invalidate_next_intent = False
        self._session_profiles: dict[SessionId, LaunchProfile] = {}
        # Where each profile's sessions get a server, owned or shared. Injected like
        # `trust_dialogs` and for the same reason: which provider needs one, how it is started
        # and how it is spoken to are provider facts, and this adapter must not import them. An
        # empty mapping launches every profile the way it did before this existed.
        self._servers = dict(servers or {})
        #: Which sessions were launched onto an owned server, so teardown knows to stop one
        #: without being told the profile again -- a cleanup names only the session.
        self._server_sessions: dict[SessionId, ProfileId] = {}

    async def launch(
        self,
        session_id: SessionId,
        project_id: ProjectId,
        profile_id: ProfileId,
        *,
        remote_control: bool = False,
        permissions: PermissionPreset | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> TerminalObservation:
        """Persist a resolved intent, launch it, then require observed pane liveness.

        `permissions` adds the arguments the agent's vertical declares for it (`LaunchPermissions`),
        and `model` / `effort` add the stored default's curated arguments (`_MODEL_ARGUMENTS`),
        each after the permission words. Both add no word for an agent that is told after launch;
        one whose server holds its conversations has this one created before the pane, so the
        default can be set on it before its first prompt.
        """
        # A prebuilt profile holds one argv and so cannot answer a request for the
        # other one, for remote control, nor the one that names an owned server. Skipped
        # rather than used, because launching the plain argv here would report a live session
        # the owner believes is connected: the pane comes up, nothing looks wrong, and the flag
        # it was asked for is simply gone. Production wires `profiles={}` and resolves every
        # launch through a factory.
        factory = self._profile_factories.get(profile_id)
        prebuilt = None if remote_control else self._profiles.get(profile_id)
        if prebuilt is not None and (factory is None or str(profile_id) not in self._servers):
            return await self._launch_profile(
                session_id,
                project_id,
                profile_id,
                None,
                resolve=lambda _: self._modeled(
                    self._permitted(prebuilt, profile_id, permissions),
                    profile_id,
                    model,
                    effort,
                ),
            )
        if factory is None:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail="invalid_intent"
            )
        return await self._launch_profile(
            session_id,
            project_id,
            profile_id,
            None,
            resolve=lambda server: self._modeled(
                self._permitted(
                    factory(session_id, remote_control, server), profile_id, permissions
                ),
                profile_id,
                model,
                effort,
            ),
            permissions=permissions,
            owes_model=model is not None or effort is not None,
        )

    async def resume(
        self,
        session_id: SessionId,
        project_id: ProjectId,
        profile_id: ProfileId,
        source_id: ProviderConversationId,
        *,
        remote_control: bool = False,
        permissions: PermissionPreset | None = None,
    ) -> TerminalObservation:
        """Launch only a curated, adapter-resolved resume profile on the owned tmux server.

        `permissions` is said again, as in `launch`: a resumed agent starts in its own default.
        So is `remote_control`, for an agent that needs it said (`connected_resumes`).
        """
        factory = self._resume_profile_factories.get(profile_id)
        if factory is None:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail="invalid_intent"
            )
        return await self._launch_profile(
            session_id,
            project_id,
            profile_id,
            None,
            resolve=lambda server: self._permitted(
                self._connected(factory(session_id, source_id, server), profile_id, remote_control),
                profile_id,
                permissions,
            ),
            permissions=permissions,
        )

    def _exporting(
        self, profile: LaunchProfile, session_id: SessionId, profile_id: ProfileId, folder: Path
    ) -> LaunchProfile:
        """`profile` with what its agent takes to export to the service, or as it is."""
        asked = self._telemetry.get(profile_id)
        try:
            told = None if asked is None else asked(session_id, folder)
        except Exception:
            _LOG.exception("%s is launched without its export", session_id)
            return profile
        if told is None:
            return profile
        return replace(
            profile,
            argv=(*profile.argv, *told.arguments),
            environment=profile.environment | dict(told.environment),
        )

    def _connected(
        self, profile: LaunchProfile, profile_id: ProfileId, wanted: bool
    ) -> LaunchProfile:
        """A resume's `profile` with what its agent takes to start connected, or as it is."""
        arguments = self._connected_resumes.get(profile_id, ()) if wanted else ()
        return replace(profile, argv=(*profile.argv, *arguments)) if arguments else profile

    def _permitted(
        self, profile: LaunchProfile, profile_id: ProfileId, permissions: PermissionPreset | None
    ) -> LaunchProfile:
        """`profile` with the arguments its agent takes for `permissions`, or as it is."""
        declared = self._launch_permissions.get(profile_id)
        arguments = () if declared is None else declared.arguments(permissions)
        return replace(profile, argv=(*profile.argv, *arguments)) if arguments else profile

    def _modeled(
        self,
        profile: LaunchProfile,
        profile_id: ProfileId,
        model: str | None,
        effort: str | None,
    ) -> LaunchProfile:
        """`profile` with its curated default model words after the permission words."""
        arguments = model_launch_arguments(profile_id, model, effort)
        return replace(profile, argv=(*profile.argv, *arguments)) if arguments else profile

    async def _permitted_on_server(
        self,
        session_id: SessionId,
        profile_id: ProfileId,
        address: AgentServerAddress | None,
        folder: Path,
        permissions: PermissionPreset | None,
        owes_model: bool,
    ) -> bool:
        """Whether the session's server holds `permissions`, for an agent told there.

        True for an agent told another way, and when no preset was asked for. An agent with no
        server (an unserved version) can be given none, so any but its own default is refused.
        """
        rules = self._server_permissions.get(profile_id)
        if rules is None or permissions is None:
            return True
        servers = self._servers.get(str(profile_id))
        if servers is None or address is None:
            return permissions is PermissionPreset.PROVIDER_DEFAULT
        try:
            conversation = await servers.conversation(session_id)
            return conversation is not None and await rules.set(
                address, conversation, folder, permissions, create=owes_model
            )
        except Exception:
            _LOG.exception("the permissions of %s could not be set on its server", session_id)
            return False

    async def reopen(
        self, session_id: SessionId, project_id: ProjectId, profile_id: ProfileId
    ) -> TerminalObservation:
        """Start this session's agent again, in its own pane and its own conversation.

        The pane is touched only once the session's server has answered, so a refusal before
        that leaves it as it was. A pane that does not come up keeps the session's server and
        its place there, unlike a failed launch: the conversation is still the session's.
        """
        factory = self._resume_profile_factories.get(profile_id)
        servers = self._servers.get(str(profile_id))
        conversation = None if servers is None else await servers.conversation(session_id)
        if factory is None or conversation is None:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail="invalid_intent"
            )
        source = ProviderConversationId(conversation)
        started = await self._start_profile(
            session_id,
            project_id,
            profile_id,
            None,
            resolve=lambda server: factory(session_id, source, server),
            start=self._gateway.respawn,
        )
        if not started.live:
            return started
        return await self._await_screen(session_id, profile_id, started)

    async def _await_screen(
        self, session_id: SessionId, profile_id: ProfileId, started: TerminalObservation
    ) -> TerminalObservation:
        """Wait until a reopened agent draws a screen it declares, dies, or runs out of time.

        A resume has no readiness marker and the session's old marks are still there, so the
        launch calls the pane ready the moment it is live.
        """
        deadline = asyncio.get_running_loop().time() + self._startup_timeout
        while asyncio.get_running_loop().time() < deadline:
            observation = await self.inspect(session_id)
            if observation is None or not observation.live:
                return observation or replace(started, live=False, detail="startup_timeout")
            if await self._draws_a_known_screen(session_id, profile_id):
                return observation
            await asyncio.sleep(0.01)
        return replace(started, live=False, detail="startup_timeout")

    async def _draws_a_known_screen(self, session_id: SessionId, profile_id: ProfileId) -> bool:
        descriptor = await self._screens(session_id, profile_id)
        if descriptor is None or descriptor.composer is None:
            return False
        try:
            title = (await self._gateway.pane_title(session_id)).rstrip("\n")
            capture = await self._gateway.capture(session_id, styled=True)
        except RuntimeError:
            return False
        return classify(capture, descriptor, title) is not PaneState.UNKNOWN

    async def _launch_profile(
        self,
        session_id: SessionId,
        project_id: ProjectId,
        profile_id: ProfileId,
        profile: LaunchProfile | None,
        *,
        resolve: Callable[[AgentServerAddress | None], LaunchProfile] | None = None,
        permissions: PermissionPreset | None = None,
        owes_model: bool = False,
    ) -> TerminalObservation:
        """Dispose of a failed server launch only when its pane is known to be absent."""
        previously_bound = session_id in self._server_sessions
        outcome = None
        try:
            outcome = await self._start_profile(
                session_id,
                project_id,
                profile_id,
                profile,
                resolve=resolve,
                permissions=permissions,
                owes_model=owes_model,
            )
            return outcome
        finally:
            if (
                not previously_bound
                and session_id in self._server_sessions
                and (outcome is None or not outcome.live)
            ):
                await self._release_failed_launch(session_id)

    async def _running_sessions(self) -> frozenset[SessionId] | None:
        """The sessions whose agents are running, or None when the inventory cannot be read."""
        try:
            inventory = await self._gateway.inventory()
        except Exception:
            _LOG.warning("could not read which sessions are running before a launch")
            return None
        if getattr(inventory, "orphans", ()) and not getattr(inventory, "complete", False):
            _LOG.warning("an unidentified pane may hold a running session; none is named")
            return None
        return frozenset(pane.session_id for pane in inventory.managed if pane.live)

    async def _release_failed_launch(self, session_id: SessionId) -> None:
        try:
            inventory = await self._gateway.inventory()
        except Exception:
            _LOG.warning("Unknown inventory after failed launch of %s", session_id)
            return
        if getattr(inventory, "orphans", ()) or any(
            pane.session_id == session_id and pane.live for pane in inventory.managed
        ):
            return
        await self._stop_server(session_id, failed_launch=True)
        directory = self._gateway.intent_directory
        try:
            if directory.resolve(strict=True) == directory.absolute():
                (directory / f"{session_id}.json").unlink(missing_ok=True)
        except OSError:
            _LOG.warning("Could not safely retire the launch intent for %s", session_id)

    async def _start_profile(
        self,
        session_id: SessionId,
        project_id: ProjectId,
        profile_id: ProfileId,
        profile: LaunchProfile | None,
        *,
        resolve: Callable[[AgentServerAddress | None], LaunchProfile] | None = None,
        start: Callable[[SessionId, ProjectId, ProfileId, Path], Awaitable[None]] | None = None,
        permissions: PermissionPreset | None = None,
        owes_model: bool = False,
    ) -> TerminalObservation:
        """Persist and execute one already-curated profile through the fixed tmux runner."""
        try:
            folder = await self._folder_for(session_id, project_id)
        except KeyError:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail=FOLDER_UNAVAILABLE
            )
        except Exception:
            # The lookup reads the worktree rows in the domain store. A locked or unreadable
            # read refuses this launch like any other unresolvable intent, rather than escaping
            # past a record the service has already saved STARTING.
            _LOG.exception("the folder of %s could not be read; launch refused", session_id)
            return TerminalObservation(
                session_id, live=False, preserved=False, detail="invalid_intent"
            )
        if folder is None:
            # Bound to a worktree that is gone. Refused before any intent or pane exists, and
            # never retried in the project folder (`WORKTREE_REMOVED`).
            return TerminalObservation(
                session_id, live=False, preserved=False, detail=WORKTREE_REMOVED
            )
        try:
            cwd = folder.resolve(strict=True)
            if not cwd.is_dir():
                raise NotADirectoryError(cwd)
        except (OSError, RuntimeError):
            return TerminalObservation(
                session_id, live=False, preserved=False, detail=FOLDER_UNAVAILABLE
            )
        if profile is None:
            # The folder is resolved first because a private server starts in it, and the argv
            # cannot be built until that server has an address. `ensure` answers None when no
            # server could be verified or held; the launch then holds too, never
            # falling through to an unmanaged private engine.
            address = None
            servers = self._servers.get(str(profile_id))
            if resolve is None:
                return TerminalObservation(
                    session_id, live=False, preserved=False, detail="invalid_intent"
                )
            # Built once without a server and thrown away, because that build is what carries
            # the launch's environment -- and the server needs it: an agent's hooks run in the
            # server, so the identity naming this session has to be there, not only in the
            # pane. The factory is pure, so the second build costs an argv substitution.
            if servers is not None:
                try:
                    preview = resolve(None)
                except (KeyError, ProfileError):
                    return TerminalObservation(
                        session_id, live=False, preserved=False, detail="invalid_intent"
                    )
                try:
                    address = await servers.ensure(
                        session_id, cwd, preview.environment, live=await self._running_sessions()
                    )
                except Exception:
                    _LOG.exception("could not start the agent server for %s", session_id)
                if address is None:
                    # An owned-server profile holds rather than falling back to an unmanaged
                    # private engine: a failed probe or ambiguous adoption must not become a
                    # second engine the owner cannot see.
                    return TerminalObservation(
                        session_id,
                        live=False,
                        preserved=False,
                        detail=SERVER_UNAVAILABLE,
                        server_hold=servers.held(session_id) or ServerHold.UNREADABLE,
                    )
                self._server_sessions[session_id] = profile_id
            if not await self._permitted_on_server(
                session_id, profile_id, address, cwd, permissions, owes_model
            ):
                return TerminalObservation(
                    session_id,
                    live=False,
                    preserved=False,
                    detail=SERVER_UNAVAILABLE,
                    server_hold=ServerHold.PERMISSIONS,
                )
            try:
                profile = resolve(address)
            except (KeyError, ProfileError):
                return TerminalObservation(
                    session_id, live=False, preserved=False, detail="invalid_intent"
                )
        intent_directory = self._gateway.intent_directory
        if open_private_directory(intent_directory) is None:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail="invalid_intent"
            )
        inboxes = self._message_inboxes.get(profile_id)
        if inboxes is not None and (inbox := inboxes.make(session_id)) is not None:
            # A pane without one has its messages typed.
            named = profile.environment | {MESSAGE_INBOX_VARIABLE: str(inbox)}
            profile = replace(profile, environment=named)
        profile = self._exporting(profile, session_id, profile_id, cwd)
        document = {
            "session_id": str(session_id),
            "profile_id": str(profile_id),
            "executable": profile.executable,
            "argv": list(profile.argv),
            "cwd": str(cwd),
            "environment": profile.environment,
        }
        if self.invalidate_next_intent:
            document["session_id"] = str(SessionId.new())
            self.invalidate_next_intent = False
        path = intent_directory / f"{session_id}.json"
        # The mode belongs to the open, so a *new* file is never briefly world-readable. This
        # document carries the launch environment and argv, which is exactly what must not be
        # read in that window. O_TRUNC rather than O_EXCL, because relaunching one session
        # rewrites its intent.
        # Refusing anywhere below is the same answer the directory guard above gives, for the
        # same class of failure. O_NOFOLLOW exists here to refuse a link planted at this exact
        # name, and refusing by raising would have gone uncaught all the way out through the
        # Telegram handler, leaving the record STARTING for reconciliation to find. A launch
        # that cannot write its intent has not launched.
        refused = TerminalObservation(
            session_id, live=False, preserved=False, detail="invalid_intent"
        )
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        except OSError:
            return refused
        try:
            # Not redundant with that mode: open applies it only when it creates the file, so
            # an intent left behind at a looser mode by an older build would keep it forever.
            # Before the write, not after, because the window being closed is precisely the
            # one where the document is on disk -- repairing the mode afterwards left the
            # launch environment and argv readable for exactly as long as the write took. On
            # the descriptor rather than the path, so the name is not resolved a second time:
            # O_NOFOLLOW has already decided what this frame is writing to.
            os.fchmod(descriptor, 0o600)
            handle = os.fdopen(descriptor, "w", encoding="utf-8")
        except OSError:
            # Only reachable while the descriptor is still this frame's to close. Once
            # `fdopen` returns, the file object owns it and the `with` below is what closes
            # it -- closing here as well would be a double close. Splitting the steps is the
            # whole point: one `try` around all of them leaked the descriptor on every failed
            # launch, and this service runs for weeks.
            os.close(descriptor)
            return refused
        try:
            with handle:
                handle.write(json.dumps(document))
        except OSError:
            return refused
        try:
            await (start or self._gateway.launch)(session_id, project_id, profile_id, cwd)
        except RuntimeError:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail="launch_failed"
            )
        self._session_profiles[session_id] = profile
        return await self._settle_launch(session_id, profile_id, profile)

    async def _settle_launch(
        self, session_id: SessionId, profile_id: ProfileId, profile: LaunchProfile
    ) -> TerminalObservation:
        """Settle the new pane, then, for an agent that declares one, wait out its handshake.

        A pane on its trust dialog is not waited on: the handshake follows the answer, and
        `answer_trust` waits for it there."""
        settled = await self._settle_readiness(session_id, profile_id, profile)
        if not settled.live or settled.awaiting_trust:
            return settled
        return await self._await_handshake(session_id, profile_id, profile, settled)

    async def _await_handshake(
        self,
        session_id: SessionId,
        profile_id: ProfileId,
        profile: LaunchProfile,
        ready: TerminalObservation,
    ) -> TerminalObservation:
        """Poll until the agent draws `handshake_marker`, asks for trust, or dies.

        Bounded by `TerminalWaits.handshake`; reaching the bound answers `ready` unchanged,
        because the agent did come up and a footer this cannot read is not a failed launch.
        A pane that dies meanwhile is answered as dead, for `_settle_readiness`'s reason: a
        reading taken before it died is not evidence about it now.
        """
        marker = profile.handshake_marker
        if marker is None:
            return ready
        gone = TerminalObservation(
            session_id, live=False, preserved=False, detail="startup_timeout"
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._waits.handshake
        while loop.time() < deadline:
            try:
                capture = await self._gateway.capture(session_id)
            except TerminalTargetMissing:
                # The pane exited inside its handshake, which is the very event this waits out.
                return gone
            # The footer is drawn at the bottom; a resumed conversation redrawn above it may
            # quote a ` · /path` of its own, so only the last lines are read.
            if marker.search("\n".join(capture.rstrip().splitlines()[-_FOOTER_LINES:])):
                return ready
            observation = await self.inspect(session_id)
            if observation is None or not observation.live:
                return observation or gone
            if self._is_awaiting_trust(profile, profile_id, capture):
                return replace(observation, awaiting_trust=True)
            if self._shows_owner_dialog(profile_id, capture):
                # Up, and stopped on a dialog only the owner may answer: its footer follows
                # their answer, not this wait (BL-146).
                return ready
            await asyncio.sleep(_HANDSHAKE_POLL_SECONDS)
        # Not a failure, but not silent either: a footer this never matches costs every launch
        # the whole bound, with the daemon guard held (a narrow pane, a changed footer).
        _LOG.info(
            "%s drew no handshake marker within %ss; reporting it ready",
            profile_id,
            self._waits.handshake,
        )
        return ready

    async def _settle_readiness(
        self, session_id: SessionId, profile_id: ProfileId, profile: LaunchProfile
    ) -> TerminalObservation:
        """Poll the new pane until it proves ready, proves blocked, or the budget runs out.

        **A blocker is now an answer rather than a reason to keep waiting**, and that is the
        whole of the delay this removes. The evidence was always on the first capture: an
        agent that has drawn its folder-trust question has finished starting and will not
        start further, so polling on to the end of the budget arrives at the same conclusion
        several seconds later and then reports it as a failure (DEC-016).

        **The settle window exists because the banner is not always last.** `claude-remote`
        prints its readiness marker *before* the dialog, so a launch that returned on the
        marker alone would race the redraw and report a ready agent that is about to stop.
        Where a profile declares a settle, a marker starts a window rather than ending the
        poll, and a blocker arriving inside it still wins.

        The startup budget bounds *starting*, so it deliberately does not cut a settle short:
        once readiness has been observed the launch has succeeded, and the only question left
        is which answer to report.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._startup_timeout
        ready: TerminalObservation | None = None
        settle_deadline = 0.0
        while True:
            now = loop.time()
            if now >= deadline and (ready is None or now >= settle_deadline):
                break
            # Checked here rather than inside the marker branch below, because a settle that
            # can only expire while the marker is still on screen is not a bound. A banner
            # that scrolls out of the viewport mid-settle used to skip the expiry test on
            # every subsequent pass, so a clean launch waited out the entire startup budget --
            # inside the method written to stop launches costing the owner that budget.
            if ready is not None and now >= settle_deadline:
                return ready
            observation = await self.inspect(session_id)
            capture = await self._gateway.capture(session_id) if observation is not None else ""
            if observation is None or not observation.live:
                # A reading taken before the pane died is not evidence about a pane that is
                # dead now. Returning it would report READY for a launch that has already
                # failed, and the longer the settle the wider that window is.
                ready = None
            elif self._is_awaiting_trust(profile, profile_id, capture):
                return replace(observation, awaiting_trust=True)
            elif self._shows_owner_dialog(profile_id, capture):
                # A blocker too, and an answer for the same reason (BL-146): Codex's hook review
                # draws none of its readiness marker, and the agent has finished starting. Live
                # and untouched; the readers name it, and nothing presses on it.
                return observation
            elif self._has_readiness_evidence(session_id, profile, capture):
                if profile.trust_settle_seconds <= 0.0:
                    return observation
                # Without a marker, as on a resume, a live pane that is still blank proves only
                # that the program was started: a busy host leaves it so for longer than the
                # settle, and the question then came after it (Pi, 2026-12-23).
                undrawn = profile.readiness_marker is None and not capture.strip()
                if ready is None or (undrawn and now < deadline):
                    ready = observation
                    settle_deadline = now + profile.trust_settle_seconds
            await asyncio.sleep(0.01)
        if ready is not None:
            return ready
        return TerminalObservation(
            session_id, live=False, preserved=False, detail="startup_timeout"
        )

    def _has_readiness_evidence(
        self, session_id: SessionId, profile: LaunchProfile, capture: str
    ) -> bool:
        """Whether the screen or the agent itself says it came up. Ask after the trust check.

        The marker has to be on the visible screen, and an agent's own startup warnings can hold
        it off for good: 172 allow rules in one project's settings did, on 2026-10-30, and a
        session that worked for three hours was recorded failed (DEC-135). So a started mark
        from `SessionStart` counts, and so does a conversation mark, which proves a turn and
        which a host that has not re-run the installer already writes. Neither ever fails a
        session: without them this is the marker alone, as it always was.
        """
        if profile.shows_ready(capture):
            return True
        session = str(session_id)
        if self._started_marks is not None and self._started_marks.exists(session):
            return True
        return (
            self._conversation_marks is not None
            and self._conversation_marks.latest(session) is not None
        )

    def _shows_owner_dialog(self, profile_id: ProfileId, capture: str) -> bool:
        """Whether this capture shows a dialog only the owner may answer, by the agent's own
        declarations (BL-146). False for an agent that declares none.

        A look, never a licence to type, so it asks no verification: a launch not yet bound to
        its program still sees Grok's sign-in screen."""
        descriptor = self._composers.get(str(profile_id))
        return descriptor is not None and owner_dialog(capture, descriptor) is not None

    async def _controls_key(self, session_id: SessionId, profile_id: ProfileId) -> str | None:
        """The controls this pane is typed into with, or None for none (`controls_key`).

        A profile that declares a program, on a terminal composed with no lookup, is None:
        nothing says what the pane runs, so it is unverified (BL-151).
        """
        if not self._programs.verifies(profile_id):
            return str(profile_id)
        if self._generation_of is None:
            return None
        try:
            generation = await self._generation_of(session_id)
        except Exception:
            _LOG.exception("could not read which program %s runs", session_id)
            return None
        return self._programs.controls_key(profile_id, generation)

    async def _screens(
        self, session_id: SessionId, profile_id: ProfileId | None
    ) -> ProviderDescriptor | None:
        """The declarations this pane is typed into with, or None when it may not be."""
        if profile_id is None:
            return None
        key = await self._controls_key(session_id, profile_id)
        return None if key is None else self._composers.get(key)

    async def _dialog(
        self, session_id: SessionId, profile_id: ProfileId | None
    ) -> TrustDialog | None:
        """The trust dialog this pane is answered with, or None when it may not be."""
        if profile_id is None:
            return None
        key = await self._controls_key(session_id, profile_id)
        return None if key is None else self._trust_dialogs.get(key)

    def _is_awaiting_trust(
        self, profile: LaunchProfile, profile_id: ProfileId, capture: str
    ) -> bool:
        """Whether this capture shows an agent stopped on its own folder-trust question.

        Two kinds of evidence. A `readiness_blocker` is a string the profile says its agent
        prints only while blocked; since BL-052 the one left is claude's pre-trust line
        (`profiles._PRE_TRUST_SCREENS`). Every dialog is recognised by the second: classifying
        the capture against the dialog its vertical declares, which needs the question, the
        affirmative and `identifies_by` together. It is gated on the same declaration
        `_trust_capture` reads, for the same reason: it is the classifier the answering path
        uses, and a pane whose dialog this holds no declaration for must not be read with
        another agent's parser.
        """
        # **A blocker alone decides this, which is why only one remains.** A lone string is met
        # by an agent that merely writes it, and this is the guard `decline_trust` relies on
        # before its unconfirmed kill (DEC-078). BL-052 first made each dialog's heading a
        # blocker and a review reproduced the cost: a working claude pane that printed "Quick
        # safety check" read as awaiting trust, and a decline on a stale UNTRUSTED record
        # killed it. So dialogs go through the classifier's three markers instead, which gives
        # the old answers on every committed capture. Since DEC-081 a misreading's reach is
        # bounded too: a pane read may clear `untrusted` and may no longer set it. What claude's
        # remaining blocker, or a screen that meets all three markers, can still do:
        #
        # - **mark a session, but only in a launch or resume settle.** A launch has drawn only
        #   its own startup. A *resume* redraws its old conversation, and one about this repo
        #   can carry the words -- that resume is then recorded UNTRUSTED (DEC-081's residual).
        # - **withhold a promotion** (`confirm_ready`, read by the reconciler and the list-open
        #   re-read): a STARTING or FAILED record is not promoted, and an UNTRUSTED one stays
        #   UNTRUSTED, while the words are on screen.
        # - **pass the decline guard** (`decline_trust`), but only for a record that is
        #   already UNTRUSTED.
        #
        # **Requiring the dialog for claude's blocker too was not done here.** It would change
        # what a claude launch concludes on that line alone, and `a blocker answers the launch
        # instead of prolonging it` is deliberate (sub-plan 1, Task 1.2);
        # `test_a_blocker_answers_the_launch_instead_of_waiting_out_the_budget` pins it.
        if any(blocker in capture for blocker in profile.readiness_blockers):
            return True
        # A look, never a licence to type: the keys go only to a verified pane (`_dialog`).
        dialog = self._trust_dialogs.get(str(profile_id))
        return dialog is not None and classify_trust_capture(capture, dialog) is TrustState.AWAITING

    def _resolved_profile(
        self, session_id: SessionId, profile_id: ProfileId
    ) -> LaunchProfile | None:
        """Resolve a profile for a session this process may not have launched itself.

        The remembered profile is process-local, so a session started by the other
        surface — or by this one before a restart — has to be resolved from the curated
        factories, or it could never be stopped by anything but a force.
        """
        remembered = self._session_profiles.get(session_id) or self._profiles.get(profile_id)
        if remembered is not None:
            return remembered
        try:
            # `remote_control=False`, and it costs nothing: the only field this caller reads
            # is `graceful_keys`, which is the agent's exit sequence and is identical on both
            # of its curated argvs. Nothing here launches -- it is resolving how to *type an
            # exit* into a pane some other process started, and which argv that pane came up
            # on is not knowable from here anyway.
            return self._profile_factories[profile_id](session_id, False, None)
        except KeyError:
            return None

    async def graceful_stop(
        self,
        session_id: SessionId,
        profile_id: ProfileId,
        *,
        only_if_idle: bool = False,
        turn_ended_at: datetime | None = None,
        answer_exit_tasks: bool = False,
    ) -> TerminalObservation:
        """Send a known profile sequence only after rechecking current trusted ownership.

        **`answer_exit_tasks` is the rollover's stop of an accepted predecessor (R9)**: when
        the exit asks what to do with background work still running (`ExitTasks`), the keys
        that end it go once, under the key lock, onto a screen still showing that exact
        question. Any other screen, and every owner's stop, is left as it is.

        **`only_if_idle` is the rollover's stop (DEC-115)**: the keys go only onto an idle
        composer, judged under the key lock they are sent under, and a running turn is never
        interrupted for it. Anything else is NOT_IDLE with nothing typed -- so a turn that
        started after the rollover looked is left running, and the owner decides.

        **A pane that is not live is a stop that was never sent** (DEC-022), and saying so is
        the whole reason this checks liveness before typing rather than after. tmux answers
        `send-keys` at a dead pane with exit 0 and no effect (Claim 10), so an unchecked stop
        into a pane that had already died out of band — an OOM kill, a crash, anything between
        the last reconciliation pass and the owner pressing Stop — would find `preserved` true
        on its very first poll, because it was true before any key was sent, and report a
        graceful exit this service did not cause. The record then reads
        GRACEFUL_STOP_REQUESTED → PANE_EXITED → CLEANUP_CONFIRMED: a history asserting a
        sequence that never left the host.
        """
        profile = self._resolved_profile(session_id, profile_id)
        observation = await self.inspect(session_id)
        if profile is None or observation is None or observation.profile_id != profile_id:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail=UNKNOWN_SESSION
            )
        if not observation.live:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail=UNKNOWN_SESSION
            )
        key = await self._controls_key(session_id, observation.profile_id)
        if key is None:
            # What this pane runs was never verified, so no key is known to stop it (DEC-177).
            return TerminalObservation(
                session_id, live=True, preserved=False, detail=GENERATION_UNVERIFIED
            )
        descriptor = self._composers.get(key)
        if self._programs.verifies(observation.profile_id) and (
            descriptor is None or descriptor.composer is None
        ):
            # A verified program whose screens were not declared: an unguarded stop would type
            # its keys onto whatever it draws (Stage 2 review, pass A).
            return TerminalObservation(
                session_id, live=True, preserved=False, detail=GENERATION_UNVERIFIED
            )
        if descriptor is not None and descriptor.composer is not None:
            if descriptor.composer.exit_confirm is not None:
                return await self._confirmed_exit(
                    session_id,
                    descriptor,
                    profile.graceful_keys,
                    only_if_idle=only_if_idle,
                )
        # Only a sequence that submits needs the screen checked. `Enter` into a draft submits
        # `<draft>/exit` as a prompt, into shell mode runs it as a command, and into a dialog takes
        # its resting yes option (BL-055); OpenCode's `C-c` does none of those. Every profile whose
        # stop submits declares a composer (`tests/architecture/test_keyed_paths.py`).
        guarded = descriptor is not None and "Enter" in profile.graceful_keys

        def stoppable(capture: str) -> bool:
            # Idle, a running turn and a screen nothing recognises all take the stop: it has to
            # reach an agent mid-turn. No title, deliberately: it only ever adds BUSY.
            if not guarded:
                return True
            if in_shell_mode(capture, descriptor) or remote_control_menu_is_open(_plain(capture)):
                # The Remote Control menu is this project's own, and `Enter` on it selects the
                # resting Continue: the menu closes and the agent keeps running. Asked of every
                # agent's screen deliberately: the predicate is structural (the footer last, the
                # row just above it), so no other agent's screen reads as it. Not a declared
                # dialog, because the relay queues a message a dialog refuses until the next turn
                # finishes (DEC-099), and a menu ends no turn.
                return False
            return classify(capture, descriptor) not in (PaneState.COMPOSING, PaneState.DIALOG)

        def unasked(capture: str) -> bool:
            # Before each later key: the first `Enter` of `/exit Enter Enter` must not be followed
            # blind onto a dialog that came up meanwhile. Only a dialog pattern stops it -- between
            # the keys the screen is a command menu or "Shutting down…" (measured: Codex 0.155.1,
            # cursor-agent 2026.09.18 and .23), which `classify` can misread (`dialog_on_screen`).
            # No Remote Control menu check here: this project opens that menu only under the key
            # lock this sequence holds; the owner opening it by hand in an attached pane inside a
            # 150 ms gap is the one way in, and its `Enter` would keep the agent running.
            return not guarded or not dialog_on_screen(capture, descriptor)

        title = ""
        if only_if_idle:
            if descriptor is None or descriptor.composer is None:
                # Nothing can tell an idle composer here, so nothing licenses the stop.
                return TerminalObservation(session_id, live=True, preserved=False, detail=NOT_IDLE)
            try:
                # Read before the hold, as the owner's interrupt reads it: the turn marker and
                # the screen, both read under the hold, are what show a Claude turn starting.
                title = (await self._gateway.pane_title(session_id)).rstrip("\n")
            except (TerminalTargetMissing, RuntimeError):
                # The pane went before any key: never sent, as the sends below report it.
                return TerminalObservation(
                    session_id, live=False, preserved=False, detail=UNKNOWN_SESSION
                )

        def idle(capture: str) -> bool:
            # Judged inside the hold the keys are sent under, so no turn can start between the
            # look and the first key.
            assert descriptor is not None
            # Read before `_judged`, which may end a marker the screen outlived: a newer
            # prompt's marker is evidence the agent's word must meet.
            started = self._turn_started(session_id)
            state = self._judged(session_id, capture, descriptor, title)
            # The agent's own word that its turn ended, after `ready` (R8): the screen then
            # vetoes a dialog, a draft or an unread screen, and a newer turn's marker.
            return idle_by_agent_word(capture, descriptor, state, turn_ended_at, started)

        # One send, whichever stop: the owner's takes any screen its keys cannot misfire on,
        # the rollover's an idle composer alone.
        check = idle if only_if_idle else stoppable
        try:
            if (
                not only_if_idle
                and guarded
                and descriptor.composer is not None
                and descriptor.composer.interrupt
            ):
                await self._interrupt_running_turn(session_id, descriptor)
            refused = await self._gateway.send_keys_when(
                session_id, profile.graceful_keys, check, between=unasked
            )
            if refused is not None and only_if_idle:
                return TerminalObservation(session_id, live=True, preserved=False, detail=NOT_IDLE)
        except KeysInterrupted:
            # Partway: a dialog came up, and the rest was not sent. Reported as never sent, which
            # understates -- the first keys landed -- as DEC-103 records.
            return TerminalObservation(session_id, live=True, preserved=False, detail=AGENT_ASKING)
        except KeysBusy:
            return TerminalObservation(session_id, live=True, preserved=False, detail=KEYS_BUSY)
        except TerminalTargetMissing:
            # The pane went while the sequence was in flight. Reported as never-sent, which
            # *understates* — a key may well have landed. **DEC-038 accepted cost 2** records
            # this, because it is the case DEC-022 did not enumerate and a code comment is not
            # where an accepted inaccuracy in the durable history belongs. Understating is the
            # side to err on: the alternative claims a graceful exit this service can no
            # longer show it caused. Before this, the typed error escaped the use case
            # entirely, after GRACEFUL_STOP_REQUESTED was already written, and the record stuck at
            # STOP_REQUESTED behind a generic "stop failed" — the one outcome DEC-022 exists
            # to replace with an event that names its cause.
            return TerminalObservation(
                session_id, live=False, preserved=False, detail=UNKNOWN_SESSION
            )
        if refused is not None and guarded:
            # Not sent, and said which (DEC-022): the owner's next step differs.
            # Which one, by what is on the screen: shell mode and a real dialog are exclusive (a
            # dialog replaces the composer row the shell pattern needs). A composer hidden under
            # the agent's own menu, with an answered trust box above, is held text -- `classify`
            # would read the stale box as a question (`dialog_on_screen`).
            asking = not in_shell_mode(refused, descriptor) and (
                remote_control_menu_is_open(_plain(refused))
                or dialog_on_screen(refused, descriptor)
            )
            return TerminalObservation(
                session_id,
                live=True,
                preserved=False,
                detail=AGENT_ASKING if asking else COMPOSER_HOLDS_TEXT,
            )
        exit_tasks = (
            descriptor.composer.exit_tasks
            if answer_exit_tasks and descriptor is not None and descriptor.composer is not None
            else None
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._startup_timeout
        look_at = loop.time()
        while loop.time() < deadline:
            observation = await self.inspect(session_id)
            if observation is not None and observation.preserved:
                return observation
            if exit_tasks is not None and loop.time() >= look_at:
                look_at = loop.time() + _EXIT_TASKS_LOOK_SECONDS
                if await self._answered_exit_tasks(session_id, exit_tasks):
                    exit_tasks = None
            await asyncio.sleep(0.01)
        return TerminalObservation(session_id, live=True, preserved=False, detail=GRACEFUL_TIMEOUT)

    async def _answered_exit_tasks(self, session_id: SessionId, exit_tasks: ExitTasks) -> bool:
        """Answer the exit's background-work question if the screen shows it (R9): True once
        the keys went, False while it is not (yet) drawn. The question is matched again under
        the key lock the answer is sent under, so a screen that changed in between gets none."""
        question = re.compile(exit_tasks.dialog, re.MULTILINE)

        def asking(capture: str) -> bool:
            # Read as the key lock's styled capture gives it: escapes out, and each row's
            # trailing padding with them (`stop_sequence/claude_exit_dialog_styled.txt`).
            rows = (row.rstrip() for row in _plain(capture).split("\n"))
            return question.search("\n".join(rows)) is not None

        try:
            if not asking(await self._gateway.capture(session_id)):
                return False
            refused = await self._gateway.send_keys_when(
                session_id, exit_tasks.keys, asking, between=asking
            )
        except (TerminalTargetMissing, RuntimeError, KeysInterrupted, KeysBusy):
            # The pane went, or the keys could not go: the wait reads which.
            return False
        return refused is None

    async def _confirmed_exit(
        self,
        session_id: SessionId,
        descriptor: ProviderDescriptor,
        keys: tuple[str, ...],
        *,
        only_if_idle: bool,
    ) -> TerminalObservation:
        """Stop an agent whose exit is a key pressed again on its own notice (Grok Build's
        `Ctrl+D` twice, `ComposerScreen.exit_confirm`).

        The first key goes onto a verified idle composer, judged under the key lock it is sent
        under, and an owner's stop also into a running turn where the exit was measured ending
        it (`ComposerScreen.exit_ends_turn`), with nothing typed in the box; every later key only
        onto a fresh screen still showing the notice. Neither stop sends anything else: a draft or
        dialog is the owner's. A refusal says which, so the owner's next step is plain.

        The agent's word that its turn ended (`turn_ended_at`, R8) is not read here: a rollover's
        stop still needs a composer the screen reads idle. A Grok predecessor's rollover stop comes
        this way (backlog-sweep Task 3.2 gave Grok an adopt line): it waits for the screen to
        read idle, and a busy one is refused `not_idle` like any other.
        """
        assert descriptor.composer is not None and descriptor.composer.exit_confirm is not None
        notice = re.compile(descriptor.composer.exit_confirm, re.MULTILINE)

        takes = {PaneState.IDLE}
        if descriptor.composer.exit_ends_turn and not only_if_idle:
            takes.add(PaneState.BUSY)

        def stoppable(capture: str) -> bool:
            state = self._judged(session_id, capture, descriptor, "")
            # A busy screen is judged before its draft, so the draft is asked for apart.
            return state in takes and not composer_draft(capture, descriptor)

        def noticed(capture: str) -> bool:
            return notice.search(_plain(main_area(capture, descriptor))) is not None

        try:
            refused = await self._gateway.send_keys_when(
                session_id, keys, stoppable, between=noticed
            )
        except KeysInterrupted:
            # The first key landed and the notice never showed: nothing more is sent. The pane
            # may have quit on it; the wait below says.
            refused = None
        except KeysBusy:
            return TerminalObservation(session_id, live=True, preserved=False, detail=KEYS_BUSY)
        except TerminalTargetMissing:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail=UNKNOWN_SESSION
            )
        if refused is not None:
            if only_if_idle:
                return TerminalObservation(session_id, live=True, preserved=False, detail=NOT_IDLE)
            state = classify(refused, descriptor)
            if state is PaneState.BUSY and composer_draft(refused, descriptor):
                state = PaneState.COMPOSING
            detail = {
                PaneState.BUSY: TURN_RUNNING,
                PaneState.DIALOG: AGENT_ASKING,
                PaneState.COMPOSING: COMPOSER_HOLDS_TEXT,
            }.get(state, TURN_RUNNING)
            return TerminalObservation(session_id, live=True, preserved=False, detail=detail)
        deadline = asyncio.get_running_loop().time() + self._startup_timeout
        while asyncio.get_running_loop().time() < deadline:
            observation = await self.inspect(session_id)
            if observation is not None and observation.preserved:
                return observation
            await asyncio.sleep(0.01)
        return TerminalObservation(session_id, live=True, preserved=False, detail=GRACEFUL_TIMEOUT)

    async def running_turn(self, session_id: SessionId) -> datetime | None:
        """`TurnInterrupt.running_turn` for an agent ended with a key: its hook marked a turn
        started, and the screen neither shows that turn over nor asks something (DEC-104)."""
        started = self._turn_started(session_id)
        if started is None:
            return None
        looked = await self._look(session_id)
        return started if looked is not None and looked[0] is PaneState.BUSY else None

    async def interrupt_turn(self, session_id: SessionId, started: datetime) -> InterruptOutcome:
        """`TurnInterrupt.interrupt_turn`: the declared key, once, onto the marked turn it names.

        The marker and the screen are read under the key lock the key goes under. A dialog, an
        unread screen, an unverified pane (DEC-177), a turn that ended meanwhile and a draft the
        key would delete each get nothing.

        It is over when the marker has gone (the agent's hook ended it) or moved (it took its
        next queued message; a nested agent's own submit in these seconds would look the same).
        For an agent whose hook says nothing of a key, a marker gone means that the turn had
        finished by itself, and one that moved means nothing: only its line on the screen counts.
        It is over too when the agent's cut-off line is newly drawn, or the prompt stands in the
        box again (Claude, before its first output). Claude fires no hook for it, so its marker is
        ended here, once the screen has stayed ended. A screen not shown over keeps it, with a new
        start: a message queued in Claude starts at once under the same marker.

        A key that ended a wait of the agent's own (`InterruptKey.waits`) is not watched: the
        marker is left to the agent's hook, and the answer is that nothing confirmed it.
        """
        observation = await self.inspect(session_id)
        if observation is None:
            return InterruptOutcome.UNKNOWN
        if not observation.live:
            return InterruptOutcome.NOT_RUNNING
        descriptor = await self._screens(session_id, observation.profile_id)
        if descriptor is None:
            return InterruptOutcome.UNVERIFIED
        interrupt = descriptor.turn_interrupt
        if not isinstance(interrupt, InterruptKey):
            return InterruptOutcome.UNAVAILABLE
        refusal: InterruptOutcome | None = None
        drawn, drafted, waiting = 0, "", False

        def running(capture: str) -> bool:
            nonlocal refusal, drawn, drafted, waiting
            waiting = shows(interrupt.waits, capture, descriptor)
            drawn = _count(interrupt.cut_off, capture)
            drafted = composer_draft(capture, descriptor) or ""
            refusal = self._interrupt_refusal(
                session_id, capture, descriptor, title, started, interrupt
            )
            return refusal is None

        try:
            title = (await self._gateway.pane_title(session_id)).rstrip("\n")
            await self._gateway.send_keys_when(
                session_id, (interrupt.key,), running, between=running
            )
        except KeysBusy:
            return InterruptOutcome.KEYS_BUSY
        except TerminalTargetMissing:
            return InterruptOutcome.NOT_RUNNING
        if refusal is not None:
            return refusal
        if waiting:
            return InterruptOutcome.UNAVAILABLE

        async def look() -> tuple[int, bool, str]:
            """The cut-off lines drawn, whether the screen shows the turn over, and the prompt it
            put back: one standing in a box that was empty, with nothing said to run."""
            title = (await self._gateway.pane_title(session_id)).rstrip("\n")
            capture = await self._gateway.capture(session_id, styled=True)
            over = turn_ended(capture, descriptor, title) and not dialog_on_screen(
                capture, descriptor
            )
            composing = classify(capture, descriptor, title) is PaneState.COMPOSING
            back = composer_draft(capture, descriptor) if composing and not drafted else None
            return _count(interrupt.cut_off, capture), over, back or ""

        deadline = asyncio.get_running_loop().time() + self._waits.interrupt
        returned = ""
        try:
            while asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.1)
                marked = self._turn_started(session_id)
                if marked != started and interrupt.hook_tells:
                    return InterruptOutcome.INTERRUPTED
                count, over, back = await look()
                if marked is None:
                    finished = count <= drawn
                    return (
                        InterruptOutcome.ALREADY_DONE if finished else InterruptOutcome.INTERRUPTED
                    )
                # Or one already there, when an older one scrolled off as this one was drawn.
                if count > drawn or (count and over) or (back and back == returned):
                    break
                returned = back
            else:
                return InterruptOutcome.UNAVAILABLE
        except RuntimeError:
            return InterruptOutcome.UNAVAILABLE
        await asyncio.sleep(self._waits.cut_off_settle)
        try:
            _count_now, over, back = await look()
        except RuntimeError:
            over, back = False, ""
        # Asked after the look: a hook that wrote or ended the marker meanwhile has the last word.
        # One that says nothing of a key may have started the next turn, not drawn yet, or be an
        # agent the ended turn ran: the screen is given as long again to tell.
        marked = self._turn_started(session_id)
        if marked not in (None, started) and over and not interrupt.hook_tells:
            await asyncio.sleep(self._waits.cut_off_settle)
            try:
                _count_now, over, _back = await look()
            except RuntimeError:
                over = False
            if over and self._turn_markers is not None:
                self._turn_markers.end(str(session_id))
        elif self._turn_markers is not None and marked == started:
            if over or (back and back == returned):
                self._turn_markers.end(str(session_id))
            else:
                # Not shown over, so kept as running, from now: a message queued in Claude
                # started, and a second press of the same control must not end it too.
                self._turn_markers.start(str(session_id))
        return InterruptOutcome.INTERRUPTED

    def _interrupt_refusal(
        self,
        session_id: SessionId,
        capture: str,
        descriptor: ProviderDescriptor,
        title: str,
        started: datetime,
        interrupt: InterruptKey,
    ) -> InterruptOutcome | None:
        """Why the interrupt key may not go onto this screen, or None when it may."""
        marked = self._turn_started(session_id)
        if marked is None:
            return InterruptOutcome.ALREADY_DONE
        if marked != started:
            return InterruptOutcome.STALE
        if remote_control_menu_is_open(_plain(capture)):
            return InterruptOutcome.ASKING
        state = self._judged(session_id, capture, descriptor, title)
        if state is not PaneState.BUSY:
            return {
                PaneState.DIALOG: InterruptOutcome.ASKING,
                PaneState.UNKNOWN: InterruptOutcome.UNKNOWN,
            }.get(state, InterruptOutcome.ALREADY_DONE)
        if turn_ended(capture, descriptor, title):
            # Only a marker still young reads BUSY here: a turn over before its hook said so, or
            # one not drawn yet. Which of them cannot be told.
            return InterruptOutcome.UNKNOWN
        if shows(interrupt.closes, capture, descriptor):
            return InterruptOutcome.ASKING
        if not interrupt.keeps_draft and composer_draft(capture, descriptor):
            return InterruptOutcome.HOLDS_TEXT
        return None

    async def _interrupt_running_turn(
        self, session_id: SessionId, descriptor: ProviderDescriptor
    ) -> None:
        """End a running turn before a stop, for an agent whose exit leaves it running.

        Without this a "Stop and close" on a busy Codex 0.158.0 pane closed the pane and the app
        server went on to finish the turn (`ComposerScreen.interrupt`). Only onto a screen
        reading BUSY with its title, which is the only place Codex marks a turn while it streams
        its answer; a dialog reads DIALOG and gets nothing, as it does from the stop's own keys.

        The title is read just before the key lock, so a turn that ends in that gap gets an
        `Esc` on an idle composer. Measured: that only swaps Codex's hint line for "esc again to
        edit previous message", and `/exit Enter Enter` still ends it. A turn still running once
        `TerminalWaits.interrupt` is up is left to the stop's own keys, as before this existed.
        """
        assert descriptor.composer is not None
        interrupt = descriptor.composer.interrupt
        title = (await self._gateway.pane_title(session_id)).rstrip("\n")

        def running(capture: str) -> bool:
            return classify(capture, descriptor, title) is PaneState.BUSY

        refused = await self._gateway.send_keys_when(
            session_id, interrupt, running, between=running
        )
        if refused is not None:
            return
        deadline = asyncio.get_running_loop().time() + self._waits.interrupt
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.1)
            title = (await self._gateway.pane_title(session_id)).rstrip("\n")
            capture = await self._gateway.capture(session_id, styled=True)
            if classify(capture, descriptor, title) is not PaneState.BUSY:
                return
        _LOG.warning("%s's turn was still running when its stop went on", session_id)

    async def confirm_ready(
        self, session_id: SessionId, profile_id: ProfileId
    ) -> TerminalObservation:
        """Recheck a failed launch against the profile's readiness evidence."""
        profile = self._resolved_profile(session_id, profile_id)
        if profile is None:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail="unknown_profile"
            )
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail=TERMINAL_NOT_LIVE
            )
        capture = await self._gateway.capture(session_id)
        # Before the marker check, not after: a blocked pane frequently has the marker on
        # screen too (claude-remote prints it first), so asking "is the marker there" first
        # would answer *ready* for the one case this branch exists to name.
        if self._is_awaiting_trust(profile, profile_id, capture):
            return replace(observation, awaiting_trust=True)
        if not self._has_readiness_evidence(session_id, profile, capture):
            return TerminalObservation(session_id, live=False, preserved=False, detail="not_ready")
        return observation

    async def cleanup(self, session_id: SessionId) -> str:
        """Remove only the exact managed session after preserved-output inspection.

        Answers `TURN_MAY_CONTINUE` when a server that outlives the session did not confirm
        that its turn stopped, and nothing otherwise.

        A pane that is already gone leaves nothing to kill but still leaves this process
        holding its profile and its intent file, so the removal is treated as done rather
        than raised. Cleaning up after a session the terminal destroyed on its own is the
        case that most needs to succeed.
        """
        ended = await self._end_turn(session_id)
        try:
            await self._gateway.destroy(session_id)
        except TerminalTargetMissing:
            pass
        self._session_profiles.pop(session_id, None)
        await self._stop_server(session_id)
        self._forget_launch(session_id)
        return "" if ended else TURN_MAY_CONTINUE

    async def sweep_servers(self, live: Collection[SessionId] | None) -> None:
        """Stop the owned servers no live session answers for, once per reconcile pass, and
        remove the message inboxes of those sessions.

        `None` is a pass whose inventory failed: destructive work is skipped entirely, because
        "no sessions" and "could not read the sessions" must never look alike here.

        Every provider's owner is asked: one that keeps nothing by that name is a no-op, and a
        failure costs the pass a sentence rather than the reconciliation it follows.
        """
        for servers in self._servers.values():
            try:
                await servers.sweep(live)
            except Exception:
                _LOG.exception("sweeping the agent servers failed")
        if live is not None:
            for inboxes in self._message_inboxes.values():
                inboxes.sweep(live)

    async def _end_turn(self, session_id: SessionId) -> bool:
        """End the turn a server would keep running without this session. False: not confirmed.

        Only a stop the owner asked for comes here. A sweep or a failed launch ends nothing.
        """
        ended = True
        for servers in self._servers.values():
            try:
                ended = await servers.end_turn(session_id) and ended
            except Exception:
                _LOG.exception("could not end the turn of %s", session_id)
                ended = False
        return ended

    async def _stop_server(self, session_id: SessionId, *, failed_launch: bool = False) -> None:
        """Stop the server this session runs on, whoever launched it.

        **Every owner is asked, not just the profile this process launched.** The bot's service
        and the console are separate processes with separate launch maps, and the console may be
        the one stopping a session the service started. Each owner reads its own record for this
        session, so an owner that kept nothing is a no-op, and one that kept a server stops it.
        Guarded: a server that will not stop costs this teardown a sentence, never the pane
        removal it just completed.
        """
        self._server_sessions.pop(session_id, None)
        for servers in self._servers.values():
            try:
                await servers.stop(session_id, failed_launch=failed_launch)
            except Exception:
                _LOG.exception("could not stop the agent server for %s", session_id)

    def _forget_launch(self, session_id: SessionId) -> None:
        """Remove what the launch left on the disk for a pane that is gone."""
        (self._gateway.intent_directory / f"{session_id}.json").unlink(missing_ok=True)
        for inboxes in self._message_inboxes.values():
            inboxes.remove(session_id)

    async def force_stop(self, session_id: SessionId) -> TerminalObservation:
        """Recheck present trusted ownership immediately before exact target removal."""
        inventory = await self._gateway.inventory()
        ended = await self._end_turn(session_id)
        if not any(pane.session_id == session_id for pane in inventory.managed):
            return TerminalObservation(
                session_id,
                live=False,
                preserved=False,
                detail=OWNERSHIP_LOST if ended else OWNERSHIP_LOST_TURN_MAY_CONTINUE,
            )
        await self._gateway.destroy(session_id)
        self._session_profiles.pop(session_id, None)
        await self._stop_server(session_id)
        self._forget_launch(session_id)
        return TerminalObservation(
            session_id, live=False, preserved=False, detail="" if ended else TURN_MAY_CONTINUE
        )

    async def inspect(self, session_id: SessionId) -> TerminalObservation | None:
        """Convert trusted dedicated-server pane evidence into terminal liveness."""
        try:
            inventory = await self._gateway.inventory()
        except RuntimeError:
            return None
        for pane in inventory.managed:
            if pane.session_id == session_id:
                return TerminalObservation(
                    session_id,
                    pane.live,
                    pane.preserved,
                    project_id=pane.project_id,
                    profile_id=pane.profile_id,
                    # Answered here as fully as `managed_observations` answers it, from the
                    # same decoded pane. `None` on this field is the port's way of saying a
                    # terminal cannot track hosting at all; one adapter filling it on one path
                    # and leaving it empty on another would make the same value mean two
                    # things, and a caller could not tell which.
                    host_session=pane.session_name,
                )
        return None

    async def shows_dialog(self, session_id: SessionId) -> bool | None:
        """Whether one managed pane shows a question its agent declares, or None if unreadable."""
        state = await self._shown(session_id)
        return None if state is None else state is PaneState.DIALOG

    async def asks_nothing(self, session_id: SessionId) -> bool:
        """Whether one managed pane shows its agent's input box and no question. False for a
        screen that is not recognised or could not be read: it may hold one."""
        return await self._shown(session_id) in (
            PaneState.IDLE,
            PaneState.BUSY,
            PaneState.COMPOSING,
        )

    async def shows_a_turn(self, session_id: SessionId) -> bool:
        """Whether one managed pane shows its agent at work. False where it could not be read."""
        return await self._shown(session_id) is PaneState.BUSY

    async def _shown(self, session_id: SessionId) -> PaneState | None:
        """What one managed pane shows, or None if unreadable."""
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return None
        descriptor = await self._screens(session_id, observation.profile_id)
        if descriptor is None or descriptor.composer is None:
            return None
        try:
            title = (await self._gateway.pane_title(session_id)).rstrip("\n")
            capture = await self._gateway.capture(session_id, styled=True)
        except RuntimeError:
            return None
        return classify(capture, descriptor, title)

    async def screen(self, session_id: SessionId) -> str | None:
        """`AskPane.screen`: a pane verified to run its program (DEC-177), as it is drawn."""
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return None
        descriptor = await self._screens(session_id, observation.profile_id)
        if descriptor is None:
            return None
        try:
            return main_area(await self._gateway.capture(session_id, styled=True), descriptor)
        except (RuntimeError, TerminalTargetMissing):
            return None

    async def press_when(
        self, session_id: SessionId, key: str, allowed: Callable[[str], bool]
    ) -> bool:
        """`AskPane.press_when`: read and pressed under one hold of the session's key lock."""
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return False
        descriptor = await self._screens(session_id, observation.profile_id)
        if descriptor is None:
            return False

        def still_shown(capture: str) -> bool:
            return allowed(main_area(capture, descriptor))

        try:
            refused = await self._gateway.send_keys_when(
                session_id, (key,), still_shown, between=still_shown
            )
        except (KeysBusy, TerminalTargetMissing):
            return False
        return refused is None

    async def open_command_menu(
        self,
        session_id: SessionId,
        command: str,
        allowed: Callable[[str], bool],
        between: Callable[[str], bool],
    ) -> bool:
        """`RemoteControlPane.open_command_menu`: type one `/` command and Enter, each guarded.

        The first screen and the Enter onto the menu are read under the pane's key lock, so an
        `Enter` never lands on a dialog raised meanwhile. The menu captures between the command
        and Enter poll for the menu without the lock, then the second guarded send re-reads it
        under the lock before pressing Enter. False means no Enter was sent (or the pane is
        unverified or unreadable).
        """
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return False
        descriptor = await self._screens(session_id, observation.profile_id)
        if descriptor is None or descriptor.composer is None:
            return False

        def accepts(capture: str) -> bool:
            return allowed(main_area(capture, descriptor))

        def still(capture: str) -> bool:
            return between(main_area(capture, descriptor))

        try:
            refused = await self._gateway.send_keys_when(
                session_id, (command,), accepts, between=accepts
            )
        except (KeysBusy, KeysInterrupted, TerminalTargetMissing):
            return False
        if refused is not None:
            return False
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 1.0
        while True:
            try:
                capture = await self._gateway.capture(session_id, styled=True)
            except (KeysBusy, KeysInterrupted, TerminalTargetMissing, RuntimeError):
                return False
            if still(capture):
                break
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.05)
        try:
            refused = await self._gateway.send_keys_when(
                session_id, ("Enter",), still, between=still
            )
        except (KeysBusy, KeysInterrupted, TerminalTargetMissing):
            return False
        return refused is None

    async def settle_turn(self, session_id: SessionId) -> None:
        """`AskPane.settle_turn`: looked at once the screen has had time to settle."""
        started = self._turn_started(session_id)
        if self._turn_markers is None or started is None:
            return
        await asyncio.sleep(self._waits.cut_off_settle)
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return
        descriptor = await self._screens(session_id, observation.profile_id)
        if descriptor is None:
            return
        try:
            title = (await self._gateway.pane_title(session_id)).rstrip("\n")
            capture = await self._gateway.capture(session_id, styled=True)
        except (RuntimeError, TerminalTargetMissing):
            return
        over = turn_ended(capture, descriptor, title) and not dialog_on_screen(capture, descriptor)
        # A message sent meanwhile has begun a turn of its own, and marked it anew.
        if over and self._turn_started(session_id) == started:
            self._turn_markers.end(str(session_id))

    async def pane_idle(self, session_id: SessionId) -> bool:
        """Whether one managed pane shows its agent's empty composer, with no turn running and
        no dialog up -- the screen the rollover launches and stops against (DEC-115).

        A look, never an act: the turn marker is read and never ended here (`_judged` ends a
        stale one only under the key lock a send holds). False on any doubt -- no live pane, a
        profile with no composer to read, a screen nothing recognises (UNKNOWN is never idle).
        """
        looked = await self._look(session_id)
        return looked is not None and looked[0] is PaneState.IDLE

    async def pane_idle_after_turn(self, session_id: SessionId, turn_ended_at: datetime) -> bool:
        """`pane_idle`, once the agent's own Stop hook said its turn ended (R8): a screen read
        busy is idle unless a turn marker started after that end, its composer holds a draft,
        or the provider's hook does not name its session exactly (`idle_by_agent_word`). Same
        look, same doubts: no live pane, no composer, a dialog or an unread screen is never
        idle."""
        looked = await self._look(session_id)
        if looked is None:
            return False
        state, capture, descriptor = looked
        return idle_by_agent_word(
            capture, descriptor, state, turn_ended_at, self._turn_started(session_id)
        )

    def _turn_started(self, session_id: SessionId) -> datetime | None:
        """When the session's running turn started, as its hook marked it; None without one."""
        return (
            None if self._turn_markers is None else self._turn_markers.started_at(str(session_id))
        )

    async def pane_look(self, session_id: SessionId) -> PaneLook | None:
        """What `pane_idle` judged, and the screen it judged, unstyled and bounded (R12)."""
        looked = await self._look(session_id)
        if looked is None:
            return None
        state, capture, descriptor = looked
        return PaneLook(state.value, screen_excerpt(main_area(capture, descriptor)))

    async def _look(
        self, session_id: SessionId
    ) -> tuple[PaneState, str, ProviderDescriptor] | None:
        """One classified capture of a managed pane, or None for no live pane, no composer to
        read, or a pane that went (or tmux failed) between the listing and the look."""
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return None
        descriptor = await self._screens(session_id, observation.profile_id)
        if descriptor is None or descriptor.composer is None:
            return None
        try:
            title = (await self._gateway.pane_title(session_id)).rstrip("\n")
            capture = await self._gateway.capture(session_id, styled=True)
        except (TerminalTargetMissing, RuntimeError):
            return None
        started = (
            None if self._turn_markers is None else self._turn_markers.started_at(str(session_id))
        )
        state = classify(capture, descriptor, title, turn_started_at=started, now=datetime.now(UTC))
        return state, capture, descriptor

    async def send_prompt(self, session_id: SessionId, text: str) -> PromptDelivery:
        """Type an owner's message into one managed pane, only if it is sitting idle (DEC-099).

        Refused without typing anything when the text is empty or would run as a shell command,
        the pane is not running (DEC-022: keys sent to a dead pane exit 0), its agent declares no
        composer, or a fresh capture -- taken under the session's key lock, immediately before
        the paste -- is not an empty idle composer. `Enter` is pressed only on a capture showing
        the pasted draft and no dialog (`composer.enter_refusal`). Anything that may have
        typed and was not seen to land is UNCONFIRMED, and is never tried again.
        """
        refusal = text_refusal(text)
        if refusal is not None:
            return PromptDelivery(PromptOutcome.REFUSED, refusal)
        cleaned = prompt_text(text)
        try:
            return await asyncio.wait_for(
                self._deliver_prompt(session_id, cleaned), self._waits.prompt_bound
            )
        except TimeoutError:
            return PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.TIMEOUT)

    async def _deliver_prompt(self, session_id: SessionId, text: str) -> PromptDelivery:
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.NOT_RUNNING)
        if await self._controls_key(session_id, observation.profile_id) is None:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.GENERATION_UNVERIFIED)
        descriptor = await self._screens(session_id, observation.profile_id)
        refusal = pre_paste_refusal(text, None if descriptor is None else descriptor.composer)
        if refusal is not None:
            return PromptDelivery(PromptOutcome.REFUSED, refusal)
        assert descriptor is not None and descriptor.composer is not None
        names_a_file_last = text.split()[-1].startswith("@")
        closing = " " if descriptor.composer.space_closes_file_list and names_a_file_last else ""
        judged: list[PaneState] = []

        changing = False

        def may_paste(capture: str, title: str) -> bool:
            nonlocal changing
            # Judged first, held or not: only a send ages out the marker of a turn that ended
            # unseen, and the change itself waits for this pane to read idle.
            judged.append(self._judged(session_id, capture, descriptor, title))
            changing = self._mode_changing(session_id)
            return judged[-1] is PaneState.IDLE and not changing

        try:
            steps = await self._gateway.deliver_prompt(
                session_id,
                text + closing,
                may_paste=may_paste,
                may_enter=lambda capture: enter_refusal(capture, descriptor, text) is None,
                settle=self._waits.prompt_settle,
                submitted=lambda capture: composer_draft(capture, descriptor) == "",
                then=DraftReader(descriptor, text).next,
            )
        except TerminalTargetMissing:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.NOT_RUNNING)
        except PromptPartway as failure:
            # Any other tmux failure. Never raised past a caller that would retry; `_LOG` is the
            # only place its detail survives, since a surface only ever sees `tmux_error`.
            _LOG.exception("relaying a message to %s failed partway", session_id)
            if not failure.touched:
                return PromptDelivery(PromptOutcome.REFUSED, PromptReason.TMUX_ERROR)
            return PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.TMUX_ERROR)
        except KeysBusy:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.KEYS_BUSY)
        except RuntimeError:
            # Raised before the delivery began -- finding the pane -- so nothing was typed.
            _LOG.exception("could not find %s's pane to relay a message", session_id)
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.TMUX_ERROR)
        if changing:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.MODE_CHANGING)
        if not steps.pasted:
            # The state the paste was refused on -- marker included -- not a fresh reading of the
            # screen alone, which would call a marked, streaming turn idle. The gateway calls
            # `may_paste` before it can decline to paste, so `judged` is set here; the fallback
            # only covers a gateway that stopped doing so.
            state = judged[-1] if judged else classify(steps.before, descriptor, steps.title)
            return PromptDelivery(
                PromptOutcome.REFUSED, prompt_refusal(state, steps.before, descriptor)
            )
        if not steps.entered:
            # None where the last capture alone is no reason: the whole draft was not the text.
            reason = enter_refusal(steps.after_paste or "", descriptor, text)
            return PromptDelivery(PromptOutcome.UNCONFIRMED, reason or PromptReason.DRAFT_NOT_SEEN)
        if composer_draft(steps.after_enter or "", descriptor) == "":
            return PromptDelivery(PromptOutcome.SENT)
        return PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.SUBMIT_NOT_SEEN)

    async def send_binding_line(self, session_id: SessionId, line: str) -> PromptDelivery:
        """Paste the service's own one `!` line and submit it, only into an empty idle composer.

        The one door past `send_prompt`'s refusal of a `!` message, so it takes nothing an owner
        wrote: its only caller builds the line from a nonce it just minted. Pasted, never typed:
        typed keys can answer a dialog the idle check did not read, and a pasted line cannot
        (`thread-binding-line-routes.json`). `Enter` is pressed only on a capture showing shell
        mode and the whole line. Otherwise the draft is cleared and nothing is submitted.
        """
        if not line.startswith("!") or "\n" in line:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.EMPTY)
        try:
            return await asyncio.wait_for(
                self._deliver_binding_line(session_id, line), self._waits.prompt_bound
            )
        except TimeoutError:
            return PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.TIMEOUT)

    async def _deliver_binding_line(self, session_id: SessionId, line: str) -> PromptDelivery:
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.NOT_RUNNING)
        descriptor = await self._screens(session_id, observation.profile_id)
        if descriptor is None or descriptor.composer is None:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.NO_COMPOSER)
        judged: list[PaneState] = []

        changing = self._mode_changing(session_id)
        if changing:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.MODE_CHANGING)

        def may_paste(capture: str, title: str) -> bool:
            nonlocal changing
            # Judged first, held or not: only a send ages out the marker of a turn that ended
            # unseen, and the change itself waits for this pane to read idle.
            judged.append(self._judged(session_id, capture, descriptor, title))
            changing = self._mode_changing(session_id)
            return judged[-1] is PaneState.IDLE and not changing

        try:
            await self._clear_own_stale_line(session_id, descriptor, line)
            steps = await self._gateway.deliver_prompt(
                session_id,
                line,
                may_paste=may_paste,
                may_enter=lambda capture: shell_line_refusal(capture, descriptor, line) is None,
                settle=self._waits.prompt_settle,
            )
        except TerminalTargetMissing:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.NOT_RUNNING)
        except PromptPartway as failure:
            _LOG.exception("sending the binding line to %s failed partway", session_id)
            if not failure.touched:
                return PromptDelivery(PromptOutcome.REFUSED, PromptReason.TMUX_ERROR)
            return PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.TMUX_ERROR)
        except KeysBusy:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.KEYS_BUSY)
        except RuntimeError:
            _LOG.exception("could not find %s's pane to send the binding line", session_id)
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.TMUX_ERROR)
        if changing:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.MODE_CHANGING)
        if not steps.pasted:
            state = judged[-1] if judged else classify(steps.before, descriptor, steps.title)
            return PromptDelivery(
                PromptOutcome.REFUSED, prompt_refusal(state, steps.before, descriptor)
            )
        if not steps.entered:
            reason = shell_line_refusal(steps.after_paste or "", descriptor, line)

            # A stranded draft would refuse every later message. Judged and sent under one key
            # lock, on a fresh capture, so it cannot land on a dialog or on what someone typed.
            def only_line(capture: str) -> bool:
                return _holds_only_this_line(capture, descriptor, line)

            try:
                await self._gateway.send_keys_when(
                    session_id, _CLEAR_DRAFT_KEYS, only_line, between=only_line
                )
            except (RuntimeError, KeysBusy):
                _LOG.exception("could not clear the binding line from %s", session_id)
            return PromptDelivery(PromptOutcome.UNCONFIRMED, reason)
        return PromptDelivery(PromptOutcome.SENT)

    def _mode_changing(self, session_id: SessionId) -> bool:
        """Whether this pane may be passing through a mode that asks nothing. A change holds
        before its first key and takes the key lock for it, so asked under that lock this is
        either seen, or the change's key comes after what is typed now."""
        return self._mode_changes is not None and self._mode_changes.held(session_id)

    async def _clear_own_stale_line(
        self, session_id: SessionId, descriptor: ProviderDescriptor, line: str
    ) -> None:
        """Clear this session's own earlier line, if a service that died left it unsubmitted.

        It would read as a draft and refuse the new line for good, and its nonce is dead by now.
        Everything up to the nonce names this session, so nothing an owner wrote can match.
        """
        session_part = line.rpartition("--nonce")[0]

        def own_stale_line(capture: str) -> bool:
            return bool(session_part) and stale_shell_line(capture, descriptor, session_part)

        await self._gateway.send_keys_when(
            session_id, _CLEAR_DRAFT_KEYS, own_stale_line, between=own_stale_line
        )

    def _judged(
        self, session_id: SessionId, capture: str, descriptor: ProviderDescriptor, title: str
    ) -> PaneState:
        """Classify a capture with the session's turn marker, ending a marker the screen outlived.

        Called inside the key-lock hold the capture was taken under. A marker past its grace on a
        screen that shows the turn over (an Esc, or a turn a limit killed, fires no hook) is
        ended here, so a later screen that shows no end line -- a cleared one -- is not held busy
        by a turn that is already over.
        """
        if self._turn_markers is None:
            return classify(capture, descriptor, title)
        key = str(session_id)
        now = datetime.now(UTC)
        started = self._turn_markers.started_at(key)
        if started is None:
            self._still.pop(key, None)
        elif not marker_is_young(started, now) and (
            turn_ended(capture, descriptor, title)
            or self._stood_still(key, capture, descriptor, title)
        ):
            self._turn_markers.end(key)
            self._still.pop(key, None)
            started = None
        return classify(capture, descriptor, title, turn_started_at=started, now=now)

    def _stood_still(
        self, key: str, capture: str, descriptor: ProviderDescriptor, title: str
    ) -> bool:
        """Whether a marked session's transcript has not moved for `_STILL_SECONDS`, with nothing
        on screen or in its title saying busy -- a turn that ended with no end line left to read.

        After an Esc followed by `/clear`, or by a local command whose output is now the last
        line, no hook fired and no end line is drawn, and the marker would otherwise hold the
        session busy until its next turn. A streaming answer moves the transcript continuously,
        and every other part of a turn draws a busy line. So a transcript standing still that
        long, unbusy, has no turn running in it.
        """
        transcript = transcript_above_box(capture, descriptor)
        if transcript is None or classify(capture, descriptor, title) is PaneState.BUSY:
            self._still.pop(key, None)
            return False
        seen = self._still.get(key)
        moment = self._clock()
        if seen is None or seen[0] != transcript:
            self._still[key] = (transcript, moment)
            return False
        return moment - seen[1] >= _STILL_SECONDS

    async def capture(self, session_id: SessionId) -> str:
        """Return one managed pane's output for the presentation boundary to sanitize."""
        return await self._gateway.capture_output(session_id)

    async def styled_screen(self, session_id: SessionId) -> str:
        """One managed pane's screen with its attributes, for a reader that never shows it."""
        return await self._gateway.capture(session_id, styled=True)

    async def pane_title(self, session_id: SessionId) -> str:
        """Return tmux metadata for one managed pane, never its captured output."""
        return await self._gateway.pane_title(session_id)

    async def copy_attach(self, session_id: SessionId) -> str | None:
        """Recheck the exact trusted pane immediately before rendering its attach command.

        Two panes qualify now, and they get different commands (DEC-021). A live pane attaches
        writably, as it always has. A **preserved** pane — the agent exited and tmux kept its
        output — attaches read-only: tmux will allow it, the output is the thing PRESERVED
        exists to keep, and the previous refusal read as though tmux forbade it.

        The recheck itself is unchanged and still the point: this answers from a fresh
        observation rather than from the record, so a pane that has gone since the row was
        drawn still yields nothing — **and it is what makes the host trustworthy**. The pane
        moves; an attach command built from anything older than the observation that produced
        it would name where the agent used to be shown.

        **The command names the session showing the pane**, which is the console while this
        agent is displayed there and its own session otherwise. Attach is the one
        agent-reaching operation that cannot name a pane — a tmux client attaches to a
        session — so this is what "follow the agent" means for it (DEC-021, re-scoped).

        `host_session` is a property of the *listing*, not of the pane, and the difference
        cost a real defect: tmux lists a linked window's pane under every session linked to
        it, in alphabetical order, so `inventory`'s dedup was choosing the host by whether a
        session's random id sorted before or after "console". A session that had never moved
        got `ra-console:`. `inventory` now keeps the home listing whenever one exists, so a
        pane is reported as hosted elsewhere only when nothing lists it under its own name —
        which is what displaced actually means.
        """
        observation = await self.inspect(session_id)
        if observation is None or not (observation.live or observation.preserved):
            return None
        return attach_command(
            session_id, read_only=not observation.live, host=observation.host_session
        )

    async def remote_control(
        self, session_id: SessionId, desired_state: RemoteControlState
    ) -> RemoteControlState:
        """Run only the qualified Claude key sequences against one idle exact managed pane.

        Nothing is typed unless a styled capture taken under the pane's key lock reads an idle
        composer (BL-055) -- a draft, a running turn and a dialog all refuse, because the sequence
        ends in `Enter` -- and a refusal raises `RemoteControlRefused` naming what refused it,
        another sender holding the pane's keys (BL-056) included (BL-109). UNKNOWN is left for
        a pane that cannot be read.

        A refusal is only ever raised from the first guarded send, while Remote Control cannot
        have changed. Once `/remote-control` + `Enter` are in, a held lock or an interrupted
        sequence answers with what the pane was last read to say: a reading, never "not
        changed".
        """
        return await self._remote_control(session_id, desired_state)

    async def _remote_control(
        self, session_id: SessionId, desired_state: RemoteControlState
    ) -> RemoteControlState:
        observation = await self.inspect(session_id)
        if (
            observation is None
            or not observation.live
            or observation.profile_id != ProfileId("claude")
        ):
            return RemoteControlState.UNKNOWN
        descriptor = await self._screens(session_id, observation.profile_id)
        if descriptor is None:
            # Nothing can tell an idle prompt from a dialog or a running turn, so nothing
            # licenses the `Enter` these sequences end in (BL-055).
            return RemoteControlState.UNKNOWN

        judged: list[PaneState] = []

        def idle(capture: str) -> bool:
            # No title: Claude, the one agent this toggles, marks nothing there. Its turn marker
            # does (BL-108, DEC-104), and is read here under this hold as the relay reads it: the
            # screen alone reads a streaming answer as idle.
            judged.append(self._judged(session_id, capture, descriptor, ""))
            return judged[-1] is PaneState.IDLE

        def unsent(error: KeysBusy | KeysInterrupted) -> RemoteControlRefused:
            # Only for the first guarded send, where nothing has changed Remote Control: a held
            # lock typed nothing, and a dialog raised between `/remote-control` and its `Enter`
            # stopped the `Enter`, leaving the command unsubmitted in the composer.
            if isinstance(error, KeysBusy):
                return RemoteControlRefused(RemoteControlRefusal.KEYS_BUSY)
            return RemoteControlRefused(RemoteControlRefusal.COMPOSING)

        def refusal() -> RemoteControlRefused:
            # The state the keys were refused on -- marker included -- as the relay keeps it, not
            # a second reading of the capture, which could end a marker the first one kept.
            state = judged[-1] if judged else PaneState.UNKNOWN
            return RemoteControlRefused(
                _REMOTE_CONTROL_REFUSAL_FOR.get(state, RemoteControlRefusal.UNRECOGNISED)
            )

        def unasked(capture: str) -> bool:
            # Before the `Enter` after `/remote-control`: never onto a dialog raised meanwhile.
            return not dialog_on_screen(capture, descriptor)

        if desired_state is RemoteControlState.ACTIVE:
            # `/remote-control` + `Enter` only onto an idle composer, judged from a styled capture
            # under the key lock (BL-055): on an approval dialog the `Enter` takes its resting yes
            # option, an approval nobody gave (DEC-063's never-approve clause); into a running turn
            # it queues a command.
            try:
                refused = await self._gateway.send_keys_when(
                    session_id,
                    REMOTE_CONTROL_ENABLE_KEYS,
                    lambda capture: (
                        _remote_control_state(_plain(capture)) is not desired_state
                        and idle(capture)
                    ),
                    between=unasked,
                )
            except (KeysBusy, KeysInterrupted) as error:
                raise unsent(error) from error
            if refused is not None:
                current = _remote_control_state(_plain(refused))
                if current is desired_state:
                    return current
                raise refusal()
            await asyncio.sleep(self._waits.remote_control_enable)
            capture = await self._gateway.capture(session_id)
            # `/remote-control` enables a disconnected pane and **opens the status menu** on a
            # connected one, and only the first of those prints a banner. So the absence of
            # the banner is what asks for tidying up -- not recognising a menu.
            #
            # Keyed that way on purpose. `remote_control_menu_is_open` is deliberately strict
            # because it licenses destructive keys, which means the day Claude rewords the menu
            # it stops being recognised; an `Escape` gated on *that* would then leave the menu
            # sitting over the owner's work, and the next thing this project sends that pane is
            # a graceful stop's `/exit` + `Enter`, which an open menu swallows -- selecting its
            # resting `Continue` instead of exiting. Reading the banner's absence needs no
            # second marker to go stale, and `Escape` costs nothing at a prompt.
            if not remote_control_was_enabled(capture):
                try:
                    await self._gateway.send_keys(session_id, REMOTE_CONTROL_DISMISS_MENU_KEYS)
                except KeysBusy:
                    # The keys are in, so this is no refusal: answer the reading below and
                    # leave the menu to whoever holds the pane's keys.
                    _LOG.warning("could not put away %s's Remote Control menu", session_id)
                else:
                    # Settle before answering. Without this the method returns while the pane
                    # is still painting the menu away, and the *caller's* next read captures a
                    # menu that is already gone -- which is how a surface ends up sending menu
                    # keys at a prompt. Measured: three consecutive captures after an un-waited
                    # Escape all still showed the menu.
                    await asyncio.sleep(self._waits.remote_control_menu)
            # Classified from the capture taken *before* the dismiss, which is the evidence of
            # what the keys did: a menu row means the pane was already connected, the banner
            # means it just was, and neither means we cannot say.
            return _remote_control_state(capture)

        # --- Disabling, which is the path that may not act on faith --------------------
        #
        # `REMOTE_CONTROL_DISCONNECT_KEYS` is `Up, Up, Enter`. Against the open menu that
        # selects *Disconnect this session*; against a bare prompt it is `history, history,
        # submit`, and measured on claude 2.1.269 it submitted the owner's previous message
        # and started an agent turn that began running shell commands. This code used to send
        # it after a fixed sleep, having asked for a menu and never looked.
        #
        # So: open the menu only if one is not already up -- asking twice is what closed it,
        # because `Enter` on the open menu selects its resting *Continue* row -- and send the
        # arrows only from a capture that proves a menu is there. No proof, no keys.
        # The open-menu keys are the enable keys, so they take the enable path's guard: only onto
        # an idle composer (BL-055). A menu already up is not idle, and needs no keys.
        try:
            refused = await self._gateway.send_keys_when(
                session_id,
                REMOTE_CONTROL_OPEN_MENU_KEYS,
                lambda capture: (
                    not remote_control_menu_is_open(_plain(capture))
                    and _remote_control_state(_plain(capture)) is not desired_state
                    and idle(capture)
                ),
                between=unasked,
            )
        except (KeysBusy, KeysInterrupted) as error:
            raise unsent(error) from error
        if refused is not None:
            plain = _plain(refused)
            if _remote_control_state(plain) is desired_state:
                return desired_state
            if not remote_control_menu_is_open(plain):
                raise refusal()
        # Settle and re-read in **both** branches, including the one that already saw a menu.
        # A capture is a picture of a pane mid-repaint as readily as of a settled one, so a
        # menu seen in the capture above may be one that has just been dismissed -- and the
        # arrows would then land on the prompt, which is the whole thing this path exists to
        # prevent. The proof that licenses the keys has to be the *last* thing read before
        # them, not merely something read at some point.
        await asyncio.sleep(self._waits.remote_control_menu)
        capture = await self._gateway.capture(session_id)
        # **Two consecutive reads, a settle apart.** One frame is not proof: a capture is a
        # picture of a pane mid-repaint as readily as of a settled one, and Claude's renderer
        # erases its dynamic region before rewriting it -- so a single frame can show the
        # transcript's last line as the screen's last line, which is precisely the shape the
        # anchored predicate trusts. Two reads a second apart cannot both land in that gap.
        # Unlike the marker anchoring, this defence depends on no string at all.
        if remote_control_menu_is_open(capture):
            await asyncio.sleep(self._waits.remote_control_menu)
            capture = await self._gateway.capture(session_id)
        if not remote_control_menu_is_open(capture):
            if not remote_control_was_enabled(capture):
                # Tidy up, exactly as the enable path does and for the same reason. A refusal
                # that walks away can leave Claude's status menu -- one we asked for and then
                # failed to recognise -- sitting over the owner's work, and the next thing
                # this project sends that pane is a graceful stop's `/exit` + `Enter`, which
                # an open menu swallows: it selects the resting `Continue`, the stop reports
                # success, and the agent is still running. A held lock here is no refusal --
                # the open-menu keys are in -- so the reading below answers either way.
                try:
                    await self._gateway.send_keys(session_id, REMOTE_CONTROL_DISMISS_MENU_KEYS)
                except KeysBusy:
                    _LOG.warning("could not put away %s's Remote Control menu", session_id)
                else:
                    await asyncio.sleep(self._waits.remote_control_menu)
            # **Report what the pane says, not a flat UNKNOWN.** The open-menu keys *are* the
            # enable keys -- `/remote-control` is one command whose meaning depends on the
            # pane -- so a disable aimed at a session that was genuinely disconnected has just
            # turned Remote Control **on**, and the capture says so in as many words. Answering
            # UNKNOWN here threw that away, and `set_remote_control_state` *clears* the record
            # on UNKNOWN: the owner pressed "turn it off", the session became reachable from
            # their phone, and both the reply and the record said nothing had happened.
            #
            # It cannot be prevented by refusing to send the keys, because a connected idle
            # pane and a disconnected idle pane are identical on screen, and refusing is what
            # left the toggle unable to reach *off* at all. Reporting the truth is what makes
            # it self-correcting instead: the record moves to ACTIVE, the surface shows the
            # state the session is really in, and the next press finds the menu and disables.
            # Found by the Stage 1 gate's Tier-2 review.
            return _remote_control_state(capture)

        # The two reads prove a settled menu; this one, under the key lock with the arrows, proves
        # it is still there when they go -- a stop from the other surface cannot come between.
        # Re-checked before each key too, so no arrow follows a menu that went away.
        def menu_up(capture: str) -> bool:
            return remote_control_menu_is_open(_plain(capture))

        try:
            refused = await self._gateway.send_keys_when(
                session_id, REMOTE_CONTROL_DISCONNECT_KEYS, menu_up, between=menu_up
            )
        except KeysBusy:
            # The open-menu keys are in and the menu is up, which only a connected pane shows.
            # Another sender holds the keys: answer that reading, and leave the menu to them.
            return _remote_control_state(capture)
        except KeysInterrupted as interrupted:
            # The menu went after an arrow had gone in, so there is no menu left to put away.
            # Answer what the pane said when the sequence stopped.
            return _remote_control_state(_plain(interrupted.capture))
        if refused is not None:
            return _remote_control_state(_plain(refused))
        await asyncio.sleep(self._waits.remote_control_disable)
        return _remote_control_state(await self._gateway.capture(session_id))

    async def remote_control_state(self, session_id: SessionId) -> RemoteControlState:
        """Report what this pane says about Remote Control, without typing at it.

        The same capture-and-classify `remote_control` performs before it acts, with the keys
        left out -- which is what lets one button flip the pane the way it was read, instead of
        offering a pair and letting half of it be a no-op.

        **The guard is duplicated from `remote_control` rather than shared, deliberately.**
        Both methods refuse anything that is not a live exact managed Claude pane, but they
        must refuse it at *different* points: this one answers UNKNOWN and stops, while
        `remote_control` has to distinguish "no reading" from "read as UNKNOWN" -- the first
        sends nothing at all, the second still sends the enable sequence, because turning
        Remote Control *on* from an unreadable pane was always the safe direction (DEC-003).
        Routing `remote_control` through this read would collapse those two into one and put
        the enable keys one wrong branch away from a pane this project does not own.
        """
        observation = await self.inspect(session_id)
        if (
            observation is None
            or not observation.live
            or observation.profile_id != ProfileId("claude")
        ):
            return RemoteControlState.UNKNOWN
        return _remote_control_state(await self._gateway.capture(session_id))

    async def waiting_reason(self, session_id: SessionId) -> str | None:
        """Read a current question from the live pane. Feed entries may already be answered."""
        try:
            observation = await self.inspect(session_id)
            if observation is None or not observation.live:
                return None
            descriptor = await self._screens(session_id, observation.profile_id)
            if descriptor is None:
                return None
            capture = await self._gateway.capture(session_id, styled=True)
            title = (await self._gateway.pane_title(session_id)).rstrip("\n")
        except (RuntimeError, OSError, TerminalTargetMissing):
            return None
        state = classify(capture, descriptor, title)
        if state in (PaneState.DIALOG, PaneState.UNKNOWN):
            # Some agents leave an answered trust question above the live composer.
            # Identify the type of question only after checking the current input state.
            dialog = await self._dialog(session_id, observation.profile_id)
            if dialog and classify_trust_capture(_plain(capture), dialog) is TrustState.AWAITING:
                return "Folder trust requested"
            named = owner_dialog(capture, descriptor)
            if named:
                return named.names
        if descriptor.action_required_title and descriptor.action_required_title.match(title):
            # The title says that the agent waits and not for what: a question of its own reads the
            # same there as an approval (BL-232).
            return "Waiting for your answer"
        return "Waiting for your answer" if state is PaneState.DIALOG else None

    async def screen_context(self, session_id: SessionId) -> ContextWindow | None:
        """The context an agent draws on its own screen, from one capture; None when it draws none.

        A look, never an act. No capture is taken of a pane that is gone, not verified to run its
        program (DEC-177), or whose agent declares no `context_screen`.
        """
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return None
        descriptor = await self._screens(session_id, observation.profile_id)
        if descriptor is None or descriptor.context_screen is None:
            return None
        try:
            capture = await self._gateway.capture(session_id)
            return descriptor.context_screen(main_area(capture, descriptor))
        except (TerminalTargetMissing, RuntimeError):
            return None

    async def limit_evidence_screen(self, session_id: SessionId) -> str | None:
        """One capture of a verified pane as its agent's vertical redacts it for a limit nobody
        has measured (BL-112), or None. A look, never an act; no capture is taken where the agent
        keeps no such evidence."""
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return None
        descriptor = await self._screens(session_id, observation.profile_id)
        licence = None if descriptor is None else descriptor.activity
        if descriptor is None or licence is None or licence.limit_evidence is None:
            return None
        try:
            capture = await self._gateway.capture(session_id)
        except (TerminalTargetMissing, RuntimeError):
            return None
        return licence.limit_evidence.screen(main_area(capture, descriptor))

    async def owner_dialog(self, session_id: SessionId) -> str | None:
        """What the dialog on this pane is called, when only the owner may answer it (BL-146).

        A look, never an act, and unlocked like `trust_state`: nothing is pressed on what this
        finds, by this or by any caller. None for a pane that is gone or not live, for an agent
        that declares no owner dialog (no capture is taken for it), and for a screen showing
        none -- a folder-trust question among them, which keeps its own row.
        """
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return None
        descriptor = await self._screens(session_id, observation.profile_id)
        if (
            descriptor is None
            or descriptor.composer is None
            or not descriptor.composer.owner_dialogs
        ):
            return None
        try:
            capture = await self._gateway.capture(session_id)
        except (TerminalTargetMissing, RuntimeError):
            return None
        found = owner_dialog(capture, descriptor)
        return None if found is None else found.names

    async def _hook_menu(self, session_id: SessionId):
        pane = await self._gateway.sole_live_owner(session_id)
        if pane is None:
            return None
        descriptor = await self._screens(session_id, pane.profile_id)
        dialog = descriptor.composer.hook_review if descriptor and descriptor.composer else None
        if dialog is None:
            return None
        screen = await self._gateway.capture(session_id)
        observed = dialog.menu(screen)
        if observed is None:
            return None
        count, cursor = observed
        # The digest identifies this owner and this menu shape. Codex can retain an older
        # hook set than hooks/list reports, so this digest can never authorize trust.
        try:
            folder = await self._folder_for(session_id, pane.project_id)
        except (KeyError, OSError):
            folder = None
        current = await dialog.current_set(folder, count) if folder else None
        identity = hashlib.sha256(
            json.dumps(
                [
                    str(session_id),
                    str(pane.project_id),
                    str(pane.profile_id),
                    pane.pane_id,
                    pane.process_id,
                    count,
                    current,
                ]
            ).encode()
        ).hexdigest()
        return HookReview(count, identity), cursor, dialog, pane, folder, current

    async def hook_review(self, session_id: SessionId) -> HookReview | None:
        try:
            menu = await self._hook_menu(session_id)
        except (RuntimeError, OSError):
            return None
        return menu[0] if menu else None

    async def answer_hook_review(
        self, session_id: SessionId, identity: str, *, trust: bool
    ) -> HookAnswer:
        try:
            found = await self._hook_menu(session_id)
            if found is None or found[0].identity != identity:
                return HookAnswer.CHANGED
            review, cursor, dialog, pane, folder, current = found
            if not current or not folder:
                return HookAnswer.CHANGED

            async def same_set() -> bool:
                return await dialog.current_set(folder, review.count) == current

            # Trust is bound to the set the card was drawn from: the identity carries it, and
            # `same_set` re-reads it before every key. The popup trusts the versions it froze
            # when it appeared, so a hook file edited between then and the card's read is
            # not caught here; the read-back below is what says so (drill, Codex 0.174.0,
            # 2026-12-06: the frozen versions were written, the edited ones stayed `modified`).
            row = dialog.trust_row if trust else dialog.decline_row
            confirmed = await self._gateway.select_review_row(
                pane, dialog, review.count, cursor, same_set, row
            )
            if not confirmed:
                return HookAnswer.CHANGED
            await asyncio.sleep(self._waits.trust_answer)
            owner = await self._gateway.sole_live_owner(session_id)
            if owner is None or (owner.pane_id, owner.process_id) != (
                pane.pane_id,
                pane.process_id,
            ):
                return HookAnswer.UNCERTAIN
            capture = await self._gateway.capture(session_id)
            descriptor = await self._screens(session_id, pane.profile_id)
            if descriptor is None or classify(capture, descriptor) is not PaneState.IDLE:
                return HookAnswer.UNCERTAIN
            if not trust:
                return HookAnswer.DECLINED
            # Nothing left for review in this folder is the proof the reviewed set was trusted.
            if await dialog.current_set(folder, 0) is not None:
                return HookAnswer.TRUSTED
            # The card's own set still pending: Codex trusted the versions it froze, and the
            # files changed before the card read them. Any other reading proves nothing.
            if await dialog.current_set(folder, review.count) == current:
                return HookAnswer.TRUSTED_OTHER
            return HookAnswer.UNCERTAIN
        except (RuntimeError, OSError):
            pass
        return HookAnswer.UNCERTAIN

    async def trust_state(self, session_id: SessionId) -> TrustState:
        """Report whether this pane is sitting on the folder-trust question.

        Read-only, and deliberately answerable for a pane whose *record* is UNTRUSTED --
        which is where a trust-blocked launch now lands -- and for one still recorded FAILED
        or STARTING, which is where the same launch landed before the state existed and
        where a late-observed dialog can still leave it for one pass. Requiring a
        live-and-RUNNING session here would make the states this exists to rescue the states
        it refuses.
        """
        try:
            read = await self._trust_capture(session_id)
        except TerminalTargetMissing:
            # A pane that is gone is not a pane that is asking, and this is a *read*: it
            # answers in its own vocabulary. An earlier revision returned a `TrustAnswer`
            # here -- `answer_trust`'s guard, misplaced into this method because the two open
            # with identical lines -- which broke `TerminalPort.trust_state` outright and,
            # via `trust_available`'s `observed is TrustState.AWAITING`, hid the row by
            # accident rather than by rule. Found by this stage's gate evaluator.
            return TrustState.UNKNOWN
        if read is None:
            return TrustState.UNKNOWN
        capture, dialog = read
        return classify_trust_capture(capture, dialog)

    async def answer_trust(self, session_id: SessionId) -> TrustAnswer:
        """Answer the folder-trust question, and only when it is actually on screen.

        The guard is the whole safety story. The confirming keypress is meaningful to every
        agent that ever runs in a pane -- so sending it to a session that is *not* asking
        this question is sending a stray keypress into somebody's work. Re-reading the pane
        here, rather than trusting the caller's earlier read, closes the window between a
        surface rendering the button and the owner pressing it.

        **The read is now used for two things, and that is the fix rather than a tidy-up.**
        This used to classify from one capture and then send a *fixed* Enter, on the
        assumption that the dialog rests on its affirmative option. Claude Code 2.1.263 rests
        it on "No, exit", so that Enter answered no and took the agent down -- the owner
        pressed *Trust* and got a pane with nothing in it. `plan_trust_keys` reads the
        cursor's actual row off the very capture that classified the dialog, so the keys and
        the classification describe one observation rather than two reads with a redraw
        between them.

        A plan of `None` is a refusal to press anything at all: a dialog this cannot read is
        left exactly as it stands, for the owner to answer by hand, rather than guessed at.

        **Each of the three refusals reports `pressed=False`, and the difference is the whole
        of BL-053's second finding.** All three used to return a bare `TrustState.UNKNOWN`,
        which is exactly what the success path returns — answering clears the dialog, so the
        capture taken afterwards no longer matches. Identical values for "it worked" and "I
        touched nothing", so the bot said *Trusted. The agent can continue* over a pane it had
        declined to type into, having already spent the one-shot token that would have let the
        owner retry. This method always knew which had happened; it simply had nowhere to say
        it (`ports.terminal.TrustAnswer`).

        **A pane that dies mid-answer is answered, not raised.** `TerminalTargetMissing` is
        ordinary evidence of an ended session rather than a fault -- its own docstring says so
        -- and letting it unwind from here threw away the very fact this method had just been
        given somewhere to report. It did so on the one path where the press may actually have
        landed: the callback token is claimed before this call, so an escaping exception cost
        the owner a spent token, a cleared spinner and no words at all. The three windows are
        caught separately because they do **not** get the same answer, which is the reason
        they are three `try` blocks rather than one.
        """
        try:
            read = await self._trust_capture(session_id)
        except TerminalTargetMissing:
            # Gone before anything was read: nothing was sent, and nothing is known.
            return TrustAnswer(pressed=False, observed=TrustState.UNKNOWN)
        if read is None:
            # No dialog declared for this profile, or the pane could not be captured.
            return TrustAnswer(pressed=False, observed=TrustState.UNKNOWN)
        capture, dialog = read
        observed = classify_trust_capture(capture, dialog)
        if observed is not TrustState.AWAITING:
            # The question is over -- answered at the keyboard, or from the other surface.
            return TrustAnswer(pressed=False, observed=observed)
        keys = plan_trust_keys(capture, dialog)
        if keys is None:
            # On screen and unreadable. Failing closed leaves the pane exactly as it stands;
            # `observed` stays AWAITING because that is what it is, and the owner is told the
            # press did nothing rather than being told it succeeded.
            return TrustAnswer(pressed=False, observed=TrustState.AWAITING)
        try:
            confirmed = await self._confirm_trust_answer(session_id, capture, dialog, accept=True)
        except (KeysBusy, KeysInterrupted):
            # Another sender held the pane's keys: nothing was pressed, and the question is
            # still on screen for a retry.
            return TrustAnswer(pressed=False, observed=TrustState.AWAITING)
        except TerminalTargetMissing:
            # **`pressed=False`, because of what tmux means by this error.** The target did
            # not exist, so `send-keys` delivered nothing -- a missing pane is not a pane that
            # received a keystroke. Reporting `True` here would be the guess this type exists
            # to stop anyone making.
            return TrustAnswer(pressed=False, observed=TrustState.UNKNOWN)
        if not confirmed:
            # The cursor never reached "Yes" (a movement the agent dropped while it was still
            # starting), so no `Enter` went in: still asking, unanswered, for a later press.
            return TrustAnswer(pressed=False, observed=TrustState.AWAITING)
        await asyncio.sleep(self._waits.trust_answer)
        try:
            after = await self._gateway.capture(session_id)
        except TerminalTargetMissing:
            # **`pressed=True`, and this is the case the catch exists for.** The keys went in
            # and the pane is gone a beat later -- an agent that took the answer and exited,
            # or one killed meanwhile. What was sent was sent, whatever happened after, and
            # the owner's wording already covers the rest ("relaunch if it already gave up").
            return TrustAnswer(pressed=True, observed=TrustState.UNKNOWN)
        observed = classify_trust_capture(after, dialog)
        if observed is not TrustState.AWAITING:
            # The answer starts the agent's daemon handshake. Waited out here, under the guard
            # `SessionService.answer_trust` holds, so a Remote Control change cannot land in it.
            await self._handshake_after_answer(session_id)
        return TrustAnswer(pressed=True, observed=observed)

    async def _handshake_after_answer(self, session_id: SessionId) -> None:
        """Wait for a just-trusted agent's handshake, when its profile declares one."""
        with contextlib.suppress(TerminalTargetMissing):
            observation = await self.inspect(session_id)
            if observation is None or not observation.live or observation.profile_id is None:
                return
            profile = self._resolved_profile(session_id, observation.profile_id)
            if profile is not None:
                await self._await_handshake(
                    session_id, observation.profile_id, profile, observation
                )

    async def decline_trust(self, session_id: SessionId) -> TerminalObservation:
        """Answer the folder-trust question with *no*, and make sure the pane is gone.

        **Two routes, and which one is taken is a property of the agent rather than of the
        owner's press.** For a profile whose dialog this project can read, the honest decline is the
        one the agent understands: send the keys that select its own negative option and let it exit
        itself, which leaves the agent's own cleanup to run. claude, codex and cursor-agent all
        declare theirs. For a profile whose vertical declares no dialog, this project will not type
        into a screen it does not parse, so the pane is killed instead; since BL-052 no production
        profile reaches that route, and it stays as a defence. Both are the owner's *no* having
        happened, which is why `SessionService` records one event for them and does not branch.

        **Three ways to reach the kill, and they are not the same thing.** An agent that takes
        the keys and does not exit within the bound is killed, because the owner asked for the
        session to be gone and asking politely is not the same as declining. A profile whose
        dialog this project will not parse is killed without keys being sent at all. And a
        dialog that is on screen but unreadable -- `plan_trust_keys` failing closed -- is
        killed too: refusing to press a key into a screen this cannot read is right, but
        refusing to end the session the owner just declined is not.

        **What is never killed is a pane that is no longer asking**, whatever the record says.
        That case is refused before any of the three, and it is the guard the whole unconfirmed
        path rests on -- see the comment on the check itself.

        A pane that is already gone is reported unreachable rather than as a completed
        decline, the same distinction DEC-017 draws for a force stop whose target had
        already died -- the record still ends, but the observation does not claim this call
        is what ended it.
        """
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail=OWNERSHIP_LOST
            )
        profile = self._resolved_profile(session_id, observation.profile_id)
        capture = await self._gateway.capture(session_id)
        if profile is None or not self._is_awaiting_trust(profile, observation.profile_id, capture):
            # **The guard that makes the unconfirmed kill safe, and it has to be here rather
            # than on the record.** `SessionService` checked that the *stored* state is
            # UNTRUSTED, and that reading can be stale: the dialog may have been answered at
            # the keyboard or from the other surface, and nothing reports that back -- only a
            # later observation notices, up to a reconciliation interval afterwards. So a
            # decline arriving in that window would find a live pane running real work, fail
            # to plan any keys for a dialog that is no longer there, and fall through to an
            # unconditional kill. Refusing here is what keeps DEC-078's premise true: the
            # only session this ends unconfirmed is one observed, now, to be waiting.
            #
            # This is the same discipline `answer_trust` above already applies for the same
            # reason, and the two answers to one question should not differ in how carefully
            # they check that the question is still being asked.
            return TerminalObservation(
                session_id, live=True, preserved=False, detail=NOT_AWAITING_TRUST
            )
        dialog = await self._dialog(session_id, observation.profile_id)
        if dialog is not None:
            keys = plan_trust_keys(capture, dialog, accept=False)
            if keys is not None:
                try:
                    confirmed = await self._confirm_trust_answer(
                        session_id, capture, dialog, accept=False
                    )
                except (KeysBusy, KeysInterrupted, TerminalTargetMissing):
                    # The declining keys could not be sent; end it the way a dialog this
                    # cannot read is ended, below.
                    return await self.force_stop(session_id)
                if not confirmed:
                    # The cursor never reached "No": an `Enter` now could trust the folder.
                    return await self.force_stop(session_id)
                deadline = asyncio.get_running_loop().time() + self._waits.decline
                while asyncio.get_running_loop().time() < deadline:
                    current = await self.inspect(session_id)
                    if current is None or not current.live:
                        await self.cleanup(session_id)
                        return TerminalObservation(session_id, live=False, preserved=False)
                    # A whole tmux inventory read per turn, so this is deliberately not a
                    # tight poll: the thing being waited on is a process shutting down.
                    await asyncio.sleep(0.1)
        return await self.force_stop(session_id)

    async def _confirm_trust_answer(
        self, session_id: SessionId, capture: str, dialog: TrustDialog, *, accept: bool
    ) -> bool:
        """Move the cursor to the chosen answer and confirm it -- `Enter` only onto that row.

        Four steps, each send under the key lock: the movement keys, onto the screen they were
        planned from; a wait, of at most `TerminalWaits.trust_cursor`, for a capture showing
        the cursor on the answer; `TerminalWaits.trust_hold`, which a dialog that puts its cursor
        back has to outlast; then `Enter`, onto a screen that still shows it. A movement
        the agent dropped -- Claude draws the dialog before it takes keys -- leaves the cursor
        where it was, and then nothing is confirmed: the dialog stays up for a later press,
        never answered the other way. True once `Enter` went onto the chosen row.
        """
        keys = plan_trust_keys(capture, dialog, accept=accept)
        if keys is None:
            return False
        movement = keys[:-1]
        if movement:

            def planned(now: str) -> bool:
                return plan_trust_keys(_plain(now), dialog, accept=accept) == keys

            if (
                await self._gateway.send_keys_when(session_id, movement, planned, between=planned)
                is not None
            ):
                return False
            deadline = asyncio.get_running_loop().time() + self._waits.trust_cursor
            while not trust_cursor_on(
                await self._gateway.capture(session_id), dialog, accept=accept
            ):
                if asyncio.get_running_loop().time() >= deadline:
                    return False
                await asyncio.sleep(0.1)

        await asyncio.sleep(self._waits.trust_hold)

        def on_answer(now: str) -> bool:
            return trust_cursor_on(_plain(now), dialog, accept=accept)

        # The plan's last key: `Enter` onto a moved cursor, or a dialog's own letter
        # (`TrustDialog.answer_keys`), which is then the whole plan.
        refused = await self._gateway.send_keys_when(
            session_id, (keys[-1],), on_answer, between=on_answer
        )
        return refused is None

    async def _trust_capture(self, session_id: SessionId) -> tuple[str, TrustDialog] | None:
        """This pane's screen **and the dialog to read it with**, or None if it may not be asked.

        The profile gate lives here rather than in each caller so that reading the state and
        answering it cannot disagree about which panes are answerable -- the duplication the
        old `domain/trust.TRUST_ANSWERABLE` existed to end, made once more at a smaller scale.

        It returns the pair because the two facts must not be looked up separately: a caller
        that fetched the capture here and resolved the dialog itself could read one agent's
        pane with another agent's declaration, and codex and cursor-agent draw the same
        question word for word. One lookup, one answer.
        """
        observation = await self.inspect(session_id)
        if observation is None or not observation.live:
            return None
        dialog = await self._dialog(session_id, observation.profile_id)
        if dialog is None:
            return None
        return await self._gateway.capture(session_id), dialog

    async def managed_observations(self) -> tuple[TerminalObservation, ...]:
        """Return trusted dedicated-server evidence for read-only reconciliation.

        A failed query is raised, never reported as an empty server. Reconciliation reads
        an empty result as proof that every recorded session is gone, so swallowing the
        failure here would end every live session's record on one unlucky tmux call. An
        absent server is not a failure: it is the one way to observe zero managed panes.
        """
        inventory = await self._gateway.inventory()
        if getattr(inventory, "orphans", ()) and not getattr(inventory, "complete", False):
            raise RuntimeError("incomplete terminal inventory, holding reconciliation")
        return tuple(
            TerminalObservation(
                pane.session_id,
                pane.live,
                pane.preserved,
                project_id=pane.project_id,
                profile_id=pane.profile_id,
                host_session=pane.session_name,
            )
            for pane in inventory.managed
        )

    async def server_started_at(self) -> datetime | None:
        """When the dedicated tmux server started, or None (`TmuxGateway.server_started_at`)."""
        return await self._gateway.server_started_at()

    async def live_process_id(self, session_id: SessionId) -> int | None:
        """The process a session's live pane runs, for reading which program it is, or None.

        None for a dead or preserved pane, whose PID may already belong to something else, and
        for a server that cannot be read: the caller then reads nothing, which is unverified.
        """
        try:
            inventory = await self._gateway.inventory()
        except RuntimeError:
            return None
        for pane in inventory.managed:
            if pane.session_id == session_id and pane.live and not pane.preserved:
                return pane.process_id
        return None

    async def managed_process_roots(self, profile_id: ProfileId | None = None) -> tuple[int, ...]:
        """Expose trusted dedicated-pane roots solely for external-process exclusion.

        Only live, non-preserved panes: a dead or preserved pane's PID may already belong to
        something else. A `profile_id` narrows the roots to that profile's managed panes.
        """
        try:
            inventory = await self._gateway.inventory()
        except RuntimeError:
            return ()
        return tuple(
            pane.process_id
            for pane in inventory.managed
            if pane.live
            and not pane.preserved
            and (profile_id is None or pane.profile_id == profile_id)
        )


def _remote_control_state(capture: str) -> RemoteControlState:
    return RemoteControlState(classify_remote_control_capture(capture).value)
