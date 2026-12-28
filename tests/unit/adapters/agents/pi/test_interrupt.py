"""Pi's turn is ended with one `Escape`, under the same guards as Claude's and Grok's (0.85.1)."""

from __future__ import annotations

import pytest
from interrupt_pane import FIXTURES, InterruptPane

from remote_agents.ports.turn_interrupt import InterruptOutcome


def _screen(name: str) -> str:
    return (FIXTURES / "panes" / "pi" / f"{name}.txt").read_text(encoding="utf-8")


#: Pi waits for its next try, or shortens the conversation, by itself: its turn's outcome is
#: already told, and `Escape` ends the wait.
WAITS = [
    "busy_retrying",
    "busy_retrying_50",
    "busy_retrying_draft",
    "busy_retrying_widget_above",
    "busy_retrying_widget_below_50",
    "busy_auto_compacting_50",
]


def _pane(tmp_path, before: str = "busy", after: str = "idle_interrupted", **more):
    return InterruptPane(tmp_path, "pi", _screen(before), _screen(after), **more)


async def _press(pane: InterruptPane) -> InterruptOutcome:
    assert pane.started is not None
    return await pane.terminal.interrupt_turn(pane.session_id, pane.started)


def _hook_ended_it(pane: InterruptPane) -> None:
    pane.markers.end(str(pane.session_id))


def _next_turn_started(pane: InterruptPane) -> None:
    pane.markers.start(str(pane.session_id), owner="the-agent")


async def test_one_escape_ends_the_marked_turn_and_pi_s_own_report_confirms_it(tmp_path) -> None:
    pane = _pane(tmp_path, after="busy", on_key=_hook_ended_it)
    assert await pane.terminal.running_turn(pane.session_id) == pane.started
    assert pane.keys == [], "a look presses nothing"

    assert await _press(pane) is InterruptOutcome.INTERRUPTED

    assert pane.keys == ["Escape"]
    assert pane.started is None


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("busy", "idle_interrupted"),
        ("busy_50", "idle_interrupted_50"),
        ("busy_command_50", "idle_command_interrupted_50"),
    ],
)
async def test_the_line_pi_draws_confirms_it_before_the_report_is_in(
    tmp_path, before: str, after: str
) -> None:
    pane = _pane(tmp_path, before, after)
    assert await _press(pane) is InterruptOutcome.INTERRUPTED
    assert pane.keys == ["Escape"]
    assert pane.started is None


async def test_an_answer_s_own_cut_off_line_is_enough(tmp_path) -> None:
    """The captures also hold an older command's `Error:` line, which is taken out here."""
    older = "Error: This operation was aborted"
    before, after = (_screen(name).replace(older, "") for name in ("busy", "idle_interrupted"))
    assert "Operation aborted" in after
    pane = InterruptPane(tmp_path, "pi", before, after)
    assert await _press(pane) is InterruptOutcome.INTERRUPTED


async def test_a_press_nothing_confirms_says_so_and_is_not_repeated(tmp_path) -> None:
    """A second `Escape` within half a second opens `/tree` on an empty box."""
    pane = _pane(tmp_path, after="busy")
    assert await _press(pane) is InterruptOutcome.UNAVAILABLE
    assert pane.keys == ["Escape"]
    assert pane.started is not None


@pytest.mark.parametrize("on_key", [_hook_ended_it, _next_turn_started, None])
@pytest.mark.parametrize("before", WAITS)
async def test_a_press_on_pi_s_own_wait_is_sent_and_never_called_an_interrupt(
    tmp_path, before: str, on_key
) -> None:
    """The report that follows says how the turn had ended, or that a queued message started."""
    pane = _pane(tmp_path, before, "idle_interrupted", on_key=on_key)
    pane.age_marker(seconds=60)
    assert await _press(pane) is InterruptOutcome.UNAVAILABLE
    assert pane.keys == ["Escape"]
    assert (pane.started is None) is (on_key is _hook_ended_it), "only Pi's hook says it is over"


async def test_a_command_the_owner_runs_beside_the_turn_is_no_wait_of_pi_s(tmp_path) -> None:
    """Pi looks for a running turn before it looks for the command, so the key ends the turn."""
    pane = _pane(tmp_path, "busy_shell", "busy_shell", on_key=_hook_ended_it)
    assert await _press(pane) is InterruptOutcome.INTERRUPTED
    assert pane.keys == ["Escape"]


async def test_an_overflow_s_own_compaction_is_a_wait_where_its_line_wraps(tmp_path) -> None:
    row = "Auto-compacting... (escape to cancel)"
    capture = _screen("busy_auto_compacting_50")
    assert capture.count(row) == 1
    wrapped = capture.replace(row, f"Context overflow detected,\n {row}")
    pane = InterruptPane(tmp_path, "pi", wrapped, wrapped, on_key=_hook_ended_it)
    assert await _press(pane) is InterruptOutcome.UNAVAILABLE


async def test_a_draft_does_not_stop_the_key_which_leaves_it_there(tmp_path) -> None:
    pane = _pane(tmp_path, "busy_draft", "busy_draft", on_key=_hook_ended_it)
    assert await _press(pane) is InterruptOutcome.INTERRUPTED
    assert pane.keys == ["Escape"]


@pytest.mark.parametrize("before", ["busy_menu", "busy_menu_50"])
async def test_no_key_while_the_list_it_would_close_is_open(tmp_path, before: str) -> None:
    """`Escape` closes the list a typed `/` opens, and the turn runs on (0.85.1)."""
    pane = _pane(tmp_path, before)
    assert await _press(pane) is InterruptOutcome.ASKING
    assert pane.keys == []
    assert pane.started is not None


@pytest.mark.parametrize(
    "before",
    sorted(
        path.stem
        for path in (FIXTURES / "panes" / "pi").glob("busy*.txt")
        if not path.stem.startswith("busy_menu") and not path.stem.endswith("_40")
    ),
)
async def test_every_other_busy_screen_takes_the_key(tmp_path, before: str) -> None:
    pane = _pane(tmp_path, before, on_key=_hook_ended_it)
    await _press(pane)
    assert pane.keys == ["Escape"]


async def test_messages_waiting_in_pi_go_back_to_the_box_and_the_turn_is_over(tmp_path) -> None:
    pane = _pane(tmp_path, "busy_queued_50", "draft_restored_by_interrupt_50")
    assert await _press(pane) is InterruptOutcome.INTERRUPTED
    assert pane.keys == ["Escape"]


@pytest.mark.parametrize(
    ("before", "said"),
    [
        ("dialog_trust", InterruptOutcome.ASKING),
        ("dialog_trust_50", InterruptOutcome.ASKING),
        ("dialog_model", InterruptOutcome.ASKING),
        ("dialog_askyes_50", InterruptOutcome.ASKING),
        ("idle_after_turn", InterruptOutcome.ALREADY_DONE),
        ("draft", InterruptOutcome.ALREADY_DONE),
        ("draft_restored_by_interrupt_50", InterruptOutcome.ALREADY_DONE),
    ],
)
async def test_any_other_screen_gets_no_key(tmp_path, before: str, said: InterruptOutcome) -> None:
    pane = _pane(tmp_path, before)
    past = pane.age_marker(seconds=60)
    assert await pane.terminal.running_turn(pane.session_id) is None
    assert await pane.terminal.interrupt_turn(pane.session_id, past) is said
    assert pane.keys == []


async def test_a_screen_nothing_here_can_read_gets_no_key(tmp_path) -> None:
    pane = InterruptPane(tmp_path, "pi", "a screen nothing here can read\n")
    assert await _press(pane) is InterruptOutcome.UNKNOWN
    assert pane.keys == []


async def test_a_turn_no_report_marked_is_offered_nothing_and_gets_no_key(tmp_path) -> None:
    """Without the extension, and for a compaction or a shell command the owner typed."""
    pane = _pane(tmp_path, marked=False)
    assert await pane.terminal.running_turn(pane.session_id) is None
