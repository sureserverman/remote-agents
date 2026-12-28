"""Grok's turn is ended with one `Ctrl+C`, onto the marked turn and nothing else (2.0.25)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from interrupt_pane import FIXTURES, InterruptPane

from remote_agents.ports.turn_interrupt import InterruptOutcome

STARTED = datetime(2026, 12, 22, tzinfo=UTC)


def _grok(name: str) -> str:
    return (FIXTURES / "grok_migration" / f"{name}.txt").read_text(encoding="utf-8")


BUSY = _grok("signed_in_busy_100")
CANCELLED = _grok("signed_in_cancelled_100")
DRAFT = "│ ❯ my draft"
BUSY_WITH_DRAFT = BUSY.replace("│ ❯" + " " * len(" my draft"), DRAFT)
assert DRAFT in BUSY_WITH_DRAFT


def _pane(tmp_path: Path, before: str = BUSY, after: str = CANCELLED, **more) -> InterruptPane:
    return InterruptPane(tmp_path, "cursor-agent", before, after, **more)


async def _press(pane: InterruptPane) -> InterruptOutcome:
    return await pane.terminal.interrupt_turn(pane.session_id, pane.started or STARTED)


async def test_one_ctrl_c_ends_the_marked_turn_and_the_cancelled_screen_confirms_it(tmp_path):
    pane = _pane(tmp_path)
    assert await pane.terminal.running_turn(pane.session_id) == pane.started
    assert pane.keys == [], "a look presses nothing"

    assert await _press(pane) is InterruptOutcome.INTERRUPTED

    assert pane.keys == ["C-c"]
    assert pane.started is None, "the ended turn's marker must not hold the session busy"


async def test_stop_cancelled_confirms_it_while_the_screen_still_looks_busy(tmp_path):
    """Grok's `StopCancelled` hook ends the marker, often before the screen is redrawn."""
    pane = _pane(tmp_path, after=BUSY, on_key=lambda p: p.markers.end(str(p.session_id)))
    assert await _press(pane) is InterruptOutcome.INTERRUPTED
    assert pane.keys == ["C-c"]


@pytest.mark.parametrize(
    "after",
    [BUSY, _grok("signed_in_plan_approval_100"), _grok("signed_in_idle_100"), "unread\n"],
    ids=["busy", "a card over the box", "a box with nothing said", "unread"],
)
async def test_a_key_nothing_confirms_is_reported_and_not_repeated(tmp_path, after):
    pane = _pane(tmp_path, after=after)
    assert await _press(pane) is InterruptOutcome.UNAVAILABLE
    assert pane.keys == ["C-c"]
    assert pane.started is not None


@pytest.mark.parametrize(
    ("before", "said"),
    [
        (_grok("signed_in_permission_100"), InterruptOutcome.ASKING),
        (_grok("signed_in_plan_approval_100"), InterruptOutcome.ASKING),
        (_grok("exit_confirm_100"), InterruptOutcome.ASKING),
        # Its marker is new, so this may be a turn not drawn yet.
        (CANCELLED, InterruptOutcome.UNKNOWN),
        # Grok clears a draft with this key and goes on with the turn.
        (BUSY_WITH_DRAFT, InterruptOutcome.HOLDS_TEXT),
        ("a screen nothing here can read\n", InterruptOutcome.UNKNOWN),
    ],
    ids=["permission", "plan approval", "exit question", "drawn over", "draft", "unread"],
)
async def test_any_other_screen_gets_no_key(tmp_path, before, said):
    pane = _pane(tmp_path, before)
    assert await _press(pane) is said
    assert pane.keys == []


async def test_a_turn_the_screen_shows_over_is_already_done(tmp_path):
    pane = _pane(tmp_path, CANCELLED)
    past = pane.age_marker(seconds=60)
    assert await pane.terminal.running_turn(pane.session_id) is None
    said = await pane.terminal.interrupt_turn(pane.session_id, past)
    assert said is InterruptOutcome.ALREADY_DONE
    assert pane.keys == []


async def test_a_draft_hides_nothing_and_a_dialog_does(tmp_path):
    """A press over a draft says what stands in the way; a dialog has its own answer."""
    drafted = _pane(tmp_path, BUSY_WITH_DRAFT)
    assert await drafted.terminal.running_turn(drafted.session_id) == drafted.started
    asking = _pane(tmp_path, _grok("signed_in_permission_100"))
    assert await asking.terminal.running_turn(asking.session_id) is None


async def test_an_unverified_pane_is_offered_nothing_and_gets_no_key(tmp_path):
    pane = _pane(tmp_path, verified=False)
    assert await pane.terminal.running_turn(pane.session_id) is None
    assert await _press(pane) is InterruptOutcome.UNVERIFIED
    assert pane.keys == []


async def test_a_turn_no_hook_marked_is_offered_nothing_and_gets_no_key(tmp_path):
    pane = _pane(tmp_path, marked=False)
    assert await pane.terminal.running_turn(pane.session_id) is None
    assert await _press(pane) is InterruptOutcome.ALREADY_DONE
    assert pane.keys == []


async def test_a_newer_turn_than_the_one_pressed_is_left_running(tmp_path):
    pane = _pane(tmp_path)
    assert pane.started is not None
    earlier = pane.started - timedelta(seconds=30)
    said = await pane.terminal.interrupt_turn(pane.session_id, earlier)
    assert said is InterruptOutcome.STALE
    assert pane.keys == []


async def test_a_turn_that_ends_between_the_press_and_the_look_gets_no_key(tmp_path):
    """The marker is read again under the key lock, on the capture the key would follow."""
    pane = _pane(tmp_path, on_capture=lambda p: p.markers.end(str(p.session_id)))
    assert await _press(pane) is InterruptOutcome.ALREADY_DONE
    assert pane.keys == []
