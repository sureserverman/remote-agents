"""Turn a workflow's `ready` envelope, or the owner's "Rollover with a note", into one fresh
successor, then stop its predecessor.

The service runs `RolloverPass.run_once` on a clock of its own, in `serve` only (DEC-115). With
the `rollover.auto_rollover` switch on, each pass walks every open rollover one step further;
with it off, only note rollovers (DEC-147), which the owner's own press asked for. Their steps
are `_ask_for_note` (the note's request, then the note), then the workflow's launch, a fixed
first message and a finished turn instead of an `accepted` envelope, then the same stop. The
rest of this note is the workflow's. Only sessions of a `rollable` profile -- one whose plan
executor writes envelopes -- take part:

- a `ready` envelope naming a RUNNING rollable session opens a rollover at HANDOFF_READY -- if
  it is first seen within `READY_FRESHNESS` of being written; an older one is cleared, unless
  it is kept for the owner (R11: an unanswered handoff its failure holds for Retry rollover, a
  later one its held session wrote, or one written since the owner's own request);
- HANDOFF_READY waits for the predecessor's pane to be IDLE, persists SUCCESSOR_STARTING, and
  launches the frozen destination project with the predecessor's profile under the key
  `rollover:<handoff_id>` (`rollover:<handoff_id>:retry-<n>` for the owner's n-th retry)
  (DEC-114), recording the successor the moment the launch returns;
- a RUNNING successor is typed its own provider's adopt template through the guarded send, with the
  schedules' retry policy (DEC-099), and moves to ADOPTING once the send is confirmed (on the
  trust path below, ADOPTING is persisted first);
- a successor that comes up on its folder-trust dialog is held, untyped, in SUCCESSOR_STARTING
  until the owner trusts it, within `TRUST_PATIENCE`, and its predecessor is still running and
  idle, within `NOT_IDLE_PATIENCE` of the trust (DEC-125): then ADOPTING is persisted first and
  the template typed once. The owner is asked by the trust notice every UNTRUSTED session
  already gets. A successor up on a dialog only the owner may answer (Codex's hook review,
  BL-146) is held the same way, under the same patience, with its own history detail
  (`OWNER_HOLD`) naming the dialog; nothing is pressed on it, and the hold goes on by itself
  once the owner has answered it in the pane;
- a successor stopped by a usage limit holds the rollover, and once that hold ends the pass types
  the same one message again: once per hold, through the same guarded send, only while neither
  session works (`_type_again`, DEC-172 as amended);
- an `accepted` envelope from that successor moves to SUCCESSOR_ACCEPTED, and only then is the
  predecessor stopped -- gracefully, against an idle pane, never by force (DEC-007).

Every state is persisted *before* the action it licenses, so a restart part-way finds the
intent and gives it up rather than repeating it (DEC-109, DEC-004): no launch is ever made from
a row that may already have launched. Each way a rollover ends short of COMPLETED, with the
code it is recorded under:

- `FAILED: predecessor-not-idle` -- the predecessor's pane was not IDLE for `NOT_IDLE_PATIENCE`
- `FAILED: predecessor-gone` -- the predecessor stopped running before its successor was up
- `FAILED: launch-failed` -- the launch raised, or answered with no session
- `FAILED: successor-unknown` -- a launch may have happened with no successor recorded
- `FAILED: successor-untrusted` -- the successor was not trusted within `TRUST_PATIENCE`, or
  still waited on a dialog only the owner may answer (its name is the failure detail)
- `FAILED: successor-failed` -- the successor failed to start, or its pane went away
- `FAILED: not-typed` -- the template could not be typed, or its send was not confirmed
- `FAILED: adoption-timeout` -- no `accepted` within `ADOPTION_PATIENCE`, not counting the
  time a spent usage limit held it, and counted anew from the second typing after one
- `FAILED: <any code of DESTINATION_FAILURE_CODES>` -- the successor's own `failed` envelope:
  the writer's whole closed set, at either version (R6); `branch-mismatch` is also this
  pass's own, from revalidating the frozen destination
- `FAILED: not-rollable` -- the owner asked for a session whose agent writes no envelopes
- `FAILED: no-handoff-root` -- the owner asked for a session with no root: its project is in no
  checkout and its writer reported none
- `FAILED: request-unwritten` -- the owner's request could not be written for the workflow
- `FAILED: request-lost` -- the written request is gone, or names another session, before the
  workflow answered it; it is never written again (DEC-004)
- `FAILED: request-unanswered` -- no `ready` answered the owner's request within
  `REQUEST_PATIENCE` of asking, or of its turn where it was queued (DEC-119)
- `FAILED: request-stale` -- a note rollover's press found no idle pane to type into within
  `NOT_IDLE_PATIENCE` because the pass was not running, and it is never typed later; or its
  note was written but first found, on an idle pane, past `NOTE_PATIENCE` (the pass was not
  running, or the session went idle only then), and no successor is started
- `FAILED: note-unwritten` -- a note rollover's session wrote no note within `NOTE_PATIENCE`
  of being asked; `FAILED: note-refused` -- what it left at the note's name is not a note (a
  link, a directory, empty, over 32 KiB, another user's)
- `STOP_FAILED` -- the graceful stop was not sent or did not verify; its typed cause is the
  code: `predecessor-not-idle` when the pane was not idle under the stop's own key lock or for
  `NOT_IDLE_PATIENCE` before it, `stop-unconfirmed` when a restart found the stop in flight.
  Force stop stays the owner's.

The predecessor is untouched by every FAILED outcome: the only call that stops it sits behind
`may_stop_predecessor`, and that stop goes only onto an idle composer, judged under the key lock
its keys are sent under -- it never interrupts a turn. At every terminal state the handoff's
envelopes are discarded and, unless another rollover of the predecessor is open, a request
naming it is withdrawn, so the directory does not fill and a later plan in the same pane does
not hand off at its first gate. One exception (R11): a FAILED handoff no session answered keeps
its `ready` for the owner's Retry rollover, the one move out of FAILED, which launches a fresh
successor for the same id under a new launch key -- never after `launch-failed` or
`successor-unknown`, where a session nobody recorded may run, and never once any session
answered the id, even late (a retry pressed before the pass read that answer fails before its
launch, `successor-unknown`); and a later `ready` of the predecessor that
failure holds waits for the owner's Rollover now instead of expiring.

`request.json` is one file per checkout, so at most one owner's request per checkout is out at
a time: the oldest open owner-asked rollover holds it until it ends, and later ones wait. A
request waits at most `REQUEST_PATIENCE` from its turn, so a plan that never reaches another
gate does not hold the checkout for ever.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from remote_agents.application.commands import (
    UNATTENDED_LAUNCH_WAIT_SECONDS,
    GracefulStopCommand,
    LaunchCommand,
)
from remote_agents.application.errors import DuplicateCommandError, MutationsDraining
from remote_agents.application.limit_lifts import LIFT_GRACE
from remote_agents.application.notification_policy import rollover_told
from remote_agents.application.permission_apply import Readiness
from remote_agents.application.prompt_delivery import DeliveryVerdict, delivery_verdict
from remote_agents.application.rollover_destinations import DestinationRefused
from remote_agents.application.schedules import RETRY_SECONDS, STARTUP_RETRIES
from remote_agents.application.session_actions import notifiable
from remote_agents.domain.cli_generation import controls_key
from remote_agents.domain.models import ProfileId, ProjectId, SessionId, SessionRecord, SessionState
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.rollover import (
    OWNER_FRESH,
    OWNER_STOPPED,
    SUCCESSOR_FAILED,
    SUCCESSOR_UNKNOWN,
    TERMINAL,
    RecoveryFacts,
    RolloverKind,
    RolloverState,
    may_stop_predecessor,
    recovery_action,
)
from remote_agents.ports.agent_control import TurnRunning, says_running
from remote_agents.ports.handoff_envelopes import (
    DESTINATION_FAILURE_CODES,
    HandoffDestination,
    HandoffEnvelope,
    HandoffEnvelopes,
    HandoffEvent,
)
from remote_agents.ports.handoff_notes import HandoffNotes, NoteReading
from remote_agents.ports.limit_stop_outcomes import UndatedStop
from remote_agents.ports.rollover_store import (
    HANDOFF_KEPT,
    HANDOFF_SPENT,
    HANDOFF_WAITS,
    LIMIT_HOLD,
    LIMIT_HOLD_UNDATED,
    LIMIT_OVER,
    NOT_TYPED_AGAIN,
    NOTE_ASKED,
    NOTE_FIRST_TYPED,
    NOTE_FOLDER,
    OWNER_HOLD,
    REQUEST_WRITTEN,
    TRUST_HOLD,
    TRUST_UNANSWERED,
    TRUSTED_WAITING,
    TYPED_AGAIN,
    TYPING_AGAIN,
    TYPING_UNCONFIRMED,
    IllegalRolloverMove,
    LimitHold,
    ResolvedRolloverDestination,
    Rollover,
    RolloverEvent,
    RolloverStore,
    RolloverTarget,
    attempts,
    handoff_spent,
    handoff_taken,
    handoff_waits,
    limit_hold,
    retryable,
)
from remote_agents.ports.terminal import (
    NOT_IDLE,
    PaneLook,
    PromptDelivery,
    PromptReason,
    TerminalObservation,
    screen_excerpt,
)

_LOG = logging.getLogger(__name__)

_S = RolloverState

NOT_IDLE_PATIENCE = timedelta(minutes=10)
"""How long a predecessor may stay not-IDLE at a step that needs it idle before it is given up.
Before the launch, counted from the later of the handoff and a limit hold's reset (R7)."""

LIMIT_READ_TIMEOUT_SECONDS = 12.0
"""How long one limit read may take before the pass goes on without it (R7)."""

NOT_IDLE_SCREEN = "not-idle screen"
"""The head of the history row a `predecessor-not-idle` ending keeps its last look in (R12)."""

ADOPTION_PATIENCE = timedelta(minutes=30)
"""How long a typed successor has to write `accepted`, counted from entering ADOPTING or, when
a spent usage limit held it, from the message typed again after it, else from the limit's end (R7):
time behind a limit is no wait."""

TRUST_PATIENCE = timedelta(hours=2)
"""How long a successor may wait on its folder-trust dialog, counted from the hold (DEC-125).
Long enough for a phone left in another room; meanwhile both sessions only sit idle."""

TRUSTED_TYPING = "trusted; typing once"
"""The detail on the ADOPTING move persisted just before typing into a trusted successor."""

REQUEST_PATIENCE = timedelta(hours=24)
"""How long an owner's request waits for the workflow's `ready`, counted from the asking, or from
its turn where another session's request held the checkout (DEC-119).

A request is answered at the plan's next stage gate, which can be hours away, so the wait is long.
It is bounded because a plan that closes out, or is abandoned, never answers: unbounded, the row
would hold the checkout's one `request.json` for ever. Quiet cancel at the last gate would need a
"plan finished" signal this service cannot see; until the workflow writes one, this is the bound.
"""

READY_FRESHNESS = timedelta(minutes=5)
"""How old a `ready` may be when first seen and still be acted on. The pass looks every 30 s,
so a `ready` first seen older than this was written while nobody was watching -- the switch
off, or `serve` down -- and the plugin then told the owner to resume by hand. Acting on it
later could put a second session on a plan the owner already resumed (DEC-115: only when
switched on), so it is cleared instead, which is the manual path it already fell to."""

PREDECESSOR_NOT_IDLE = "predecessor-not-idle"
PREDECESSOR_GONE = "predecessor-gone"
LAUNCH_FAILED = "launch-failed"
_LAUNCH_UNCERTAIN = frozenset({LAUNCH_FAILED, SUCCESSOR_UNKNOWN})
"""Failures after which a session may run that nobody recorded: never retried (R11)."""
SUCCESSOR_UNTRUSTED = "successor-untrusted"
NOT_TYPED = "not-typed"
BINDING_FAILED = "binding-failed"
"""The successor's thread was never bound, so its handoff would refuse. Nothing was typed."""
PERMISSIONS_FAILED = "permissions-failed"
"""The successor's permission preset is not on its provider's server, so its pane runs on the
provider's own default. Nothing was typed, and the detail says why it was not applied."""
ADOPTION_TIMEOUT = "adoption-timeout"
STOP_UNCONFIRMED = "stop-unconfirmed"
NOT_ROLLABLE = "not-rollable"
NO_TEMPLATE = "no adopt template declared"
PROGRAM_UNREAD = "the successor's program could not be read"
"""Why a successor was not typed when its profile's vertical stopped declaring a template
while the rollover was open (a revert, across a restart): nothing is typed that it did not
declare. A `not-typed` detail, so worded, never a code (the notifier's code sweep)."""
NO_HANDOFF_ROOT = "no-handoff-root"
REQUEST_UNWRITTEN = "request-unwritten"
REQUEST_LOST = "request-lost"
REQUEST_UNANSWERED = "request-unanswered"
_HOLDS_THE_SLOT = "'s request holds this checkout"
"""How the note of a request queued behind another session's ends, after that session's id."""
NOTE_UNWRITTEN = "note-unwritten"
NOTE_REFUSED = "note-refused"
REQUEST_STALE = "request-stale"
#: How the detail of a `request-stale` note found past `NOTE_PATIENCE` begins: the notice tells
#: that case, which waited `NOTE_PATIENCE`, from a press too old to type (`NOT_IDLE_PATIENCE`).
STALE_NOTE_DETAIL = "the note was first read after"

NOTE_PATIENCE = timedelta(minutes=10)
"""How long a note rollover waits for the agent's note, counted from the typing (BL-119)."""

NOTE_REQUEST = (
    "Write a handoff note for a fresh session to `{path}`: what this session was doing, what is"
    " done, what is next, and what the next session must not repeat. Write only that file,"
    " then stop."
)
"""The one text a note rollover types into the predecessor, after the owner's press (OD-2,
amending DEC-099). Its only field is the note's path, built from the session's root and the
rollover's own id. The root may be a folder the session reported, so it is held to `_typable`
(printable, one line, no backtick, bounded); no byte of the text is anything an agent wrote."""

NOTE_FIRST_MESSAGE = "Read {path} and continue the work it describes. Work in {folder}."
"""The one text a note rollover types into its successor: the note's path and the folder the
note was written for (BL-178, amending DEC-147), never its words (BL-119). With `NOTE_REQUEST`,
the only two messages this kind types, both after the owner's press, and neither holding a byte
an agent wrote. Each field is one code span (`_code_span`)."""

#: What a booting agent shows on its way to an idle composer, so the template waits it out.
_BOOTING = frozenset(
    {DeliveryVerdict.WAIT, DeliveryVerdict.NOT_RUNNING, DeliveryVerdict.UNRECOGNISED}
)

#: A predecessor in one of these is no longer running and will not run again in this pane.
_STOPPED = frozenset({SessionState.ENDED, SessionState.PRESERVED})

#: A launched successor in one of these is typed to; the send waits out a still-booting agent,
#: as the schedules' first prompt does.
_UP = frozenset({SessionState.RUNNING, SessionState.STARTING})


@dataclass(frozen=True, slots=True)
class RolloverReport:
    """An ended rollover the owner is told about, with its predecessor as last seen."""

    rollover: Rollover
    predecessor: SessionRecord | None
    successor: SessionRecord | None = None
    """The successor as last seen, when one was launched -- a FAILED rollover leaves it running."""


@dataclass(frozen=True, slots=True)
class _Seen:
    """One pass's view: the sessions, and where each rollable session's envelopes live.

    Keyed by session, not project (BL-116): a session in its own worktree writes its envelopes
    under that worktree's top level, so two sessions of one project can have two roots. A
    session whose writer reported another root works there, and its envelopes are read there
    (DEC-131). A session with no root here -- no checkout and no report, or a worktree that is
    gone and no report -- is never rolled over, and never read under the project's main
    checkout instead.

    `defaults` is the root each session would have had with no report: its worktree's or its
    project's, where it has one."""

    sessions: dict[SessionId, SessionRecord]
    roots: dict[SessionId, Path]
    defaults: dict[SessionId, Path]

    def running(self, session_id: SessionId | None) -> bool:
        record = None if session_id is None else self.sessions.get(session_id)
        return record is not None and record.state is SessionState.RUNNING

    def root_of(self, rollover: Rollover) -> Path | None:
        """The checkout a rollover's envelopes live in: its predecessor's, which its successor
        shares -- reusing the folder, or bound to the root the predecessor's writer reported.
        Read off the successor once the predecessor is no longer listed, so a successor's
        `accepted` is still found and the envelopes still cleaned."""
        if rollover.source_root is not None:
            return rollover.source_root
        root = self.roots.get(rollover.predecessor_session_id)
        if root is None and rollover.successor_session_id is not None:
            root = self.roots.get(rollover.successor_session_id)
        return root

    def untrusted(self, session_id: SessionId | None) -> bool:
        """Whether a successor is up on its folder-trust dialog, waiting on the owner."""
        record = None if session_id is None else self.sessions.get(session_id)
        return record is not None and record.state is SessionState.UNTRUSTED

    def up(self, session_id: SessionId | None) -> bool:
        """Whether a successor is still there: running, or still recorded as starting."""
        record = None if session_id is None else self.sessions.get(session_id)
        return record is not None and record.state in _UP


class _NotYet(Exception):
    """The pane took nothing now and may take it later; its text says what is in the way."""


class RolloverPass:
    """One pass over envelopes and open rollovers. Everything outside is handed in."""

    def __init__(
        self,
        store: RolloverStore,
        envelopes: HandoffEnvelopes,
        *,
        adopt_templates: Mapping[ProfileId | str, str],
        sessions: Callable[[], Awaitable[Sequence[SessionRecord]]],
        handoff_root: Callable[[ProjectId], Path | None],
        worktree_roots: Callable[[], Awaitable[Mapping[SessionId, Path | None]]] | None = None,
        reported_roots: Callable[[], Awaitable[Mapping[SessionId, Path]]] | None = None,
        enabled: Callable[[], Awaitable[bool]],
        idle: Callable[[SessionId], Awaitable[bool]],
        #: The newest time the session's agent itself reported a finished turn (its Stop hook's
        #: `completed`), and the screen's verdict once it has (R8). Both or neither: without
        #: them the screen alone decides, as it did before.
        turn_ends: Callable[[SessionId], Awaitable[datetime | None]] | None = None,
        idle_after_turn: Callable[[SessionId, datetime], Awaitable[bool]] | None = None,
        turn_running: TurnRunning | None = None,
        launch: Callable[[LaunchCommand], Awaitable[object]],
        send: Callable[[SessionId, str], Awaitable[PromptDelivery]],
        ready: Callable[[SessionId, ProfileId], Awaitable[Readiness]] | None = None,
        graceful_stop: Callable[[GracefulStopCommand], Awaitable[TerminalObservation]],
        notify: Callable[[RolloverReport], Awaitable[None]] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        operation: Callable[[], AbstractAsyncContextManager[object]] = nullcontext,
        resolve_destination: Callable[[HandoffDestination], Awaitable[ResolvedRolloverDestination]]
        | None = None,
        resolve_legacy_destination: Callable[
            [ProjectId, HandoffDestination], Awaitable[ResolvedRolloverDestination]
        ]
        | None = None,
        handoff_versions: Callable[[SessionId], Awaitable[tuple[int, ...]]] | None = None,
        continuation_permissions: Callable[[SessionRecord], Awaitable[PermissionPreset | None]]
        | None = None,
        note_rollable: frozenset[ProfileId] = frozenset(),
        notes: HandoffNotes | None = None,
        working_folder: Callable[[SessionId, ProjectId], Awaitable[Path | None]] | None = None,
        finished_turn: Callable[[SessionId, datetime], Awaitable[bool]] | None = None,
        owner_dialog: Callable[[SessionId], Awaitable[str | None]] | None = None,
        look: Callable[[SessionId], Awaitable[PaneLook | None]] | None = None,
        limit_lifted_at: Callable[[str], Awaitable[datetime | None]] | None = None,
        limit_reset: Callable[
            [ProfileId, SessionId | None], Awaitable[datetime | UndatedStop | None]
        ]
        | None = None,
        limit_read_timeout: float = LIMIT_READ_TIMEOUT_SECONDS,
    ) -> None:
        #: The name of a dialog only the owner may answer on a pane, or None (BL-146): a look,
        #: never an act. None here reads no pane, and holds only for folder trust.
        self._owner_dialog = owner_dialog
        #: When a spent usage limit lifts, for a profile or, given a session, for that session
        #: too; None when nothing is spent (R7). A read, never an act; None never holds.
        self._limit_reset = limit_reset
        self._limit_lifted_at = limit_lifted_at
        #: A limits read can wedge (Codex's holds an app-server child): bounded like every
        #: other caller's, and a read past it holds nothing.
        self._limit_read_timeout = limit_read_timeout
        #: What a not-idle verdict saw, kept on the rollover it fails (R12). A look, never an
        #: act; None keeps no screen and words the failure without one.
        self._pane_look = look
        self._resolve_legacy_destination = resolve_legacy_destination
        self._handoff_versions = handoff_versions
        self._resolve_destination = resolve_destination
        self._continuation_permissions = continuation_permissions
        self._store = store
        self._envelopes = envelopes
        #: The only text a rollover types: the template of the program the successor's pane
        #: runs, declared in its vertical (DEC-122). An envelope supplies the id, which the
        #: reader has already held to `^h-[0-9a-f]{20}$`; it never supplies text. Keyed as a
        #: pane's controls are (`ProgramTable.controls_key`): its keys are the rollable set.
        #: Held by the key's string.
        self._declared = dict(adopt_templates)
        self._templates = {str(key): text for key, text in self._declared.items()}
        self._ready = ready
        self._sessions = sessions
        self._handoff_root = handoff_root
        #: The root of every session bound to a worktree, read once per pass (BL-126): None
        #: for one whose worktree is gone. A session absent from it is regular and uses its
        #: project's root.
        self._worktree_roots = worktree_roots
        #: The root each session's handoff writer last reported, read once per pass (DEC-131).
        #: Only roots the one acceptance rule passes reach here; a session absent from it keeps
        #: its default root.
        self._reported_roots = reported_roots
        self._enabled = enabled
        self._idle = idle
        self._turn_ends = turn_ends
        self._idle_after_turn = idle_after_turn
        self._turn_running = turn_running
        #: Each open handoff's `ready`, as its writer stamped it, read with the envelopes at the
        #: start of every pass: the turn that wrote `ready` ends after it (R8).
        self._ready_at: dict[str, tuple[SessionId, datetime]] = {}
        self._launch = launch
        self._send = send
        self._graceful_stop = graceful_stop
        self._notify = notify
        self._now = now
        self._sleep = sleep
        #: The session service's shutdown gate (`SessionLocks.operation`), held from persisting
        #: a launch or stop to finishing it. Shut, it refuses before anything is persisted, so
        #: the rollover waits for the next start instead of failing; open, the drain waits for
        #: the act to finish (BL-130). Persisted states never move back, so this is the only
        #: order in which a shutdown cannot spend a rollover.
        self._operation = operation
        #: The profiles whose sessions may roll over with a note (their verticals'
        #: `note_rollover`), and each one's note folder. Without `notes` no note rollover
        #: is ever asked for: its rows fail `not-rollable`.
        self._note_rollable = note_rollable
        self._notes = notes
        #: Where a session works (`SessionFolders.folder_for`), for its note's folder.
        self._working_folder = working_folder
        #: Whether the agent reported a finished turn of a session at or after an instant: a
        #: note rollover's adoption. Without it no note successor is ever taken as adopted,
        #: and such a rollover ends `adoption-timeout` with its predecessor running.
        self._finished_turn = finished_turn
        #: What keeps a held successor's message from being typed again, by rollover id, as the
        #: last look had it, and when this process first looked. An entry is also this process's
        #: knowledge that nothing was typed since the intent it wrote: an intent with no entry is
        #: another process's, or one whose outcome could not be recorded, and is never typed on
        #: (`_type_again`).
        self._untyped: dict[str, tuple[str, datetime]] = {}
        self._recovered = False
        self._notes_recovered = False

    @property
    def adopt_templates(self) -> Mapping[ProfileId | str, str]:
        """What this pass types per program; its keys are the programs it rolls over."""
        return dict(self._declared)

    def _template_of(self, record: SessionRecord) -> str | None:
        """The adopt template of the program `record`'s pane runs, or None. A pane that was not
        verified to run its profile's declared program has no key, so the profile alone never
        decides."""
        key = controls_key(record.profile_id, record.cli_generation)
        return None if key is None else self._templates.get(key)

    def _rolls(self, record: SessionRecord) -> bool:
        """Whether `record`'s session rolls over by its handoff: its program has a template."""
        return self._template_of(record) is not None

    async def run_once(self) -> None:
        """Walk every rollover one step, each from what is persisted now.

        With the switch off no workflow rollover is opened, launched, typed or stopped, and
        none of their rows is written; the pass walks only note rollovers, which the owner's
        own press asked for, and withdraws requests no open rollover stands behind.
        """
        seen = await self._look()
        enabled = await self._enabled()
        if enabled:
            if not self._recovered:
                await self._note_restart(seen, notes=not self._notes_recovered)
                self._recovered = self._notes_recovered = True
            frozen_roots = [
                r.source_root
                for r in await self._store.open_rollovers()
                if r.source_root is not None
            ]
            self._ready_at.clear()
            for root in dict.fromkeys([*seen.roots.values(), *frozen_roots]):
                try:
                    for pending in await self._store.open_rollovers():
                        if pending.state is _S.REQUESTED and seen.root_of(pending) == root:
                            await self._consume_finished(pending, seen)
                    await self._pick_up_ready(root, seen)
                except Exception:
                    # One checkout's envelopes cost that checkout this pass, never the steps of
                    # rollovers already open -- an accepted one's stop among them.
                    _LOG.exception(
                        "handoff envelopes in %s could not be read; tried next pass", root
                    )
        elif not self._notes_recovered:
            await self._note_restart(seen, workflows=False)
            self._notes_recovered = True
        # A note rollover is the owner's press, which is its own consent for that one rollover
        # (OD-2): it is walked whatever the switch says. A workflow rollover only with it on.
        for rollover in await self._store.open_rollovers():
            if not enabled and rollover.kind is not RolloverKind.NOTE:
                continue
            try:
                await self._step(rollover, seen)
            except IllegalRolloverMove:
                # Another writer moved it since it was read (the owner's cancel); its move
                # stands, and the next pass reads where it now is.
                _LOG.info("rollover %s moved under this pass; left as it is", rollover.id)
            except MutationsDraining:
                # The service is stopping and the gate is shut. Nothing was persisted for
                # this step, and every later rollover would meet the same gate.
                _LOG.debug("the rollover pass met the shutdown drain; resumed next start")
                break
            except Exception:
                # One rollover's fault costs that rollover this pass, never the others'.
                # It is not marked failed: what went wrong is unknown, and every step is
                # taken again from what is persisted.
                _LOG.exception(
                    "rollover %s could not be walked; it is tried next pass", rollover.id
                )
        await self._withdraw_stale_requests(seen)

    async def _looks_idle(self, rollover: Rollover) -> bool:
        """The one idle look at a rollover's predecessor, with a look that raised read as not
        idle: the step then waits, and its patience runs, rather than failing every pass on the
        same fault.

        The screen first; when it does not read idle, the predecessor's own Stop hook after
        `ready` decides, and the screen only vetoes (R8, `idle_by_agent_word`). Either way a
        provider control that says a turn runs vetoes too: a later turn started (BL-166)."""
        session_id = rollover.predecessor_session_id
        try:
            if await self._idle(session_id):
                return not await says_running(self._turn_running, session_id)
            ended = await self._turn_ended_after_ready(rollover)
            return (
                ended is not None
                and self._idle_after_turn is not None
                and await self._idle_after_turn(session_id, ended)
                and not await says_running(self._turn_running, session_id)
            )
        except Exception:
            _LOG.exception("could not look at %s; read as not idle", session_id)
            return False

    async def _turn_ended_after_ready(self, rollover: Rollover) -> datetime | None:
        """When the predecessor's agent reported its turn finished, if that was at or after its
        `ready` -- the turn that wrote `ready` ends after it. None for no hook, no `ready` read
        this pass (a note rollover has none), or a finished turn older than `ready`. Never
        raises: no evidence leaves the screen to decide."""
        if self._turn_ends is None or rollover.handoff_id is None:
            return None
        read = self._ready_at.get(rollover.handoff_id)
        if read is None or read[0] != rollover.predecessor_session_id:
            return None
        since = read[1]
        try:
            ended = await self._turn_ends(rollover.predecessor_session_id)
        except Exception:
            _LOG.exception("could not read %s's turn ends", rollover.predecessor_session_id)
            return None
        return ended if ended is not None and ended >= since else None

    async def _not_idle(self, rollover: Rollover, waited: str) -> str:
        """The detail of a `predecessor-not-idle` ending: what one last look saw, its screen
        kept first as a history row of this rollover (R12). Never raises."""
        look = None
        if self._pane_look is not None:
            try:
                look = await self._pane_look(rollover.predecessor_session_id)
            except Exception:
                _LOG.exception("could not look at %s", rollover.predecessor_session_id)
        if look is None:
            return f"the predecessor was not idle {waited}; no screen could be read"
        try:
            # Only while the rollover is where the caller read it: an owner's cancel since is
            # left alone, as the record-before-act notes are.
            await self._store.note(
                rollover.id,
                f"{NOT_IDLE_SCREEN} ({look.state})\n{screen_excerpt(look.screen)}",
                at=self._now(),
                expected_state=rollover.state,
            )
        except Exception:
            _LOG.exception("could not keep the screen of %s", rollover.predecessor_session_id)
        # The look is a second one, after the verdict: a pane idle by now says so.
        now = "reads idle now" if look.state == "idle" else f"read {look.state}"
        return f"the predecessor was not idle {waited}; its pane {now}"

    async def _successor_refusal(self, rollover: Rollover, envelope: HandoffEnvelope) -> str:
        """The detail of the successor's own `failed`: whose it is, and for a branch mismatch
        the branch the handoff froze and the one the checkout is on now (R12)."""
        code = envelope.failure_code or SUCCESSOR_FAILED
        said = f"successor {rollover.successor_session_id} wrote failed: {code}"
        target = rollover.target
        if code != "branch-mismatch" or target is None:
            return said
        # Its envelope carries no branch, so the one it saw is not known here.
        return (
            f"{said} (its own branch is not carried); the handoff froze "
            f"{target.destination.branch or '(none)'}, the supervisor reads "
            f"{await self._branch_now(target, rollover.source_root)}"
        )

    async def _branch_now(self, target: RolloverTarget, source_root: Path | None) -> str:
        """The destination's branch as the supervisor reads it now, by the resolver
        `_validate_target` uses, or why it cannot be read."""
        try:
            if target.version == 1 and self._resolve_legacy_destination is not None:
                resolved = await self._resolve_legacy_destination(
                    target.project_id, target.destination
                )
            elif self._resolve_destination is not None:
                resolved = await self._resolve_destination(
                    target.destination, source_root=source_root
                )
            else:
                return "unknown (no branch reader)"
        except DestinationRefused as error:
            return error.branch or f"no branch ({error.code})"
        except Exception as error:
            return f"unreadable ({type(error).__name__})"
        return resolved.destination.branch or "(none)"

    async def _note_restart(
        self, seen: _Seen, *, workflows: bool = True, notes: bool = True
    ) -> None:
        """This pass is new, so every rollover already open was left by one that is gone: say
        so on each, with what the restart table makes of it (brief §26), before it is walked.
        The walk itself agrees with the table; the row is what lets the audit see a restart."""
        for rollover in await self._store.open_rollovers():
            if not (notes if rollover.kind is RolloverKind.NOTE else workflows):
                continue
            facts = RecoveryFacts(
                has_successor_id=rollover.successor_session_id is not None,
                successor_alive=seen.up(rollover.successor_session_id),
                timed_out=rollover.state is _S.ADOPTING
                and not await self._owes_typing(rollover)
                and self._now() - await self._waited_from(rollover) >= ADOPTION_PATIENCE,
                trust_held=rollover.state is _S.SUCCESSOR_STARTING
                and (
                    seen.untrusted(rollover.successor_session_id)
                    or await self._trust_hold(rollover) is not None
                ),
                successor_on_trust_dialog=seen.untrusted(rollover.successor_session_id),
            )
            action = recovery_action(rollover.state, facts)
            await self._store.note(rollover.id, f"restart: {action.value}", at=self._now())

    async def _look(self) -> _Seen:
        sessions = {record.session_id: record for record in await self._sessions()}
        bound = {} if self._worktree_roots is None else await self._worktree_roots()
        reported = {} if self._reported_roots is None else await self._reported_roots()
        project_roots: dict[ProjectId, Path | None] = {}
        roots: dict[SessionId, Path] = {}
        defaults: dict[SessionId, Path] = {}
        for record in sessions.values():
            if not self._rolls(record) and record.profile_id not in self._note_rollable:
                continue
            if record.session_id in bound:
                root = bound[record.session_id]
            else:
                if record.project_id not in project_roots:
                    project_roots[record.project_id] = self._handoff_root(record.project_id)
                root = project_roots[record.project_id]
            if root is not None:
                defaults[record.session_id] = root
            # The writer's own report, when it made one, is where it works (DEC-131) -- also for
            # a session whose worktree is gone: it has no default, and the report is a root of
            # its own. Bounded as any report is: a `ready` there answers only for this session
            # (DEC-115), and only a git top level this user owns is ever reported.
            root = reported.get(record.session_id, root)
            if root is not None:
                roots[record.session_id] = root
        return _Seen(sessions, roots, defaults)

    # -- envelopes ---------------------------------------------------------------------------

    async def _pick_up_ready(self, root: Path, seen: _Seen) -> None:
        """Open, or find again, the rollover each `ready` in this checkout names -- for a
        session whose own root this is, and no other."""
        opened = await self._store.open_rollovers()
        held = {r.handoff_id for r in opened if r.handoff_id}
        channels = {
            r.predecessor_session_id: r.source_root for r in opened if r.source_root is not None
        }
        targets = {r.handoff_id: r.target for r in opened if r.target is not None}
        groups = _grouped(self._envelopes.events(root))
        # The owner's own press asked: a `ready` written since, or the later handoff the row
        # told them waits, is taken whatever its age; an older leftover still expires (R11).
        requests = [
            r for r in opened if r.state is _S.REQUESTED and r.kind is RolloverKind.WORKFLOW
        ]
        notes = await self._store.events_for_each([r.id for r in requests])
        asking = {
            r.predecessor_session_id: (r.requested_at, handoff_taken(notes.get(r.id, ())))
            for r in requests
        }
        kept, waiting = await self._held_handoffs(root, groups, seen)
        for handoff_id, group in groups.items():
            ready = group.get(HandoffEvent.READY)
            if ready is None:
                if HandoffEvent.FINISHED in group:
                    # Finished is answered only against its persisted, outstanding request.
                    continue
                # An `accepted` or `failed` with no `ready` belongs to no rollover this
                # service can still act on -- one already finished, or a forgery.
                if handoff_id not in held:
                    self._envelopes.discard(root, handoff_id)
                continue
            if handoff_id in kept:
                # No session answered it: it waits for the owner's Retry rollover (R11).
                continue
            predecessor = _session_id(ready.managed_session_id)
            if predecessor is not None and predecessor in waiting:
                failed, newest = waiting[predecessor]
                if newest is ready:
                    # A later handoff of a session its failed rollover holds: kept for the
                    # owner's Rollover now, never opened by itself (DEC-115, R11).
                    await self._note_waits(failed, handoff_id, root)
                else:
                    self._envelopes.discard(root, handoff_id)  # an older one it replaced
                continue
            asked = None if predecessor is None else asking.get(predecessor)
            if (
                handoff_id not in held
                and (asked is None or (ready.timestamp < asked[0] and handoff_id != asked[1]))
                and self._now() - ready.timestamp > READY_FRESHNESS
            ):
                # Nobody was watching when it was written (see `READY_FRESHNESS`).
                self._envelopes.discard(root, handoff_id)
                continue
            record = None if predecessor is None else seen.sessions.get(predecessor)
            # A `ready` answers only under its session's one root -- reported, worktree or project
            # -- so a file in a root another session reported never speaks for this one (DEC-115).
            if (
                record is None
                or channels.get(record.session_id, seen.roots.get(record.session_id)) != root
                or not self._rolls(record)
                or record.state is not SessionState.RUNNING
            ):
                continue
            # Only a `ready` that speaks for its session sets when that session's turn must
            # have ended by: one in another root, or naming another session, sets nothing.
            self._ready_at[handoff_id] = (record.session_id, ready.timestamp)
            try:
                target = targets.get(handoff_id) or await self._target_for(ready, record, root)
            except DestinationRefused as error:
                refused = await self._store.open_for_ready(
                    record.session_id,
                    handoff_id,
                    project_id=record.project_id,
                    profile_id=record.profile_id,
                    plan=ready.plan,
                    at=self._now(),
                    source_root=root,
                )
                if refused is not None and refused.state not in TERMINAL:
                    await self._fail(refused, seen, error.code, error.detail)
                continue
            rollover = await self._store.open_for_ready(
                record.session_id,
                handoff_id,
                project_id=record.project_id,
                profile_id=record.profile_id,
                plan=ready.plan,
                at=self._now(),
                source_root=root,
                target=target,
            )
            # None is not an error: another rollover is open for this predecessor, or its
            # last one failed and the `ready` waits for the owner to ask again (DEC-115; a
            # later one is kept for that above, R11).
            if rollover is not None and rollover.state in TERMINAL:
                # A replayed `ready` of a finished handoff: its envelopes go, and the
                # predecessor's request is withdrawn only if none of its rollovers is open.
                await self._finish(rollover, seen)

    async def _held_handoffs(
        self,
        root: Path,
        groups: Mapping[str, Mapping[HandoffEvent, HandoffEnvelope]],
        seen: _Seen,
    ) -> tuple[set[str], dict[SessionId, tuple[Rollover, HandoffEnvelope]]]:
        """What a failed rollover holds in this checkout (R11): the ids whose `ready` waits for
        the owner's Retry rollover, and, per running predecessor its failure holds, the newest
        later `ready` it wrote, which waits for the owner's Rollover now."""
        readies = [g[HandoffEvent.READY] for g in groups.values() if HandoffEvent.READY in g]
        predecessors = []
        for ready in readies:
            session = _session_id(ready.managed_session_id)
            record = None if session is None else seen.sessions.get(session)
            if (
                record is not None
                and record.state is SessionState.RUNNING
                and self._rolls(record)
                and seen.roots.get(record.session_id) == root
            ):
                predecessors.append(record.session_id)
        if not predecessors:
            return set(), {}
        latest = await self._store.latest_for_each(predecessors)
        failed = {s: r for s, r in latest.items() if r.state is _S.FAILED}
        history = await self._store.events_for_each([r.id for r in failed.values()])
        kept = {
            r.handoff_id
            for r in failed.values()
            if r.handoff_id is not None and retryable(r, history.get(r.id, ()))
        }
        waiting: dict[SessionId, tuple[Rollover, HandoffEnvelope]] = {}
        for ready in readies:
            session = _session_id(ready.managed_session_id)
            rollover = None if session is None else failed.get(session)
            if (
                rollover is None
                or ready.handoff_id == rollover.handoff_id
                or ready.timestamp <= rollover.updated_at
            ):
                continue
            if session not in waiting or ready.timestamp > waiting[session][1].timestamp:
                waiting[session] = (rollover, ready)
        return kept - {r.handoff_id for r, _ in waiting.values()}, waiting

    async def _note_waits(self, failed: Rollover, handoff_id: str, root: Path) -> None:
        """Say once, on the failed rollover, which later handoff waits for the owner; its own
        `ready`, now stale, goes (R11)."""
        if handoff_waits(await self._store.events(failed.id)) == handoff_id:
            return
        # The note first: from then on no Retry rollover can reopen the row (the store re-reads
        # the attempt's notes), so the `ready` goes only if no retry reopened it before.
        await self._store.note(failed.id, HANDOFF_WAITS + handoff_id, at=self._now())
        now = await self._store.get(failed.id)
        if failed.handoff_id is not None and now is not None and now.state is _S.FAILED:
            self._envelopes.discard(root, failed.handoff_id)

    async def _target_for(
        self, ready: HandoffEnvelope, record: SessionRecord, root: Path
    ) -> RolloverTarget:
        destination = ready.destination or HandoffDestination(root, "", ready.plan or "", "", None)
        project = record.project_id
        if ready.version == 1 and self._resolve_legacy_destination is not None:
            resolved = await self._resolve_legacy_destination(project, destination)
            project, destination = resolved.project_id, resolved.destination
        elif self._resolve_destination is not None:
            # A v1 root another registered project owns is that project's, as the legacy
            # resolver also answers (R1, WF-CONT-003 step 1). Only a composition without the
            # legacy resolver gets here (tests); there a v1 ready also takes the v2 branch rules.
            resolved = await self._resolve_destination(destination, source_root=root)
            project, destination = resolved.project_id, resolved.destination
        elif ready.version == 2:
            raise DestinationRefused(
                "destination-routing-unavailable",
                "a v2 ready names a destination and no destination routing is configured",
            )
        permissions = (
            None
            if self._continuation_permissions is None
            else await self._continuation_permissions(record)
        )
        return RolloverTarget(
            ready.version,
            project,
            destination,
            ready.source_plan,
            ready.selection,
            ready.content_sha256,
            permissions,
        )

    async def _validate_target(self, rollover: Rollover) -> None:
        target = rollover.target
        if target is None:
            raise DestinationRefused(
                "legacy-destination-unbound", "the rollover has no frozen destination"
            )
        if self._resolve_destination is not None:
            resolved = (
                await self._resolve_legacy_destination(target.project_id, target.destination)
                if target.version == 1 and self._resolve_legacy_destination is not None
                else await self._resolve_destination(
                    target.destination, source_root=rollover.source_root
                )
            )
            if (
                resolved.project_id != target.project_id
                or resolved.destination != target.destination
            ):
                raise DestinationRefused(
                    "stale-destination",
                    f"{target.destination.root} now resolves to project {resolved.project_id}"
                    f" on {resolved.destination.branch or '(none)'}; frozen as"
                    f" {target.project_id} on {target.destination.branch or '(none)'}",
                )
        ready = next(
            (
                e
                for e in self._envelopes.events(rollover.source_root)
                if e.event is HandoffEvent.READY and e.handoff_id == rollover.handoff_id
            ),
            None,
        )
        if (
            ready is None
            or ready.version != target.version
            or ready.managed_session_id != str(rollover.predecessor_session_id)
            or ready.plan != target.destination.plan
        ):
            raise DestinationRefused(
                "stale-destination", "the ready this rollover froze is gone or no longer matches"
            )
        if target.version == 2 and ready.content_sha256 != target.ready_sha256:
            raise DestinationRefused(
                "stale-destination", "the ready's content changed after it was frozen"
            )

    def _answered(self, rollover: Rollover, seen: _Seen) -> bool:
        """Whether the successor has answered this handoff, `accepted` or `failed` (R2,
        WF-CONT-003 step 3).

        From an `accepted` on the destination is its own: it may switch to a new branch at
        once, so the frozen target is not checked again -- only before acceptance can a
        changed destination mean the successor would adopt the wrong work. A `failed` ends
        the rollover with the successor's own code, never one a re-check would put over it."""
        if rollover.state is _S.SUCCESSOR_ACCEPTED:
            return True
        if rollover.state is not _S.ADOPTING:
            return False
        return self._adoption(rollover, seen) is not None

    def _adoption(self, rollover: Rollover, seen: _Seen) -> HandoffEnvelope | None:
        """The successor's own `accepted` or `failed` for this handoff, if it wrote one."""
        root = seen.root_of(rollover)
        if root is None or rollover.handoff_id is None or rollover.successor_session_id is None:
            return None
        group = _grouped(self._envelopes.events(root)).get(rollover.handoff_id, {})
        for event in (HandoffEvent.ACCEPTED, HandoffEvent.FAILED):
            envelope = group.get(event)
            # A handoff id answers only for the session this service launched: an envelope
            # from any other id is ignored, never acted on (DEC-115).
            if envelope is not None and envelope.managed_session_id == str(
                rollover.successor_session_id
            ):
                target = rollover.target
                if envelope.version != (1 if target is None else target.version):
                    continue
                expected_plan = rollover.plan if target is None else target.destination.plan
                if envelope.plan != expected_plan:
                    continue
                if (
                    target is not None
                    and target.version == 2
                    and (
                        envelope.version != 2
                        or envelope.ready_sha256 != target.ready_sha256
                        or envelope.destination != target.destination
                        or envelope.source_plan != target.source_plan
                        or envelope.selection != target.selection
                        or envelope.predecessor_session_id != str(rollover.predecessor_session_id)
                        or envelope.source_root != rollover.source_root
                    )
                ):
                    continue
                return envelope
        return None

    # -- one step ----------------------------------------------------------------------------

    async def _step(self, rollover: Rollover, seen: _Seen) -> None:
        if rollover.kind is RolloverKind.NOTE:
            # Its successor starts where its predecessor works, by the legacy path; it has no
            # frozen destination to validate, and is never held as an unbound one.
            match rollover.state:
                case _S.REQUESTED:
                    await self._ask_for_note(rollover, seen)
                case _S.HANDOFF_READY:
                    await self._start_successor(rollover, seen)
                case _S.SUCCESSOR_STARTING:
                    await self._found_starting(rollover, seen)
                case _S.ADOPTING:
                    await self._await_note_adoption(rollover, seen)
                case _S.SUCCESSOR_ACCEPTED:
                    await self._stop_predecessor(rollover, seen)
                case _S.PREDECESSOR_STOPPING:
                    await self._reconcile_stop(rollover, seen)
            return
        if self._resolve_destination is not None and rollover.state not in (
            _S.REQUESTED,
            _S.HANDOFF_READY,
            _S.PREDECESSOR_STOPPING,
        ):
            if rollover.target is None:
                # A legacy launch has no frozen destination. Its mutable/latest root cannot
                # prove where the original adoption happened, so preserve both sessions.
                detail = (
                    "waiting: legacy-destination-unbound; original channel needs owner resolution"
                )
                if not any(e.detail == detail for e in await self._store.events(rollover.id)):
                    await self._store.note(rollover.id, detail, at=self._now())
                return
            if not self._answered(rollover, seen):
                try:
                    await self._validate_target(rollover)
                except DestinationRefused as error:
                    # The successor may answer and switch branch between the envelope read and
                    # the git read: an answer read now still wins over the refusal.
                    if not self._answered(rollover, seen):
                        await self._fail(rollover, seen, error.code, error.detail)
                        return
        match rollover.state:
            case _S.REQUESTED:
                await self._signal(rollover, seen)
            case _S.HANDOFF_READY:
                await self._start_successor(rollover, seen)
            case _S.SUCCESSOR_STARTING:
                await self._found_starting(rollover, seen)
            case _S.ADOPTING:
                await self._await_adoption(rollover, seen)
            case _S.SUCCESSOR_ACCEPTED:
                await self._stop_predecessor(rollover, seen)
            case _S.PREDECESSOR_STOPPING:
                await self._reconcile_stop(rollover, seen)

    async def _signal(self, rollover: Rollover, seen: _Seen) -> None:
        """The owner asked: write the request once, recorded first, so a restart never re-asks
        (DEC-004). A request found gone is given up, never written again."""
        predecessor = seen.sessions.get(rollover.predecessor_session_id)
        if predecessor is None or predecessor.state is not SessionState.RUNNING:
            await self._fail(rollover, seen, PREDECESSOR_GONE, _gone(predecessor, "predecessor"))
            return
        if not self._rolls(predecessor):
            key = controls_key(predecessor.profile_id, predecessor.cli_generation)
            detail = (
                program_unverified(predecessor) if key is None else f"{key} has no adopt template"
            )
            await self._fail(rollover, seen, NOT_ROLLABLE, detail)
            return
        root = seen.root_of(rollover)
        if root is None:
            await self._fail(rollover, seen, NO_HANDOFF_ROOT, _no_root(rollover))
            return
        if rollover.source_root is None:
            rollover = await self._store.freeze(rollover.id, root, None, at=self._now())
        holder = await self._request_slot_holder(root, seen)
        if holder is not None and holder.id != rollover.id:
            await self._note_waiting(rollover, holder)
            return
        if (
            not await self._limit_held(rollover, rollover.predecessor_session_id)
            and self._now() - await self._waited_from(rollover, await self._asked_from(rollover))
            > REQUEST_PATIENCE
        ):
            # Given up, which frees the checkout's slot; `_finish` withdraws the request.
            await self._fail(
                rollover, seen, REQUEST_UNANSWERED, f"no ready within {_span(REQUEST_PATIENCE)}"
            )
            return
        wanted = str(rollover.predecessor_session_id)
        versions = (
            (1,)
            if self._handoff_versions is None
            else await self._handoff_versions(predecessor.session_id)
        )
        correlated = 2 in versions
        nonce = _request_id(rollover)
        if await self._store.record_request(rollover.id, at=self._now()):
            options = (
                {"request_id": nonce, "requested_at": rollover.requested_at} if correlated else {}
            )
            if not self._envelopes.write_request(root, wanted, **options):
                await self._fail(
                    rollover, seen, REQUEST_UNWRITTEN, f"the request could not be written in {root}"
                )
        elif correlated:
            request = self._envelopes.request_details(root)
            if (
                request is None
                or request.version != 2
                or request.managed_session_id != wanted
                or request.request_id != nonce
                or request.requested_at != rollover.requested_at.replace(microsecond=0)
            ):
                await self._fail(
                    rollover,
                    seen,
                    REQUEST_LOST,
                    f"the request in {root} is gone or is another request's",
                )
                return
        elif self._envelopes.requested(root) != wanted:
            # Recorded as written, and not there: a crash between the record and the write, or
            # the file removed or replaced by someone else. Never written twice (DEC-004).
            await self._fail(
                rollover, seen, REQUEST_LOST, f"the request in {root} is gone or names another"
            )

    async def _ask_for_note(self, rollover: Rollover, seen: _Seen) -> None:
        """The owner asked for a rollover with a note: once the agent is idle, type it
        `NOTE_REQUEST` once, recorded first (DEC-004); then wait for its note and an idle
        agent, within `NOTE_PATIENCE` of the typing, and hand the rollover to a successor.

        Nothing is typed into a session that is not idle -- busy, composing, on a dialog or on
        a screen nothing recognises -- and one not idle for `NOT_IDLE_PATIENCE` of the press
        is given up. No request is ever written for the workflow: the note is this kind's own
        channel, and `request.json` stays the workflow's.
        """
        predecessor = seen.sessions.get(rollover.predecessor_session_id)
        if predecessor is None or predecessor.state is not SessionState.RUNNING:
            await self._fail(rollover, seen, PREDECESSOR_GONE, _gone(predecessor, "predecessor"))
            return
        if predecessor.profile_id not in self._note_rollable or self._notes is None:
            await self._fail(
                rollover,
                seen,
                NOT_ROLLABLE,
                f"{predecessor.display.agent_label} takes no note rollover",
            )
            return
        root = seen.root_of(rollover)
        if root is None:
            await self._fail(rollover, seen, NO_HANDOFF_ROOT, _no_root(rollover))
            return
        if rollover.source_root is None:
            rollover = await self._store.freeze(rollover.id, root, None, at=self._now())
        events = await self._store.events(rollover.id)
        asked_at = next((e.created_at for e in events if e.detail == NOTE_ASKED), None)
        recorded = _recorded_note_folder(events)
        if asked_at is None:
            base = recorded or await self._working_base(rollover, root)
            await self._type_note_request(rollover, seen, base, recorded=recorded is not None)
            return
        reading = self._notes.read(recorded or root, rollover.id)
        idle = await self._looks_idle(rollover)
        if (
            await self._limit_held(rollover, rollover.predecessor_session_id)
            or self._now() - await self._waited_from(rollover, asked_at) < NOTE_PATIENCE
        ):
            if reading is NoteReading.WRITTEN and idle:
                await self._store.advance(
                    rollover.id,
                    _S.HANDOFF_READY,
                    at=self._now(),
                    detail="note written",
                    expected_from=_S.REQUESTED,
                )
            return
        # Past the patience, nothing is acted on, and the end says what was found: no note, a
        # note that is not one, a note on a session that never went idle again, or a note first
        # seen now because the pass was not running -- a hand-over gone stale.
        code = {
            NoteReading.ABSENT: NOTE_UNWRITTEN,
            NoteReading.REFUSED: NOTE_REFUSED,
            NoteReading.WRITTEN: REQUEST_STALE if idle else PREDECESSOR_NOT_IDLE,
        }[reading]
        detail = {
            NOTE_UNWRITTEN: f"no note within {_span(NOTE_PATIENCE)} of the request",
            NOTE_REFUSED: "the note file is not a note",
            REQUEST_STALE: f"{STALE_NOTE_DETAIL} {_span(NOTE_PATIENCE)}",
        }.get(code)
        if detail is None:
            detail = await self._not_idle(
                rollover, f"when last looked at, {_span(NOTE_PATIENCE)} after its note was asked"
            )
        await self._fail(rollover, seen, code, detail)

    async def _working_base(self, rollover: Rollover, root: Path) -> Path:
        """Where a note rollover's own folder is to be made, asked before it is recorded: where
        the predecessor works (DEC-147 as amended), when that lies inside `root`, the checkout
        it rolls over from -- a project registered below its repository's top keeps its note
        there, the one place Codex's sandbox writes. Anything else -- no answer, any raise, a
        folder outside `root` or a link out of it, or `root` itself -- is `root`, as before."""
        if self._working_folder is None:
            return root
        try:
            folder = await self._working_folder(
                rollover.predecessor_session_id, rollover.project_id
            )
            if folder is None:
                return root
            resolved, top = folder.resolve(strict=True), root.resolve(strict=True)
        except Exception:
            # Best effort: the checkout's top is where the note went before this lookup existed.
            _LOG.exception("could not read where %s works", rollover.predecessor_session_id)
            return root
        if top not in resolved.parents:
            return root
        return resolved

    async def _note_base(self, rollover: Rollover, root: Path) -> Path:
        """The folder recorded for a note rollover's own folder, else `root`: a rollover that
        never got as far as recording one made nothing anywhere else."""
        return _recorded_note_folder(await self._store.events(rollover.id)) or root

    async def _type_note_request(
        self, rollover: Rollover, seen: _Seen, root: Path, *, recorded: bool
    ) -> None:
        assert self._notes is not None  # checked by the caller
        idle = await self._looks_idle(rollover)
        if (
            not await self._limit_held(rollover, rollover.predecessor_session_id)
            and self._now() - await self._waited_from(rollover, rollover.requested_at)
            >= NOT_IDLE_PATIENCE
        ):
            # The press is the consent for a request typed soon after it. One older than its
            # patience -- the service down or wedged meanwhile -- is never typed, even onto an
            # idle pane: the owner may have moved on, as a stale `ready` is never acted on.
            if idle:
                await self._fail(
                    rollover,
                    seen,
                    REQUEST_STALE,
                    f"the press is older than {_span(NOT_IDLE_PATIENCE)}",
                )
            else:
                await self._fail(
                    rollover,
                    seen,
                    PREDECESSOR_NOT_IDLE,
                    await self._not_idle(
                        rollover, f"when last looked at, {_span(NOT_IDLE_PATIENCE)} after the press"
                    ),
                )
            return
        if not idle:
            return
        path = self._notes.note_path(root, rollover.id)
        if path is None or not _typable(str(path)):
            # A root a writer reported is a folder name the session chose: one that would put a
            # control character or a backtick into the typed request is never typed.
            await self._fail(rollover, seen, NO_HANDOFF_ROOT, "the note's path cannot be typed")
            return
        if not recorded:
            # Recorded before anything is made, as the asking is before the keys (DEC-004): every
            # later step reads this folder back, never asks again. A cancel that landed since
            # refuses it in the store's own statement, so nothing is made.
            await self._store.note(
                rollover.id, f"{NOTE_FOLDER}{root}", at=self._now(), expected_state=_S.REQUESTED
            )
        if not self._notes.prepare(root, rollover.id):
            await self._fail(rollover, seen, NO_HANDOFF_ROOT, "the note's folder")
            return
        # Recorded before the keys, so a restart part-way never types it twice (DEC-004). A
        # cancel that landed since this pass read the row refuses the record in the store's
        # own statement (`IllegalRolloverMove`, which the walk logs): nothing is typed.
        await self._store.note(rollover.id, NOTE_ASKED, at=self._now(), expected_state=_S.REQUESTED)
        try:
            delivery = await self._send(rollover.predecessor_session_id, _note_request(path))
        except Exception:
            _LOG.exception("typing the note request into %s failed partway", rollover.id)
            await self._fail(rollover, seen, NOT_TYPED, DeliveryVerdict.UNCONFIRMED.value)
            return
        verdict = delivery_verdict(delivery)
        if verdict is not DeliveryVerdict.SENT:
            reason = delivery.reason.value if delivery.reason is not None else verdict.value
            await self._fail(rollover, seen, NOT_TYPED, reason)

    async def _consume_finished(self, rollover: Rollover, seen: _Seen) -> None:
        """Only a recorded, still outstanding v2 request may finish without a successor."""
        root = rollover.source_root
        if (
            root is None
            or rollover.reason != "owner"
            or rollover.kind is not RolloverKind.WORKFLOW
            or self._handoff_versions is None
        ):
            return
        if 2 not in await self._handoff_versions(rollover.predecessor_session_id):
            return
        if not any(e.detail == REQUEST_WRITTEN for e in await self._store.events(rollover.id)):
            return
        request = self._envelopes.request_details(root)
        nonce, wanted = _request_id(rollover), str(rollover.predecessor_session_id)
        if (
            request is None
            or request.version != 2
            or request.request_id != nonce
            or request.managed_session_id != wanted
            or request.requested_at != rollover.requested_at.replace(microsecond=0)
        ):
            return
        for event in self._envelopes.events(root):
            if (
                event.event is HandoffEvent.FINISHED
                and event.version == 2
                and event.request_id == nonce
                and event.handoff_id == nonce
                and event.managed_session_id == wanted
                and event.source_root == root
                and event.requested_at == request.requested_at
            ):
                ended = await self._store.advance(
                    rollover.id,
                    _S.WORKFLOW_FINISHED,
                    at=self._now(),
                    expected_from=_S.REQUESTED,
                    detail="workflow completed; no successor needed",
                )
                await self._finish(ended, seen)
                return

    async def _request_slot_holder(self, root: Path, seen: _Seen) -> Rollover | None:
        """The oldest open owner-asked rollover in a checkout. `request.json` is one file per
        checkout, and each owner-asked rollover holds it from its write until it ends, so a
        later one waits rather than overwriting it."""
        for other in await self._store.open_rollovers():
            if (
                other.reason == "owner"
                and other.kind is RolloverKind.WORKFLOW
                and seen.root_of(other) == root
            ):
                return other
        return None

    async def _asked_from(self, rollover: Rollover) -> datetime:
        """Where a request's wait starts: its asking, or its own turn if it waited for one. A
        turn is taken by writing the request, so one not written yet is taken now."""
        events = await self._store.events(rollover.id)
        if not any((event.detail or "").endswith(_HOLDS_THE_SLOT) for event in events):
            return rollover.requested_at
        written = (event.created_at for event in events if event.detail == REQUEST_WRITTEN)
        return next(written, self._now())

    async def _note_waiting(self, rollover: Rollover, holder: Rollover) -> None:
        """Say once, on the waiting row, whose request it waits behind: nothing else shows that
        wait, and `REQUEST_PATIENCE` counts only from its end."""
        detail = f"waiting: {holder.predecessor_session_id}{_HOLDS_THE_SLOT}"
        if any(event.detail == detail for event in await self._store.events(rollover.id)):
            return
        await self._store.note(rollover.id, detail, at=self._now())

    def _successor_launch(self, rollover: Rollover, seen: _Seen, attempt: int = 0) -> LaunchCommand:
        """A frozen destination controls the successor project, folder and preset.

        The legacy fallback carries on where its predecessor worked. Its predecessor's folder --
        the same worktree when it has one (BL-116, amending DEC-115) -- unless the predecessor's
        writer reported another root: then it starts there, bound to that folder, because its
        adopt step resolves its repo root from its own folder and finds the `ready` only there
        (DEC-131). A folder not yet trusted holds it on its trust dialog (DEC-125).

        The two roots are compared resolved: a report is a resolved path and a default may be
        reached through a link, and the same folder must keep its worktree binding."""
        if rollover.target is not None:
            target = rollover.target
            folder = target.destination.root
            default = seen.defaults.get(rollover.predecessor_session_id)
            reuse = (
                target.project_id == rollover.project_id
                and default is not None
                and os.path.realpath(folder) == os.path.realpath(default)
            )
            return LaunchCommand(
                target.project_id,
                rollover.profile_id,
                f"rollover:{_retried(rollover.handoff_id, attempt)}",
                guard_wait=UNATTENDED_LAUNCH_WAIT_SECONDS,
                folder=None if reuse else folder,
                reuse_folder_of=rollover.predecessor_session_id if reuse else None,
                permissions=target.permissions,
                inherit_permissions_of=rollover.predecessor_session_id
                if target.permissions is None
                else None,
            )
        # A workflow's key is its handoff's id; a note rollover's, which has none, its own.
        key = rollover.handoff_id if rollover.kind is RolloverKind.WORKFLOW else rollover.id
        assert key is not None  # a workflow's HANDOFF_READY is opened from a `ready` only
        key = _retried(key, attempt)
        predecessor = rollover.predecessor_session_id
        reported = seen.roots.get(predecessor)
        default = seen.defaults.get(predecessor)
        if reported is not None and (
            default is None or os.path.realpath(reported) != os.path.realpath(default)
        ):
            return LaunchCommand(
                rollover.project_id,
                rollover.profile_id,
                f"rollover:{key}",
                guard_wait=UNATTENDED_LAUNCH_WAIT_SECONDS,
                folder=reported,
                inherit_permissions_of=predecessor,
            )
        return LaunchCommand(
            rollover.project_id,
            rollover.profile_id,
            f"rollover:{key}",
            guard_wait=UNATTENDED_LAUNCH_WAIT_SECONDS,
            reuse_folder_of=predecessor,
            inherit_permissions_of=predecessor,
        )

    async def _start_successor(self, rollover: Rollover, seen: _Seen) -> None:
        if rollover.successor_session_id is not None:
            # Recorded only once SUCCESSOR_STARTING is persisted, so one here is a contradiction;
            # giving up is the reading that cannot launch twice.
            await self._fail(
                rollover, seen, SUCCESSOR_UNKNOWN, "a successor was recorded before any launch"
            )
            return
        answered = self._answered_before_launch(rollover, seen)
        if answered is not None:
            # An owner's retry pressed before the pass read a late answer of the earlier
            # successor (R11): the id is spent, and a second successor must not start on it.
            await self._fail(
                rollover,
                seen,
                SUCCESSOR_UNKNOWN,
                f"an earlier successor answered this handoff ({answered}) before this attempt"
                " launched",
            )
            return
        if not seen.running(rollover.predecessor_session_id):
            await self._fail(
                rollover,
                seen,
                PREDECESSOR_GONE,
                _gone(seen.sessions.get(rollover.predecessor_session_id), "predecessor"),
            )
            return
        # An idle predecessor waits on nothing, so only the account's limit holds the launch. One
        # that is not idle may be on its own limit's dialog, which its stop says.
        idle = await self._looks_idle(rollover)
        if await self._limit_held(rollover, None if idle else rollover.predecessor_session_id):
            return
        if not idle:
            if self._now() - await self._waited_from(rollover) >= NOT_IDLE_PATIENCE:
                await self._fail(
                    rollover,
                    seen,
                    PREDECESSOR_NOT_IDLE,
                    await self._not_idle(
                        rollover,
                        f"when last looked at, {_span(NOT_IDLE_PATIENCE)}"
                        " after the handoff was read",
                    ),
                )
            return
        try:
            if rollover.kind is RolloverKind.NOTE:
                pass  # started where its predecessor works; nothing frozen to validate
            elif rollover.target is None:
                assert rollover.handoff_id is not None  # a workflow's HANDOFF_READY has one
                root = seen.root_of(rollover)
                record = seen.sessions.get(rollover.predecessor_session_id)
                if root is None or record is None:
                    raise DestinationRefused(
                        "legacy-destination-unbound",
                        "the legacy handoff's root or predecessor is no longer known",
                    )
                ready = next(
                    (
                        e
                        for e in self._envelopes.events(root)
                        if e.event is HandoffEvent.READY and e.handoff_id == rollover.handoff_id
                    ),
                    None,
                )
                if (
                    ready is None
                    or ready.version != 1
                    or ready.plan != rollover.plan
                    or ready.managed_session_id != str(record.session_id)
                ):
                    raise DestinationRefused(
                        "legacy-destination-unbound",
                        "the legacy ready is gone or no longer matches this rollover",
                    )
                target = await self._target_for(ready, record, root)
                rollover = await self._store.freeze(rollover.id, root, target, at=self._now())
            if rollover.kind is RolloverKind.WORKFLOW:
                await self._validate_target(rollover)
        except DestinationRefused as error:
            await self._fail(rollover, seen, error.code, error.detail)
            return
        async with self._operation():
            starting = await self._store.advance(rollover.id, _S.SUCCESSOR_STARTING, at=self._now())
            try:
                attempt = attempts(await self._store.events(rollover.id))
                outcome = await self._launch(self._successor_launch(rollover, seen, attempt))
            except DuplicateCommandError:
                await self._fail(
                    starting, seen, SUCCESSOR_UNKNOWN, "the launch key was already claimed"
                )
                return
            except Exception as error:
                # The launch may have got part-way; its key may be claimed, so it is never tried
                # again. A `CodexRemoteControlBusy` lands here too, after the unattended wait:
                # nothing started, but SUCCESSOR_STARTING is persisted and cannot step back, so
                # the rollover fails under that name (BL-037's residual for a wedged change).
                _LOG.exception("launching the successor for rollover %s failed", rollover.id)
                await self._fail(starting, seen, LAUNCH_FAILED, type(error).__name__)
                return
            record = getattr(outcome, "record", None)
            if record is None:
                await self._fail(
                    starting, seen, LAUNCH_FAILED, "the launch answered with no session"
                )
                return
            # Inside the hold too: a successor launched but not recorded is the one state a
            # restart can only give up on (successor-unknown). One up on its folder-trust
            # dialog is recorded with its hold, in one transaction: typing would answer the
            # dialog (DEC-099), so it is held until the owner trusts it, and no restart can
            # find it recorded but not held (DEC-125).
            # Or up on a dialog only the owner may answer (BL-146): held the same way, typed
            # nothing, and its dialog named in its own detail.
            waits = await self._waits_on(record.session_id) if record.state in _UP else None
            held = record.state is SessionState.UNTRUSTED or waits is not None
            starting = await self._store.record_successor(
                rollover.id, record.session_id, at=self._now(), held=held
            )
            if waits is not None:
                await self._store.note(rollover.id, OWNER_HOLD + waits, at=self._now())
        if held:
            # `_found_starting` takes it from here.
            return
        if record.state not in _UP:
            # The launch's own refusal code when it started no pane (R12); otherwise the
            # state it landed in.
            detail = getattr(outcome, "refusal", None) or record.state.value
            await self._fail(starting, seen, SUCCESSOR_FAILED, detail)
            return
        # Before the template: its adoption asks `session-id`, which refuses an unbound thread,
        # and its work must not start on permissions the launch did not ask for.
        held = await self._held(record.session_id, rollover.profile_id)
        if held is not None:
            # The binding's wait is bounded (about 80 s) and a dialog only the owner may answer
            # can outlast it: then the rollover holds for the owner, not `binding-failed`
            # (Stage 3 gate). The binder waits the dialog out on its own clock.
            waits = await self._waits_on(record.session_id)
            if waits is not None:
                await self._store.note(rollover.id, TRUST_HOLD, at=self._now())
                await self._store.note(rollover.id, OWNER_HOLD + waits, at=self._now())
                return
            await self._fail(starting, seen, *held)
            return
        # The launch and a binding's wait can last a minute, and two sessions must not work one
        # plan. Every provider, so a turn begun since the check before the launch is not raced.
        if not await self._looks_idle(rollover):
            await self._fail(
                starting,
                seen,
                PREDECESSOR_NOT_IDLE,
                await self._not_idle(starting, "when looked at once its successor was up"),
            )
            return
        # Looked at again just before the keys: a dialog drawn after the launch's look, behind
        # the binding's wait, holds rather than taking the template as its answer (BL-146).
        waits = await self._waits_on(record.session_id)
        if waits is not None:
            await self._store.note(rollover.id, TRUST_HOLD, at=self._now())
            await self._store.note(rollover.id, OWNER_HOLD + waits, at=self._now())
            return
        reason = await self._type_into_successor(rollover, record.session_id)
        if reason is not None:
            await self._fail(starting, seen, NOT_TYPED, reason)
            return
        await self._store.advance(rollover.id, _S.ADOPTING, at=self._now())

    async def _type_into_successor(
        self, rollover: Rollover, successor: SessionId, *, booting: bool = True
    ) -> str | None:
        """Type the successor its one message: a workflow's adopt template, or a note
        rollover's `NOTE_FIRST_MESSAGE`. None once it landed, else why it was not typed. A
        successor past its boot (not `booting`) is not waited for: `_NotYet`."""
        if rollover.kind is RolloverKind.NOTE:
            root = rollover.source_root
            notes = self._notes
            base = None if root is None or notes is None else await self._note_base(rollover, root)
            path = None if base is None or notes is None else notes.note_path(base, rollover.id)
            if path is None or base is None or not _typable(str(path)):
                return "the note's path cannot be typed"
            # Before the keys: its time is the line the successor's finished turn must cross. It
            # is taken before `_type_text`'s boot retries, so a turn the successor reported while
            # still booting would count. Accepted: no agent that rolls over with a note
            # reports a finished turn it was never given. Claude's and Codex's were read for it
            # (BL-119, Task 2.4 review); Grok's counts only an `end_turn` that names the prompt it
            # answered (`grok_hooks._finished_turn`).
            if await self._first_typed(rollover) is None:
                await self._store.note(rollover.id, NOTE_FIRST_TYPED, at=self._now())
            return await self._type_text(
                successor, _note_first_message(path, base), booting=booting
            )
        assert rollover.handoff_id is not None  # a workflow's successor starts from a `ready`
        return await self._type_template(
            successor,
            rollover.handoff_id,
            source_root=rollover.source_root
            if rollover.target and rollover.target.version == 2
            else None,
            booting=booting,
        )

    async def _held(self, session_id: SessionId, profile_id: ProfileId) -> tuple[str, str] | None:
        """Why this successor may not be typed its template, as a failure code and its detail,
        or None when it may. Never raises into the pass."""
        if self._ready is None:
            return None
        try:
            readiness = await self._ready(session_id, profile_id)
        except Exception as error:
            _LOG.exception("waiting for %s to be ready failed", session_id)
            return BINDING_FAILED, f"its readiness could not be read: {type(error).__name__}"
        if not readiness.bound:
            # The cause when both hold: an unbound thread is also why no preset was applied.
            return BINDING_FAILED, "its thread was not bound to the session in time"
        if readiness.unapplied is not None:
            return PERMISSIONS_FAILED, readiness.unapplied
        return None

    async def _type_template(
        self,
        session_id: SessionId,
        handoff_id: str,
        *,
        source_root: Path | None = None,
        booting: bool = True,
    ) -> str | None:
        """None once the template landed, else why it was not typed. Never typed twice: a send
        that may have typed is given up (DEC-099), as the schedules' first prompt is.

        The template is the successor's own program's, read off its record as its launch
        bound it: a successor not read as a program with a template is typed nothing. A read
        that fails is a reason too, so the rollover fails now, typed nothing, rather than being
        advanced untyped by the next pass and waiting out the adoption bound."""
        try:
            records = await self._sessions()
        except Exception:
            _LOG.exception("reading successor %s before typing it failed", session_id)
            return PROGRAM_UNREAD
        record = next((r for r in records if r.session_id == session_id), None)
        if record is None:
            return NO_TEMPLATE
        if controls_key(record.profile_id, record.cli_generation) is None:
            return program_unverified(record)
        template = self._template_of(record)
        if template is None:
            return NO_TEMPLATE
        text = template.format(handoff_id=handoff_id)
        if source_root is not None:
            text += " --handoff-root " + shlex.quote(str(source_root))
        return await self._type_text(session_id, text, booting=booting)

    async def _type_text(
        self, session_id: SessionId, text: str, *, booting: bool = True
    ) -> str | None:
        """Type one fixed text into a successor with the schedules' retry while it boots; None
        once it landed. Never typed twice: a send that may have typed is given up (DEC-099).
        Not `booting`, nothing is retried here: `_NotYet` where a later look may find it idle."""
        retries = 0  # counted, never read off the clock (`STARTUP_RETRIES`)
        while True:
            try:
                delivery = await self._send(session_id, text)
            except Exception:
                _LOG.exception("typing the adoption template into %s failed partway", session_id)
                return DeliveryVerdict.UNCONFIRMED.value
            verdict = delivery_verdict(delivery)
            if verdict is DeliveryVerdict.SENT:
                return None
            # Worded as the schedules' first prompt words it, so one reason reads the same
            # whichever pass typed.
            if verdict not in _BOOTING:
                if verdict is DeliveryVerdict.REFUSED and delivery.reason is not None:
                    return delivery.reason.value
                if delivery.reason is PromptReason.MENU:
                    # A `/` command whose menu cannot be read: no dialog is up, so say which.
                    return PromptReason.MENU.value
                return verdict.value
            if not booting:
                raise _NotYet(
                    "the successor is busy" if verdict is DeliveryVerdict.WAIT else verdict.value
                )
            if retries >= STARTUP_RETRIES:
                if verdict in (DeliveryVerdict.NOT_RUNNING, DeliveryVerdict.UNRECOGNISED):
                    return verdict.value
                return "not_ready"
            retries += 1
            await self._sleep(RETRY_SECONDS)

    async def _found_starting(self, rollover: Rollover, seen: _Seen) -> None:
        """A launch this pass did not make just now: a restart, a pass cut short, or a successor
        held on its folder-trust dialog.

        No successor recorded means a launch may or may not have happened, and there is no
        lookup from the key to a session, so it is given up -- never launched again. A
        recorded, running successor may or may not have been typed to; it is never typed to
        again, only waited on, and the adoption's own patience bounds the wait.

        A successor held on its trust dialog (`TRUST_HOLD`) was never typed to: nothing is
        typed while it is up. It is waited on for `TRUST_PATIENCE`. Once the owner trusts it,
        its predecessor must be running and idle; a working one is waited on for
        `NOT_IDLE_PATIENCE`, counted from the first pass that found it so (`TRUSTED_WAITING`).
        Then ADOPTING is persisted *before* the template is typed, so a restart part-way finds
        ADOPTING, which waits and never types (DEC-099: never typed twice).
        """
        if rollover.successor_session_id is None:
            await self._fail(
                rollover,
                seen,
                SUCCESSOR_UNKNOWN,
                "a restart found the launch in flight with no successor recorded",
            )
            return
        details: dict[str | None, datetime] = {}
        for event in await self._store.events(rollover.id):
            details.setdefault(event.detail, event.created_at)  # each one's first time
        held_at = details.get(TRUST_HOLD)
        if held_at is None and seen.untrusted(rollover.successor_session_id):
            # On its dialog with no hold recorded: a row a 0.63.0 pass left, which wrote the
            # hold after the record and could end between the two. Nothing was typed: only a
            # launch settle records UNTRUSTED (DEC-081), and the launch types only into a
            # successor up on its composer. So it is held from now.
            await self._store.note(rollover.id, TRUST_HOLD, at=self._now())
            return
        if held_at is None:
            if seen.up(rollover.successor_session_id):
                await self._store.advance(
                    rollover.id,
                    _S.ADOPTING,
                    at=self._now(),
                    detail="found starting; the template is never typed twice",
                )
            else:
                await self._fail(rollover, seen, SUCCESSOR_FAILED, _successor_gone(rollover, seen))
            return
        # A dialog only the owner may answer holds like the folder question, under the same
        # patience (BL-146). Read on a pane that is there, and named once in the history.
        successor = rollover.successor_session_id
        waits = (
            await self._waits_on(successor)
            if seen.up(successor) or seen.untrusted(successor)
            else None
        )
        if waits is not None and not any(
            (detail or "").startswith(OWNER_HOLD) for detail in details
        ):
            await self._store.note(rollover.id, OWNER_HOLD + waits, at=self._now())
        if seen.untrusted(successor) or waits is not None:
            if self._now() - held_at >= TRUST_PATIENCE:
                await self._fail(
                    rollover,
                    seen,
                    SUCCESSOR_UNTRUSTED,
                    waits or TRUST_UNANSWERED,
                )
            return
        if not seen.up(rollover.successor_session_id):
            # Declined ("No, exit"), stopped, or failed while it was asking.
            await self._fail(
                rollover,
                seen,
                SUCCESSOR_FAILED,
                _successor_gone(rollover, seen) + " while held on its dialog",
            )
            return
        # Before ADOPTING, which a restart reads as "typed", so this can still fail cleanly. And
        # before the idle check below, so a wait here cannot make that check stale.
        held = await self._held(rollover.successor_session_id, rollover.profile_id)
        if held is not None:
            # As at the launch: a dialog only the owner may answer that outlasted the binding's
            # wait goes on holding, under the same patience.
            waits = await self._waits_on(successor)
            if waits is not None:
                if not any((detail or "").startswith(OWNER_HOLD) for detail in details):
                    await self._store.note(rollover.id, OWNER_HOLD + waits, at=self._now())
                return
            await self._fail(rollover, seen, *held)
            return
        # The hold can last hours, and the owner may have gone back to the old session: its
        # handoff is then stale, and two sessions would work one plan. So the predecessor must
        # still be running and idle -- the launch's own condition -- before the template goes in.
        if not seen.running(rollover.predecessor_session_id):
            gone = _gone(seen.sessions.get(rollover.predecessor_session_id), "predecessor")
            # An owner's Stop or Fresh in this window found a successor already started, so it
            # could only note its cause (`RolloverBook.cancel_for_owner`): the failure names it.
            owner = next((d for d in details if d in (OWNER_STOPPED, OWNER_FRESH)), None)
            await self._fail(
                rollover,
                seen,
                PREDECESSOR_GONE,
                gone if owner is None else f"{gone}: {owner} while its successor waited",
            )
            return
        if not await self._looks_idle(rollover):
            # Its own clock, started now: the trust may have come late in its patience, and a
            # session busy at that moment is owed the launch's wait for idle, not none.
            waiting_since = details.get(TRUSTED_WAITING)
            if waiting_since is None:
                await self._store.note(rollover.id, TRUSTED_WAITING, at=self._now())
            elif (
                not await self._limit_held(rollover, rollover.predecessor_session_id)
                and self._now() - await self._waited_from(rollover, waiting_since)
                >= NOT_IDLE_PATIENCE
            ):
                await self._fail(
                    rollover,
                    seen,
                    PREDECESSOR_NOT_IDLE,
                    await self._not_idle(
                        rollover, f"for {_span(NOT_IDLE_PATIENCE)} after the trust"
                    ),
                )
            return
        # Looked at again before ADOPTING, which a restart reads as "typed": a hook review drawn
        # after the look above -- behind the binding's wait, or just after the folder answer --
        # holds rather than failing the rollover as not typed (BL-146, Task 3.2 review).
        late = await self._waits_on(successor)
        if late is not None:
            if not any((detail or "").startswith(OWNER_HOLD) for detail in details):
                await self._store.note(rollover.id, OWNER_HOLD + late, at=self._now())
            return
        adopting = await self._store.advance(
            rollover.id, _S.ADOPTING, at=self._now(), detail=TRUSTED_TYPING
        )
        reason = await self._type_into_successor(adopting, rollover.successor_session_id)
        if reason is not None:
            await self._fail(adopting, seen, NOT_TYPED, reason)

    async def _waits_on(self, session_id: SessionId) -> str | None:
        """The dialog only the owner may answer on this pane, by name, or None. A look; total:
        a read that fails is no dialog, and the guarded send still refuses any dialog."""
        if self._owner_dialog is None:
            return None
        try:
            names = await self._owner_dialog(session_id)
        except Exception:
            _LOG.debug("reading %s for an owner dialog failed", session_id, exc_info=True)
            return None
        return names if isinstance(names, str) and names.strip() else None

    async def _limit_held(self, rollover: Rollover, session_id: SessionId | None) -> bool:
        """Hold while the profile's usage limit is spent -- or, given a session, while its own
        is (R7: on 2026-11-22 a successor answered its adopt command with a limit stop and the
        rollover timed out behind it). Noted once per reset instant and state, again when a
        sooner one was noted after it, and again after the message was typed again: that is a
        new hold. Never acted on.

        A stop that names no reset holds until it is no longer the session's undecided news, and
        for `UNDATED_PATIENCE` at most. Nothing decides such a stop at a lift, so after a hold of
        this state one holds only when it came after that hold, and once: again only after a
        second typing. A reset already named is kept."""
        if self._limit_reset is None:
            return False
        events = await self._store.events(rollover.id)
        hold = limit_hold(events)
        ahead = hold is not None and hold.open_at(self._now())
        try:
            until = await asyncio.wait_for(
                self._limit_reset(rollover.profile_id, session_id), self._limit_read_timeout
            )
        except Exception:
            # A timeout included. Not a hold of its own: the rollover goes on as it would with no
            # reader, said loudly, so a broken reader does not pass for "nothing is spent". Nor
            # does it end one already noted, which its own reset ends.
            _LOG.warning("reading the limit for rollover %s failed", rollover.id, exc_info=True)
            return ahead
        if isinstance(until, UndatedStop):
            if ahead:
                return True
            if hold is not None and (
                until.stopped_at <= hold.over_at
                or (hold.outcome_at is None and _held_undated(events))
            ):
                return False
        elif until is None or until <= self._now():
            if not ahead:
                return False
            assert hold is not None
            if (
                hold.until is not None
                and session_id is not None
                and not await self._lifted_early(hold, session_id)
            ):
                # No reading says "spent", which a missing or stale one says too. A launch, which
                # asks of no session, goes on, and its successor's own stop would hold it; a
                # session already stopped waits.
                # An undated hold ends here: its stop is no longer the session's undecided news.
                return True
            await self._store.note(
                rollover.id, LIMIT_OVER, at=self._now(), expected_state=rollover.state
            )
            return False
        detail = (
            LIMIT_HOLD_UNDATED
            if isinstance(until, UndatedStop)
            else f"{LIMIT_HOLD}{until.isoformat()}"
        )
        # A reset already named is noted again only where the newest hold is over or ends sooner:
        # the newest is the one the row names and the wait counts from, and two resets read in
        # turn must not fill the history.
        outlasted = (
            hold is None or not ahead or (isinstance(until, datetime) and until > hold.ends_by)
        )
        if outlasted or detail not in _standing_holds(events):
            await self._store.note(
                rollover.id, detail, at=self._now(), expected_state=rollover.state
            )
        return True

    async def _lifted_early(self, hold: LimitHold, session_id: SessionId | None) -> bool:
        """Whether the lift pass judged this session's stop lifted since the hold was noted: the
        one judge of a lift ahead of its reset, and only on positive evidence (DEC-118).

        Never for a repeated hold. The first lift was called too early, and believing a second
        would have the pass type into a stopped agent again and again."""
        if hold.repeated or session_id is None or self._limit_lifted_at is None:
            return False
        try:
            lifted_at = await self._limit_lifted_at(str(session_id))
        except Exception:
            _LOG.warning("reading whether %s's limit lifted failed", session_id, exc_info=True)
            return False
        return lifted_at is not None and lifted_at >= hold.noted_at

    async def _waited_from(self, rollover: Rollover, asked_at: datetime | None = None) -> datetime:
        """Where this state's patience starts: `asked_at`, else its last move, or the end of the
        latest limit hold and what was typed after it, whichever is later -- time spent behind a
        spent limit is not a wait."""
        hold = limit_hold(await self._store.events(rollover.id))
        since = asked_at or rollover.updated_at
        return since if hold is None else max(since, hold.over_at)

    async def _owes_typing(self, rollover: Rollover) -> bool:
        """Whether a hold of this state has had no second typing yet, tried or done."""
        hold = limit_hold(await self._store.events(rollover.id))
        return hold is not None and hold.outcome is None and not hold.unsure

    async def _settle_typing(self, rollover: Rollover) -> None:
        """Give up a second typing that a process which is gone left unfinished: whether it
        landed is unknown (DEC-099). Before the limit is read, since a new hold would hide it."""
        if rollover.id in self._untyped:
            return
        hold = limit_hold(await self._store.events(rollover.id))
        if hold is not None and hold.typing and hold.outcome is None:
            await self._note_typing(rollover, TYPING_UNCONFIRMED)

    async def _type_again(self, rollover: Rollover, seen: _Seen) -> None:
        """Type the successor its one message again, once its limit hold is over: the limit was
        its only answer to the first, and nothing else would restart it (2026-12-29).

        Once per hold, whatever the "resume after a limit" switch says: the message is the
        rollover's own. The intent is recorded first and the outcome over it, so a restart
        between them gives it up (`_settle_typing`), and a typing that may have landed is the
        state's last (DEC-099). Only while neither session works: a working
        successor may be adopting, and beside a working predecessor two sessions would work one
        plan. Both, and permissions still to be applied, are looked at again next pass."""
        hold = limit_hold(await self._store.events(rollover.id))
        successor = rollover.successor_session_id
        if hold is None or hold.outcome is not None or hold.unsure or successor is None:
            return
        if hold.ended_at is None and self._now() < hold.ends_by + LIFT_GRACE:
            # The provider rolls its counters on its own clock: the lift rule's own margin.
            return
        _, looked_at = self._untyped.get(rollover.id, ("", self._now()))
        try:
            if await self._works(successor):
                raise _NotYet("the successor is busy")
            if seen.running(rollover.predecessor_session_id) and not await self._looks_idle(
                rollover
            ):
                raise _NotYet("the predecessor is not idle")
            held = await self._held(successor, rollover.profile_id)
            if held is not None:
                raise _NotYet(held[1])
            if await self._has_answered(rollover, seen):
                return
            async with self._operation():
                if not hold.typing:
                    await self._store.note(
                        rollover.id, TYPING_AGAIN, at=self._now(), expected_state=rollover.state
                    )
                self._untyped.pop(rollover.id, None)
                reason = await self._type_into_successor(rollover, successor, booting=False)
                await self._note_typing(
                    rollover, TYPED_AGAIN if reason is None else NOT_TYPED_AGAIN + reason
                )
        except _NotYet as waits:
            self._untyped[rollover.id] = (str(waits), looked_at)

    async def _note_typing(self, rollover: Rollover, outcome: str) -> None:
        self._untyped.pop(rollover.id, None)
        await self._store.note(rollover.id, outcome, at=self._now(), expected_state=rollover.state)

    async def _works(self, session_id: SessionId) -> bool:
        """Whether a turn runs in this session, by its provider's word or its screen. A look that
        failed counts as one: nothing is typed on a doubt."""
        if await says_running(self._turn_running, session_id):
            return True
        if self._pane_look is None:
            return False
        try:
            look = await self._pane_look(session_id)
        except Exception:
            _LOG.exception("could not look at %s; read as working", session_id)
            return True
        return look is not None and look.state == "busy"

    async def _has_answered(self, rollover: Rollover, seen: _Seen) -> bool:
        """Whether the successor took the work, or refused it, since this pass looked."""
        if rollover.kind is RolloverKind.WORKFLOW:
            return self._adoption(rollover, seen) is not None
        typed_at = await self._first_typed(rollover)
        successor = rollover.successor_session_id
        return (
            typed_at is not None
            and successor is not None
            and self._finished_turn is not None
            and await self._finished_turn(successor, typed_at)
        )

    async def _first_typed(self, rollover: Rollover) -> datetime | None:
        """When a note rollover's first message was first typed, or None if it never was."""
        for event in await self._store.events(rollover.id):
            if event.detail == NOTE_FIRST_TYPED:
                return event.created_at
        return None

    async def _await_the_answer(self, rollover: Rollover, seen: _Seen, silence: str) -> None:
        """No answer, and no limit holds: type the message again if a hold just ended, else
        time the wait out, saying `silence` and what kept the message from being typed again."""
        await self._type_again(rollover, seen)
        waited_from = await self._waited_from(rollover)
        why, looked_at = self._untyped.get(rollover.id, ("its time ran out first", waited_from))
        # From the first look where that came later: a service that was down over the reset would
        # otherwise fail the rollover on the one look it had.
        if self._now() - max(waited_from, looked_at) < ADOPTION_PATIENCE:
            return
        self._untyped.pop(rollover.id, None)
        hold = limit_hold(await self._store.events(rollover.id))
        said = None if hold is None else hold.outcome
        if hold is not None and said is None:
            said = TYPING_UNCONFIRMED if hold.unsure else NOT_TYPED_AGAIN + why
        if said is not None and said != TYPED_AGAIN:
            silence = f"{silence}; {said}"
        await self._fail(rollover, seen, ADOPTION_TIMEOUT, silence)

    async def _trust_hold(self, rollover: Rollover) -> datetime | None:
        """When this rollover's successor was held on its trust dialog, or None if it never was."""
        for event in await self._store.events(rollover.id):
            if event.detail == TRUST_HOLD:
                return event.created_at
        return None

    async def _await_adoption(self, rollover: Rollover, seen: _Seen) -> None:
        envelope = self._adoption(rollover, seen)
        if envelope is not None and envelope.event is HandoffEvent.ACCEPTED:
            accepted = await self._store.advance(rollover.id, _S.SUCCESSOR_ACCEPTED, at=self._now())
            await self._stop_predecessor(accepted, seen)
        elif envelope is not None:
            await self._fail(
                rollover,
                seen,
                envelope.failure_code or SUCCESSOR_FAILED,
                await self._successor_refusal(rollover, envelope),
            )
        elif not seen.up(rollover.successor_session_id):
            await self._fail(rollover, seen, SUCCESSOR_FAILED, _successor_gone(rollover, seen))
        else:
            await self._settle_typing(rollover)
            if await self._limit_held(rollover, rollover.successor_session_id):
                return
            await self._await_the_answer(
                rollover,
                seen,
                f"no accepted or failed from the successor within {_span(ADOPTION_PATIENCE)}",
            )

    async def _await_note_adoption(self, rollover: Rollover, seen: _Seen) -> None:
        """A note successor has adopted the work once it finishes a turn begun after its first
        message was typed -- one it finished before never read the note."""
        typed_at = await self._first_typed(rollover)
        successor = rollover.successor_session_id
        if typed_at is None:
            # Recorded before the keys, so its absence proves nothing was typed: a restart came
            # between the launch and the first message. The successor never read the note, and
            # it is never typed to now (DEC-099), so the rollover ends here, its predecessor kept.
            await self._fail(rollover, seen, NOT_TYPED, "a restart came before the first message")
            return
        if await self._has_answered(rollover, seen):
            accepted = await self._store.advance(
                rollover.id,
                _S.SUCCESSOR_ACCEPTED,
                at=self._now(),
                detail="successor finished its first turn",
            )
            await self._stop_predecessor(accepted, seen)
        elif not seen.up(successor):
            await self._fail(rollover, seen, SUCCESSOR_FAILED, _successor_gone(rollover, seen))
        else:
            await self._settle_typing(rollover)
            if await self._limit_held(rollover, successor):
                return
            await self._await_the_answer(
                rollover,
                seen,
                f"the successor finished no turn within {_span(ADOPTION_PATIENCE)} of its note",
            )

    async def _stop_predecessor(self, rollover: Rollover, seen: _Seen) -> None:
        predecessor = seen.sessions.get(rollover.predecessor_session_id)
        if not seen.up(rollover.successor_session_id):
            # Accepted, then gone: stopping the predecessor now would leave nobody holding the
            # work, so it is kept, and the rollover ends failed rather than half-done.
            await self._fail(
                rollover, seen, SUCCESSOR_FAILED, "the successor went away after accepting"
            )
            return
        if predecessor is None or predecessor.state in _STOPPED:
            stopping = await self._store.advance(
                rollover.id, _S.PREDECESSOR_STOPPING, at=self._now()
            )
            await self._complete(stopping, seen, "the predecessor had already stopped")
            return
        # Anything but a running, idle pane waits, and not forever: an ORPHANED or still-starting
        # predecessor is handed to the owner as a failed stop rather than left holding the row.
        if predecessor.state is not SessionState.RUNNING or not await self._looks_idle(rollover):
            held = predecessor.state is SessionState.RUNNING and await self._limit_held(
                rollover, rollover.predecessor_session_id
            )
            if not held and self._now() - await self._waited_from(rollover) >= NOT_IDLE_PATIENCE:
                stopping = await self._store.advance(
                    rollover.id, _S.PREDECESSOR_STOPPING, at=self._now()
                )
                detail = (
                    await self._not_idle(
                        stopping,
                        f"when last looked at, {_span(NOT_IDLE_PATIENCE)} after the accept",
                    )
                    if predecessor.state is SessionState.RUNNING
                    else f"the predecessor is {predecessor.state.value}, not running"
                )
                await self._stop_failed(stopping, seen, PREDECESSOR_NOT_IDLE, detail)
            return
        async with self._operation():
            stopping = await self._store.advance(
                rollover.id, _S.PREDECESSOR_STOPPING, at=self._now()
            )
            if may_stop_predecessor(stopping):
                # The one stop in this module, and the only branch that reaches it.
                try:
                    # Only onto an idle composer, judged again under the stop's own key lock: a turn
                    # that started since the look above is never interrupted (DEC-115).
                    observation = await self._graceful_stop(
                        GracefulStopCommand(
                            rollover.predecessor_session_id,
                            predecessor.profile_id,
                            only_if_idle=True,
                            turn_ended_at=await self._turn_ended_after_ready(rollover),
                            # A workflow's successor accepted the handoff: work the predecessor
                            # left running is a leftover (R9). A note rollover's predecessor may
                            # run what the owner started, so its question stays the owner's.
                            answer_exit_tasks=rollover.kind is RolloverKind.WORKFLOW,
                        )
                    )
                except Exception as error:
                    _LOG.exception("stopping the predecessor of rollover %s failed", rollover.id)
                    await self._stop_failed(stopping, seen, STOP_UNCONFIRMED, type(error).__name__)
                    return
                if observation.preserved:
                    await self._complete(stopping, seen)
                else:
                    if observation.detail == NOT_IDLE:
                        await self._stop_failed(
                            stopping,
                            seen,
                            PREDECESSOR_NOT_IDLE,
                            await self._not_idle(stopping, "when its stop was judged"),
                        )
                    else:
                        await self._stop_failed(
                            stopping,
                            seen,
                            observation.detail or STOP_UNCONFIRMED,
                            f"the stop was refused: {observation.detail or 'no reason given'}",
                        )

    async def _reconcile_stop(self, rollover: Rollover, seen: _Seen) -> None:
        """A stop found in flight. It is never sent again (DEC-004): a stopped predecessor
        completes the rollover, a running one is the owner's, as any failed stop is. One in
        between (a stop still being recorded) is waited on, then handed over the same way."""
        predecessor = seen.sessions.get(rollover.predecessor_session_id)
        if predecessor is None or predecessor.state in _STOPPED:
            await self._complete(rollover, seen)
        elif (
            predecessor.state is SessionState.RUNNING
            or self._now() - rollover.updated_at >= NOT_IDLE_PATIENCE
        ):
            await self._stop_failed(
                rollover,
                seen,
                STOP_UNCONFIRMED,
                f"a restart found the stop in flight; the predecessor is {predecessor.state.value}",
            )

    # -- endings -----------------------------------------------------------------------------

    async def _fail(self, rollover: Rollover, seen: _Seen, code: str, detail: str) -> None:
        ended = await self._store.advance(
            rollover.id, _S.FAILED, at=self._now(), failure_code=code, failure_detail=detail
        )
        # Told before the clean-up, which touches the filesystem and may raise: the move is
        # made once, so a notice skipped here would never be made again.
        await self._tell(ended, seen)
        await self._finish(ended, seen)

    async def _stop_failed(self, rollover: Rollover, seen: _Seen, code: str, detail: str) -> None:
        ended = await self._store.advance(
            rollover.id, _S.STOP_FAILED, at=self._now(), failure_code=code, failure_detail=detail
        )
        # Told before the clean-up, which touches the filesystem and may raise: the move is
        # made once, so a notice skipped here would never be made again.
        await self._tell(ended, seen)
        await self._finish(ended, seen)

    async def _complete(self, rollover: Rollover, seen: _Seen, detail: str | None = None) -> None:
        ended = await self._store.advance(rollover.id, _S.COMPLETED, at=self._now(), detail=detail)
        await self._finish(ended, seen)

    async def _tell(self, rollover: Rollover, seen: _Seen) -> None:
        """Hand an ended rollover to the notifier, once: called at the move itself, which the
        store makes only once. Never raises -- a notice lost is logged, never a pass lost."""
        if self._notify is None or not rollover_told(rollover.state):
            return
        try:
            successor = rollover.successor_session_id
            await self._notify(
                RolloverReport(
                    rollover,
                    seen.sessions.get(rollover.predecessor_session_id),
                    None if successor is None else seen.sessions.get(successor),
                )
            )
        except Exception:
            _LOG.exception("the notice for rollover %s could not be handed on", rollover.id)

    async def _finish(self, rollover: Rollover, seen: _Seen) -> None:
        """A terminal rollover leaves nothing behind: its envelopes, and its predecessor's
        request -- unless another rollover of that predecessor is open and the request is its.
        A FAILED handoff no session answered keeps its envelopes for a retry (R11)."""
        if rollover.source_root is None and self._resolve_destination is not None:
            # Unknown legacy channels are owner-held; a latest report cannot grant cleanup.
            return
        root = seen.root_of(rollover)
        if root is None:
            return
        if rollover.kind is RolloverKind.NOTE:
            # A note rollover wrote no request and holds no envelope: only its note goes.
            if self._notes is not None:
                self._notes.discard(await self._note_base(rollover, root), rollover.id)
            return
        if rollover.handoff_id is not None and not await self._kept_for_retry(rollover, root):
            self._envelopes.discard(root, rollover.handoff_id)
        if any(
            other.predecessor_session_id == rollover.predecessor_session_id
            for other in await self._store.open_rollovers()
        ):
            return
        if self._handoff_versions is not None and 2 in await self._handoff_versions(
            rollover.predecessor_session_id
        ):
            self._envelopes.clear_request(
                root,
                str(rollover.predecessor_session_id),
                request_id=_request_id(rollover),
                requested_at=rollover.requested_at,
            )
            self._envelopes.discard(root, _request_id(rollover))
        else:
            self._envelopes.clear_request(root, str(rollover.predecessor_session_id))

    def _answered_before_launch(self, rollover: Rollover, seen: _Seen) -> str | None:
        """The code of an answer a workflow rollover's handoff already has when no successor of
        this attempt exists: `accepted`, or the `failed` envelope's code."""
        root = seen.root_of(rollover)
        if (
            rollover.kind is not RolloverKind.WORKFLOW
            or rollover.handoff_id is None
            or root is None
        ):
            return None
        group = _grouped(self._envelopes.events(root)).get(rollover.handoff_id, {})
        if HandoffEvent.ACCEPTED in group:
            return "accepted"
        failed = group.get(HandoffEvent.FAILED)
        return None if failed is None else (failed.failure_code or "failed")

    async def _kept_for_retry(self, rollover: Rollover, root: Path) -> bool:
        """Whether a FAILED workflow rollover keeps its handoff for the owner's Retry rollover
        (R11), noting which once: kept when no session answered it and its `ready` is still
        there; spent, with the answer's code, when one did (the writer allows one outcome per
        id). Any other ending keeps nothing."""
        if rollover.state is not _S.FAILED or rollover.handoff_id is None:
            return False
        events = await self._store.events(rollover.id)
        group = _grouped(self._envelopes.events(root)).get(rollover.handoff_id, {})
        answer = group.get(HandoffEvent.ACCEPTED) or group.get(HandoffEvent.FAILED)
        if answer is not None:
            if handoff_spent(events) is None:
                code = (
                    "accepted"
                    if answer.event is HandoffEvent.ACCEPTED
                    else (answer.failure_code or "failed")
                )
                await self._store.note(rollover.id, HANDOFF_SPENT + code, at=self._now())
            return False
        if handoff_spent(events) is not None or rollover.failure_code in _LAUNCH_UNCERTAIN:
            # Spent stays spent (a re-published copy goes like any finished handoff's); and
            # a launch that may have started a session nobody recorded is never run again.
            return False
        ready = group.get(HandoffEvent.READY)
        if ready is None or handoff_waits(events) is not None:
            return False
        if rollover.target is None and ready.version != 1:
            # Only a v1 `ready` can freeze its destination at the launch (`_start_successor`).
            return False
        if not retryable(rollover, events):
            await self._store.note(rollover.id, HANDOFF_KEPT, at=self._now())
        return True

    async def _withdraw_stale_requests(self, seen: _Seen) -> None:
        """A request stands only while its session's rollover is open. It is withdrawn for every
        other running rollable session (only a running one can read it), so an end this pass
        did not see -- the owner's cancel from the other surface, a crash between a terminal
        move and its clean-up -- leaves none behind."""
        open_for = {r.predecessor_session_id for r in await self._store.open_rollovers()}
        for record in seen.sessions.values():
            if record.session_id in open_for or (
                not self._rolls(record) and record.profile_id not in self._note_rollable
            ):
                continue
            try:
                latest = await self._store.latest_for(record.session_id, include_cancelled=True)
                if (
                    latest is not None
                    and latest.state in TERMINAL
                    and latest.source_root is not None
                ):
                    await self._finish(latest, seen)
                root = seen.roots.get(record.session_id)
                if root is not None and record.state is SessionState.RUNNING:
                    self._envelopes.clear_request(root, str(record.session_id))
            except Exception:
                _LOG.exception(
                    "request cleanup for %s postponed to the next pass", record.session_id
                )


_TYPABLE_PATH = 512
"""The longest note path typed: a root is a folder a session may have reported, so its length is
bounded as well as its characters."""


_PLAIN_PATH_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/._-+@~"
)


def _standing_holds(events: Sequence[RolloverEvent]) -> set[str]:
    """The limit holds noted since the state's last move, an early end or a second typing: the
    ones a pass need not note again."""
    noted: set[str] = set()
    for event in reversed(events):
        detail = event.detail or ""
        if (
            event.from_state is not event.to_state
            or detail in (LIMIT_OVER, TYPING_AGAIN, TYPED_AGAIN)
            or detail.startswith(NOT_TYPED_AGAIN)
        ):
            break
        if detail == LIMIT_HOLD_UNDATED or detail.startswith(LIMIT_HOLD):
            noted.add(detail)
    return noted


def _held_undated(events: Sequence[RolloverEvent]) -> bool:
    """Whether a stop with no reset was held since the state's last move or second typing."""
    for event in reversed(events):
        detail = event.detail or ""
        if (
            event.from_state is not event.to_state
            or detail == TYPED_AGAIN
            or detail.startswith(NOT_TYPED_AGAIN)
        ):
            return False
        if detail == LIMIT_HOLD_UNDATED:
            return True
    return False


def _recorded_note_folder(events: Sequence[RolloverEvent]) -> Path | None:
    """The folder a note rollover recorded for its own folder, or None before it recorded one."""
    return next(
        (
            Path(e.detail[len(NOTE_FOLDER) :])
            for e in events
            if (e.detail or "").startswith(NOTE_FOLDER)
        ),
        None,
    )


def _typable(text: str) -> bool:
    """Whether `text` can sit inside the typed request as it is: at most `_TYPABLE_PATH`
    characters, each an ASCII letter or digit, one of `/ . _ - + @ ~`, or a letter outside
    ASCII. An allow-list, not a deny-list: the agent reads the request as a line it may hand to
    a shell, so a space, a quote, `$`, a backslash, `; & | < >`, a bracket, a backtick, a
    newline or any control character is never typed; such a folder fails `no-handoff-root`."""
    return len(text) <= _TYPABLE_PATH and all(
        character in _PLAIN_PATH_CHARACTERS or (not character.isascii() and character.isalpha())
        for character in text
    )


def _code_span(text: str) -> str:
    """`text` as a Markdown code span that still reads as one path: a space stays inside the
    span, and a backtick inside it gets a longer fence around both (CommonMark's rule)."""
    longest = run = 0
    for character in text:
        run = run + 1 if character == "`" else 0
        longest = max(longest, run)
    fence = "`" * (longest + 1)
    if text.startswith("`") or text.endswith("`"):
        return f"{fence} {text} {fence}"
    return f"{fence}{text}{fence}"


def _note_first_message(path: Path, folder: Path) -> str:
    """`NOTE_FIRST_MESSAGE` with the note's path and the folder the note was written for."""
    return NOTE_FIRST_MESSAGE.format(path=_code_span(str(path)), folder=_code_span(str(folder)))


def _note_request(path: Path) -> str:
    """`NOTE_REQUEST` with the note's path, the one field the service fills in."""
    return NOTE_REQUEST.format(path=path)


def _span(patience: timedelta) -> str:
    """A patience as a reader says it: `10 min`, `2 h`, `24 h`."""
    minutes = int(patience.total_seconds() // 60)
    return f"{minutes // 60} h" if minutes % 60 == 0 and minutes >= 60 else f"{minutes} min"


def program_unverified(record: SessionRecord) -> str:
    return f"{record.display.agent_label}'s program is not verified"


def _gone(record: SessionRecord | None, role: str) -> str:
    """A session a step needed running, as it was found (R12)."""
    if record is None:
        return f"the {role} is no longer listed"
    return f"the {role} is {record.state.value}"


def _successor_gone(rollover: Rollover, seen: _Seen) -> str:
    successor = rollover.successor_session_id
    return _gone(None if successor is None else seen.sessions.get(successor), "successor")


def _no_root(rollover: Rollover) -> str:
    return f"no handoff folder is known for project {rollover.project_id}"


def _request_id(rollover: Rollover) -> str:
    # A rollover id is minted before the request, so a restart derives the same nonce.
    return "h-" + rollover.id[:20]


#: FAILED codes that end with the launched successor still open, so the owner may want it gone:
#: every code a successor's own `failed` envelope can carry (R6), and the pass's own after a
#: launch.
SUCCESSOR_LEFT_OPEN = DESTINATION_FAILURE_CODES | frozenset(
    {
        "not-typed",
        "binding-failed",
        "permissions-failed",
        "successor-untrusted",
        "adoption-timeout",
        "id-mismatch",
        "no-ready",
        "cwd-mismatch",
        "branch-mismatch",
        "plan-missing",
    }
)


def rollover_notice_settled(
    rollovers: RolloverStore,
    session: Callable[[SessionId], Awaitable[SessionRecord | None]],
) -> Callable[[str], Awaitable[bool]]:
    """Whether a failed rollover's message is over before its lifetime, by rollover id.

    Over when the rollover is gone, when a newer rollover of the same session has opened, or
    when the session the failure left running has stopped -- the owner has acted on it. A
    `predecessor-gone` failure never left it running, so only time or a newer rollover ends
    that one; otherwise its message would go before the owner could read it.
    """

    async def settled(rollover_id: str) -> bool:
        rollover = await rollovers.get(rollover_id)
        if rollover is None:
            return True
        latest = await rollovers.latest_for(rollover.predecessor_session_id)
        if latest is not None and latest.id != rollover.id:
            return True
        if rollover.failure_code == PREDECESSOR_GONE:
            return False
        record = await session(rollover.predecessor_session_id)
        if record is not None and notifiable(record.state):
            return False
        if (
            rollover.failure_code in SUCCESSOR_LEFT_OPEN
            and rollover.successor_session_id is not None
        ):
            successor = await session(rollover.successor_session_id)
            return successor is None or not notifiable(successor.state)
        return True

    return settled


def _retried(key: str, attempt: int) -> str:
    """A launch key, unique per owner's retry: each key is claimed once, for good (DEC-114)."""
    return key if attempt == 0 else f"{key}:retry-{attempt}"


def _grouped(
    envelopes: Sequence[HandoffEnvelope],
) -> dict[str, dict[HandoffEvent, HandoffEnvelope]]:
    """Envelopes by handoff id, then by event. Never by order: their timestamps come from the
    files and have one-second resolution, so causality is read off the id and event alone."""
    grouped: dict[str, dict[HandoffEvent, HandoffEnvelope]] = {}
    for envelope in envelopes:
        grouped.setdefault(envelope.handoff_id, {})[envelope.event] = envelope
    return grouped


def _session_id(value: str) -> SessionId | None:
    try:
        return SessionId.parse(value)
    except ValueError:
        return None
