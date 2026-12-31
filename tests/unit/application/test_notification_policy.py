"""The grouping half of the notification policy, now that it lives in the application layer.

These cases were `tests/unit/adapters/telegram/test_notifications.py`'s and moved here with the
functions they exercise; their bodies and the `_observed` fixture that feeds them are relocated,
not rewritten. What is new is the guards at the top -- the purity sweep, the clock sweep, and the
sweep for the shape the limit rule cannot be expressed without (DEC-043).

`_observed` stamps `REPORTED`, and the history of that line is worth keeping. It derived
`confidence` from the kind, because the one inferred observation the project had was the kind this
fixture sampled everywhere; a flat default would have stamped it wrongly. That kind was retired on
2026-08-30 and the derivation had nothing left to decide, so it became the flat default it once
could not be. The original was written the careful way because an earlier Tier-2 review found it
written the careless way -- the fixture had been rewritten while the move was being described as
pure, and the cases could not see it, because they build *both* sides of every comparison with
this helper and so drift together (DEC-019's recorded failure mode). Nothing here is inferred
today; a case that needs an inferred observation must say so itself.
"""

from __future__ import annotations

import ast
import inspect
import pathlib
from collections import deque
from datetime import UTC, datetime, timedelta

import pytest

from remote_agents.application import notification_policy
from remote_agents.application.notification_policy import (
    SessionGroup,
    current,
    enqueue,
    for_update,
    grouped_for_delivery,
    merged,
    shown_in_message,
)
from remote_agents.domain.rollover import RolloverState
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    BackgroundWork,
)

SESSION_A = "0191f2c2-0000-7000-8000-00000000aaaa"
SESSION_B = "0191f2c2-0000-7000-8000-00000000bbbb"
OBSERVED = datetime(2026, 8, 11, 14, 5, tzinfo=UTC)
EVERY_KIND_IN_ORDER = (
    ActivityKind.COMPLETED,
    ActivityKind.LIMIT_REACHED,
    ActivityKind.OUTPUT_LIMIT,
    ActivityKind.NEEDS_ANSWER,
)


def _observed(
    session_id: str,
    kind: ActivityKind,
    *,
    detail: str | None = None,
    minute: int = 0,
) -> AgentActivity:
    confidence = ActivityConfidence.REPORTED
    return AgentActivity(
        session_id=session_id,
        kind=kind,
        detail=detail,
        observed_at=OBSERVED + timedelta(minutes=minute),
        confidence=confidence,
    )


# The guards ---------------------------------------------------------------------------


def _imported_modules() -> set[str]:
    """Every module name this policy module imports, read from its source rather than run."""
    source = pathlib.Path(notification_policy.__file__).read_text(encoding="utf-8")
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_the_policy_module_imports_no_delivery_machinery() -> None:
    """The point of the move: this is policy, and policy cannot reach the wire.

    Swept over the parsed import graph rather than over a `grep`, so an import written in any
    of the forms `grep` misses -- aliased, relative, inside a `TYPE_CHECKING` block -- is still
    seen. The three names are the delivery stack this module was extracted out of: `telegram`
    is PTB, `httpx` is the transport underneath it.
    """
    forbidden = {"telegram", "httpx"}
    reached = {name.split(".")[0] for name in _imported_modules()}

    assert not (reached & forbidden), f"the policy module reaches delivery machinery: {reached}"


def test_the_policy_module_reads_no_clock() -> None:
    """Every moment this module reasons about arrives as data on an observation.

    A relocation that quietly acquired a clock would be untestable in exactly the way the
    grouping rules below are testable: they are handed everything a pass observed and read
    nothing else, which is why none of these cases needs a fake clock or a sleep.

    Matches a bare name as well as an attribute, because `from time import monotonic` then
    `monotonic()` parses as neither an attribute nor anything `datetime.now()` would catch --
    the close-out evaluator found that hole.

    **Disclosed limit.** A clock reached through an alias this list does not name
    (`from time import monotonic as tick`) still slips past. Naming the readings is the only
    sweep available short of forbidding every zero-argument call, and that would forbid most of
    the module.
    """
    source = pathlib.Path(notification_policy.__file__).read_text(encoding="utf-8")
    reading = {"now", "utcnow", "today", "monotonic", "perf_counter", "time"}
    clock_calls = [
        ast.unparse(node)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and (
            getattr(node.func, "attr", None) in reading or getattr(node.func, "id", None) in reading
        )
    ]

    assert clock_calls == [], f"the policy module reads a clock: {clock_calls}"


@pytest.mark.parametrize("function", [shown_in_message, for_update])
def test_the_line_limit_is_asked_for_and_never_assumed(function: object) -> None:
    """The number belongs to the surface; only the rule for spending it moved (DEC-034 cost 4).

    Swept for the **shape** the rule cannot be expressed without rather than for the constant's
    name (DEC-043): a default here -- any default, however faithful to the bot's five -- is the
    function acquiring an opinion about a quantity a second frontend would answer differently,
    and it would acquire it silently, because every existing caller passes the value anyway.
    Keyword-only so a positional call cannot drift onto it either.
    """
    limit = inspect.signature(function).parameters.get("limit")

    assert limit is not None, "the limit must be asked for"
    assert limit.kind is inspect.Parameter.KEYWORD_ONLY, "the limit must be keyword-only"
    assert limit.default is inspect.Parameter.empty, "the limit must have no default"


# Grouping a pass's observations -- relocated from the adapter's suite ------------------------


def test_two_sessions_whose_observations_interleave_come_back_in_first_appearance_order() -> None:
    """The queue feeding this is FIFO and grouping must not quietly re-sort it.

    The session heard from first is told first, whatever its identifier is and whatever the
    clock says: here the session that speaks first carries the *latest* stamp in the batch, so
    a grouping that ordered by time across sessions would put it second.
    """
    groups = grouped_for_delivery(
        [
            _observed(SESSION_B, ActivityKind.COMPLETED, detail="pushed the branch", minute=9),
            _observed(SESSION_A, ActivityKind.COMPLETED, detail="ran the suite", minute=1),
            _observed(SESSION_B, ActivityKind.NEEDS_ANSWER, detail="may I write here?", minute=2),
            _observed(SESSION_A, ActivityKind.LIMIT_REACHED, minute=3),
        ]
    )

    assert [group.session_id for group in groups] == [SESSION_B, SESSION_A]
    assert len(groups[0].activities) == 2
    assert len(groups[1].activities) == 2


def test_the_same_thing_said_twice_collapses_to_the_copy_carrying_the_newer_moment() -> None:
    """A `Stop` hook fires per turn, so one instruction reports "finished" several times over.

    Both reports are true and the owner needs one of them — the later, because it is the one
    that is still true when the message arrives.
    """
    groups = grouped_for_delivery(
        [
            _observed(SESSION_A, ActivityKind.COMPLETED, detail="Ran the suite.", minute=1),
            _observed(SESSION_A, ActivityKind.COMPLETED, detail="Ran the suite.", minute=6),
        ]
    )

    assert len(groups) == 1
    assert groups[0].activities == (
        _observed(SESSION_A, ActivityKind.COMPLETED, detail="Ran the suite.", minute=6),
    )


def test_the_same_kind_said_twice_is_one_sentence_carrying_the_newer_words() -> None:
    """The owner's rule: just the last of them.

    Keyed on `(kind, detail)` these were two distinct things and both were rendered, which is
    how one session's message became a wall of "the agent has finished its work" with five
    different last replies hanging off it. The sentence is what the notification says, and it
    says the session stopped and wants them -- once, in whatever words are current.
    """
    groups = grouped_for_delivery(
        [
            _observed(SESSION_A, ActivityKind.COMPLETED, detail="Ran the suite.", minute=1),
            _observed(SESSION_A, ActivityKind.COMPLETED, detail="Pushed the branch.", minute=2),
        ]
    )

    assert len(groups) == 1
    assert [activity.detail for activity in groups[0].activities] == ["Pushed the branch."]


def test_two_observations_with_no_detail_still_collapse_on_kind() -> None:
    """A pair of `None` details is the real duplicate case, and the easiest one to get wrong.

    The identity is the kind (DEC-034); the detail is not part of it. A rule that reached for
    the detail to decide whether two observations matched would collapse nothing at all for a
    pair that carries none -- and every kind can arrive that way. An agent that finishes without
    saying anything, and the Codex title edge, which is content-free by construction under
    DEC-063, are both ordinary rather than edge cases.
    """
    groups = grouped_for_delivery(
        [
            _observed(SESSION_A, ActivityKind.LIMIT_REACHED, minute=1),
            _observed(SESSION_A, ActivityKind.LIMIT_REACHED, minute=4),
        ]
    )

    assert len(groups) == 1
    assert groups[0].activities == (_observed(SESSION_A, ActivityKind.LIMIT_REACHED, minute=4),)


def test_a_single_observation_becomes_a_group_of_one() -> None:
    """The ordinary case, and the one the delivery pass sees most: one session, one thing."""
    only = _observed(SESSION_A, ActivityKind.NEEDS_ANSWER, detail="which branch?", minute=2)

    assert grouped_for_delivery([only]) == (SessionGroup(SESSION_A, (only,)),)


def test_a_group_reads_in_the_order_its_observations_were_made() -> None:
    """One session's news is a small timeline, so it is told in the order it happened."""
    groups = grouped_for_delivery(
        [
            _observed(SESSION_A, ActivityKind.LIMIT_REACHED, minute=7),
            _observed(SESSION_A, ActivityKind.COMPLETED, detail="ran the suite", minute=2),
            _observed(SESSION_A, ActivityKind.NEEDS_ANSWER, detail="which branch?", minute=5),
        ]
    )

    assert [activity.kind for activity in groups[0].activities] == [
        ActivityKind.COMPLETED,
        ActivityKind.NEEDS_ANSWER,
        ActivityKind.LIMIT_REACHED,
    ]


def test_a_collapsed_observation_takes_the_place_its_newest_copy_earned() -> None:
    """Collapse first, order second, because a survivor carries its newest stamp.

    Ordering first would leave the surviving line where its *earliest* copy sat, so a sentence
    stamped 14:20 would be printed above one stamped 14:10 — a timeline that runs backwards
    inside a single message.
    """
    groups = grouped_for_delivery(
        [
            _observed(SESSION_A, ActivityKind.COMPLETED, detail="ran the suite", minute=1),
            _observed(SESSION_A, ActivityKind.NEEDS_ANSWER, detail="which branch?", minute=5),
            _observed(SESSION_A, ActivityKind.COMPLETED, detail="ran the suite", minute=9),
        ]
    )

    assert [activity.kind for activity in groups[0].activities] == [
        ActivityKind.NEEDS_ANSWER,
        ActivityKind.COMPLETED,
    ]


# The backlog and its cap -------------------------------------------------------------------


def test_the_backlog_holds_up_to_its_cap_without_evicting_anything() -> None:
    """Nothing is dropped until the cap is actually reached."""
    held: deque[AgentActivity] = deque()

    reports = enqueue(
        held,
        [_observed(SESSION_A, ActivityKind.COMPLETED, minute=n) for n in range(5)],
        maximum=5,
    )

    assert reports == ()
    assert len(held) == 5


def test_the_cap_costs_the_session_that_filled_it() -> None:
    """DEC-031: eviction falls on the session using the most of the queue, not on its head.

    Delivery is per session and so is fairness -- grouping orders by first appearance precisely
    so a burst cannot starve a quiet session -- but retention used to be global and per
    observation. Simulated then: five sessions reporting once against one session emitting
    twenty-five records a pass ended with the queue holding only the loud session, and
    the evicted reports were destroyed permanently, because the drain deletes a record before
    returning it and there is no second chance anywhere in the system.
    """
    held: deque[AgentActivity] = deque()
    enqueue(held, [_observed(SESSION_B, ActivityKind.LIMIT_REACHED, minute=1)], maximum=4)
    enqueue(
        held,
        [_observed(SESSION_A, ActivityKind.COMPLETED, minute=n) for n in range(2, 5)],
        maximum=4,
    )

    reports = enqueue(held, [_observed(SESSION_A, ActivityKind.NEEDS_ANSWER, minute=9)], maximum=4)

    assert reports == ((SESSION_A, 3),), "the loudest session pays, and the report says who"
    assert SESSION_B in {activity.session_id for activity in held}, (
        "the quiet session's only report was evicted by a louder neighbour"
    )


def test_the_evicted_observation_is_the_loudest_sessions_oldest() -> None:
    """Within one session the newest news is the news worth keeping."""
    held: deque[AgentActivity] = deque()
    enqueue(
        held,
        [_observed(SESSION_A, kind, minute=n) for n, kind in enumerate(EVERY_KIND_IN_ORDER)],
        maximum=len(EVERY_KIND_IN_ORDER),
    )
    oldest = held[0]

    enqueue(held, [_observed(SESSION_A, ActivityKind.LIMIT_REACHED, minute=99)], maximum=len(held))

    assert oldest not in held
    assert len(held) == len(EVERY_KIND_IN_ORDER)


def test_eviction_reports_rather_than_says() -> None:
    """DEC-043: the policy hands back a signal; the sentence in the journal is the surface's.

    `enqueue` returns `(session_id, how_many_it_held)` per eviction and writes no message. The
    warning the operator reads is `ActivityNotifier`'s, because the wording is sized for a
    journal line and a second frontend would size it differently -- or, having no journal of
    its own, would not write one at all.
    """
    held: deque[AgentActivity] = deque()
    enqueue(
        held, [_observed(SESSION_A, ActivityKind.COMPLETED, minute=n) for n in range(3)], maximum=3
    )

    reports = enqueue(held, [_observed(SESSION_A, ActivityKind.LIMIT_REACHED, minute=9)], maximum=3)

    assert reports == ((SESSION_A, 3),)
    session_id, count = reports[0]
    assert " " not in session_id, "a session id, not a sentence about one"
    assert isinstance(count, int), "a count the surface may word however it likes"


# Lines later news made obsolete (limit-lifecycle sub-plan 2 Task 1.1) ------------------------

NA, LIMIT, DONE = ActivityKind.NEEDS_ANSWER, ActivityKind.LIMIT_REACHED, ActivityKind.COMPLETED


def _kinds_and_details(
    activities: tuple[AgentActivity, ...],
) -> list[tuple[ActivityKind, str | None]]:
    return [(activity.kind, activity.detail) for activity in activities]


@pytest.mark.parametrize(
    ("carried", "arrived", "expected"),
    [
        pytest.param(
            [(NA, "which branch?", 1)],
            [(DONE, "done", 2)],
            [(DONE, "done")],
            id="question-then-completed",
        ),
        pytest.param(
            [(NA, "which branch?", 1)],
            [(NA, "push now?", 2)],
            [(NA, "push now?")],
            id="question-then-different-question",
        ),
        pytest.param(
            [(NA, "which branch?", 1)],
            [(NA, "which branch?", 2)],
            [(NA, "which branch?")],
            id="question-then-same-question",
        ),
        pytest.param(
            [(LIMIT, None, 1)],
            [(DONE, "done", 2)],
            [(DONE, "done")],
            id="limit-then-completed",
        ),
        pytest.param(
            [(DONE, "done", 1)],
            [(NA, "which branch?", 2)],
            [(DONE, "done"), (NA, "which branch?")],
            id="completed-then-question-drops-nothing",
        ),
        pytest.param(
            [(NA, "which branch?", 1)],
            [(LIMIT, None, 2)],
            [(LIMIT, None)],
            id="question-then-limit",
        ),
        pytest.param(
            [(LIMIT, None, 1)],
            [(NA, "which branch?", 2)],
            [(NA, "which branch?")],
            id="limit-then-question",
        ),
        pytest.param(
            [(DONE, "done", 5)],
            [(NA, "which branch?", 3)],
            [(NA, "which branch?"), (DONE, "done")],
            id="a-late-question-is-never-retired-by-what-the-message-carries",
        ),
        pytest.param(
            [(NA, "which branch?", 1), (DONE, "done", 4)],
            [(ActivityKind.OUTPUT_LIMIT, None, 2)],
            [(ActivityKind.OUTPUT_LIMIT, None), (DONE, "done")],
            id="a-carried-question-is-retired-by-an-older-arrival-only-when-newer-than-it",
        ),
        pytest.param(
            [(DONE, "done", 1), (NA, "which branch?", 2)],
            [],
            [(DONE, "done"), (NA, "which branch?")],
            id="nothing-arrived-nothing-dropped",
        ),
    ],
)
def test_obsolete_lines_are_dropped_by_merged(carried, arrived, expected) -> None:
    def build(rows):
        return tuple(
            _observed(SESSION_A, kind, detail=detail, minute=m) for kind, detail, m in rows
        )

    assert _kinds_and_details(merged(build(carried), build(arrived))) == expected


def test_obsolete_lines_within_one_pass_are_dropped_by_current() -> None:
    """A question and a later finish heard in the same pass: the question is already answered."""
    pass_ = (
        _observed(SESSION_A, NA, detail="which branch?", minute=1),
        _observed(SESSION_A, LIMIT, minute=2),
        _observed(SESSION_A, DONE, detail="done", minute=3),
    )

    assert current(pass_) == (pass_[2],)


def test_obsolete_is_never_decided_by_a_tie() -> None:
    """Two stamps that agree say nothing about which came first, so neither retires the other."""
    tied = (
        _observed(SESSION_A, DONE, detail="done", minute=2),
        _observed(SESSION_A, NA, detail="which branch?", minute=2),
    )

    assert current(tied) == tied


def test_obsolete_rule_leaves_the_other_kinds_alone() -> None:
    older = (
        _observed(SESSION_A, DONE, detail="done", minute=1),
        _observed(SESSION_A, ActivityKind.OUTPUT_LIMIT, minute=2),
        _observed(SESSION_A, NA, detail="which branch?", minute=3),
    )

    assert current(older) == older


# --- schedule notices (DEC-031 as amended for scheduled sessions) -------------------------------


def test_every_schedule_fire_is_told_even_one_a_restart_found_launched() -> None:
    """A duplicate is a fire whose first attempt never got as far as telling anyone."""
    from remote_agents.application.notification_policy import schedule_told
    from remote_agents.application.schedules import FireOutcome

    assert {outcome for outcome in FireOutcome if schedule_told(outcome)} == set(FireOutcome)


@pytest.mark.parametrize("state", list(RolloverState), ids=lambda state: state.value)
def test_only_a_rollover_that_failed_is_told(state: RolloverState) -> None:
    """DEC-031: a rollover's success is a silent redraw; only FAILED and STOP_FAILED push, since
    each leaves the owner something to do (DEC-115)."""
    told = notification_policy.rollover_told(state)

    assert told is (state in (RolloverState.FAILED, RolloverState.STOP_FAILED))


# A limit stop on a new window is news (BL-110) ------------------------------------------------


def test_an_inferred_wordless_question_seen_again_is_not_news() -> None:
    """The title watch guesses one from a marker it polls; a hook reports one per question."""
    from remote_agents.application.notification_policy import unheard

    def ask(minute: int, confidence: ActivityConfidence) -> AgentActivity:
        at = datetime(2026, 12, 22, 12, minute, tzinfo=UTC)
        return AgentActivity("s", ActivityKind.NEEDS_ANSWER, None, at, confidence)

    guess, fact = ActivityConfidence.INFERRED, ActivityConfidence.REPORTED
    assert unheard((ask(0, guess),), (ask(5, guess),)) == ()
    assert unheard((ask(0, fact),), (ask(5, fact),)) == (ActivityKind.NEEDS_ANSWER,)


def test_a_report_made_while_the_told_question_still_stands_is_not_news() -> None:
    from dataclasses import replace

    from remote_agents.application.notification_policy import merged, unheard

    told = AgentActivity("s", ActivityKind.NEEDS_ANSWER, None, datetime(2026, 12, 31, tzinfo=UTC))
    later = replace(told, observed_at=told.observed_at + timedelta(minutes=5))
    noise = replace(later, still_asked=True)

    assert unheard((told,), merged((told,), (noise,))) == ()
    assert merged((told,), (noise,)) == (noise,), "it is written into the message"
    assert unheard((told,), merged((told,), (later,))) == (ActivityKind.NEEDS_ANSWER,)
    # One that Telegram held back still rings when the noise joins it in the queue.
    (group,) = grouped_for_delivery(
        (later, replace(noise, observed_at=later.observed_at + timedelta(minutes=1)))
    )
    assert unheard((told,), merged((told,), group.activities)) == (ActivityKind.NEEDS_ANSWER,)
    # A message that carries no question has not told of one, whatever the pane shows.
    assert unheard((), (noise,)) == (ActivityKind.NEEDS_ANSWER,)


def _stop(window: str | None, *, minute: int = 0) -> AgentActivity:
    from dataclasses import replace

    from remote_agents.ports.agent_activity import LimitHit

    return replace(
        _observed(SESSION_A, ActivityKind.LIMIT_REACHED, minute=minute),
        limit=LimitHit(window, None),
    )


def test_a_new_limit_window_alerts() -> None:
    """The message says the 5-hour window stopped the session; the week stopping it is news."""
    from remote_agents.application.notification_policy import unheard

    assert unheard((_stop("5h"),), (_stop("week", minute=5),)) == (ActivityKind.LIMIT_REACHED,)


def test_the_same_limit_window_is_silent() -> None:
    from remote_agents.application.notification_policy import unheard

    assert unheard((_stop("5h"),), (_stop("5h", minute=5),)) == ()


@pytest.mark.parametrize(("standing", "shown"), [(None, "5h"), ("5h", None), (None, None)], ids=str)
def test_an_unknown_limit_window_is_silent(standing: str | None, shown: str | None) -> None:
    """An unnamed window matches any: a legacy `LimitHit(None, None)` row never alerts."""
    from remote_agents.application.notification_policy import unheard

    assert unheard((_stop(standing),), (_stop(shown, minute=5),)) == ()


def _at(kind: ActivityKind, minute: int, **fields: object) -> AgentActivity:
    return AgentActivity(SESSION_A, kind, None, OBSERVED + timedelta(minutes=minute), **fields)


_SHELL_RUNS = _at(ActivityKind.PAUSED, 5, background=BackgroundWork(shells=1))


@pytest.mark.parametrize(
    "standing", [(), (_at(ActivityKind.COMPLETED, 0),), (_at(ActivityKind.PAUSED, 0),)]
)
def test_a_pause_never_alerts(standing: tuple[AgentActivity, ...]) -> None:
    shown = merged(standing, (_SHELL_RUNS,))

    assert shown == (_SHELL_RUNS,)
    assert notification_policy.unheard(standing, shown) == ()


def test_the_finish_after_a_pause_alerts_though_an_older_one_was_told() -> None:
    """The pause took the older "finished" off the message: it is no longer true."""
    paused = merged((_at(ActivityKind.COMPLETED, 0),), (_SHELL_RUNS,))
    finish = _at(ActivityKind.COMPLETED, 9)

    shown = merged(paused, (finish,))

    assert shown == (finish,), "the session's next news drops the paused line"
    assert notification_policy.unheard(paused, shown) == (ActivityKind.COMPLETED,)


def test_a_pause_and_the_finish_after_it_in_one_pass_leave_the_finish() -> None:
    finish = _at(ActivityKind.COMPLETED, 9)

    assert current((_SHELL_RUNS, finish)) == (finish,)
    assert current((_at(ActivityKind.COMPLETED, 0), _SHELL_RUNS)) == (_SHELL_RUNS,)


@pytest.mark.parametrize(
    ("background", "kept"),
    [
        (BackgroundWork(shells=2), False),
        (BackgroundWork(helpers=1), True),
        (BackgroundWork(), True),
        (BackgroundWork(shells=1, other=1), True),
        (None, True),
    ],
)
def test_a_question_stands_through_a_pause_only_where_a_helper_may_have_asked_it(
    background: BackgroundWork | None, kept: bool
) -> None:
    """The main conversation cannot end its turn over a question of its own, so with only shells
    running the question was answered. A helper's may still be open, and it is never hidden."""
    ask = _at(ActivityKind.NEEDS_ANSWER, 0)
    pause = _at(ActivityKind.PAUSED, 5, background=background)

    assert (ask in merged((ask,), (pause,))) is kept
    assert (ask in current((ask, pause))) is kept
