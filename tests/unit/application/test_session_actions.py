"""The one authority over which lifecycle actions a session offers."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from remote_agents.application.session_actions import (
    _FORCE_FAILURES,
    _GRACEFUL_FAILURES,
    ACTION_LABELS,
    CANCEL_ROLLOVER,
    GRACEFUL_TIMEOUT,
    INTERRUPT_ALL,
    INTERRUPT_ALL_LABEL,
    NOTE_ROLLOVER,
    OWNERSHIP_LOST,
    OWNERSHIP_LOST_TURN_MAY_CONTINUE,
    RETRY_ROLLOVER,
    ROLLOVER,
    ROLLOVER_ACTION_LABELS,
    StopFailure,
    available_actions,
    compact_offered,
    compact_sentence,
    decline_trust_available,
    force_stop_failure,
    interrupt_all_offered,
    interrupt_all_sentence,
    notifiable,
    rollover_actions,
    rollover_outcome,
    stop_failure,
)
from remote_agents.domain.models import OrphanProvenance, ProfileId, SessionState
from remote_agents.domain.rollover import RolloverState
from remote_agents.ports.session_compact import CompactOutcome, CompactResult

# Enumerated reflectively so a state added to the enum later fails here until it is
# classified, rather than silently inheriting whatever the last branch returned.
#
# Keyed on the *conservative* provenance. Every state but ORPHANED ignores the second
# argument entirely, and ORPHANED's adopted branch is the one exception, pinned separately
# below rather than folded in here — a single table keyed on both axes would have six rows
# that exist only to say "provenance changed nothing".
EXPECTED: dict[SessionState, tuple[str, ...]] = {
    SessionState.STARTING: (),
    SessionState.RUNNING: ("graceful", "force"),
    SessionState.STOP_REQUESTED: ("force",),
    SessionState.PRESERVED: ("cleanup", "force"),
    SessionState.FAILED: ("force",),
    # Force and nothing else. A trust-blocked pane is live, so it must be endable -- but a
    # graceful stop signals an agent that is not listening, and there is no preserved output
    # to clean up because nothing ran.
    SessionState.UNTRUSTED: ("force",),
    SessionState.ENDED: (),
    # The ambiguous branch, and the branch every row written before migration 6 falls to.
    # The evidence supports no action, so none is offered (DEC-020).
    SessionState.ORPHANED: (),
}

CONSERVATIVE = (None, OrphanProvenance.AMBIGUOUS)
"""The two provenances that must render identically: unknown, and known-to-be-ambiguous."""


def test_every_state_is_classified() -> None:
    assert set(EXPECTED) == set(SessionState)


@pytest.mark.parametrize("provenance", CONSERVATIVE)
@pytest.mark.parametrize("state", list(SessionState))
def test_available_actions_for_every_state(
    state: SessionState, provenance: OrphanProvenance | None
) -> None:
    assert available_actions(state, provenance) == EXPECTED[state]


@pytest.mark.parametrize("state", list(SessionState))
def test_only_known_actions_are_ever_offered(state: SessionState) -> None:
    for provenance in (None, *OrphanProvenance):
        assert set(available_actions(state, provenance)) <= {"graceful", "cleanup", "force"}


@pytest.mark.parametrize("state", list(SessionState))
def test_graceful_only_from_running(state: SessionState) -> None:
    assert ("graceful" in available_actions(state, None)) is (state is SessionState.RUNNING)


@pytest.mark.parametrize("state", list(SessionState))
def test_cleanup_only_from_preserved(state: SessionState) -> None:
    assert ("cleanup" in available_actions(state, None)) is (state is SessionState.PRESERVED)


@pytest.mark.parametrize("state", list(SessionState))
def test_force_reconciles_the_two_prior_copies(state: SessionState) -> None:
    """The token issuer's set wins over the list builder's force-from-everything.

    ORPHANED is no longer decided by state alone — DEC-020 splits it — so this pins the four
    states whose answer provenance never touches, and the ORPHANED pair is pinned below.
    """
    forceable = {
        SessionState.RUNNING,
        SessionState.STOP_REQUESTED,
        SessionState.PRESERVED,
        SessionState.FAILED,
        # UNTRUSTED joins them: its pane is live, so a stop must be able to reach it, and
        # force is the only one of the three that fits a session which never ran.
        SessionState.UNTRUSTED,
    }
    assert ("force" in available_actions(state, None)) is (state in forceable)


# DEC-020 — ORPHANED is two situations ----------------------------------------------------


def test_an_adopted_orphan_offers_force_and_only_force() -> None:
    """The live agent the database lost. Force is the action its pane actually supports.

    Only force: graceful needs a managed pane this app can address by its own record, and
    cleanup is about a *preserved* pane's retained output. An adopted record has neither.
    """
    assert available_actions(SessionState.ORPHANED, OrphanProvenance.ADOPTED) == ("force",)


@pytest.mark.parametrize("provenance", CONSERVATIVE)
def test_a_muddled_evidence_orphan_still_offers_nothing(
    provenance: OrphanProvenance | None,
) -> None:
    """The half of DEC-020 that is a refusal, and the half a later edit is likeliest to lose.

    A row that predates migration 6 reads `None`, and it must render exactly as a known
    ambiguous one does — otherwise the migration's conservative default would be a different
    product experience from the branch it was chosen to imitate.
    """
    assert available_actions(SessionState.ORPHANED, provenance) == ()


@pytest.mark.parametrize(
    "state", [state for state in SessionState if state is not SessionState.ORPHANED]
)
def test_provenance_changes_nothing_for_any_state_but_orphaned(state: SessionState) -> None:
    """The new parameter is inert everywhere else, so a caller passing it cannot skew a row.

    Worth pinning because the argument is now threaded through seven call sites: if it ever
    started mattering for, say, PRESERVED, a surface that passes it and one that does not
    would silently disagree — the DEC-007 divergence the parity contract exists to catch.
    """
    answers = {available_actions(state, provenance) for provenance in (None, *OrphanProvenance)}

    assert len(answers) == 1


def test_a_starting_session_offers_nothing() -> None:
    assert available_actions(SessionState.STARTING, None) == ()


def test_an_ended_session_offers_nothing() -> None:
    assert available_actions(SessionState.ENDED, None) == ()


def test_ordering_is_stable_and_puts_force_last() -> None:
    """Force is the destructive option; it never leads a menu."""
    for state in SessionState:
        for provenance in (None, *OrphanProvenance):
            actions = available_actions(state, provenance)
            if "force" in actions:
                assert actions[-1] == "force"


# `stop_failure` — the shared vocabulary both surfaces render -----------------------------
#
# Tested here rather than only through the two adapters, which is where its whole coverage
# lived until a gate review said so. `tests/contract/test_stop_result_parity.py` proves the
# surfaces agree and parametrizes over the two *known* causes, so the decision this function
# actually makes — is this a failure at all — and its fallback for a cause nobody has words
# for were exercised nowhere in the tree.


@dataclass(frozen=True, slots=True)
class _Observation:
    """The two fields `stop_failure` reads. Any `TerminalObservation` satisfies this."""

    preserved: bool
    detail: str = ""


def test_a_preserved_stop_is_not_a_failure() -> None:
    """`preserved` is the whole test for success, and it is the one that must not drift.

    A surface that reported every stop as suspect would be worse than one that reported none:
    the owner would learn to ignore it, which is where BL-008 started.
    """
    assert stop_failure(_Observation(preserved=True)) is None
    assert stop_failure(_Observation(preserved=True, detail=GRACEFUL_TIMEOUT)) is None, (
        "a stale detail on a preserved observation must not manufacture a failure"
    )


@pytest.mark.parametrize("detail", sorted(_GRACEFUL_FAILURES))
def test_each_known_cause_gets_its_own_words(detail: str) -> None:
    failure = stop_failure(_Observation(preserved=False, detail=detail))
    assert failure is not None
    assert failure.detail == detail
    assert failure.summary and failure.remedy


def test_no_two_known_causes_share_wording() -> None:
    """The requirement is that they cannot be mistaken for each other, at the source.

    The contract test asserts this of the *rendered* surfaces, which is where it matters; this
    asserts it of the vocabulary itself, so a convergence is caught before either surface has
    a chance to render it identically.

    Enumerated over the whole table rather than over the pair it was written for. When
    `ownership_lost` joined it for BL-026 this test still compared exactly two causes and would
    have kept passing had the third been written in the second's words — a pairwise assertion
    over a growing table only ever checks the pair somebody remembered to name.
    """
    graceful = [
        stop_failure(_Observation(preserved=False, detail=cause)) for cause in _GRACEFUL_FAILURES
    ]
    forced = [
        force_stop_failure(_Observation(preserved=False, detail=cause)) for cause in _FORCE_FAILURES
    ]
    failures = [failure for failure in graceful + forced if failure is not None]
    assert len(failures) == len(_GRACEFUL_FAILURES) + len(_FORCE_FAILURES), (
        "a cause stopped being recognised by its own reader"
    )

    summaries = {failure.summary for failure in failures}
    remedies = {failure.remedy for failure in failures}
    assert len(summaries) == len(failures), f"two causes share a summary: {summaries}"
    assert len(remedies) == len(failures), f"two causes share a remedy: {remedies}"


def test_neither_reader_can_reach_the_other_s_causes() -> None:
    """The disjointness the two readers depend on, enforced rather than assumed.

    Both used to read one table, so they were disjoint only because `TmuxRuntime.graceful_stop`
    and `TmuxRuntime.force_stop` happen to emit different strings. A graceful stop that ever
    reported `ownership_lost` would have been handed force's sentence — "the record has been
    cleared... look for it with tmux" — over a session that is still sitting in the list. Found
    by the Stage 3 gate's Tier-2 review, which noted nothing typed or tested the partition.

    Asserted over the tables rather than over a sample of details, so a fourth cause added to
    either one cannot land in both without failing here.
    """
    assert not _GRACEFUL_FAILURES.keys() & _FORCE_FAILURES.keys(), (
        "a cause is reachable through both readers, so one of them can render wording written "
        "for the other action"
    )
    for cause in _FORCE_FAILURES:
        assert stop_failure(_Observation(preserved=False, detail=cause)) == StopFailure(
            cause,
            "The terminal did not report a clean exit.",
            f"The terminal reported {cause!r} and the session was left as it is. "
            "Force stop it if you need it ended now.",
        ), "graceful's reader recognised a force cause instead of falling back"
    for cause in _GRACEFUL_FAILURES:
        assert force_stop_failure(_Observation(preserved=False, detail=cause)) is None, (
            "force's reader recognised a graceful cause"
        )


def test_force_reads_the_detail_because_every_force_leaves_preserved_false() -> None:
    """`stop_failure` cannot read a force, and this is the line that says so out loud.

    Force removes the pane, so `preserved` is false on the successful outcome too — the field
    `stop_failure` keys on carries no signal here. Handing it a force observation would report
    every completed kill as a failure, which is why BL-026's fix is a second reader rather than
    a second caller of the first.
    """
    killed = _Observation(preserved=False)
    found_nothing = _Observation(preserved=False, detail=OWNERSHIP_LOST)

    assert force_stop_failure(killed) is None, "a completed force stop has nothing to report"
    assert stop_failure(killed) is not None, (
        "the sibling still reads the same observation as a failure — which is exactly why "
        "force must not be routed through it"
    )

    lost = force_stop_failure(found_nothing)
    assert lost is not None
    assert lost.detail == OWNERSHIP_LOST
    assert lost.summary and lost.remedy


def test_an_unrecognised_force_detail_is_reported_to_the_log_but_a_clean_kill_is_not(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failing open quietly is not the same as failing open. Found by the Stage 3 evaluator.

    An empty detail is the ordinary kill and must stay silent — logging there would warn on
    every successful force. A detail this table does not know is a cause somebody added without
    coming here, and answering `None` for it makes both surfaces report "the session has ended"
    over an observation nobody has read. On the one path that kills, that is worth a line in
    the log; the alternative is that the defect BL-026 closed returns silently.
    """
    with caplog.at_level(logging.WARNING):
        assert force_stop_failure(_Observation(preserved=False, detail="")) is None
    assert not caplog.records, "a completed force stop must not warn"

    with caplog.at_level(logging.WARNING):
        assert force_stop_failure(_Observation(preserved=False, detail="something_new")) is None
    assert "something_new" in caplog.text, (
        "a cause nobody has words for was reported as a completed kill with nothing said"
    )


def test_an_unrecognised_detail_is_not_a_force_failure() -> None:
    """The mirror image of the sibling's fail-closed default, and deliberately so.

    `stop_failure` treats an unknown detail as a failure because `preserved` false already
    established that the exit sequence did not work. Nothing establishes that here: force sets
    a detail only when it found no pane, and the ordinary kill carries none. Defaulting the
    unknown to a failure would announce one on every successful force the moment some unrelated
    detail is added.
    """
    assert force_stop_failure(_Observation(preserved=False, detail="something_new")) is None


@pytest.mark.parametrize("detail", ["", "something_new"])
def test_an_unrecognised_cause_is_still_a_failure(detail: str) -> None:
    """The fail-dangerous default, closed — and the branch nothing else in the tree reaches.

    `preserved` false means the exit sequence did not work whatever the terminal called the
    reason. Answering `None` here would report a stop that did nothing as a stop that
    succeeded, which is the defect in `_issue_stop`'s old trailing `else` written one layer up.
    """
    failure = stop_failure(_Observation(preserved=False, detail=detail))
    assert failure is not None
    assert failure.detail == detail
    assert repr(detail) in failure.remedy, (
        "a cause nobody has a sentence for must still name itself, or it cannot be traced"
    )


def test_the_fallback_does_not_stutter_when_a_surface_prefixes_it() -> None:
    """The TUI renders `f"{label} did not take effect. {summary}"`, so the summary cannot.

    A gate evaluator read the composed line: "Stop and close did not take effect. The stop did
    not take effect." Pinned here rather than in the surface, because the surface is only the
    place it was noticed — the constraint belongs to whoever writes the summary.
    """
    failure = stop_failure(_Observation(preserved=False, detail="something_new"))
    assert failure is not None
    assert "did not take effect" not in failure.summary


# `notifiable` — which sessions an unprompted notification can still be news about ---------


@pytest.mark.parametrize("state", list(SessionState))
def test_notifiable_answers_for_every_state_and_only_a_working_one_is_news(
    state: SessionState,
) -> None:
    """The predicate is total, and exactly the two working states answer True.

    Parametrized over the enum rather than over a hand-written list of states, for the reason
    `EXPECTED` is: a state added later must fail here until somebody decides what a
    notification about it would claim, instead of silently inheriting a `False` nobody chose.

    STARTING is in the True half deliberately and is the half an edit is likeliest to lose —
    it looks like the not-working-yet state, and dropping it would discard a real agent's
    first report whenever its hook beats reconciliation to the record.

    UNTRUSTED is the third, and it is the clearest case of all: a message about it is not
    reporting the owner's own action back to them, it is the only way they learn that a
    launch they started is standing still waiting for them.
    """
    expected = state in {
        SessionState.STARTING,
        SessionState.RUNNING,
        SessionState.UNTRUSTED,
    }

    assert notifiable(state) is expected


@pytest.mark.parametrize(
    "state",
    [
        SessionState.STOP_REQUESTED,
        SessionState.PRESERVED,
        SessionState.FAILED,
        SessionState.ENDED,
        SessionState.ORPHANED,
    ],
)
def test_a_session_the_owner_has_already_dealt_with_is_never_notified_about(
    state: SessionState,
) -> None:
    """The complaint that produced the predicate, pinned as its own assertion.

    Each of these is a session whose stopping the owner either did themselves or has already
    watched, so a notification announcing it tells them their own action back. Named
    separately from the total test above so a regression here reads as the product defect it
    is rather than as a table that stopped matching.
    """
    assert notifiable(state) is False


@pytest.mark.parametrize("state", list(SessionState))
def test_declining_trust_is_offered_for_exactly_one_state(state: SessionState) -> None:
    """Kept outside `available_actions` for the reason `trust_available` is (DEC-007).

    The parity contract compares stop-action sets, and this is not a stop action -- it is the
    other answer to a question. Folding it in would make the contract's comparison depend on
    something that is not a stop, which is the coupling `trust_available`'s own comment
    declines.
    """
    record = SimpleNamespace(profile_id=ProfileId("claude"), state=state)

    assert decline_trust_available(record) is (state is SessionState.UNTRUSTED)


def test_declining_trust_is_offered_without_consulting_the_profile_at_all() -> None:
    """The row that does not depend on being able to read a screen, whichever agent it is.

    Answering *yes* means typing into the agent's dialog, so it is offered only where a
    vertical declares one. Answering *no* ends a session that never started, which needs no
    screen — so the two halves of one question keep different availability, and this half
    consults nothing but the state. That asymmetry is unchanged by the widening: what changed
    is only which agents the *other* half reaches.
    """
    # codex and cursor-agent, which both declare a dialog now, so this asserts the half that
    # does not care. `opencode` declares no readiness blocker, so nothing can put one of its
    # sessions in UNTRUSTED -- asserting the affordance for it would be asserting a
    # combination that cannot arise.
    for profile in ("codex", "cursor-agent"):
        record = SimpleNamespace(profile_id=ProfileId(profile), state=SessionState.UNTRUSTED)

        assert decline_trust_available(record)


# --- the Send message action (DEC-099) --------------------------------------------------------


@pytest.mark.parametrize("state", list(SessionState))
def test_a_message_can_be_sent_only_to_a_running_session_whose_agent_declares_a_composer(
    state: SessionState,
) -> None:
    from remote_agents.application.session_actions import message_available

    relayable = frozenset({"claude"})

    assert message_available(state, ProfileId("claude"), relayable) is (
        state is SessionState.RUNNING
    )
    assert message_available(state, ProfileId("mystery-agent"), relayable) is False


def _graceful_stop_details() -> set[str]:
    """Every `detail=` the terminal's `graceful_stop` can return, read from its source."""
    import ast
    from pathlib import Path

    from remote_agents.ports import terminal

    runtime = Path(__file__).resolve().parents[3] / "src/remote_agents/adapters/tmux/runtime.py"
    tree = ast.parse(runtime.read_text(encoding="utf-8"))
    method = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "graceful_stop"
    )
    # Every port constant named anywhere in a `detail=` value, so a conditional detail
    # (`AGENT_ASKING if asking else COMPOSER_HOLDS_TEXT`) yields both of its answers.
    names = {
        name.id
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        for keyword in node.keywords
        if keyword.arg == "detail"
        for name in ast.walk(keyword.value)
        if isinstance(name, ast.Name) and hasattr(terminal, name.id)
    }
    return {getattr(terminal, name) for name in names}


def test_every_detail_a_graceful_stop_can_return_has_its_own_words() -> None:
    """Swept from `graceful_stop`'s returns, so a new refusal cannot fall to the generic line.

    `composer_holds_text` and `keys_busy` (0.47.0) did: the owner read "the terminal did not
    report a clean exit" for a stop that was never sent at all.
    """
    details = _graceful_stop_details()
    assert len(details) >= 5, f"the sweep found too little to mean anything: {details}"

    assert details <= _GRACEFUL_FAILURES.keys(), details - _GRACEFUL_FAILURES.keys()
    from remote_agents.application.services import _STOP_EVENTS

    assert details <= _STOP_EVENTS.keys(), details - _STOP_EVENTS.keys()
    for detail in details:
        failure = stop_failure(_Observation(preserved=False, detail=detail))
        assert failure is not None
        assert failure.summary != "The terminal did not report a clean exit.", detail


# `rollover_actions` — Rollover now and Cancel rollover (DEC-046, DEC-115) -----------------
#
# A hardcoded expectation per situation, for the reason `EXPECTED` above is one: the parity
# contract derives both of its sides from the policy, so this is the only place the
# classification is written down independently of it.

_ROLLABLE = frozenset({ProfileId("claude")})


def _rollover(
    state: SessionState = SessionState.RUNNING,
    profile: str = "claude",
    *,
    switch_on: bool = True,
    open_state: RolloverState | None = None,
) -> tuple[str, ...]:
    return rollover_actions(
        state, ProfileId(profile), _ROLLABLE, switch_on=switch_on, open_state=open_state
    )


def test_rollover_now_is_offered_on_a_running_rollable_session_with_the_switch_on() -> None:
    assert _rollover() == (ROLLOVER,)


def test_rollover_now_is_absent_with_the_switch_off() -> None:
    assert _rollover(switch_on=False) == ()


@pytest.mark.parametrize("open_state", list(RolloverState))
def test_rollover_now_is_absent_while_a_rollover_is_open(open_state: RolloverState) -> None:
    """One rollover at a time per session: whatever an open one's state, no second ask."""
    assert ROLLOVER not in _rollover(open_state=open_state)


@pytest.mark.parametrize(
    "state", [state for state in SessionState if state is not SessionState.RUNNING]
)
def test_rollover_now_is_absent_on_a_session_that_is_not_running(state: SessionState) -> None:
    assert _rollover(state) == ()


@pytest.mark.parametrize("profile", ["codex", "opencode", "cursor-agent"])
def test_rollover_now_is_absent_on_a_profile_that_writes_no_handoffs(profile: str) -> None:
    assert _rollover(profile=profile) == ()


@pytest.mark.parametrize("switch_on", [True, False])
def test_cancel_is_offered_while_the_rollover_is_only_requested(switch_on: bool) -> None:
    """Withdrawing a request is harmless, so the switch does not gate it (a request asked
    while it was on must stay withdrawable after it is turned off)."""
    assert _rollover(switch_on=switch_on, open_state=RolloverState.REQUESTED) == (CANCEL_ROLLOVER,)


@pytest.mark.parametrize(
    "open_state", [state for state in RolloverState if state is not RolloverState.REQUESTED]
)
def test_cancel_is_absent_outside_requested(open_state: RolloverState) -> None:
    assert CANCEL_ROLLOVER not in _rollover(open_state=open_state)


def test_nothing_open_offers_no_cancel() -> None:
    assert CANCEL_ROLLOVER not in _rollover()


def test_each_rollover_action_has_one_label_and_the_two_never_coincide() -> None:
    assert set(ROLLOVER_ACTION_LABELS) == {ROLLOVER, NOTE_ROLLOVER, CANCEL_ROLLOVER, RETRY_ROLLOVER}
    assert ROLLOVER_ACTION_LABELS[ROLLOVER] == "Rollover now"
    assert ROLLOVER_ACTION_LABELS[RETRY_ROLLOVER] == "Retry rollover"
    assert ROLLOVER_ACTION_LABELS[NOTE_ROLLOVER] == "Rollover with a note"
    assert ROLLOVER_ACTION_LABELS[CANCEL_ROLLOVER] == "Cancel rollover"
    # Disjoint from the stop labels, so the parity contract's stop decoder can never read a
    # rollover row as a stop or the other way round.
    assert not set(ROLLOVER_ACTION_LABELS.values()) & set(ACTION_LABELS.values())


def test_the_four_outcomes_are_four_different_sentences() -> None:
    """Asked; already open; cancelled; nothing to cancel -- one wording, both surfaces."""
    words = {
        rollover_outcome(ROLLOVER, done=True),
        rollover_outcome(ROLLOVER, done=False),
        rollover_outcome(CANCEL_ROLLOVER, done=True),
        rollover_outcome(CANCEL_ROLLOVER, done=False),
    }
    assert len(words) == 4
    assert all(words)


# `NOTE_ROLLOVER` — Rollover with a note (BL-119, OD-2) ------------------------------------
#
# Offered on a RUNNING session of a profile that declares `note_rollover`, with no rollover
# open, whatever the auto-rollover switch: the press is the owner's consent for this one.

_NOTE_ROLLABLE = frozenset({ProfileId("claude"), ProfileId("codex")})


def _with_note(
    state: SessionState = SessionState.RUNNING,
    profile: str = "claude",
    *,
    switch_on: bool = True,
    open_state: RolloverState | None = None,
) -> tuple[str, ...]:
    return rollover_actions(
        state,
        ProfileId(profile),
        _ROLLABLE,
        switch_on=switch_on,
        open_state=open_state,
        note_rollable=_NOTE_ROLLABLE,
    )


@pytest.mark.parametrize("switch_on", [True, False])
def test_rollover_with_a_note_is_offered_whatever_the_switch(switch_on: bool) -> None:
    offered = _with_note(switch_on=switch_on)
    assert NOTE_ROLLOVER in offered
    assert (ROLLOVER in offered) is switch_on


def test_rollover_with_a_note_is_offered_on_codex_beside_no_rollover_now() -> None:
    assert _with_note(profile="codex") == (NOTE_ROLLOVER,)


@pytest.mark.parametrize("profile", ["opencode", "cursor-agent"])
def test_rollover_with_a_note_is_absent_on_a_profile_that_declares_none(profile: str) -> None:
    assert _with_note(profile=profile) == ()


@pytest.mark.parametrize(
    "state", [state for state in SessionState if state is not SessionState.RUNNING]
)
def test_rollover_with_a_note_is_absent_on_a_session_that_is_not_running(
    state: SessionState,
) -> None:
    assert _with_note(state) == ()


@pytest.mark.parametrize("open_state", list(RolloverState))
def test_rollover_with_a_note_is_absent_while_a_rollover_is_open(
    open_state: RolloverState,
) -> None:
    assert NOTE_ROLLOVER not in _with_note(open_state=open_state)


@pytest.mark.parametrize("program", [None, "grok"])
def test_rollover_with_a_note_needs_a_verified_pane(program: str | None) -> None:
    """The note is asked for by typing into the pane, so an unverified one is offered nothing."""
    from remote_agents.domain.cli_generation import CliGeneration

    grok = ProfileId("cursor-agent")
    offered = rollover_actions(
        SessionState.RUNNING,
        grok,
        _ROLLABLE,
        switch_on=False,
        open_state=None,
        note_rollable=frozenset({grok}),
        program=None if program is None else CliGeneration(program),
    )
    assert offered == (() if program is None else (NOTE_ROLLOVER,))


def test_no_note_rollable_profiles_offers_no_note_rollover() -> None:
    """The default: a caller that hands in no set offers it on nothing."""
    assert NOTE_ROLLOVER not in _rollover()


def test_the_note_outcomes_are_their_own_sentences() -> None:
    words = {
        rollover_outcome(action, done=done)
        for action in (ROLLOVER, NOTE_ROLLOVER, CANCEL_ROLLOVER, RETRY_ROLLOVER)
        for done in (True, False)
    }
    assert len(words) == 7, "the two 'already open' sentences may coincide; nothing else may"
    assert "note" in rollover_outcome(NOTE_ROLLOVER, done=True)


def test_a_lost_pane_whose_turn_may_continue_says_both_and_claims_no_closed_pane() -> None:
    """Nothing was killed, so "the pane is closed" would be false, and the way to look for a
    drifted pane is needed more when its agent may still be at work."""
    failure = force_stop_failure(
        _Observation(preserved=False, detail=OWNERSHIP_LOST_TURN_MAY_CONTINUE)
    )

    assert failure is not None
    said = f"{failure.summary} {failure.remedy}"
    assert "no pane" in said and "list-panes -a" in said
    assert "may still be working" in said and "Check the project" in said
    assert "closed" not in said


# A profile that declares a program is offered Rollover now only on a pane verified to run it,
# never by its profile alone.

_PROGRAMS_ROLLABLE = frozenset({ProfileId("claude"), ProfileId("cursor-agent")})


@pytest.mark.parametrize(
    ("program", "offered"),
    [("grok", (ROLLOVER,)), ("cursor", ()), (None, ())],
    ids=["grok", "another-program", "unverified"],
)
def test_rollover_now_on_cursor_agent_follows_the_program_its_pane_runs(program, offered) -> None:
    from remote_agents.domain.cli_generation import CliGeneration

    actions = rollover_actions(
        SessionState.RUNNING,
        ProfileId("cursor-agent"),
        _PROGRAMS_ROLLABLE,
        switch_on=True,
        open_state=None,
        program=None if program is None else CliGeneration(program),
    )
    assert actions == offered


def test_a_single_program_profile_is_offered_by_its_id_whatever_the_program_field() -> None:
    assert rollover_actions(
        SessionState.RUNNING,
        ProfileId("claude"),
        _PROGRAMS_ROLLABLE,
        switch_on=True,
        open_state=None,
    ) == (ROLLOVER,)


# Interrupt all: a second action beside Interrupt, offered while the family works -------------


def test_interrupt_all_has_its_own_label_and_names_the_dropped_queue() -> None:
    assert INTERRUPT_ALL == "interrupt-all"
    assert INTERRUPT_ALL != "interrupt"
    assert "Interrupt all" in INTERRUPT_ALL_LABEL
    assert "queued" in INTERRUPT_ALL_LABEL
    assert "drop" in INTERRUPT_ALL_LABEL.casefold()


@pytest.mark.parametrize(
    ("state", "family", "expected"),
    [
        (SessionState.RUNNING, True, True),
        (SessionState.RUNNING, False, False),
        (SessionState.RUNNING, None, False),
        (SessionState.PRESERVED, True, False),
        (SessionState.STOP_REQUESTED, True, False),
        (SessionState.ENDED, True, False),
    ],
)
def test_interrupt_all_is_offered_only_while_the_family_is_at_work(state, family, expected) -> None:
    assert interrupt_all_offered(state, family) is expected


def test_the_interrupt_all_sentences_give_the_count_and_the_nothing_running_answer() -> None:
    assert "Nothing was running" in interrupt_all_sentence(0)
    assert "3" in interrupt_all_sentence(3)
    assert interrupt_all_sentence(3) != interrupt_all_sentence(0)
    refused = interrupt_all_sentence(None)
    assert "confirm" in refused
    assert "Nothing was running" not in refused


def test_compact_is_offered_on_a_running_session_whose_agent_declares_it() -> None:
    for state in SessionState:
        assert compact_offered(state, True) is (state is SessionState.RUNNING)
        assert not compact_offered(state, False)


def test_each_outcome_of_a_compact_has_its_own_sentence_and_says_what_was_done() -> None:
    results = {
        each: CompactResult(each, "why" if each is CompactOutcome.UNAVAILABLE else None)
        for each in CompactOutcome
    }
    said = {each: compact_sentence(result) for each, result in results.items()}
    said[None] = compact_sentence(None)
    assert len(set(said.values())) == len(CompactOutcome) + 1

    assert said[CompactOutcome.STARTED].startswith("Compacting")
    for nothing in (CompactOutcome.BUSY, CompactOutcome.UNAVAILABLE, None):
        assert "othing was compacted" in said[nothing]
    assert "busy" in said[CompactOutcome.BUSY]
    assert "pane" in said[CompactOutcome.UNAVAILABLE]
    # It may be compacting, so this one may not say that nothing happened.
    assert "othing was compacted" not in said[CompactOutcome.UNCONFIRMED]
