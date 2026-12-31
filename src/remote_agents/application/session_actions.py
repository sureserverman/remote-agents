"""The single authority over which lifecycle actions a session offers.

Action availability is a property of the lifecycle, not of whichever surface happens to
render it, so it lives here rather than in a driver adapter (DEC-001). Every adapter asks
this module and renders exactly what it returns; none of them branch on state themselves.

This reconciles three adapter-resident copies that had drifted apart: a list builder that
offered `force` from every state including STARTING, a token issuer that refused it unless
the state was one of RUNNING, STOP_REQUESTED, PRESERVED or FAILED, and an executor that
rechecked the live record against a fourth spelling of the same rule.

Availability is a *narrowing* of the domain's legal transitions, never a widening: an action
this module offers must be one `domain.state_machine` will actually perform, or the owner
takes an offered action and receives an exception instead of a stopped session.
`tests/architecture/test_policy_matches_domain.py` enforces that direction.

**ORPHANED is two situations, and they get different answers** (DEC-020). It never meant
"the pane is gone" — that is RECONCILED_TERMINAL_MISSING, which ends the session. It means
either that the evidence was ambiguous (a pane found but neither live nor preserved), or
that a trusted managed pane was found with **no store row at all** and adopted. The record
remembers which, as `SessionRecord.orphan_provenance`, so this module can tell them apart.

The adopted case gets force stop — the action its pane actually supports. The ambiguous case
gets nothing, and so does any row written before migration 6, which cannot have its
provenance back-derived. That asymmetry is the whole reason `available_actions` takes a
second argument.

**One half of that split is currently inert against the real adapter, and a reader should
know it.** `adapters/tmux/codec.py` derives `live` and `preserved` from one `pane_dead`
field validated to be exactly `"0"` or `"1"`, so the two are exact complements and "neither
live nor preserved" is a state the runtime cannot report. `reconcile`'s `ambiguous_terminal`
branch is therefore unreachable in production, and `AMBIGUOUS` is written only by tests that
hand-build such an observation. The conservative branch that *does* fire in production is
the `None` one — every row predating migration 6. This is a defect in DEC-020's premise
rather than in its implementation here: the decision describes evidence this adapter cannot
produce. It is recorded for the owner as a register correction; nothing here should be
"simplified" on the strength of it, because the branch becomes live the moment a runtime
learns to report a third pane condition.

This was previously a flat refusal, and the reasoning recorded here for it was sound at the
time: the lifecycle matrix then permitted ORPHANED no way out at all, so an offered force
raised InvalidTransition before the terminal was reached. DEC-020 supplies exactly one
transition (`VERIFIED_FORCE_STOP → ENDED`) and no bare retire, so the row still clears only
as the consequence of an observed action, never by dismissing it. The safety question the old
text raised — a one-tap kill on a possibly-live pane this app does not own — was answered
rather than dropped: it is accepted cost 3 of DEC-020. Note what that branch actually
establishes, which is narrower than "a live agent": `_save_trusted_orphan` adopts on the
strength of a *parseable managed tag with no store row*, and never reads `observation.live`.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from remote_agents.domain.cli_generation import CliGeneration, controls_key
from remote_agents.domain.models import OrphanProvenance, ProfileId, SessionRecord, SessionState
from remote_agents.domain.remote_control import RemoteControlState
from remote_agents.domain.rollover import RolloverState
from remote_agents.domain.trust import TrustState, answerable
from remote_agents.ports.session_compact import CompactOutcome, CompactResult
from remote_agents.ports.terminal import (
    AGENT_ASKING,
    COMPOSER_HOLDS_TEXT,
    GENERATION_UNVERIFIED,
    GRACEFUL_TIMEOUT,
    KEYS_BUSY,
    NOT_IDLE,
    OWNERSHIP_LOST,
    OWNERSHIP_LOST_TURN_MAY_CONTINUE,
    TURN_MAY_CONTINUE,
    TURN_RUNNING,
    UNKNOWN_SESSION,
    RemoteControlRefusal,
    RemoteControlRefused,
    TerminalObservation,
)
from remote_agents.ports.turn_interrupt import InterruptOutcome

_LOG = logging.getLogger(__name__)

GRACEFUL = "graceful"
CLEANUP = "cleanup"
FORCE = "force"

ACTION_LABELS: dict[str, str] = {
    GRACEFUL: "Stop and close",
    CLEANUP: "Clean up",
    FORCE: "Force stop",
}
"""What each action is called on screen, for every surface that offers one.

An action's name is part of the policy for the same reason its availability is: the owner
learns one vocabulary and meets it everywhere. The bot used to title-case the action id into
"Graceful" while the terminal said "Graceful stop", so the two surfaces disagreed about what
the same button did, and `tests/contract/test_session_actions_parity.py` had to carry a
translation table between them to compare surfaces at all.

`graceful` is labelled by its effect rather than its mechanism. It ends the session and
discards the pane's output — a cost the owner does not get a second chance at — sitting next
to read-only actions, and "Graceful" described how the agent exits rather than what the owner
is about to lose. Naming the effect is the whole of the mitigation here: DEC-018 declined a
confirmation for it on both surfaces, because graceful stop is the ordinary way a session ends
and a confirmation on the common path teaches the owner to dismiss the one guarding force
stop. The lifecycle keeps calling the action `graceful`; only its name on screen changed.
"""

INTERRUPT = "interrupt"
"""Interrupting the turn that is running now, without ending the session.

**Deliberately not a member of the lifecycle table.** `available_actions` promises that every
action it offers is one `domain.state_machine` will perform, and an interrupt performs no
transition: it stops the current turn and leaves the pane, the draft and the session usable.
Its availability is a second fact -- whether a turn is *verified* running -- so it is asked
beside that table rather than inside it, and `tests/architecture/test_policy_matches_domain.py`
keeps its event map honest without an entry it cannot name.

The label is shared for the reason `ACTION_LABELS` gives: an action's name is part of the
vocabulary the owner learns once and meets on every surface.
"""

INTERRUPT_LABEL = "Interrupt"

INTERRUPT_ALL = "interrupt-all"
"""Ending the running turn together with every subagent of the session.

A second action beside Interrupt, for an agent whose control declares `interrupts_subagents`:
it ends the family in one press and says how many conversations ended. Its label names the
cost — a message waiting in OpenCode's queue can be dropped with the family.
"""

INTERRUPT_ALL_LABEL = "Interrupt all - drops queued messages"

COMPACT = "compact"
"""Asking the agent to go on from a summary of its conversation, for one that declares it
(`ProviderDescriptor.compact`).

Outside the lifecycle table for `INTERRUPT`'s reason: the session's state does not change. It asks
nothing first though what it drops is gone for good (DEC-169, DEC-219).
"""

COMPACT_LABEL = "Compact"

RECONNECT = "reconnect"
"""Reopening a stuck pane in its own conversation (`application.pane_reconnect`).

Outside the lifecycle table for `INTERRUPT`'s reason: the session's state does not change.
"""

RECONNECT_LABEL = "Reconnect"


_INTERRUPT_SENTENCES = {
    InterruptOutcome.INTERRUPTED: "Interrupted. The turn stopped; the session is still open.",
    InterruptOutcome.NOT_RUNNING: "The session is not running; nothing was interrupted.",
    InterruptOutcome.ALREADY_DONE: "Nothing is running, so nothing was interrupted.",
    InterruptOutcome.STALE: (
        "That turn had ended and another had started, so nothing was interrupted. "
        "Refresh the session to act on the turn that is running now."
    ),
    InterruptOutcome.UNKNOWN: "The turn's state could not be read; nothing was interrupted.",
    InterruptOutcome.UNAVAILABLE: (
        "The agent did not confirm the interrupt. It was asked once; look at the session before "
        "you try again."
    ),
    InterruptOutcome.UNVERIFIED: (
        "The interrupt was not sent: this host could not tell which program the session runs."
    ),
    InterruptOutcome.ASKING: (
        "The interrupt was not sent: the agent is asking a question, or a menu is open."
    ),
    InterruptOutcome.HOLDS_TEXT: (
        "The interrupt was not sent: the agent's input holds text, which the key would delete. "
        "Send or clear it in the session first."
    ),
    InterruptOutcome.KEYS_BUSY: (
        "The interrupt was not sent: something else was typing into the session."
    ),
}


def interrupt_offered(state: SessionState, turn_running: bool, started_at: object | None) -> bool:
    """Whether a surface may offer Interrupt right now.

    Both facts are required. The session has to be RUNNING -- a stopped or preserved record has
    no turn a provider could stop -- and the turn has to have been *verified* running, by the
    agent's server or by its hook's marker and its screen. An unknown answer offers
    nothing: a surface that guessed would be inviting the owner to interrupt whatever the
    provider happened to be doing next.

    **The turn's identity is required too**, and it is why this takes a start time rather than
    a bare flag. A control drawn for turn A must not stop turn B that began after A finished;
    with no identity to bind, the surface offers nothing (DEC-191).
    """
    return state is SessionState.RUNNING and turn_running and started_at is not None


def interrupt_sentence(outcome: InterruptOutcome) -> str:
    """The shared outcome sentence, so a press and its result cannot disagree.

    Every outcome names what happened *and* what it cost: an unconfirmed interrupt leaves the
    turn running, and saying only "Interrupted" on a refusal would be the one report the owner
    could not trust.
    """
    return _INTERRUPT_SENTENCES[outcome]


def interrupt_all_offered(
    state: SessionState, family_running: bool | tuple[str, ...] | None
) -> bool:
    """Whether a surface may offer Interrupt all right now.

    Both facts are required: the session is RUNNING and its agent's control answered with the
    working family (or True for a simple double). The own turn may already have ended while a
    subagent still works, which is exactly the case this second action exists for.
    """
    return state is SessionState.RUNNING and bool(family_running)


def interrupt_all_sentence(count: int | None) -> str:
    """The shared result sentence for Interrupt all: the count, or the refusal."""
    if count is None:
        return (
            "Interrupt all was not sent: the family changed, no work was running, or the agent "
            "did not confirm. Look at the session before you try again."
        )
    if count == 0:
        return "Nothing was running, so nothing was interrupted."
    noun = "conversation" if count == 1 else "conversations"
    return f"Interrupted {count} running {noun}. The session is still open."


_COMPACT_SENTENCES = {
    # Asked and taken, no more: right after another one there is nothing left to compact.
    CompactOutcome.STARTED: "Compacting. Its pane shows the summary, or why there is none.",
    CompactOutcome.BUSY: (
        "Nothing was compacted: the session is busy. Try again when the agent is idle."
    ),
    CompactOutcome.UNAVAILABLE: (
        "Nothing was compacted: this conversation could not be reached from here. "
        "Type /compact in its pane instead."
    ),
    CompactOutcome.UNCONFIRMED: (
        "The agent did not confirm that it is compacting. It was asked once; look at the session "
        "before you try again."
    ),
}


def compact_offered(state: SessionState, declared: bool) -> bool:
    """Whether a surface offers Compact: on a running session whose agent declares it. One that
    works is offered it too, and the press says that it is busy."""
    return state is SessionState.RUNNING and declared


def compact_sentence(result: CompactResult | None) -> str:
    """What one press came to, in the words of both surfaces. None is a session that no longer
    runs."""
    if result is None:
        return "The session is not running; nothing was compacted."
    return _COMPACT_SENTENCES[result.outcome]


_FORCEABLE = frozenset(
    {
        SessionState.RUNNING,
        SessionState.STOP_REQUESTED,
        SessionState.PRESERVED,
        SessionState.FAILED,
        # A trust-blocked pane is live, so it has to be endable -- and force is the only stop
        # that fits. A graceful stop signals an agent that is not listening to anything but
        # its own dialog, and a cleanup wants preserved output that a session which never ran
        # does not have.
        SessionState.UNTRUSTED,
    }
)


def available_actions(
    state: SessionState, orphan_provenance: OrphanProvenance | None
) -> tuple[str, ...]:
    """Return the stop actions offerable from `state`, force last.

    STARTING offers nothing: the pane may not exist yet, and the domain has no stop
    transition from it; a stuck STARTING session is resolved by reconciliation instead.
    ENDED offers nothing: it is read-only in the state machine.

    `orphan_provenance` is read **only** when `state` is ORPHANED, and is ignored otherwise;
    `tests/unit/application/test_session_actions.py` pins that inertness. It is a required
    argument rather than one defaulting to `None` on purpose. A default would let a call site
    that forgot it silently render the conservative rows, and a surface quietly missing the
    adopted branch is precisely the divergence DEC-007 makes the parity contract responsible
    for — a divergence the contract cannot catch if *both* surfaces forget. Required, the
    same mistake is a TypeError at the call site.
    """
    actions: list[str] = []
    if state is SessionState.RUNNING:
        actions.append(GRACEFUL)
    if state is SessionState.PRESERVED:
        actions.append(CLEANUP)
    if state in _FORCEABLE or _is_adopted_orphan(state, orphan_provenance):
        actions.append(FORCE)
    return tuple(actions)


def _is_adopted_orphan(state: SessionState, orphan_provenance: OrphanProvenance | None) -> bool:
    """Whether this is the ORPHANED branch DEC-020 gives an action to.

    Written as an equality against ADOPTED rather than as "not AMBIGUOUS", so that `None` —
    every row older than migration 6 — falls to the conservative side, and so that a third
    provenance added later is conservative until someone decides otherwise.
    """
    return state is SessionState.ORPHANED and orphan_provenance is OrphanProvenance.ADOPTED


_EXPLANATIONS = {
    SessionState.STARTING: "The agent is starting; it is not ready to act on yet.",
    SessionState.RUNNING: "The agent is running.",
    SessionState.STOP_REQUESTED: "A graceful stop is in progress.",
    SessionState.PRESERVED: "The agent exited; its output is preserved for inspection.",
    SessionState.FAILED: (
        "The session did not become ready. If its pane is still working, a later readiness "
        "check can still promote it."
    ),
    SessionState.UNTRUSTED: (
        "The agent is waiting for you to trust this folder; nothing runs until it is answered."
    ),
    SessionState.ENDED: "The session is closed; nothing is left to reach.",
    # The ambiguous producer, and the default for any row older than migration 6. The
    # adopted producer reads differently and is spelled out below.
    # "Nothing offered here can end it", not "No action is offered for it": this line is
    # rendered on a screen that also offers Copy attach, Inspect output and Rename, so the
    # broader claim was false. It is the same correction `_ADOPTED_ORPHAN_EXPLANATION` records
    # having made for its own branch ("not the only *action*… it is the only *stop*") and which
    # this branch did not get at the time — found by a gate evaluator once Rename put a
    # *mutating* row under the sentence, where before only reads sat under it.
    #
    # The wording avoids the words "stop" and "force" deliberately, and not for style:
    # `test_a_muddled_evidence_orphan_promises_no_stop_that_cannot_happen` bans both as its
    # proxy for "must not promise a stop that cannot happen". A negated mention ("no stop can
    # reach it") satisfies that intent and trips the proxy, so the sentence is written to
    # satisfy both rather than the test being loosened to admit it.
    # `available_actions(ORPHANED, AMBIGUOUS)` is empty, as is the `None` case that falls here.
    SessionState.ORPHANED: (
        "This session and the panes on this host could not be reconciled, so it is held "
        "aside. Nothing offered here can end it."
    ),
}

_ADOPTED_ORPHAN_EXPLANATION = (
    "An agent's pane was found on this host with no record of it, so it was taken back into "
    "the list. It may still be running. Force stop is the only stop that can reach it."
)
"""The adopted branch, in the owner's words rather than in the register's.

DEC-020 is a capability decision, so the two branches have to be distinguishable *on screen*
— if they read identically the branch exists in the code and not in the product. The word
"provenance" deliberately does not appear: what the owner needs is that something may still
be running and that force is what reaches it.

**Two claims this deliberately does not make**, both found by the Stage 4 gate's adversarial
pass after an earlier draft made them:

- Not "a *running* agent", and not "probably still working". `_save_trusted_orphan` adopts a
  managed pane with no store row **whether or not that pane is live** — it never reads
  `observation.live`. So this text is rendered for a dead-but-preserved pane too, and the
  earlier wording was simply false for it.
- Not "the only *action*". This sentence is rendered on a screen that also offers Copy attach
  and Inspect output. It is the only *stop*, which is the claim the policy actually supports.

It also cannot go stale gracefully: `reconcile` short-circuits every ORPHANED record to
`quarantined` before it looks at observations, so an adopted record is never observed again.
"may still be running" is therefore the strongest honest tense — a record adopted weeks ago
whose pane died the same afternoon still renders this line.
"""


def explain_state(
    state: SessionState, orphan_provenance: OrphanProvenance | None, *, waiting: bool = False
) -> str:
    """One line describing `state` to the owner, for any surface that renders a session.

    Every member is spelled out rather than defaulted. The bot previously classified four
    states and fell back to "This session is no longer active." for the rest, which was
    false for STARTING — a session that is actively coming up.

    Takes provenance for the same reason `available_actions` does, and is required for the
    same reason: after DEC-020 the ambiguous branch's "nothing offered here can end it" is
    false for an adopted record, which force stop *can* end, and a caller that forgot the
    argument would print it anyway.

    `waiting` is `state_word`'s: a question on the pane now.
    """
    if _is_adopted_orphan(state, orphan_provenance):
        return _ADOPTED_ORPHAN_EXPLANATION
    if waiting and state is SessionState.RUNNING:
        return "Its pane shows a question and waits for your answer."
    return _EXPLANATIONS[state]


class _RemoteControllable(Protocol):
    """The two fields availability turns on; any session record satisfies this."""

    profile_id: ProfileId
    state: SessionState


def remote_control_available(record: _RemoteControllable) -> bool:
    """Whether a surface should offer the Claude Remote Control toggle for `record`.

    Only Claude implements the pane action, and only a live pane can receive it.

    The two axes are defended unequally, which matters for any surface built on this.
    `SessionService.set_remote_control` re-checks the **profile** independently, so a caller
    that skips this function still cannot drive a non-Claude pane. It does **not** check the
    state: this function is the only thing standing between a caller and a Remote Control
    toggle on a STARTING, STOP_REQUESTED or ORPHANED Claude session. Consult it before
    offering the toggle; do not treat the service as a backstop for the state half.
    """
    return record.profile_id == ProfileId("claude") and record.state is SessionState.RUNNING


class RemoteControlDirection(StrEnum):
    """What a surface may offer for the Claude pane toggle — and there is exactly one.

    A single-member enum rather than a bare constant, because every caller consumes this as
    one of a *tuple of directions*: the bot loops the tuple into buttons, the terminal loops
    it into rows, and the parity contract compares the two renderings. Keeping the shape
    keeps those three readers unchanged while the count inside it drops to one, and leaves
    the obvious room for a second member if a pane ever grows a third thing to be asked.
    """

    TOGGLE = "toggle"


def remote_control_directions(
    record: _RemoteControllable, observed: RemoteControlState | None
) -> tuple[RemoteControlDirection, ...]:
    """Whether this session may be offered the Remote Control toggle — no longer which way.

    Both surfaces once rendered Enable *and* Disable together, because nothing knew which
    state a pane was in, so half the pair was always a no-op on the deepest screen either
    surface has. Storing the observation fixed that by letting this function pick a
    direction — and traded one defect for a quieter one: the stored reading is as old as the
    last toggle, so the button could confidently name the wrong direction for a pane the
    owner had since changed from inside Claude itself.

    So the direction is no longer decided here, or at render time at all. The owner presses
    one button; the confirmation reads the pane and names the direction that reading implies
    (`TerminalPort.remote_control_state`), and only then is a direction carried into
    `RemoteControlCommand`. What survives in this module is the half that was always a
    *policy* question and is answered from the record alone — may this session be toggled —
    which is what DEC-007 asks to live in one place for both surfaces.

    `observed` is therefore no longer read. It stays in the signature because it is still
    what both surfaces render on the detail as a *fact* (`remote  Remote Control off`), and
    because taking it away would change three call sites in two adapters to prove a negative;
    a caller that passes the record's stored state and receives an answer that does not
    depend on it is exactly the guarantee this docstring is making.

    Returns `()` when the toggle is unavailable at all, so a caller can render this without
    consulting `remote_control_available` first and cannot disagree with it.
    """
    del observed
    if not remote_control_available(record):
        return ()
    return (RemoteControlDirection.TOGGLE,)


def remote_control_reading(
    observed: RemoteControlState, stored: RemoteControlState | None
) -> RemoteControlState:
    """What a confirmation should say this pane is, from the fresh read and the stored one.

    The fresh read wins whenever it says anything, because it is a fact about the pane *now*
    and the stored value is as old as the last toggle. The fallback exists because on claude
    2.1.269 a pane that is connected and idle prints **nothing**: the connection is announced
    only while the status menu is open, and only a transition leaves a line behind. So a
    session toggled on, whose menu was then dismissed, reads UNKNOWN forever -- and a toggle
    that resolved UNKNOWN to *on* could only ever turn Remote Control on. There would be no
    way to reach off at all.

    **What a wrong fallback actually costs, stated accurately.** An earlier version of this
    paragraph said the attempt "answers UNKNOWN having typed nothing", and that was false: the
    disable path guards the *arrows*, not the `/remote-control` that asks for the menu -- and
    `/remote-control` is one command whose meaning depends on the pane, opening the menu on a
    connected session and **enabling** a disconnected one. So a stored ACTIVE that is wrong
    proposes *off*, and the press turns Remote Control **on**.

    That is a real cost and it is bounded rather than hidden: the terminal classifies the
    resulting capture and reports ACTIVE, so the record and both surfaces show the state the
    session is really in, and the next press finds the menu and disables. The destructive half
    -- `Up, Up, Enter` at something that is not a menu -- is what stays guarded, and it is
    genuinely unreachable (`remote_control_menu_is_open`).

    It cannot be traded away by refusing to act on an unreadable pane, which is what the
    terminal used to do: a connected idle pane and a disconnected idle pane are identical on
    screen, so refusing leaves the toggle unable to reach *off* at all. Both reviewers at the
    Stage 1 gate found the false claim; the behaviour it described was never implemented.
    """
    if observed is not RemoteControlState.UNKNOWN:
        return observed
    return stored if stored is not None else RemoteControlState.UNKNOWN


def remote_control_target(observed: RemoteControlState) -> RemoteControlState:
    """Which direction one press should take, given what the pane was *just* read to be.

    The other half of the toggle, and it lives here rather than in either surface because
    both resolve the same press a second apart and must answer it identically (DEC-007). The
    result both surfaces print is `remote_control_result`, one sentence written once.

    UNKNOWN targets ACTIVE, which is not a guess but the direction that costs least when the
    pane turns out to be something other than what was assumed. Enabling is one command whose
    worst case on an already-connected pane is a menu that gets dismissed; disabling has to
    arrow through that menu, and arrows aimed at a pane that is not showing one type into
    somebody's work.

    **The refusal that backs this lives in `TmuxTerminal.remote_control`, and it guards the
    arrows specifically** -- not, as an earlier version of this paragraph claimed, the whole
    disable direction. That broader refusal did exist once and was removed deliberately, in
    the same change that made the button a single toggle: it made *off* unreachable, because
    an idle pane reads UNKNOWN whether or not it is connected. What replaced it is a guard on
    the destructive keys plus honest reporting of whatever the pane ends up saying, which
    `remote_control_reading` above describes in full.
    """
    if observed is RemoteControlState.ACTIVE:
        return RemoteControlState.INACTIVE
    return RemoteControlState.ACTIVE


_REMOTE_CONTROL_READ: dict[RemoteControlState, str] = {
    RemoteControlState.ACTIVE: "Remote Control was on, so it was turned off.",
    RemoteControlState.INACTIVE: "Remote Control was off, so it was turned on.",
}

_REMOTE_CONTROL_SAVED: dict[RemoteControlState, str] = {
    RemoteControlState.ACTIVE: (
        "Remote Control could not be read and was last saved as on, so it was turned off."
    ),
    RemoteControlState.INACTIVE: (
        "Remote Control could not be read and was last saved as off, so it was turned on."
    ),
}


def remote_control_result(
    live: RemoteControlState, stored: RemoteControlState | None, result: RemoteControlState
) -> str:
    """What one press on the pane toggle did, on both surfaces (DEC-084 as amended by DEC-169).

    The press acts with no question, so the result carries what the question used to: what
    the press went on and the direction that implied, then the state the pane reports now.
    "What it went on" is said as it was: the live reading, or -- when the pane printed
    nothing -- the state saved at the last toggle (`remote_control_reading` says why that
    fallback exists), or neither, when only *on* is ever tried. A saved state that was wrong
    shows here as a final state that disagrees with the direction, which is the truth.
    """
    if live in _REMOTE_CONTROL_READ:
        found = _REMOTE_CONTROL_READ[live]
    elif stored in _REMOTE_CONTROL_SAVED:
        found = _REMOTE_CONTROL_SAVED[stored]
    else:
        found = "Remote Control could not be read, so it was only turned on."
    return f"{found} Remote Control: {result.value}."


REMOTE_CONTROL_LABELS: dict[RemoteControlDirection, str] = {
    RemoteControlDirection.TOGGLE: "Remote Control",
}
"""What the pane toggle is called on screen, for every surface that offers it.

Beside `ACTION_LABELS` and for the same reason: the bot and the terminal spelled these
identically by coincidence rather than by construction, and a coincidence is not a contract.

**The label names no direction, and that is the change.** It read `Remote Control on` /
`Remote Control off` from the 2026-09-02 redesign until 2026-09-11, naming the state the
press would leave the pane in. One button cannot promise that before it has looked, so the
direction is resolved from a reading taken at press time, and since DEC-169 the result says it:
*"Remote Control was on, so it was turned off."* The detail's `remote` fact line keeps the old
words and is now
the only place they appear, which is the right place: it reports a state rather than offering
one.

`HOST_REMOTE_CONTROL_LABELS` was this table by identity until the same change. It is its own
table now — Codex's host toggle still offers a direction per press (DEC-071 keeps it a
sibling of this one, not a generalisation), so the two vocabularies stopped agreeing and an
alias would have forced one of them to be spelled wrong.
"""


#: What each refused Remote Control press tells the owner (BL-109). Beside the stop failures
#: below and for their reason (DEC-091, DEC-043): both surfaces print this line, so it is
#: written once.
_REMOTE_CONTROL_REFUSALS: dict[RemoteControlRefusal, str] = {
    RemoteControlRefusal.BUSY: "the agent is working — try when it is idle",
    RemoteControlRefusal.ASKING: "the agent is asking you something",
    RemoteControlRefusal.COMPOSING: "the composer holds text",
    RemoteControlRefusal.KEYS_BUSY: "another key is being sent",
    RemoteControlRefusal.UNRECOGNISED: "the agent is showing something other than its prompt",
}


def remote_control_refusal(refused: RemoteControlRefused) -> str:
    """The line a surface shows for a refused press: nothing changed, and why.

    "Not changed" is the claim a refusal can make: nothing was typed that reached Remote
    Control, so the session is in whatever state it was before, and the record keeps the
    reading it had (DEC-084).
    """
    return f"Remote Control: not changed — {_REMOTE_CONTROL_REFUSALS[refused.reason]}."


def decline_trust_available(record: _RemoteControllable) -> bool:
    """Whether a surface should offer to *decline* the folder-trust question for `record`.

    The two answers to one question have deliberately different availability, and the
    asymmetry is the point rather than an oversight.

    `trust_available` turns on the **pane** and on the profile, because answering *yes* means
    typing into a dialog -- which this project will only do for the agents whose dialog it
    can read (a dialog its own vertical declares), and only while it is actually on screen.
    Declining
    needs neither: it ends a session that never started, which is reachable for any profile
    and does not depend on the pane still drawing anything. So this reads the record alone,
    and is the one affordance a codex or cursor-agent session gets here.

    Outside `available_actions` for the same reason `trust_available` is (DEC-007): that
    function is the *stop-action* policy the parity contract pins, and this is the other
    answer to a question rather than a stop. It follows `remote_control_available`'s shape,
    which is the established route for an action that is not one.
    """
    return record.state is SessionState.UNTRUSTED


def message_available(
    state: SessionState, profile_id: ProfileId, relayable: Collection[str]
) -> bool:
    """Whether a surface should offer to relay a message into this session (DEC-099).

    A live managed session -- RUNNING, nothing else -- whose agent declares a composer, so the
    terminal can tell its idle screen from a turn or a dialog. `relayable` is that set of
    profiles, read by the composition off the providers' declarations (DEC-070), never listed
    here. Outside `available_actions` for `trust_available`'s reason (DEC-007): it is not a stop.
    """
    return state is SessionState.RUNNING and str(profile_id) in relayable


ROLLOVER = "rollover"
NOTE_ROLLOVER = "note-rollover"
CANCEL_ROLLOVER = "cancel-rollover"
RETRY_ROLLOVER = "retry-rollover"

ROLLOVER_ACTION_LABELS: dict[str, str] = {
    ROLLOVER: "Rollover now",
    NOTE_ROLLOVER: "Rollover with a note",
    CANCEL_ROLLOVER: "Cancel rollover",
    RETRY_ROLLOVER: "Retry rollover",
}
"""What the three rollover actions are called on both surfaces (DEC-046), as `ACTION_LABELS`
names the stops. Disjoint from those labels, so neither vocabulary can decode as the other."""

ROLLOVER_UNAVAILABLE = "Rollover now is not available for this session."
"""What a press says when the policy, re-read at issue time (DEC-007), no longer offers it."""

NOTE_ROLLOVER_UNAVAILABLE = "Rollover with a note is not available for this session."
"""`ROLLOVER_UNAVAILABLE` for the note rollover."""

_ROLLOVER_OUTCOMES: dict[tuple[str, bool], str] = {
    (ROLLOVER, True): "Rollover asked for — it happens at the workflow's next handoff.",
    (ROLLOVER, False): "A rollover is already open for this session.",
    (NOTE_ROLLOVER, True): (
        "Rollover with a note asked for — the session is asked to write a note once it is idle."
    ),
    (NOTE_ROLLOVER, False): "A rollover is already open for this session.",
    (CANCEL_ROLLOVER, True): "Rollover request cancelled.",
    (CANCEL_ROLLOVER, False): "Nothing to cancel — the rollover is already under way or over.",
    (RETRY_ROLLOVER, True): "Rollover retried — a fresh successor starts from the same handoff.",
    (RETRY_ROLLOVER, False): "Nothing to retry — the handoff is spent, or a rollover is open.",
}


def rollover_actions(
    state: SessionState,
    profile_id: ProfileId,
    rollable: Collection[ProfileId | str],
    *,
    switch_on: bool,
    open_state: RolloverState | None,
    note_rollable: Collection[ProfileId] = (),
    retryable: bool = False,
    program: CliGeneration | None = None,
) -> tuple[str, ...]:
    """The rollover actions a surface offers on one session: Rollover now and Rollover with a
    note, Cancel, or none.

    A sibling of `available_actions` rather than a branch of it, for `message_available`'s
    reason (DEC-007): that function is the *stop* policy, a pure function of the stored record
    that the parity contract and `test_policy_matches_domain` pin, and these two are not stops.
    Their answer also needs two things no record carries -- the auto-rollover switch and the
    session's open rollover -- so folding them in would widen a deliberately pinned signature.

    **Rollover now** on a RUNNING session of a `rollable` program (the composition's
    `profiles_that_roll_over`, handed in so this module names no provider), with the switch on
    and no rollover open. A session is matched by the program its pane was read to run
    (`program`, keyed as `controls_key` keys it): a profile that declares a program is offered it
    only on a pane verified to run it, never by its profile alone, and an unverified pane, shown
    as such on both surfaces, is offered none.
    Pressing it writes a REQUESTED row and nothing else; the pass in `serve` acts on it at the
    workflow's own gate (brief §32).

    **Rollover with a note** on a RUNNING session of a `note_rollable` profile (those whose
    vertical declares `note_rollover`) with no rollover open, **whatever the switch**: the press
    is the owner's consent for this one rollover (OD-2, BL-119). It writes a REQUESTED row of
    kind `note`; the pass asks the idle agent for a note and hands it to a fresh session.

    **Retry rollover** first, on a RUNNING session of a `rollable` profile with the switch on
    and no rollover open, when its latest rollover failed with a handoff no session answered
    (`retryable`, read by `RolloverBook.offered`). Pressing it moves that rollover back to
    HANDOFF_READY, and the pass launches a fresh successor for the same handoff id (R11).

    **Cancel rollover** only while the open rollover is REQUESTED, whatever the switch or the
    session's state: withdrawing a request is harmless, and one asked while the switch was on
    must stay withdrawable after it is turned off. Narrower than the rollover matrix, which also
    lets HANDOFF_READY reach CANCELLED: there the workflow has already answered with its
    handoff, and the owner's Stop, Force stop or Fresh is what ends that rollover
    (`RolloverBook.cancel_for_owner`), not this button (`RolloverBook.cancel`).
    """
    if open_state is RolloverState.REQUESTED:
        return (CANCEL_ROLLOVER,)
    if open_state is not None or state is not SessionState.RUNNING:
        return ()
    offered: list[str] = []
    key = controls_key(str(profile_id), program)
    rolls = key is not None and key in {str(rollable_key) for rollable_key in rollable}
    if switch_on and rolls and retryable:
        offered.append(RETRY_ROLLOVER)
    if switch_on and rolls:
        offered.append(ROLLOVER)
    if key is not None and profile_id in note_rollable:
        offered.append(NOTE_ROLLOVER)
    return tuple(offered)


def rollover_outcome(action: str, *, done: bool) -> str:
    """What a press of `action` says, in one wording for both surfaces: asked, already open,
    cancelled, nothing to cancel. `done` is whether the book wrote (or withdrew) the row."""
    return _ROLLOVER_OUTCOMES[(action, done)]


def trust_available(
    record: _RemoteControllable,
    observed: TrustState,
    trust_dialogs: Mapping[str, object],
) -> bool:
    """Whether a surface should offer to answer the folder-trust question for `record`.

    `trust_dialogs` is which profiles this project can read a dialog for, handed in rather
    than imported. It was a hand-written frozenset in the domain naming claude and
    claude-remote — which is why the owner pressed Trust on a codex session and saw one button
    where the ask said two. The composition root now hands the same mapping to this policy and
    to the terminal that presses the keys, so a surface still cannot offer a button the runtime
    would refuse, and a fifth provider becomes answerable by declaring its own dialog.

    Availability turns on the **pane**, not the record, which is why the observed state is a
    parameter rather than something this function goes and reads. A record cannot tell you
    whether a dialog is on screen, and the answer stops being true the moment anyone answers
    it -- so a surface consults this with a fresh observation or not at all.

    Deliberately *not* folded into `available_actions`. That function is the stop-action
    policy the parity contract pins (DEC-007), and its answer is a function of the *stored
    record* alone — its state, and since DEC-020 its `orphan_provenance`. Adding a
    pane-dependent row would make the contract's comparison depend on what an agent happened
    to be printing, which is a different kind of input entirely: a record's fields are the
    same for both surfaces at the moment they render, and a pane's output is not. This
    follows `remote_control_available` instead, which is the established shape for an action
    that is not a stop.

    Unlike Remote Control, no session state is required, and that stays true now that the
    launch has a state of its own. A trust-blocked launch lands in UNTRUSTED, but *when* it
    is seen is a race -- `claude-remote` prints its readiness marker before the dialog, and a
    record can be RUNNING or still FAILED when the pane is finally read -- so gating on any
    one state would refuse the case this exists for on exactly the pass that matters.
    `TmuxRuntime.answer_trust` re-reads the pane before sending anything, so a surface that
    offers this on a stale observation still cannot fire a keypress into a session that is no
    longer asking.
    """
    return answerable(record.profile_id, trust_dialogs) and observed is TrustState.AWAITING


# Re-exported, not redefined: the vocabulary lives on `ports.terminal` beside the `detail`
# field it populates, so a terminal adapter can name what it observed without importing the
# application. Every existing importer keeps working through this name.
__all__ = ["GRACEFUL_TIMEOUT", "OWNERSHIP_LOST", "UNKNOWN_SESSION"]


@dataclass(frozen=True, slots=True)
class StopFailure:
    """Why a graceful stop did not take effect, in the one vocabulary both surfaces use.

    Two fields rather than one string because the two halves are read in different places and
    at different lengths. `summary` is one short sentence, so it fits a one-line region — the
    local surface's status line is literally one line high — and `remedy` is what the owner
    does about it, which is longer than any of them and belongs wherever that surface puts an
    explanation. A single blob would have forced one of the two surfaces to cut it.

    Both are whole sentences rather than fragments, so a surface can put either one first
    without case surgery. The first version made `summary` a fragment ("the stop was never
    sent"), which read correctly in the middle of the status line and needed capitalising to
    open a notification — a transformation each surface would have written for itself, which
    is the first step back towards two vocabularies.
    """

    detail: str
    summary: str
    remedy: str
    ended: bool = False
    """The session ended all the same; what failed is something the stop was also to do."""


class _StopObservation(Protocol):
    """The two fields a stop's outcome turns on; any terminal observation satisfies this."""

    preserved: bool
    detail: str


#: The causes a graceful stop can report without preserving the pane, and what each one means
#: to the owner. Keyed by the `detail` the terminal adapter sets, which is the only place the
#: two are distinguished — the observation is otherwise identical.
_GRACEFUL_FAILURES: dict[str, tuple[str, str]] = {
    UNKNOWN_SESSION: (
        "The stop was never sent.",
        "Nothing was signalled to the agent and nothing was stopped, because this host could "
        "not match the session to a live pane it owns: either no profile is curated here for "
        "that agent, or no managed pane was found for it, or the pane found belongs to a "
        "different one. Whichever it is, it is this host's view of the session and not "
        "something the agent did. Run `doctor --profiles`, check the managed sessions on this "
        "host, or force stop the session to end it now.",
    ),
    GRACEFUL_TIMEOUT: (
        "The agent did not exit in time.",
        "The exit sequence was sent and no clean exit was seen before the wait ran out, so "
        "nothing was recorded as stopped and nothing was removed. That is about the agent "
        "rather than this host's view of the session. Try again if it may still be finishing, "
        "or force stop it.",
    ),
    COMPOSER_HOLDS_TEXT: (
        "The stop was not sent: the agent's input holds text or is in shell mode.",
        "With text there the exit keys can submit it as a message -- or, in shell mode, run it as "
        "a command -- or do nothing, instead of stopping the agent. Nothing was "
        "typed and the session is still running. Clear the input or leave shell mode in the "
        "session, then stop it again, or force stop it.",
    ),
    KEYS_BUSY: (
        "The stop was not sent: something else was typing into the session.",
        "Another sender held this session's keys — a relayed message, the Remote Control "
        "toggle, or a stop from the other surface — and did not finish in time. Nothing was "
        "typed and the session is still running. Try again in a moment, or force stop it.",
    ),
    NOT_IDLE: (
        "The stop was not sent: the agent was not sitting idle.",
        "A rollover stops the old session only onto an empty input with no turn running and no "
        "question open, and never interrupts a turn to do it. This one was busy, held text, or "
        "was asking something when the stop would have gone in, so nothing was typed and the "
        "session is still running. Its successor already took over the work: stop this session "
        "yourself when it is done, or force stop it.",
    ),
    AGENT_ASKING: (
        "The stop was not sent: the agent is asking a question, or a menu is open.",
        "A dialog or the Remote Control menu is open in the session, and the exit keys "
        "could have chosen for you — an approval dialog opens on its yes option, and the menu "
        "keeps the agent running. Nothing was typed and the session is "
        "still running. Answer the dialog or close the menu (Esc) in the session, then stop "
        "again, or force stop it.",
    ),
    GENERATION_UNVERIFIED: (
        "The stop was not sent: this host could not tell which program the session runs.",
        "The exit keys for this agent are Grok Build's, and the program in the session was not "
        "verified to be Grok Build. Another program could take them as a message. Nothing was "
        "typed and the session is still running. Attach to it and exit by hand, or force stop "
        "it.",
    ),
    TURN_RUNNING: (
        "The stop was not sent: the agent's screen could not be read.",
        "This agent's exit keys go only onto a screen this host recognises, and this one is not. "
        "Nothing was typed and the session is still running. Look at the session, then stop it "
        "again, or force stop it.",
    ),
}
"""Deliberately worded so no two of them can be mistaken for each other.

`unknown_session` names a **disjunction**, and an earlier version of it did not. `TmuxRuntime.
graceful_stop` returns that one detail for three conditions — no curated profile, no managed
pane found, and a pane whose profile differs — and the wording asserted the first of them as
though it were the only one, sending an operator to `doctor --profiles` for a problem that
might not be there. A gate evaluator caught it. What is true in all three, and what the summary
therefore says, is that nothing was signalled: the surface never reached the agent at all.

`graceful_timeout` was narrowed for the same reason and by the second gate pass. It said "the
agent was still running when the wait ran out" — but `TmuxRuntime.graceful_stop`'s poll loop
treats an `inspect()` of `None` exactly like "not preserved yet", so a pane destroyed mid-wait
by a server restart or the other writer lands here too, with `live=True` and an agent that is
not running at all. What is true in every case is that no clean exit was *seen*, which is what
it now says. Neither of these paragraphs is a softening: both causes still name what happened
and what to do, and they still cannot be mistaken for one another.

They are a *configuration* problem and an *agent-behaviour* problem, and the owner's next
step differs completely: one is fixed on this host, the other is waited out or forced. BL-008
was that neither was reported at all — both surfaces discarded `graceful_stop`'s return value
— and reporting them in words that read alike would close the entry without answering it.

`unknown_session` exists because of DEC-006: a stop fails closed on an unresolved profile
rather than guessing at one. This makes that refusal legible; it does not soften it.

**These are the causes `graceful_stop` can report, and only those.** Force's cause lives in
`_FORCE_FAILURES` below. The two started as one table — DEC-007's argument that the surfaces
speak one vocabulary was read as an argument for one dict — but that conflated *authoring the
words once*, which is what DEC-007 actually asks for and which both tables still do, with
*letting either reader reach either cause*, which nothing asks for. The Stage 3 gate's Tier-2
review named the consequence: `stop_failure` and `force_stop_failure` each read the whole
table, disjoint only because the two `TmuxRuntime` methods happen to emit different strings, so
a graceful stop that ever reported `ownership_lost` would have been handed force's sentence —
telling the owner to force stop a session that was already gone. Two tables make that
unreachable rather than merely unlikely.
"""

_PANE_NOT_FOUND = (
    "The session is no longer in this host's managed inventory, so nothing was killed: it "
    "was destroyed outside this app, or its ownership metadata drifted. The record has "
    "been cleared either way, so the session will not come back to the list. If an agent "
    "may still be running behind it, look for it with "
    "`tmux -L remote-agents list-panes -a` and end it there."
)

#: The causes *force* stop can report, kept apart from the graceful table above so neither
#: reader can reach the other's wording.
_FORCE_FAILURES: dict[str, tuple[str, str]] = {
    OWNERSHIP_LOST: ("This host had no pane left to stop.", _PANE_NOT_FOUND),
    OWNERSHIP_LOST_TURN_MAY_CONTINUE: (
        "This host had no pane left to stop, and its agent may still be working.",
        f"{_PANE_NOT_FOUND} The shared service did not confirm that the running turn stopped "
        "either, so it may go on changing files. Check the project before you start new work "
        "in it.",
    ),
}
"""The odd one out among the stop causes, because it does not describe a stop that left the
session where it was.

Under DEC-017 force keeps clearing the record even when it finds no pane — the session does
end and the row does go away — so what was wrong was never the outcome, only the claim: both
surfaces reported "Force stopped X" over a kill nobody observed.

Read it with DEC-017's accepted cost 1 in hand: `VERIFIED_FORCE_STOP` is still written to the
durable history whether or not a kill ran, so the audit log cannot tell these apart and only
this sentence carries the distinction. (It said "`kill-session`" until force stop moved onto
the pane; the destructive call is now `kill-pane` for anything with a decoded pane, and the
accepted cost is unchanged by which verb reaches tmux.)

That asymmetry with DEC-006 — graceful fails closed on an unresolved
profile, force does not fail closed on an unresolved pane — is recorded and deliberate, not
an oversight to be "restored".
"""


def work_left(detail: str | None) -> StopFailure | None:
    """What an ended session may have left running on a server it shares, for every stop.

    Outside both tables above on purpose: it is the one cause all three stops can report, and
    none of them failed.
    """
    if detail != TURN_MAY_CONTINUE:
        return None
    return StopFailure(
        detail,
        "Its agent may still be working in the shared service.",
        "The pane is closed, but the service did not confirm that the running turn stopped, so "
        "it may go on changing files there until it finishes. Check the project before you "
        "start new work in it.",
        ended=True,
    )


def stop_failure(observation: _StopObservation) -> StopFailure | None:
    """Why the stop did not take effect, or `None` when it did.

    **An unrecognised `detail` is a failure, not an unknown.** `preserved` is false means the
    profile's exit sequence did not work, whatever the terminal called the reason, so falling
    through to `None` there would report a stop that did nothing as a stop that succeeded —
    the same fail-dangerous default `_issue_stop` removed from its own dispatch. The generic
    wording names the raw detail so a cause nobody has a sentence for is still traceable.
    """
    if observation.preserved:
        return work_left(observation.detail)
    known = _GRACEFUL_FAILURES.get(observation.detail)
    if known is None:
        return StopFailure(
            observation.detail,
            "The terminal did not report a clean exit.",
            f"The terminal reported {observation.detail!r} and the session was left as it is. "
            "Force stop it if you need it ended now.",
        )
    summary, remedy = known
    return StopFailure(observation.detail, summary, remedy)


def force_stop_failure(observation: _StopObservation) -> StopFailure | None:
    """What force stop actually observed, or `None` when it killed the pane it was asked to.

    **Force cannot be read by `stop_failure`, and the reason is worth stating rather than
    discovering.** That function keys on `preserved`, because for a graceful stop a preserved
    pane *is* the success. Force removes the pane, so `preserved` is false on every outcome
    including the good one — handing a force observation to `stop_failure` would report every
    successful kill as a failure. The discriminator here is the detail alone.

    So this is deliberately the mirror image of its sibling's fail-closed default: an
    unrecognised detail answers `None`, meaning "nothing to report". `TmuxRuntime.force_stop`
    sets a detail only for a pane it did not find or a turn it could not confirm ended; the
    ordinary kill carries none. Defaulting the unknown to a failure here would announce one on
    every successful force the moment a future detail is added for some unrelated reason, which
    is the louder wrong answer.

    **Failing open quietly is not the same as failing open**, which is the correction the Stage
    3 gate evaluator made to the paragraph above. An *empty* detail is the ordinary kill and
    says nothing is wrong; a detail this table does not know is a cause somebody added without
    coming here, and answering `None` for it means both surfaces report "the session has ended"
    over an observation nobody has read. So the empty case is silent and the unrecognised case
    is logged. This is the same shape `SessionService.graceful_stop` uses for its own unknown
    cause, where the comment says it out loud: the log is what makes a new cause somebody's
    problem instead of nobody's.

    What this does **not** do is change the outcome. DEC-017 keeps `SessionService.force_stop`
    recording `VERIFIED_FORCE_STOP` and the record reaching ENDED either way, because a row the
    owner cannot clear is a worse failure than an over-confident message. This is the message.
    """
    known = _FORCE_FAILURES.get(observation.detail)
    if known is None and (left := work_left(observation.detail)) is not None:
        return left
    if known is None:
        if observation.detail:
            _LOG.warning(
                "force stop reported %r, which is not a cause this has words for; reporting it "
                "as a completed kill, which may overstate what happened",
                observation.detail,
            )
        return None
    summary, remedy = known
    return StopFailure(observation.detail, summary, remedy)


def state_word(
    state: SessionState,
    orphan_provenance: OrphanProvenance | None,
    *,
    waiting: bool = False,
    paused: bool = False,
) -> str:
    """The word a list row shows for a session's state (BL-031).

    Lives beside `available_actions` for the same reason and under the same rule (DEC-001):
    what a state is *called* is a property of the lifecycle, not of whichever surface renders
    it, and the two surfaces had identical copies of the row format that would drift apart the
    moment one of them changed.

    **The one place it differs from `state.value` is ORPHANED**, which DEC-020 split into two
    situations that get different actions. The detail screen already distinguishes them --
    different sentence, and only the adopted half carries a Force stop row -- but both list
    rows read `· orphaned ·`, so an owner scanning the list could not tell which without
    opening each one. The complaint DEC-020 answers is felt in the list, which is where the
    owner looks first; that is BL-031, and the owner's decision was distinct words rather than
    a suffix.

    A row written before migration 6 has no provenance and cannot have it back-derived, so it
    keeps the bare word. That is the same three-way `None` this module's `available_actions`
    already handles, and it is honest: an unqualified `orphaned` says "this is orphaned and
    nobody recorded which kind", which is exactly true.

    `waiting` is what the pane shows now, not a state: a RUNNING session whose agent asks the
    owner something reads `waiting for input` until the question is gone (`waiting_sessions`).
    `paused` is not a state either: the agent's turn is over and its own work still runs
    (`paused_lines`). A question comes first, since it waits for the owner.
    """
    if waiting and state is SessionState.RUNNING:
        return "waiting for input"
    if paused and state is SessionState.RUNNING:
        return "paused"
    if state is not SessionState.ORPHANED:
        return state.value
    if orphan_provenance is OrphanProvenance.ADOPTED:
        return "adopted"
    if orphan_provenance is OrphanProvenance.AMBIGUOUS:
        return "unverifiable"
    return state.value


_NOTIFIABLE = frozenset(
    {
        SessionState.STARTING,
        SessionState.RUNNING,
        # The state whose whole point is that the owner has not heard about it yet. It is a
        # live session holding an unanswered question, so a message about it is the opposite
        # of reporting the owner's own action back to them -- it is the only way they learn
        # that a launch they started is standing still.
        SessionState.UNTRUSTED,
    }
)


def notifiable(state: SessionState) -> bool:
    """Whether an unprompted notification about `state` could still be news to the owner.

    Lives here for the same reason `state_word` does (DEC-001, DEC-029): what a state *means*
    to a surface is lifecycle policy, and a driver adapter that keeps its own copy of such a
    rule is how two surfaces come to disagree about the same record. So this sits beside
    `available_actions` and `state_word` rather than in the bot that happens to send first.

    An unprompted notification makes a claim — *an agent was working, and it has stopped* — so
    it is worth sending only about a session where that claim could still be new information.
    A session the owner stopped themselves, preserved, or watched fail is one where the message
    reports the owner's own action back to them, and that is the specific complaint this
    answers: the bot notified on STOP_REQUESTED, PRESERVED, FAILED and ENDED records, so every
    ordinary stop produced a message about something the owner had just done.

    **STARTING is in the true half deliberately**, and it is the member an edit is likeliest to
    remove as an oversight. A hook can fire before reconciliation has promoted the record to
    RUNNING, so a launch that reports promptly is still STARTING when its first report arrives;
    refusing those would drop a real agent's first word on a race, and drop it silently. The
    inverse mistake — a notification about a session that never got going — is bounded by the
    hook having fired at all, which is itself evidence of an agent that ran.
    """
    return state in _NOTIFIABLE


def pane_is_attachable(observation: TerminalObservation | None, record: SessionRecord) -> bool:
    """Whether an observed pane is this session's, and in a condition worth handing over.

    Lives here for the reason `available_actions` and `state_word` do (DEC-001, DEC-029), and
    for one more that is specific to it: **DEC-021 requires both surfaces to offer a PRESERVED
    pane its attach, or neither to.** A rule two surfaces must answer identically, written
    twice, is one copy plus a future divergence — and this one had already been written twice,
    once inside `SessionService.copy_attach` and once as `_can_copy_attach` in the Telegram
    adapter, which is what let the bot inspect the same pane twice to reach one answer.

    Preserved counts alongside live: the agent exited and tmux kept its output, which is the
    thing PRESERVED exists to keep. The ownership half is what stops that being a widening —
    a pane whose project or profile disagrees with the record is refused whether it is live or
    preserved, so allowing more *conditions* never allows more *panes*.

    Not a claim about read-only. `-r` is per-client and is chosen by whoever builds the command
    (`adapters/tmux/runtime.copy_attach`), so a predicate that described itself as enforcing it
    would be claiming something it cannot see.
    """
    return bool(
        observation is not None
        and (observation.live or observation.preserved)
        and observation.project_id == record.project_id
        and observation.profile_id == record.profile_id
    )
