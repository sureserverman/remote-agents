"""Spool what an agent hook observed into the service's private activity directory.

This runs as a hook inside the agent's own process, not inside the service, which fixes two
things about it. The first is that it must never fail loudly: anything raised here surfaces in
the session the operator is working in, so losing one activity record is always the lesser
failure and every path below ends in exit status zero. The second is that it is reachable by
any agent on the machine, so the environment variable the service exports decides whether to
spool at all: absent or malformed, this writes nothing. That is a guarantee about a session
that merely *doesn't have* the variable - the ordinary case of an operator running claude by
hand - and it is worth stating exactly that narrowly. It is not a guarantee against a process
that sets the variable deliberately, and no check here could be: the spool is owner-only, the
hook runs as that owner, and anything else running as that owner can write into the directory
without going through this file at all.

For a provider the service writes a roster for, the payload decides instead of the variable, and
the guarantee is weaker: a Codex the owner starts by hand in a folder where a managed Codex
session is live is filed under that session (`spool_agent_event` and `hook_identity` say why,
DEC-126).

What the guard below does buy, which the variable cannot, is that an *authorized* record
lands where it was meant to. Deciding who may spool says nothing about where the spool goes,
so the directory is opened through a check that refuses a symlink left lying in wait rather
than through a plain mkdir, which would follow one.

What lands here is deliberately narrower than what the hook receives. The notification the
service will send needs an event name, the field that discriminates that event, one short
line of detail, the class of thing an agent is waiting on, a session, and a time; the
transcript path and working directory the payload also carries would leak filesystem layout
into a Telegram message, so they never leave here.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, TYPE_CHECKING

from remote_agents.adapters.agents.hook_identity import (
    RosterEntry,
    note_unplaced,
    read_roster,
    resolve,
    roster_path,
)
from remote_agents.adapters.agents.turn_markers import (
    FileClaimedEvents,
    FileConversationMarks,
    FileConversationOwners,
    FileFinishedTurns,
    FileStartedMarks,
    FileTurnMarkers,
)
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    BackgroundWork,
    bounded_detail_line,
)
from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE, safe_session_id
from remote_agents.ports.turn_markers import TurnMarkers

if TYPE_CHECKING:
    # Annotations only: at run time it would load the descriptor port and the domain models
    # on the "not mine" path, which every turn of every session on the machine takes.
    from remote_agents.ports.provider_descriptor import EventLicence, HookLicence

MAXIMUM_PAYLOAD_BYTES = 32_768

_PLAIN_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,64}")
#: How many times a colliding name is stepped over before the record is dropped in silence.
#:
#: A collision needs two events in the same *microsecond* for one session, so the hooks
#: firing together at the end of a turn do not approach this; reaching eight means something
#: is wrong that a ninth attempt would not fix. Exhausting it is a silent drop, which is the
#: right answer in a hook -- it is stated here because the loop's `return` is inside the
#: `try`, so the fall-through is easy to read as unreachable rather than as a decision.
_MAXIMUM_NAME_ATTEMPTS = 8


@dataclass(frozen=True, slots=True)
class ObservedAgentEvent:
    """The bounded shape of one hook observation, and the only shape that reaches disk."""

    session_id: str
    event: str
    reason: str | None
    detail: str | None
    observed_at: datetime
    kind: ActivityKind
    """What the event means, from the licence (BL-131): the drain reads this, never `event`."""
    confidence: ActivityConfidence = ActivityConfidence.REPORTED
    """Every hook record is the agent's own word; only the title watcher infers."""
    ask: str | None = None
    """Which CLASS of thing the agent is waiting on, as the provider's own token.

    A third kind of string, kept apart from the other two on purpose. `reason` discriminates an
    event into a kind and is never rendered; `detail` is **the agent's own words** and is
    rendered as a sentence the agent wrote. This is neither: `Bash` is a provider's name for a
    tool, and its whole use is that a *surface* turns it into wording of its own ("waiting for
    an answer about a shell command").

    **DEC-074**, which supersedes DEC-067's rejected-alternative clause. DEC-067 declined
    `tool_name` on two grounds. The first -- that putting a token in `detail` conflates two
    kinds of string in a field every consumer reads as prose -- is answered by this field
    existing, and stands unamended. The second was the **ordering**: "storing ahead of
    rendering inverts the rule above", declined because nobody had yet taken the wording
    decision rendering it would require. That premise is what changed; DEC-074 records the
    decision and the argument for it.

    An earlier version of this docstring claimed the split "completes DEC-067 on its own terms
    and supersedes nothing", and asserted the owner's approval inline. Both were wrong in the
    same way: DEC-067's ordering objection is a separate clause that this does override, and an
    owner decision living only in a code comment is exactly the unrecorded decision this project
    treats as reversible by the next edit. A Tier-1 review found it.
    """
    background: BackgroundWork | None = None
    """What of the agent's own work still runs, where the licence names this event a pause rather
    than an end: three counts, and no field of what runs. The record says `paused` beside them."""
    ends_pause: bool = False
    """Whether the licence gives this event a meaning only for a session that is paused."""
    exact: bool | None = None
    """Whether the payload thread that filed this record is the session's own (BL-169).

    `True` when the thread is bound to the session or is its resume source, `False` when the
    folder-and-time fallback placed it there, and `None` for an agent not filed by thread —
    whose record carries no such field at all (and for a record written before this flag)."""

    def document(self) -> dict[str, object]:
        document: dict[str, object] = {
            "session_id": self.session_id,
            "event": self.event,
            "reason": self.reason,
            "detail": self.detail,
            "observed_at": self.observed_at.isoformat(),
            "ask": self.ask,
            "paused": self.background is not None,
            "kind": self.kind.value,
            "confidence": self.confidence.value,
        }
        if self.exact is not None:
            document["exact"] = self.exact
        if self.background is not None:
            document["background"] = self.background.counts()
        if self.ends_pause:
            document["ends_pause"] = True
        return document


def spool_agent_event(
    payload: IO[bytes],
    *,
    activity_directory: Path,
    licence: Callable[[], HookLicence | None],
    hook_name: str | None = None,
    environment: Mapping[str, str] = os.environ,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    markers: TurnMarkers | None = None,
    reply: Callable[[str], object] | None = None,
    terminal: Callable[[], int] = lambda: os.getsid(0),
) -> int:
    """Record one hook event privately, and always report success to the agent.

    `reply` is where an answer to an ask is printed for the agent. Only the hook command has one:
    with None, no event waits for the owner.

    A submit starts the session's turn marker and, when its agent owns that marker, writes the
    agent's own conversation id as the session's conversation mark -- an identifier, never the
    prompt; it records no activity. A finished turn ends the marker and is then recorded as
    before. What is recorded, and whether a submit marks a turn at all, is the licence the
    hook's vertical declares (BL-050): this module names no provider, and a hook with no
    licence records nothing and starts no marker.

    `licence` is a lookup, not a value, and required. It is called only past the session gate,
    because finding a licence imports a whole vertical: done earlier, every turn of every
    session on the machine paid for it -- 144 modules became 214-232 on the "not mine" path --
    and a broken vertical raised into the agent before this frame could swallow it. Past the
    gate it is the first thing called, because the licence names which event starts a turn and
    which ends one (BL-131): a vertical that cannot load therefore leaves a started marker for
    the screen read to end (DEC-104, DEC-143). Required, so a caller cannot forget it and get
    silence by default.

    **Whose event it is.** When the service has written a roster for `hook_name`, the payload
    names the session and the environment is not read at all (DEC-126): a provider that runs its
    hooks in a shared daemon hands every hook the environment of whichever pane started that
    daemon, so the variable names the wrong session -- or an ended one, or none. With no roster
    the variable decides, except for an event that names another conversation than the one the
    variables do. Reading the roster is one `open` that fails on the
    "not mine" path of every provider the service writes none for.
    """
    try:
        roster = (
            None if hook_name is None else read_roster(roster_path(activity_directory, hook_name))
        )
        if roster is None and safe_session_id(environment.get(SESSION_ID_VARIABLE)) is None:
            return 0
        raw = payload.read(MAXIMUM_PAYLOAD_BYTES + 1)
        document = _document(raw)
        if document is not None:
            fields: Mapping[str, object] = document
        elif len(raw) > MAXIMUM_PAYLOAD_BYTES:
            # Past the bound nothing is recorded, as before; but a long pasted prompt is still a
            # turn, and a long final answer still ends one, so the two fields the marker needs
            # are recovered from the prefix already read.
            fields = _fields_in_prefix(raw, _MARKER_FIELDS)
        else:
            return 0
        # The licence says which event starts a turn and which ends one (BL-131), so it is
        # looked up before either. Accepted cost: a vertical that fails to load no longer ends
        # the marker its turn started; the screen read ends it, as DEC-104 allows.
        found = licence()
        if document is None and found is not None and found.longest_payload > len(raw):
            raw += payload.read(found.longest_payload + 1 - len(raw))
            if len(raw) <= found.longest_payload:
                document = _document(raw, found.longest_payload)
                if document is None:
                    return 0
                fields = document
        recovered_from_prefix = False
        if document is None and found is not None and found.oversized is not None:
            # A provider whose long answer comes before the standard names (Grok's does) says
            # how to read its own event from the prefix; its result is the whole document the
            # licence will judge, so nothing else of the payload is kept.
            recovered = found.oversized(
                _fields_in_prefix(raw, (*_MARKER_FIELDS, *found.prefix_fields))
            )
            if recovered is not None:
                document = fields = recovered
                recovered_from_prefix = True
        if document is not None and found is not None and found.in_standard_names is not None:
            document = fields = found.in_standard_names(document)
        event = fields.get("hook_event_name")
        from remote_agents.ports.provider_descriptor import HookIdentity

        session_id = None
        exact: bool | None = None
        if roster is None:
            session_id = safe_session_id(environment.get(SESSION_ID_VARIABLE))
            if session_id is None:
                return 0
            if (
                found is not None
                and found.identity is HookIdentity.PAYLOAD_CONVERSATION
                and isinstance(event, str)
                and (not found.identity_events or event in found.identity_events)
                and fields.get("session_id") is not None
            ):
                # No service roster on this host's spool: a v2 event names its conversation
                # root, and the server adapter records which live managed session adopted it.
                # Without that record the inherited id stands only for the conversation it was
                # launched with: a shared server runs others, the owner's own included.
                conversation = safe_session_id(fields.get("session_id"))
                launched = found.conversation_variable
                adopted = (
                    None
                    if conversation is None
                    else FileConversationOwners(activity_directory).owner(conversation)
                )
                if adopted is not None:
                    session_id = adopted
                elif (
                    conversation is None
                    or launched is None
                    or environment.get(launched) != conversation
                ):
                    return 0
        else:
            candidate = safe_session_id(environment.get(SESSION_ID_VARIABLE))
            live_pane = (
                candidate
                if candidate is not None and any(entry.session_id == candidate for entry in roster)
                else None
            )
            if found is None:
                session_id = None
            elif found.identity is HookIdentity.PAYLOAD_CONVERSATION:
                if (
                    isinstance(event, str)
                    and event in found.identity_events
                    and fields.get("session_id") is not None
                ):
                    # v2 payload: exact current conversation owner, never the inherited pane id.
                    session_id = resolve(
                        fields.get("session_id"),
                        fields.get("cwd"),
                        roster,
                        conversation_only=True,
                        activity_directory=activity_directory,
                    )
                elif isinstance(event, str) and event in found.pane_events:
                    # v1 legacy event: the payload carries no managed identity, so the live
                    # pane's environment decided, verified against the live roster.
                    session_id = live_pane
                else:
                    session_id = None
            elif found.identity is HookIdentity.PAYLOAD_THREAD:
                if (
                    not found.identity_events
                    or (isinstance(event, str) and event in found.identity_events)
                ) and fields.get("session_id") is not None:
                    # Codex-style payload thread: keep the existing folder/time bootstrap. The
                    # folder is compared inside `resolve` and goes no further (DEC-013 clause 2).
                    session_id = resolve(
                        fields.get("session_id"),
                        fields.get("cwd"),
                        roster,
                        activity_directory=activity_directory,
                    )
                    if session_id is None:
                        note_unplaced(
                            activity_directory, fields.get("session_id"), fields.get("cwd"), roster
                        )
                    else:
                        exact = _thread_is_the_sessions_own(
                            activity_directory, roster, fields.get("session_id"), session_id
                        )
                elif isinstance(event, str) and event in found.pane_events:
                    session_id = live_pane
                else:
                    session_id = None
            else:
                # An environment-identified provider keeps its live pane id, verified live.
                session_id = live_pane
            if session_id is None:
                return 0
        # The agent's own id for its session, not the pane's: an agent started inside a managed
        # pane inherits the pane's id, and only this tells its hooks from its parent's.
        owner = fields.get("session_id")
        turns = FileTurnMarkers(activity_directory) if markers is None else markers
        if found is not None and found.foreign is not None and found.foreign(fields):
            # Another agent's event in this provider's format, whatever pane it ran in: it is
            # nobody's turn here, so it neither moves the marker nor writes a record.
            return 0
        if (
            found is not None
            and found.once_per_event_field is not None
            and event in found.identity_events
            and owner is not None
            and not (
                fields.get(found.once_per_event_field) is None
                and found.on_shared_server is not None
                and not found.on_shared_server(activity_directory, session_id)
            )
            and not FileClaimedEvents(activity_directory).first(
                session_id, fields.get(found.once_per_event_field)
            )
        ):
            # Another copy of the plugin delivered this event, or nothing names it. Taken before
            # any marker moves, so a late copy of a start cannot reopen a finished turn. A plugin
            # from before ids is still heard on a private server, which loads a single copy.
            return 0
        # Past the session gate, where the licence lookup has loaded the descriptor port anyway.
        from remote_agents.ports.provider_descriptor import TurnEdge

        entry = found.events.get(event) if found is not None and isinstance(event, str) else None
        within = entry is not None and entry.within_turn is not None and entry.within_turn(fields)
        edge = None if entry is None or within else entry.turn
        if edge is TurnEdge.STARTS:
            starter = owner if isinstance(owner, str) else None
            keeps_terminal = found is not None and found.keeps_its_terminal
            previous_owner = None
            if keeps_terminal:
                try:
                    previous_owner = turns.owner(session_id)
                except Exception:
                    previous_owner = None
            marked = None
            if keeps_terminal and recovered_from_prefix:
                try:
                    marked = FileConversationMarks(activity_directory).latest(session_id)
                except Exception:
                    marked = None
            different_owner = (previous_owner is not None and previous_owner != starter) or (
                previous_owner is None and marked is not None and marked != starter
            )
            # A recovered prefix cannot prove it is no helper subagent: it may never take over
            # a different owner nor create a marker when the pane already names another
            # conversation. It may only keep the terminal session of its own conversation.
            start_marker = not (keeps_terminal and recovered_from_prefix and different_owner)
            follow_terminal = keeps_terminal and not recovered_from_prefix
            if keeps_terminal and recovered_from_prefix and start_marker:
                follow_terminal = previous_owner == starter or (
                    previous_owner is None and marked is not None and marked == starter
                )
            if start_marker:
                if follow_terminal:
                    turns.start(session_id, owner=starter, terminal=terminal())
                else:
                    turns.start(session_id, owner=starter)
            takeover = (
                keeps_terminal
                and not recovered_from_prefix
                and previous_owner is not None
                and previous_owner != starter
            )
            # The turn's owner names its own conversation, kept for the resume after a restart.
            # Only the agent that holds the marker after `start` writes it: a nested agent lands
            # on its parent's running turn and never owns it (DEC-104), so it never replaces
            # the parent's conversation. A licence naming its own `conversation_event` takes the
            # conversation from that alone (Grok's `SessionStart`): a child's submit after the
            # screen read ended the parent's marker would own it. Guarded on its own: it never
            # costs the marker.
            try:
                agent = safe_session_id(owner)
                if start_marker and agent is not None and turns.owner(session_id) == agent:
                    # A licence with no conversation event takes the conversation from the
                    # start itself (Claude's, Codex's). One that names events takes it from
                    # the event the licence lists -- so a provider whose turn can be lost
                    # *before* it finishes still leaves a recovery handle, which is what the
                    # first-turn loss was missing (repair 2.3). One that keeps its terminal
                    # may take the marker over on this start after losing the earlier turn;
                    # its conversation mark must follow that takeover (Grok's `/new`).
                    if (
                        not found.conversation_events
                        or event in found.conversation_events
                        or takeover
                    ):
                        conversations = FileConversationMarks(activity_directory)
                        conversations.record(session_id, agent)
            except Exception:
                pass
        if document is not None and found is not None and found.tells_step is not None:
            # Guarded on its own: a step that is not shown never costs a record.
            try:
                from remote_agents.adapters.agents.current_steps import FileCurrentSteps

                steps = FileCurrentSteps(activity_directory)
                found.tells_step(steps, session_id, document, turns.owner(session_id), now())
            except Exception:
                pass
        if entry is not None and entry.forgets_asks:
            # Another agent's model call says nothing of what this conversation asked.
            another = found is not None and found.noted_aside
            if not another or not another(fields, turns.owner(session_id)):
                from remote_agents.adapters.agents.ask_notes import FileAskNotes

                FileAskNotes(activity_directory).forget_own(session_id)
        if edge is TurnEdge.STARTS or within:
            return 0
        # Ending a marker that was never started is a no-op. Guarded on its own, so a marker
        # that cannot be removed never costs the "finished" record.
        #
        # An ending that may also name the conversation is read BEFORE the edge moves the
        # marker: OpenCode's own completion removes its marker, and a nested run that landed in
        # somebody else's turn must still be told apart afterwards (DEC-127). Two reads, once
        # per turn ending, and none on any other event.
        marker_held: bool | None = None
        marker_owner: str | None = None
        if edge is TurnEdge.ENDS and found is not None and event in found.conversation_events:
            try:
                marker_held = turns.started_at(session_id) is not None
                marker_owner = turns.owner(session_id)
            except Exception:
                marker_held, marker_owner = True, None
        if edge is TurnEdge.ENDS:
            try:
                turns.end_if_owned_by(session_id, owner)
            except Exception:
                pass
            if found is not None and found.limit_evidence is not None and document is not None:
                # Guarded on its own: it never costs the record.
                try:
                    kept = found.limit_evidence.payload(document)
                    if kept is not None:
                        from remote_agents.adapters.agents.evidence_files import FileEvidence

                        FileEvidence(activity_directory).keep(session_id, kept, now())
                except Exception:
                    pass
            if found is not None and found.once_per_turn_field is not None:
                if document is None or entry is None:
                    return 0
                if entry.kind is None and entry.kind_when_paused is None:
                    return 0
                if found.admits is not None and not found.admits(document):
                    return 0
                if not _first_end_of_parent_turn(
                    activity_directory, session_id, owner, document.get(found.once_per_turn_field)
                ):
                    return 0
        wait = None
        if reply is not None and found is not None and found.awaits_answer is not None:
            # Before the record, so whoever reads that finds the ask it is about, and for a
            # payload past the bound too, whose ids are known. Guarded on its own, so an ask that
            # cannot be held never costs the record.
            try:
                wait = found.awaits_answer(activity_directory, session_id, fields)
            except Exception:
                pass
        if document is None:
            return 0
        if edge is TurnEdge.ENDS and found is not None and found.ask_card is not None:
            # A turn paused for work of its own can still ask about the call that was noted.
            # Nor does another agent's end, inside a turn that goes on, take its calls away.
            idle = found.paused is None or found.paused(document) is None
            if idle and turns.started_at(session_id) is None:
                from remote_agents.adapters.agents.ask_notes import FileAskNotes

                FileAskNotes(activity_directory).forget(session_id)
        if entry is not None and entry.notes_ask:
            aside = found is not None and found.noted_aside is not None
            aside = aside and found.noted_aside(document, turns.owner(session_id))
            _note_ask(activity_directory, session_id, document, entry, now(), aside=aside)
            return 0
        # A fresh conversation announced while an earlier turn's marker still stands: Claude's
        # `/clear` SessionStart (`source: clear`) ends that stale marker and records the new
        # conversation before any prompt is typed (BL-190).
        if (
            found is not None
            and found.fresh_conversation is not None
            and found.fresh_conversation(fields)
        ):
            try:
                conversation = safe_session_id(fields.get("session_id"))
                if conversation is not None:
                    turns.end(session_id)
                    FileConversationMarks(activity_directory).record(session_id, conversation)
            except Exception:
                pass
        # The agent's word that it came up, and nothing it said (DEC-135).
        if found is not None and found.started_event is not None and event == found.started_event:
            FileStartedMarks(activity_directory).mark(session_id)
            return 0
        if found is not None and found.conversation_events and event in found.conversation_events:
            # The agent's own conversation id, for the resume after a restart; it goes into the
            # mark and no record (`_observed` reads only the licence's fields). The owner rule
            # (DEC-127): an agent that keeps no turn marker marks the session only while no
            # other agent's turn holds it -- a nested agent started by a tool inside a parent's
            # turn inherits the pane's session and must not replace the parent's conversation.
            # Since OpenCode 2 ends its own marker, a session with no marker counts as free, and
            # a marker still held must name this very conversation; an ownerless one does not,
            # so a nested run cannot adopt a marker it did not own.
            # Guarded on its own: it never costs the record.
            try:
                conversation = safe_session_id(fields.get("session_id"))
                if conversation is not None:
                    held = marker_held
                    holder = marker_owner
                    if held is None:
                        held = turns.started_at(session_id) is not None
                        holder = turns.owner(session_id)
                    if held and found.keeps_its_terminal and not recovered_from_prefix:
                        ran_in_of = getattr(turns, "ran_in", None)
                        ran_in = None if ran_in_of is None else ran_in_of(session_id)
                        if ran_in is not None and ran_in == terminal():
                            turns.end(session_id)
                            held = False
                    if not held or holder == conversation:
                        FileConversationMarks(activity_directory).record(session_id, conversation)
            except Exception:
                pass
        try:
            observed = _observed(document, session_id, now(), found, exact=exact)
            told = (
                observed is not None
                and edge is TurnEdge.ENDS
                and found is not None
                and found.watched_turn_field is not None
                and _the_watch_told(
                    activity_directory, session_id, document.get(found.watched_turn_field)
                )
            )
            if observed is not None and not told:
                _write_privately(observed, activity_directory)
        finally:
            answer = None if wait is None else wait()
            if answer is not None and reply is not None:
                reply(answer)
    except Exception:
        # Catching broadly is correct exactly here and nowhere else in this package. This
        # frame is the boundary of a hook running inside the agent's process, so an escaping
        # exception would disrupt the session the operator is working in. Every unexpected
        # failure - an unreadable stream, a spool that is not a writable directory, a full
        # disk - costs one activity record and nothing more.
        return 0
    return 0


def _note_ask(
    activity_directory: Path,
    session_id: str,
    document: Mapping[str, object],
    entry: EventLicence,
    moment: datetime,
    *,
    aside: bool,
) -> None:
    """Keep this call among the session's last, with no words when it has none to use: that it was
    made tells that the question before it was answered."""
    from remote_agents.adapters.agents.ask_notes import FileAskNotes, whole_command
    from remote_agents.ports.ask_notes import AskNote

    notes = FileAskNotes(activity_directory)
    detail = _detail(document, entry)
    ask = _first(document, entry.ask_fields, _plain_token)
    said = document.get("tool_input") if entry.detail_from_tool_input else None
    command = whole_command(said.get(_ASK_COMMAND_FIELD)) if isinstance(said, Mapping) else None
    notes.keep(session_id, AskNote(moment.astimezone(UTC), detail, ask, aside, command))


def _thread_is_the_sessions_own(
    activity_directory: Path, roster: tuple[RosterEntry, ...], thread: object, session_id: str
) -> bool:
    """Whether a payload thread is the session's own, by a binding or as its resume source.

    The folder-and-time fallback is placement, not proof (DEC-126); an untrusted binding store
    refuses the claim rather than losing the record (DEC-128).
    """
    from remote_agents.adapters.agents.thread_binding import UntrustedBinding, bound_session

    try:
        if bound_session(activity_directory, thread) == session_id:
            return True
    except UntrustedBinding:
        pass
    return any(
        entry.session_id == session_id and entry.resume_source_id == thread for entry in roster
    )


def _first_end_of_parent_turn(
    activity_directory: Path, session_id: str, agent: object, turn: object
) -> bool:
    """Whether `agent` is the session's conversation and `turn` has not ended before.

    The conversation is checked first, so a child's end never uses up its parent's turn. Any
    failure answers no: a lost completion leaves the message queued, and a false one may type.
    The turn is taken before its record is written, so a write that then fails loses this
    completion rather than risking a second one; the queued message waits for the next.
    """
    try:
        mine = safe_session_id(agent)
        if mine is None or FileConversationMarks(activity_directory).latest(session_id) != mine:
            return False
        return FileFinishedTurns(activity_directory).first(session_id, turn)
    except Exception:
        return False


def _the_watch_told(activity_directory: Path, session_id: str, turn: object) -> bool:
    """Whether the service heard this turn end from the agent's server, and told of it.

    Taking the turn also keeps the watch from telling it after this record. The second name is
    this hook's own, so its next end of the same turn is not taken for the watch's. Any failure
    answers no: the record is written, as it was before there was a watch.
    """
    if not isinstance(turn, str) or not turn:
        return False
    turns = FileFinishedTurns(activity_directory)
    first = turns.first(session_id, turn)
    return turns.first(session_id, f"hook:{turn}") and not first


def _observed_event(
    payload: IO[bytes], session_id: str, moment: datetime, licence: HookLicence | None
) -> ObservedAgentEvent | None:
    """Read a bounded payload and keep only the fields a notification is built from."""
    document = _payload_document(payload)
    return None if document is None else _observed(document, session_id, moment, licence)


def _payload_document(payload: IO[bytes]) -> dict | None:
    """The payload as a JSON object, read once and bounded, or None."""
    return _document(payload.read(MAXIMUM_PAYLOAD_BYTES + 1))


def _document(raw: bytes, bound: int = MAXIMUM_PAYLOAD_BYTES) -> dict | None:
    """A bounded read as a JSON object, or None -- also when it filled the bound."""
    if not raw or len(raw) > bound:
        return None
    try:
        document = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        return None
    return document if isinstance(document, dict) else None


_DECODER = json.JSONDecoder()
_BLANK = re.compile(r"[ \t\n\r]*")
#: What the marker step reads from a payload: the event, the agent's own id for its session, and
#: the folder its turn runs in -- which a rostered hook needs to name its session at all -- plus
#: the camel-case event name another agent may add, which a licence's `foreign` rule reads.
_MARKER_FIELDS = ("hook_event_name", "session_id", "cwd", "hookEventName")


def _fields_in_prefix(raw: bytes, names: tuple[str, ...]) -> dict[str, object]:
    """The named top-level fields of a payload cut at the bound, as far as the cut allows.

    Walks the object's top-level keys in order, decoding each value whole with the standard
    decoder and discarding the ones not named, so text inside a value -- a prompt that spells a
    key -- is never read as a key. The walk stops at the first value the cut leaves incomplete:
    a field that comes after the long one is not in the prefix, and is not guessed. Claude
    2.1.282 and Codex 0.155.1 both send `session_id` and `hook_event_name` before `prompt` and
    `last_assistant_message` (measured 2026-09-25). Codex 0.162.1 sends `cwd`, which a rostered
    hook needs, before `last_assistant_message` in a `Stop` (pinned by
    `tests/live/test_codex_shared_daemon_attribution.py`); its place against `prompt` in a
    `UserPromptSubmit` is not measured. A resumed thread is named without it, and any other loses
    its turn-marker step rather than being guessed -- an oversized payload is never recorded
    (DEC-126).
    """
    found: dict[str, object] = {}
    text = raw.decode("utf-8", errors="replace")
    try:
        position = _BLANK.match(text, 0).end()
        if text[position] != "{":
            return found
        position += 1
        while True:
            position = _BLANK.match(text, position).end()
            if text[position] != '"':
                return found
            key, position = _DECODER.raw_decode(text, position)
            position = _BLANK.match(text, position).end()
            if text[position] != ":":
                return found
            position = _BLANK.match(text, position + 1).end()
            value, position = _DECODER.raw_decode(text, position)
            if key in names:
                found[key] = value
                if len(found) == len(names):
                    return found
            position = _BLANK.match(text, position).end()
            if text[position] != ",":
                return found
            position += 1
    except (IndexError, ValueError):
        return found


def _observed(
    document: Mapping[str, object],
    session_id: str,
    moment: datetime,
    licence: HookLicence | None,
    *,
    exact: bool | None = None,
) -> ObservedAgentEvent | None:
    """Keep only the fields the hook's licence admits for this event.

    The event name is matched exactly against the licence's own list, not through
    `_plain_token`: OpenCode's names carry a dot, and widening the token reader to admit one
    would loosen the guard on `reason` and on every `ask` at the same time to make one
    provider's vocabulary fit. An exact list is narrower than the reader rather than wider. An
    event the licence does not list writes nothing (BL-131: its meaning is undeclared).

    Every field below is read through the licence's tuples and nothing else, so a field no
    vertical declared never reaches disk (DEC-013, DEC-037); what crosses is bounded by
    `bounded_detail_line` or `_plain_token`, because the far end of the spool measures against
    the same budget.
    """
    if licence is None:
        return None
    event = document.get("hook_event_name")
    if not isinstance(event, str):
        return None
    fields = licence.events.get(event)
    if fields is None:
        return None
    reason = _first(document, fields.discriminating_fields, _plain_token)
    # What the event means, from the licence alone (BL-131). No meaning, no record: the drain
    # would have no kind to give it, and dropped every such record when it decided by name.
    kind = fields.kind
    if kind is None and reason is not None:
        kind = fields.kinds_by_reason.get(reason)
    ends_pause = fields.ends_pause
    if kind is None:
        kind, ends_pause = fields.kind_when_paused, True
    if kind is None:
        return None
    if licence.admits is not None and not licence.admits(document):
        return None
    detail = _detail(document, fields)
    lead = None if reason is None else fields.detail_lead_by_reason.get(reason)
    if lead is not None:
        detail = lead if detail is None else (bounded_detail_line(f"{lead}: {detail}") or lead)
    return ObservedAgentEvent(
        session_id=session_id,
        event=event,
        reason=reason,
        detail=detail,
        observed_at=moment.astimezone(UTC),
        kind=kind,
        ask=_first(document, fields.ask_fields, _plain_token),
        background=None if licence.paused is None else licence.paused(document),
        ends_pause=ends_pause,
        exact=exact,
    )


def _detail(document: Mapping[str, object], fields: EventLicence) -> str | None:
    if fields.detail_from_tool_input:
        return _ask_detail(document)
    return _first(document, fields.detail_fields, bounded_detail_line)


#: What a `PermissionRequest`'s nested `tool_input` may contribute as DETAIL (DEC-098).
#:
#: Two keys, measured on both providers the same day
#: (`docs/acceptance-2026-09-19-ask-payloads.md`): Codex `Bash` and Claude `Bash` each carry
#: `command` and `description`, and Codex `apply_patch` carries `command` alone. That the two
#: agents agree on these names is why one reader serves both rather than one per provider.
#:
#: **Read by name, one level down, and no further.** `tool_input` is the only nested object this
#: spool descends into, and it descends exactly one level: a recursive walk would turn every future
#: tool's payload into detail sight unseen, which is the assumption Claude's licence
#: (`claude/hooks.py`, its discriminating fields) exists to warn about. A tool carrying neither key
#: yields no detail and still spools its record.
#:
#: Deliberately NOT admitted, and still refused after DEC-098: `transcript_path` and `cwd`, which
#: are on this event and are filesystem layout rather than anything the owner is being asked
#: about.
_ASK_REASON_FIELD = "description"
_ASK_COMMAND_FIELD = "command"

#: What a Claude ask carries when it is not a command: a path, or a question.
#:
#: Measured the same day. `Edit` carries `file_path` beside `old_string`/`new_string`, and those
#: two are file CONTENT -- deliberately not read, because the owner is being asked *which file*,
#: not shown a diff on a phone. `AskUserQuestion` nests its text one level deeper again, in
#: `questions[0]["question"]`, and only the question is taken: the options are a menu, and a
#: menu is what opening the session is for.
_ASK_PATH_FIELD = "file_path"
_ASK_QUESTIONS_FIELD = "questions"
_ASK_QUESTION_FIELD = "question"


def _first_question(tool_input: Mapping[str, object]) -> str | None:
    """The text of the first question an `AskUserQuestion` payload carries, if it carries one."""
    questions = tool_input.get(_ASK_QUESTIONS_FIELD)
    if not isinstance(questions, list) or not questions:
        return None
    first = questions[0]
    if not isinstance(first, Mapping):
        return None
    return bounded_detail_line(first.get(_ASK_QUESTION_FIELD))


def _ask_detail(document: Mapping[str, object]) -> str | None:
    """Compose the agent's reason and the command it is about into one bounded line.

    Either half alone when the other is absent -- which is not defensive coding but the measured
    case: `apply_patch` carries a command and no description, and a formatter written from the
    `Bash` sample alone would render the literal word `None` into a notification.

    Each half is bounded before it is joined and the join is bounded again. The inner pass is
    what keeps a 30 KB patch envelope from being concatenated in full before being cut, and the
    outer pass is what keeps the budget the far end measures against honest once a separator has
    been added between them.
    """
    tool_input = document.get("tool_input")
    if not isinstance(tool_input, Mapping):
        return None
    reason = bounded_detail_line(tool_input.get(_ASK_REASON_FIELD))
    command = bounded_detail_line(tool_input.get(_ASK_COMMAND_FIELD))
    if reason is not None and command is not None:
        return bounded_detail_line(f"{reason} — $ {command}")
    if command is not None:
        return bounded_detail_line(f"$ {command}")
    if reason is not None:
        return reason
    # Ordered by how much the half above says, not by provider. A tool carrying a command is
    # answered by the command; one carrying only a path is answered by the path; a question is
    # answered by itself. Nothing here branches on `tool_name`, so a tool that starts carrying
    # a `description` gains one without this function learning its name.
    path = bounded_detail_line(tool_input.get(_ASK_PATH_FIELD))
    if path is not None:
        return path
    return _first_question(tool_input)


def _first(
    document: Mapping[str, object], fields: tuple[str, ...], read: Callable[[object], str | None]
) -> str | None:
    """Return the first field of a group this event actually carries.

    The four hook events name their discriminating field differently, and only one of those
    names is ever present, so reading them as a group avoids branching on the event name and
    keeps an event added upstream from silently losing its detail line.
    """
    values = (read(document.get(field)) for field in fields)
    return next((value for value in values if value is not None), None)


def _plain_token(value: object) -> str | None:
    """Accept an enumerated hook value only in the unpunctuated form the documentation uses."""
    return value if isinstance(value, str) and _PLAIN_TOKEN.fullmatch(value) else None


def _write_privately(observed: ObservedAgentEvent, activity_directory: Path) -> None:
    """Publish one owner-only file, named so the drain can order what it finds.

    The record is written to a uniquely named temporary and then *linked* into place, so it
    appears under the name the drain collects only once all of its bytes are there. Creating
    it directly at its final name left it visible and empty for as long as the write took,
    and a drain passing through that window would have read nothing parseable and deleted it
    -- losing a record the hook had already reported writing.

    ``os.link`` rather than ``os.replace`` because the final name still has to be *claimed*,
    not overwritten: two events in the same microsecond propose the same name, and link fails
    where replace would silently discard the first. Renaming a temporary into place got the
    atomicity right and lost that, since the temporary was gone by the time the second event
    looked for it. ``mkstemp`` opens the temporary owner-only, so the mode is never repaired
    after the fact and the content is never briefly readable by anyone else.
    """
    if open_private_directory(activity_directory) is None:
        return
    content = json.dumps(observed.document(), sort_keys=True).encode("utf-8")
    stamp = observed.observed_at.strftime("%Y%m%dT%H%M%S%fZ")
    descriptor, name = tempfile.mkstemp(dir=activity_directory, prefix=".pending-", suffix=".tmp")
    pending = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(_MAXIMUM_NAME_ATTEMPTS):
            suffix = "" if attempt == 0 else f"-{attempt}"
            try:
                os.link(pending, activity_directory / f"{observed.session_id}-{stamp}{suffix}.json")
            except FileExistsError:
                continue
            return
    finally:
        pending.unlink(missing_ok=True)
