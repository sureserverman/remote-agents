"""Claude's turn is ended with one `Esc`, under the same guards as Grok's key (2.1.356).

Unlike Grok's, the key keeps a typed draft, and no hook reports it: Claude's cut-off line is the
only word, and the marker it leaves is ended by the service.
"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest
from interrupt_pane import FIXTURES, InterruptPane

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.composer import turn_ended
from remote_agents.ports.turn_interrupt import InterruptKey, InterruptOutcome

PANES = FIXTURES / "panes"
CLAUDE = next(d for d in provider_descriptors() if str(d.profile_id) == "claude")
RECORD = Path(__file__).resolve().parents[5] / "docs/acceptance-2026-12-21-claude-interrupt.md"


def _turn(name: str) -> str:
    return (PANES / "turn_states" / "claude" / f"{name}.txt").read_text(encoding="utf-8")


def _screen(name: str) -> str:
    return (PANES / "claude" / f"{name}.txt").read_text(encoding="utf-8")


STREAMING = _turn("streaming_answer")
CUT_OFF = _turn("interrupted_answer")
LINE = "∷ Interrupted · What should Claude do instead?"
QUEUED_NEXT = CUT_OFF.replace(LINE, f"{LINE}\n\n❯ next one\n\n● line 0")
assert QUEUED_NEXT != CUT_OFF


def _pane(tmp_path: Path, before: str = STREAMING, after: str = CUT_OFF, **more) -> InterruptPane:
    return InterruptPane(tmp_path, "claude", before, after, **more)


async def _press(pane: InterruptPane) -> InterruptOutcome:
    assert pane.started is not None
    return await pane.terminal.interrupt_turn(pane.session_id, pane.started)


def test_the_declared_key_is_the_recorded_verdict() -> None:
    verdict = re.search(r"^Verdict: (.+)$", RECORD.read_text(encoding="utf-8"), re.MULTILINE)
    assert verdict is not None and verdict.group(1) == "Esc interrupts"
    assert isinstance(CLAUDE.turn_interrupt, InterruptKey)
    assert CLAUDE.turn_interrupt.key == "Escape"


@pytest.mark.parametrize("after", [CUT_OFF, _turn("interrupted")], ids=["answer", "command"])
async def test_one_esc_ends_the_marked_turn_and_its_marker(tmp_path, after) -> None:
    pane = _pane(tmp_path, after=after)
    assert await pane.terminal.running_turn(pane.session_id) == pane.started
    assert await _press(pane) is InterruptOutcome.INTERRUPTED
    assert pane.keys == ["Escape"]
    assert pane.started is None, "no hook of Claude's ends it"
    assert turn_ended(after, CLAUDE)


async def test_a_message_queued_in_claude_keeps_the_marker_it_runs_under(tmp_path) -> None:
    """Claude starts it at once and its submit hook has already fired, so with the marker gone a
    running turn would read idle."""
    pane = _pane(tmp_path, after=QUEUED_NEXT)
    started = pane.age_marker(seconds=60)
    assert await _press(pane) is InterruptOutcome.INTERRUPTED
    assert pane.started is not None and pane.started > started, "the next turn's own start"
    assert pane.markers.owner(str(pane.session_id)) == "the-agent"

    again = await pane.terminal.interrupt_turn(pane.session_id, started)
    assert again is InterruptOutcome.STALE, "the control offered for the first turn"
    assert pane.keys == ["Escape"]


async def test_a_marker_written_during_the_last_look_is_left_alone(tmp_path) -> None:
    """The next turn's own hook wrote it: ended here, that running turn would read idle."""
    looks = 0

    def submit(pane: InterruptPane) -> None:
        nonlocal looks
        looks += bool(pane.keys)
        if looks == 2:
            pane.markers.start(str(pane.session_id), owner="the-agent")

    pane = _pane(tmp_path, on_capture=submit)
    started = pane.age_marker(seconds=60)
    assert await _press(pane) is InterruptOutcome.INTERRUPTED
    assert looks == 2
    assert pane.started is not None and pane.started > started


async def test_a_marker_the_agent_ended_during_the_last_look_is_not_put_back(tmp_path) -> None:
    looks = 0

    def stop(pane: InterruptPane) -> None:
        nonlocal looks
        looks += bool(pane.keys)
        if looks == 2:
            pane.markers.end(str(pane.session_id))

    pane = _pane(tmp_path, after=QUEUED_NEXT, on_capture=stop)
    assert await _press(pane) is InterruptOutcome.INTERRUPTED
    assert looks == 2 and pane.started is None


async def test_panes_that_cannot_be_listed_are_not_called_a_session_that_ended(
    tmp_path, monkeypatch
) -> None:
    pane = _pane(tmp_path)

    async def failed():
        raise RuntimeError("tmux did not answer")

    monkeypatch.setattr(pane.terminal._gateway, "inventory", failed)
    assert await _press(pane) is InterruptOutcome.UNKNOWN
    assert pane.keys == []


async def test_a_turn_cut_off_before_any_output_is_seen_by_the_prompt_put_back(tmp_path) -> None:
    """Claude draws no line then: it returns the prompt to the box (2.1.356)."""
    pane = _pane(tmp_path, before=_screen("busy"), after=_turn("interrupted_before_output"))
    assert await _press(pane) is InterruptOutcome.INTERRUPTED
    assert pane.keys == ["Escape"]
    assert pane.started is None


async def test_a_draft_that_was_there_before_the_key_confirms_nothing(tmp_path) -> None:
    returned = _turn("interrupted_before_output")
    pane = _pane(tmp_path, before=returned, after=returned)
    assert await _press(pane) is InterruptOutcome.UNAVAILABLE
    assert pane.started is not None


async def test_an_older_cut_off_line_does_not_confirm_a_new_key(tmp_path) -> None:
    pane = _pane(tmp_path, before=QUEUED_NEXT, after=QUEUED_NEXT)
    assert await _press(pane) is InterruptOutcome.UNAVAILABLE
    assert pane.keys == ["Escape"]
    assert pane.started is not None


async def test_a_draft_does_not_stop_the_key(tmp_path) -> None:
    drafted = re.sub(r"^❯\s*$", "❯ my draft\n", STREAMING, flags=re.MULTILINE)
    assert drafted != STREAMING
    pane = _pane(tmp_path, before=drafted)
    assert await _press(pane) is InterruptOutcome.INTERRUPTED
    assert pane.keys == ["Escape"]


@pytest.mark.parametrize("dialog", ["dialog_approval", "dialog_trust"])
async def test_a_question_gets_no_key(tmp_path, dialog) -> None:
    """`Esc` answers it: it declines what Claude asked."""
    pane = _pane(tmp_path, before=_screen(dialog))
    assert await pane.terminal.running_turn(pane.session_id) is None
    assert await _press(pane) is InterruptOutcome.ASKING
    assert pane.keys == []


async def test_a_turn_already_over_and_another_turn_get_no_key(tmp_path) -> None:
    over = _pane(tmp_path / "over", before=_turn("finished_footer"))
    past = over.age_marker(seconds=60)
    assert await over.terminal.running_turn(over.session_id) is None
    said = await over.terminal.interrupt_turn(over.session_id, past)
    assert said is InterruptOutcome.ALREADY_DONE

    other = _pane(tmp_path / "other")
    assert other.started is not None
    earlier = other.started - timedelta(seconds=30)
    said = await other.terminal.interrupt_turn(other.session_id, earlier)
    assert said is InterruptOutcome.STALE
    assert over.keys == other.keys == []
