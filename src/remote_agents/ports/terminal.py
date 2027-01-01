"""Technology-neutral terminal observations and capabilities."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import RemoteControlState
from remote_agents.domain.trust import TrustState
from remote_agents.ports.agent_server import ServerHold
from remote_agents.ports.hook_review import HookAnswer, HookReview


class TerminalTargetMissing(RuntimeError):
    """Raised when a managed target no longer exists on the terminal.

    A session killed out from under the service — by an OOM kill, or by a terminal
    crash that took every pane with it — leaves a durable record pointing at a target
    that is simply gone. That is ordinary evidence of an ended session, not a fault, so
    it is a distinct type callers can answer rather than an opaque failure they can only
    propagate. It subclasses RuntimeError so existing handlers keep their behaviour.
    """


class RemoteControlRefusal(StrEnum):
    """Why a Remote Control press typed nothing that changed the pane (BL-109)."""

    BUSY = "busy"
    """A turn is running."""
    ASKING = "asking"
    """A dialog is up."""
    COMPOSING = "composing"
    """The composer holds text -- the owner's draft, or a command typed before a dialog rose."""
    KEYS_BUSY = "keys_busy"
    """Another sender held the pane's keys."""
    UNRECOGNISED = "unrecognised"
    """The screen is not recognisably the agent's prompt."""


class RemoteControlRefused(RuntimeError):
    """A Remote Control press refused, with the reason read off the screen that refused it.

    Raised rather than answered as UNKNOWN, because UNKNOWN is a *reading* and the record clears
    on one. A refusal left the pane as it was, so the stored reading is no staler than before the
    press, and the owner is told why instead of shown a bare value (DEC-084).
    """

    def __init__(self, reason: RemoteControlRefusal) -> None:
        super().__init__(f"Remote Control press refused: {reason.value}")
        self.reason = reason


@dataclass(frozen=True, slots=True)
class TrustAnswer:
    """What answering the folder-trust question actually did, as distinct from what the pane shows.

    **Two facts, because the caller needs both and one cannot be derived from the other.**
    `observed` is the pane afterwards. `pressed` is whether this call put a key into it.

    The second is not a pane state and could not be one. `TrustState` has exactly two members
    deliberately — `classify_trust_capture` gives the reason: nothing in a capture separates
    "answered a moment ago" from "never asked", so a third member invented from an absence is
    the failure DEC-009 names. But *did I send a key* is not read off a capture at all; the
    terminal knows it for certain, having either called `send_keys` or not. Returning it is
    reporting a fact, not inferring one.

    **What it was before.** All three refusal paths returned bare `TrustState.UNKNOWN`, and so
    did the success path — because answering clears the dialog, so the capture taken afterwards
    stops matching. The values were identical, so the surface reported *Trusted. The agent can
    continue* for a pane it had declined to touch, having already burned the one-shot token.
    Failing closed was right; saying it worked was not.
    """

    pressed: bool
    observed: TrustState


#: The `detail` values a terminal adapter may set on an observation that reports no pane.
#:
#: They live on the port because they are the vocabulary of the boundary itself: the adapter
#: is the only thing that can tell these apart, and the application is the only thing that
#: decides what each one means to the owner (`application/session_actions` renders them,
#: `application/services` maps them to lifecycle events). Defined in the application, they
#: made a terminal adapter import the application to say what it had observed — ARCH-02's
#: inward rule inverted for three string constants, and the reason `check_imports` finds
#: nothing to complain about now.
UNKNOWN_SESSION = "unknown_session"
GRACEFUL_TIMEOUT = "graceful_timeout"
COMPOSER_HOLDS_TEXT = "composer_holds_text"
"""A fixed key sequence was not sent because the composer held text its `Enter` would submit."""
KEYS_BUSY = "keys_busy"
"""A fixed key sequence was not sent because another sender held the pane's keys (BL-056)."""
AGENT_ASKING = "agent_asking"
"""A stop was not sent because a dialog -- or Claude's Remote Control menu -- was up, where its
`Enter` would have chosen for the owner (BL-055, DEC-103)."""
NOT_IDLE = "not_idle"
"""A stop asked to go only onto an idle composer was not sent: under the key lock the keys would
have gone under, the pane showed a running turn, held text, a dialog, or nothing recognisable.
The rollover's stop (DEC-115); an owner's stop never asks for it."""
GENERATION_UNVERIFIED = "generation_unverified"
"""No key was sent because the pane was never verified to run the program its profile declares
(`cursor-agent`: Grok Build), and another program would take the keys otherwise (DEC-177)."""
TURN_RUNNING = "turn_running"
"""A stop was not sent because the screen read as nothing known, for an agent whose exit goes only
onto a screen it was measured on (`ComposerScreen.exit_confirm`), or because a turn was running and
that exit was not measured ending one (`ComposerScreen.exit_ends_turn`)."""
OWNERSHIP_LOST = "ownership_lost"
TURN_MAY_CONTINUE = "turn_may_continue"
"""The session ended, and the server that outlives it did not confirm that its turn stopped."""
OWNERSHIP_LOST_TURN_MAY_CONTINUE = "ownership_lost_turn_may_continue"
"""Both at once: no pane was found to end, and its turn may still run on the server."""
NOT_AWAITING_TRUST = "not_awaiting_trust"
"""A live pane that is no longer sitting on its folder-trust question.

The distinction a decline turns on. A stored record can read `UNTRUSTED` while the pane has
already been answered -- at the keyboard, or from the other surface -- because nothing reports
that back and only a later observation notices. So "the record says untrusted" is not evidence
that the agent is still waiting, and an unconfirmed kill may not act on it.
"""

TERMINAL_NOT_LIVE = "terminal_not_live"
"""A readiness recheck found no live pane for this session at all.

Distinct from a bare "not ready", and the distinction is load-bearing: an agent that is slow
or quiet is one a later pass can still promote, and a pane that is gone is not. Only the
adapter can tell them apart, and until this was named the application could only see that
`live` was False and had to treat both as "come back later" -- which left a session whose
agent quit at its own trust dialog waiting for a promotion that could never arrive.
"""


INVALID_INTENT = "invalid_intent"
"""The terminal could not resolve what to start (profile, folder, intent file) and started
nothing: no intent was written for a pane and no pane exists."""

FOLDER_UNAVAILABLE = "folder_unavailable"
"""The selected folder could not be resolved to a usable directory; no pane was started."""

SERVER_UNAVAILABLE = "server_unavailable"
"""No agent server could be verified for the session; no pane was started. The observation's
`server_hold` says why."""

WORKTREE_REMOVED = "worktree_removed"
"""A launch or resume was refused because the session is bound to a worktree that is gone.

Removed by the cleanup pass, or deleted by hand. Never answered by launching in the project's
main checkout instead: the session was given its own folder to keep its work apart from that
one, and an agent landing there would carry on in the folder it was meant to stay out of.
"""

SessionFolderLookup = Callable[[SessionId, ProjectId], Awaitable[Path | None]]
"""The folder a session works in: its worktree when bound, else its project's folder.

None means bound to a worktree that is gone (`WORKTREE_REMOVED`). An unknown project or
unavailable outside-folder binding raises `KeyError` (`FOLDER_UNAVAILABLE`); neither falls
back to the project folder.
"""


@dataclass(frozen=True, slots=True)
class TerminalObservation:
    session_id: SessionId
    live: bool
    preserved: bool
    detail: str = ""
    project_id: ProjectId | None = None
    profile_id: ProfileId | None = None

    host_session: str | None = None
    """Which terminal session is *showing* this pane, when the terminal can say.

    Provenance, never a lifecycle input. A pane can be hosted by a session that is not its
    own — the console displays an agent by taking its pane — and the point of recording that
    is so a reader can tell "displaced" from "gone" without inferring it. Reconciliation must
    keep deciding on identity alone: if the host changed a verdict, moving a pane would move
    a session's state, which is the coupling pane addressing exists to remove.

    `None` from any terminal that does not track hosting, which keeps the port honest about
    what it can answer rather than inventing a default that reads as fact.
    """

    awaiting_trust: bool = False
    """The agent is stopped on its own folder-trust question right now.

    A *reason*, which is the thing this type could not previously carry. `live` and
    `preserved` describe the pane; they cannot distinguish an agent that is still starting
    from one that has finished starting and is waiting for an answer nobody is at the
    keyboard to give. Without somewhere to say which, a trust-blocked launch could only be
    reported by spending the whole startup budget and then claiming a failure.

    Defaulted to False so every existing construction keeps its exact meaning: an adapter
    that cannot tell says nothing rather than guessing.
    """

    server_hold: ServerHold | None = None
    """Why no agent server was given; set exactly when `detail` is `SERVER_UNAVAILABLE`."""


class PromptOutcome(StrEnum):
    """What `send_prompt` did with an owner's message (DEC-099)."""

    SENT = "sent"
    """Pasted, submitted with one `Enter`, and the composer was seen empty afterwards."""
    REFUSED = "refused"
    """Nothing was typed. `reason` says why."""
    UNCONFIRMED = "unconfirmed"
    """Something may have been typed, and it was not seen to land. Never retried: a double
    submit is worse than an unconfirmed one."""


class PromptReason(StrEnum):
    """Why a message was refused or is unconfirmed -- a key, never a sentence (DEC-043)."""

    EMPTY = "empty"
    SHELL = "shell"
    """It begins with `!`, which Claude and Codex run as a shell command (owner's ruling)."""
    NOT_RUNNING = "not_running"
    NO_COMPOSER = "no_composer"
    """The agent declares no composer, so nothing can tell its idle screen from a turn."""
    GENERATION_UNVERIFIED = "generation_unverified"
    """The pane was never verified to run the program its profile declares (`cursor-agent`: Grok
    Build), so its composer may not be typed into (DEC-177)."""
    BUSY = "busy"
    """A turn is running, by any reading but the agent's declared running-turn line: its busy
    patterns on screen, its title, or the session's turn marker."""
    BUSY_ON_SCREEN = "busy_on_screen"
    """A turn is running, read from the line the agent draws only while one runs
    (`ComposerScreen.running_turn`, declared by an agent whose turn can outlive its pane).
    Codex 0.170.0 spins its title while it boots and draws its MCP start, but not this line
    (BL-137, `docs/acceptance-2026-11-surviving-codex-turn.md`)."""
    TURN_RUNNING = "turn_running"
    """A turn is running, by the word of the agent's own route (`ports.message_route`). Never a
    boot, which `BUSY` can be."""
    COMPOSING = "composing"
    """The composer already holds text; a paste would be joined to it."""
    DIALOG = "dialog"
    STUCK_PANE = "stuck_pane"
    """The pane shows a dialog whose request is gone and no turn runs, so nothing would ever
    free it for a waiting message (`application.pane_reconnect`)."""
    UNRECOGNISED = "unrecognised"
    DRAFT_NOT_SEEN = "draft_not_seen"
    """After pasting, the composer did not show the text, so `Enter` was not pressed."""
    MENU = "menu"
    """A command menu offered something other than the command typed, so `Enter` was not
    pressed."""
    SUBMIT_NOT_SEEN = "submit_not_seen"
    """`Enter` was pressed and the composer was not seen to empty."""
    TIMEOUT = "timeout"
    """tmux did not answer in time; whether anything landed is unknown."""
    KEYS_BUSY = "keys_busy"
    """Another sender was typing into this pane and did not finish in time."""
    TMUX_ERROR = "tmux_error"
    """tmux failed partway through; whether anything landed is unknown."""
    NOT_CONFIRMED = "not_confirmed"
    """Handed to the agent by its own route (`ports.message_route`), and no answer proved that it
    took the message. Only ever UNCONFIRMED."""
    NO_TURN = "no_turn"
    """Meant for the turn that runs (`MessageRoute.steer`), and none does. Nothing was sent."""
    CANNOT_STEER = "cannot_steer"
    """The agent has no way to take a message into the turn that runs, or none for this one."""
    MODE_CHANGING = "mode_changing"
    """The pane's permission mode is being changed, and the way there can pass a mode that asks
    nothing (`ports.mode_changes`). Ends with the change, not with a turn."""
    PRESET_PENDING = "preset_pending"
    """The agent's server restarted and the session's permissions are not on it again, after the
    wait a message gets for them (`application.permission_apply.PresetInPlace`)."""
    PRESET_FAILED = "preset_failed"
    """The session's permissions could not be set on the server that runs now, and only a new
    pick of the owner's has them tried again."""


#: How much of a screen a reader keeps (R12): its last rows, and at most this many characters.
PANE_EXCERPT_ROWS = 40
PANE_EXCERPT_CHARS = 4000
_SCREEN_ESCAPE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"  # CSI, any parameters and final
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC, BEL- or ST-terminated
    r"|\x1b[()*+-./][ -~]"  # charset designation
    r"|\x1b[ -~]?"  # any other escape, and a lone ESC
    r"|[\x00-\x08\x0b-\x1f\x7f-\x9f]"  # C0 and C1 controls but tab and newline
)


def screen_excerpt(capture: str) -> str:
    """The last rows of a capture as a record may keep them: CSI and OSC sequences and any
    other control character removed, trailing blanks and blank last rows dropped, at most
    `PANE_EXCERPT_ROWS` rows and `PANE_EXCERPT_CHARS` characters (R12)."""
    rows = [row.rstrip() for row in _SCREEN_ESCAPE.sub("", capture).splitlines()]
    while rows and not rows[-1]:
        rows.pop()
    return "\n".join(rows[-PANE_EXCERPT_ROWS:])[-PANE_EXCERPT_CHARS:]


@dataclass(frozen=True, slots=True)
class PaneLook:
    """What one look at a managed pane saw (R12): the state its screen classified as (`idle`,
    `busy`, `composing`, `dialog`, `unknown`) and the screen itself, as `screen_excerpt` keeps
    it. A look, never an act."""

    state: str
    screen: str


@dataclass(frozen=True, slots=True)
class PromptDelivery:
    """The outcome of one `send_prompt`, with its reason when it was not SENT."""

    outcome: PromptOutcome
    reason: PromptReason | None = None


class TerminalPort(Protocol):
    async def managed_process_roots(self, profile_id: ProfileId | None = None) -> tuple[int, ...]:
        """Root PIDs of live managed panes, optionally narrowed to one profile."""
        ...

    # When the terminal's server started, or None when none runs. Observations answer a
    # missing server with no panes; the resume-after-restart pass needs to know whether a
    # session's pane was lost with its server.
    async def server_started_at(self) -> datetime | None: ...
    # `remote_control` asks for the agent's reviewed remote-control launch, where it has one.
    #
    # Defaulted to False -- the unconnected launch -- because that is the value every answer
    # except an explicit *on* produces, and because the flag **overrides** the provider's own
    # settings file (`docs/acceptance-2026-09-11-surface-refresh.md` section 8 part C): a
    # caller that passed it without meaning to would contradict a setting the owner had
    # turned off, which is the one direction this project must not be able to take. An
    # adapter whose agent has no such variant ignores it. A resume ignores it too for an agent
    # that reads a setting of its own at every start: only one with no such setting is told.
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
    ) -> TerminalObservation: ...
    async def resume(
        self,
        session_id: SessionId,
        project_id: ProjectId,
        profile_id: ProfileId,
        source_id: ProviderConversationId,
        *,
        remote_control: bool = False,
        permissions: PermissionPreset | None = None,
    ) -> TerminalObservation: ...
    async def copy_attach(self, session_id: SessionId) -> str | None: ...
    async def remote_control(
        self, session_id: SessionId, desired_state: RemoteControlState
    ) -> RemoteControlState:
        """Press Remote Control toward `desired_state` and report what the pane then says.

        A press the pane refuses raises `RemoteControlRefused` with its reason. A pane that
        cannot be read -- gone, not Claude, or unrecognisable after the keys -- still returns
        UNKNOWN, which is a reading.
        """
        ...

    async def remote_control_state(self, session_id: SessionId) -> RemoteControlState: ...
    async def hook_review(self, session_id: SessionId) -> HookReview | None: ...
    async def answer_hook_review(
        self, session_id: SessionId, identity: str, *, trust: bool
    ) -> HookAnswer: ...
    async def trust_state(self, session_id: SessionId) -> TrustState: ...
    async def owner_dialog(self, session_id: SessionId) -> str | None:
        """The name of a dialog only the owner may answer, on this pane now, or None (BL-146).

        Read-only: no caller presses a key on what it reports."""
        ...

    async def answer_trust(self, session_id: SessionId) -> TrustAnswer: ...
    async def decline_trust(self, session_id: SessionId) -> TerminalObservation: ...
    async def pane_idle(self, session_id: SessionId) -> bool: ...
    async def pane_idle_after_turn(self, session_id: SessionId, turn_ended_at: datetime) -> bool:
        """`pane_idle`, once the agent's own Stop hook said its turn ended at `turn_ended_at`:
        a screen read busy is idle unless a newer turn started since (R8). A dialog, a typed
        draft (also under a busy line) or a screen nothing recognises is never idle, and a
        provider whose hook is filed by folder and time (Codex) gets no say."""
        ...

    async def pane_look(self, session_id: SessionId) -> PaneLook | None:
        """What `pane_idle` judged, with the screen it judged; None when there was no live pane
        or no composer to read."""
        ...

    async def shows_dialog(self, session_id: SessionId) -> bool | None: ...

    async def reopen(
        self, session_id: SessionId, project_id: ProjectId, profile_id: ProfileId
    ) -> TerminalObservation: ...

    async def inspect(self, session_id: SessionId) -> TerminalObservation | None: ...
    async def confirm_ready(
        self, session_id: SessionId, profile_id: ProfileId
    ) -> TerminalObservation: ...
    async def graceful_stop(
        self,
        session_id: SessionId,
        profile_id: ProfileId,
        *,
        only_if_idle: bool = False,
        turn_ended_at: datetime | None = None,
        answer_exit_tasks: bool = False,
    ) -> TerminalObservation: ...
    async def cleanup(self, session_id: SessionId) -> str: ...
    async def force_stop(self, session_id: SessionId) -> TerminalObservation: ...
    async def send_prompt(self, session_id: SessionId, text: str) -> PromptDelivery: ...
    async def send_binding_line(self, session_id: SessionId, line: str) -> PromptDelivery: ...
