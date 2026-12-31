"""What OpenCode is now declared to report, and the two kinds it still cannot.

Until 2026-09-06 this provider was `UNOBSERVED`: the owner was told nothing about an OpenCode
session, ever. What changed is a measured plugin surface
(`docs/acceptance-2026-09-06-opencode-activity.md`), and what did not change is that a provider
publishing no equivalent of Claude's `StopFailure` cannot report a limit — the same line
Codex's licence already draws, drawn again rather than inherited.

The kinds are asserted *against the declared events* rather than restated, so an event added to
`INSTALLED_EVENTS` without a kind, or a kind claimed without an event to report it, fails here.
"""

from __future__ import annotations

from remote_agents.adapters.agents.opencode import descriptor
from remote_agents.adapters.agents.opencode.hooks import INSTALLED_EVENTS, RETIRED_EVENTS
from remote_agents.adapters.agents.registry import (
    activity_source_of,
    profile_reported_kinds,
    reported_kinds_of,
)
from remote_agents.ports.agent_activity import ActivityKind, ActivitySource

#: The profiles whose licence says they report alone, derived from the verticals (BL-050).
HOOK_SOURCED_PROFILES = frozenset(
    name
    for name in profile_reported_kinds()
    if activity_source_of(name) is ActivitySource.HOOK_EXCLUSIVE
)


def test_the_profiles_that_report_alone_are_these_four() -> None:
    """Pinned as values once, so the derived set above cannot shrink without failing here."""
    assert HOOK_SOURCED_PROFILES == {"claude", "opencode", "cursor-agent", "pi"}


#: Which activity kind each measured event becomes. The plugin's whole vocabulary.
#:
#: Since 2026-12-14 the plugin also forwards the turn's edges and two ways a turn ends without
#: finishing (`session.execution.started|interrupted|failed`). They carry no kind by design: a
#: started turn is not an observation and an interrupted one is not a completion, so they move
#: the marker and write no record. This table is the kind-bearing events only, and the test
#: below derives the set from the licence rather than restating it.
_KIND_BY_EVENT = {
    "session.idle": ActivityKind.COMPLETED,
    "session.execution.succeeded": ActivityKind.COMPLETED,
    "session.execution.interrupted": ActivityKind.INTERRUPTED,
    "permission.asked": ActivityKind.NEEDS_ANSWER,
    "form.created": ActivityKind.NEEDS_ANSWER,
    "session.model.selected": ActivityKind.MODEL_CHANGED,
    # The plugin's own: the last job ended and no turn followed.
    "remote-agents.work.ended": ActivityKind.COMPLETED,
}


def test_opencode_is_watched_through_its_own_plugin_and_nothing_else() -> None:
    """Hook-exclusive, not hybrid: there is no pane marker to infer anything from."""
    assert activity_source_of("opencode") is ActivitySource.HOOK_EXCLUSIVE
    assert "opencode" in HOOK_SOURCED_PROFILES


def test_the_reported_kinds_are_exactly_what_the_declared_events_can_carry() -> None:
    """Derived from the licence, so the two lists cannot drift apart silently."""
    from remote_agents.adapters.agents.opencode.hooks import HOOK_LICENCE

    kind_events = {name for name, entry in HOOK_LICENCE.events.items() if entry.kind is not None}
    assert kind_events == set(_KIND_BY_EVENT), "a kind-bearing event was added or removed"
    carried = {_KIND_BY_EVENT[event] for event in kind_events}
    # A completion with its jobs running is a pause, and a failure is told of a paused session.
    carried |= {ActivityKind.PAUSED}
    carried |= {entry.kind_when_paused for entry in HOOK_LICENCE.events.values()} - {None}
    assert HOOK_LICENCE.paused is not None
    assert reported_kinds_of("opencode") == carried


def test_the_turn_events_move_the_marker_and_record_nothing() -> None:
    """The four edges are declared as edges, with no kind to announce them as observations."""
    from remote_agents.adapters.agents.opencode.hooks import HOOK_LICENCE
    from remote_agents.ports.provider_descriptor import TurnEdge

    events = HOOK_LICENCE.events
    assert {name for name, entry in events.items() if entry.turn is TurnEdge.STARTS} == {
        "session.execution.started"
    }
    assert {name for name, entry in events.items() if entry.turn is TurnEdge.ENDS} == {
        "session.idle",
        "session.execution.succeeded",
        "session.execution.interrupted",
        "session.execution.failed",
    }
    # A start and a failure move the marker and announce nothing. An interrupt is an
    # observation the owner is owed -- the turn stopped -- so it has a kind of its own, and it
    # is not a completion: only `succeeded` is.
    for name in ("session.execution.started", "session.execution.failed"):
        assert events[name].kind is None, f"{name} would announce a turn edge as an observation"
    assert events["session.execution.interrupted"].kind is ActivityKind.INTERRUPTED


def test_opencode_claims_neither_limit_kind() -> None:
    """No `StopFailure` equivalent exists, so a limit is not something to guess from a pane."""
    kinds = reported_kinds_of("opencode")
    assert ActivityKind.LIMIT_REACHED not in kinds
    assert ActivityKind.OUTPUT_LIMIT not in kinds


def test_the_descriptor_declares_the_hook_name_the_installer_accepts() -> None:
    """One package, one descriptor, one registry entry (DEC-070) — including this capability."""
    assert descriptor().hooks == "opencode"


def test_the_retired_event_set_exists_from_this_provider_s_first_commit() -> None:
    """DEC-051: an event leaves `INSTALLED_EVENTS` by moving here, never by disappearing."""
    assert RETIRED_EVENTS == ()
    assert set(INSTALLED_EVENTS).isdisjoint(RETIRED_EVENTS)
