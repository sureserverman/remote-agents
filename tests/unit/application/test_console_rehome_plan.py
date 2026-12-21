"""When an agent may be moved out of the console into a recreated window, and when not.

The move is a `join-pane`, which empties a pane out of a window. It is only safe from a window
that keeps other panes, and only right for an agent whose own window is gone.
"""

from __future__ import annotations

from remote_agents.application.console import _rehome_plan
from remote_agents.domain.models import SessionId
from remote_agents.ports.console import ConsolePaneSlot, HostedPane

_A = SessionId.parse("01234567-89ab-cdef-0123-456789abcdef")
_B = SessionId.parse("11234567-89ab-cdef-0123-456789abcdef")


def _console(pane_id: str, index: int, slot: str | None = None, identity=None) -> HostedPane:
    return HostedPane(
        None, True, 0, index, pane_id, identity, slot == ConsolePaneSlot.PROJECTS.value, slot
    )


def _home(host: SessionId, pane_id: str, identity=None, slot: str | None = None) -> HostedPane:
    return HostedPane(
        host, False, 0, 0, pane_id, identity, slot == ConsolePaneSlot.PROJECTS.value, slot
    )


_SESSIONS = ConsolePaneSlot.SESSIONS.value
_PROJECTS = ConsolePaneSlot.PROJECTS.value


def test_an_agent_in_the_column_with_no_window_is_moved_home() -> None:
    plan = _rehome_plan(
        (
            _console("%15", 0, identity=_B),
            _console("%12", 1, identity=_A),
            _console("%7", 2, _SESSIONS),
            _home(_B, "%14", slot=_PROJECTS),
        )
    )

    assert plan is not None and (plan.pane_id, plan.session_id) == ("%12", _A)


def test_an_agent_whose_window_still_exists_is_left_to_the_exchange() -> None:
    assert (
        _rehome_plan(
            (
                _console("%12", 0, identity=_A),
                _console("%7", 1, _SESSIONS),
                _home(_A, "%14", slot=_PROJECTS),
            ),
            include_slot=True,
        )
        is None
    )


def test_the_slot_is_left_alone_unless_asked() -> None:
    arrangement = (
        _console("%12", 0, identity=_A),
        _console("%14", 1, _PROJECTS),
        _console("%7", 2, _SESSIONS),
    )

    assert _rehome_plan(arrangement) is None
    plan = _rehome_plan(arrangement, include_slot=True)
    assert plan is not None and plan.pane_id == "%12"


def test_a_console_window_of_one_pane_is_never_emptied() -> None:
    """Moving the only pane out would destroy the console session."""
    assert _rehome_plan((_console("%12", 0, identity=_A),), include_slot=True) is None
