"""Antigravity's turn is ended with one `Escape`, under the same guards as the others' (1.6.3).

No event reports a cancelled turn, so the line it draws directly above the box is what confirms it.
"""

from __future__ import annotations

import re

import pytest
from interrupt_pane import FIXTURES, InterruptPane

from remote_agents.ports.turn_interrupt import InterruptOutcome

_BOX = re.compile(r"(?m)^─{10,}\n[>!][^\n]*(?:\n  [^\n]*)*\n─+ ctx")
_LINE = "  ⎿  Interrupted · What should Antigravity CLI do"
_QUEUED = "▸ a message for later (alt+m to send immediately)\n"


def _screen(name: str) -> str:
    return (FIXTURES / "panes" / "agy" / f"{name}.txt").read_text(encoding="utf-8")


def _over(above: str, box: str) -> str:
    """One screen's rows above its box, and another's box and what is under it."""
    upper, lower = list(_BOX.finditer(above))[-1], list(_BOX.finditer(box))[-1]
    return above[: upper.start()] + box[lower.start() :]


def _queued(running: str) -> str:
    """A running screen with a message queued: its row above the box, and the words below."""
    box = list(_BOX.finditer(running))[-1].start()
    under = re.sub(r"esc to cancel[^\n]*(\s*)\Z", r"  Press up to edit queued messages\1", running)
    return running[:box] + _QUEUED + under[box:]


RUNNING = {
    "answer": (_screen("busy"), _screen("idle_interrupted")),
    "command": (_screen("busy_command"), _screen("idle_interrupted")),
    "answer_50": (_screen("busy_50"), _screen("idle_interrupted_50")),
}
OVER_A_DRAFT = {
    "100": (_screen("busy_draft"), _screen("draft_after_interrupt")),
    "50": (
        _over(_screen("busy_50"), _screen("draft_50")),
        _over(_screen("idle_interrupted_50"), _screen("draft_50")),
    ),
}
WITH_ONE_QUEUED = {
    "100": (_screen("busy_queued"), _over(_screen("idle_interrupted"), _screen("draft"))),
    "50": (
        _queued(_screen("busy_50")),
        _over(_screen("idle_interrupted_50"), _screen("draft_50")),
    ),
}


async def _press(pane: InterruptPane) -> InterruptOutcome:
    assert pane.started is not None
    return await pane.terminal.interrupt_turn(pane.session_id, pane.started)


@pytest.mark.parametrize("case", RUNNING)
async def test_one_escape_ends_the_turn_and_the_line_confirms_it(tmp_path, case: str) -> None:
    pane = InterruptPane(tmp_path, "agy", *RUNNING[case])
    assert await pane.terminal.running_turn(pane.session_id) == pane.started
    assert pane.keys == [], "a look presses nothing"

    assert await _press(pane) is InterruptOutcome.INTERRUPTED

    assert pane.keys == ["Escape"]
    assert pane.started is None, "no event says it is over, so the mark is ended here"


@pytest.mark.parametrize("columns", OVER_A_DRAFT)
async def test_a_draft_stays_and_does_not_stop_the_key(tmp_path, columns: str) -> None:
    pane = InterruptPane(tmp_path, "agy", *OVER_A_DRAFT[columns])

    assert await _press(pane) is InterruptOutcome.INTERRUPTED

    assert pane.keys == ["Escape"]
    assert pane.started is None


@pytest.mark.parametrize("columns", WITH_ONE_QUEUED)
async def test_a_queued_message_goes_back_to_the_box(tmp_path, columns: str) -> None:
    pane = InterruptPane(tmp_path, "agy", *WITH_ONE_QUEUED[columns])

    assert await _press(pane) is InterruptOutcome.INTERRUPTED

    assert pane.keys == ["Escape"]
    assert pane.started is None


@pytest.mark.parametrize(
    "screen",
    [
        _screen("busy_menu"),
        _over(_screen("busy_50"), _screen("menu_50")),
        _over(_screen("busy"), _screen("draft_file_list")),
        # What `Escape` ends there was not measured: the turn, or shell mode.
        _over(_screen("busy"), _screen("shell_mode")),
    ],
    ids=["commands", "commands_50", "files", "shell"],
)
async def test_no_key_while_a_list_has_the_keys(tmp_path, screen: str) -> None:
    """`Escape` closes the list, and the turn runs on."""
    pane = InterruptPane(tmp_path, "agy", screen)

    assert await _press(pane) is InterruptOutcome.ASKING

    assert pane.keys == []
    assert pane.started is not None


@pytest.mark.parametrize(
    "card",
    [
        "command_card",
        "command_card_50",
        "command_card_long",
        "edit_card",
        "edit_card_50",
        "create_card",
        "create_card_50",
        "question_card",
        "question_card_50",
    ],
)
async def test_a_card_gets_no_key(tmp_path, card: str) -> None:
    """An edit card takes none, and a question is only skipped: neither would end the turn."""
    pane = InterruptPane(tmp_path, "agy", _screen(card))

    assert await _press(pane) is InterruptOutcome.ASKING

    assert pane.keys == []
    assert pane.started is not None


@pytest.mark.parametrize("screen", ["dialog_trust", "dialog_trust_50"])
async def test_the_trust_question_gets_no_key(tmp_path, screen: str) -> None:
    pane = InterruptPane(tmp_path, "agy", _screen(screen))

    assert await _press(pane) is InterruptOutcome.ASKING

    assert pane.keys == []


@pytest.mark.parametrize(
    "screen",
    [
        "idle",
        "idle_50",
        "idle_after_turn",
        "idle_after_turn_50",
        "idle_interrupted",
        "idle_interrupted_50",
        "draft",
        "draft_50",
        "draft_after_interrupt",
        "background_running",
        "background_running_50",
        "subagent_card",
    ],
)
async def test_a_turn_that_is_done_gets_no_key(tmp_path, screen: str) -> None:
    pane = InterruptPane(tmp_path, "agy", _screen(screen))
    past = pane.age_marker(seconds=60)
    assert await pane.terminal.running_turn(pane.session_id) is None

    assert await pane.terminal.interrupt_turn(pane.session_id, past) is (
        InterruptOutcome.ALREADY_DONE
    )

    assert pane.keys == []


@pytest.mark.parametrize("screen", ["busy", "busy_50"])
async def test_another_turn_than_the_one_offered_gets_no_key(tmp_path, screen: str) -> None:
    pane = InterruptPane(tmp_path, "agy", _screen(screen))
    offered = pane.age_marker(seconds=60)
    pane.markers.start(str(pane.session_id), owner="the-agent")
    assert pane.started != offered

    assert await pane.terminal.interrupt_turn(pane.session_id, offered) is InterruptOutcome.STALE

    assert pane.keys == []


@pytest.mark.parametrize(
    "screen",
    [
        "a screen nothing here can read\n",
        _over(_screen("busy"), _screen("idle")).replace(" ctx ", " now "),
        _over(_screen("busy_50"), _screen("idle_50")).replace(" ctx ", " now "),
        _screen("dialog_resume_50"),
        _screen("dialog_usage"),
    ],
    ids=["words", "another rule", "another rule_50", "a page_50", "a page"],
)
async def test_a_screen_that_does_not_read_as_running_gets_no_key(tmp_path, screen: str) -> None:
    pane = InterruptPane(tmp_path, "agy", screen)

    assert await _press(pane) in (InterruptOutcome.UNKNOWN, InterruptOutcome.ASKING)

    assert pane.keys == []


@pytest.mark.parametrize("screen", ["busy", "busy_50"])
async def test_a_press_nothing_confirms_says_so_and_is_not_repeated(tmp_path, screen: str) -> None:
    """The line in the answer itself is no sign: Antigravity draws its own above the box."""
    quoted = _screen(screen).replace("\n", f"\n{_LINE} instead?\n", 1)
    pane = InterruptPane(tmp_path, "agy", _screen(screen), quoted)

    assert await _press(pane) is InterruptOutcome.UNAVAILABLE

    assert pane.keys == ["Escape"]
    assert pane.started is not None


@pytest.mark.parametrize("width", ["", "_50"])
@pytest.mark.parametrize("line", [False, True], ids=["no line", "the line"])
async def test_a_turn_its_own_hook_ended_was_not_interrupted(
    tmp_path, line: bool, width: str
) -> None:
    """Antigravity tells of no turn a key ended, so one that was told had finished by itself."""
    pane = InterruptPane(
        tmp_path,
        "agy",
        _screen(f"busy{width}"),
        _screen(f"idle_interrupted{width}" if line else f"idle_after_turn{width}"),
        on_key=lambda pane: pane.markers.end(str(pane.session_id)),
    )

    said = await _press(pane)

    # Another reader of the screen ends the marker too, once the line stands there.
    assert said is (InterruptOutcome.INTERRUPTED if line else InterruptOutcome.ALREADY_DONE)
    assert pane.keys == ["Escape"]


@pytest.mark.parametrize("line", [False, True], ids=["it runs on", "the line"])
@pytest.mark.parametrize("width", ["", "_50"])
async def test_another_agent_started_as_the_key_goes_ends_no_turn(
    tmp_path, line: bool, width: str
) -> None:
    """One the turn runs as a command: it starts under the session's own marker."""

    def another(pane: InterruptPane) -> None:
        pane.markers.start(str(pane.session_id), "another-conversation")

    after = _screen(f"idle_interrupted{width}" if line else f"busy{width}")
    pane = InterruptPane(tmp_path, "agy", _screen(f"busy{width}"), after, on_key=another)

    said = await _press(pane)

    assert said is (InterruptOutcome.INTERRUPTED if line else InterruptOutcome.UNAVAILABLE)
    assert (pane.markers.started_at(str(pane.session_id)) is None) is line


@pytest.mark.parametrize("width", ["", "_50"])
async def test_a_turn_that_starts_while_the_line_still_stands_keeps_its_mark(
    tmp_path, width: str
) -> None:
    """The owner's next message: its hook ran, and the screen follows a moment later."""
    looks = 0

    def next_turn(pane: InterruptPane) -> None:
        nonlocal looks
        looks += bool(pane.keys)
        if looks == 2:
            pane.markers.start(str(pane.session_id), "the-agent")
        if looks == 3:
            pane.after = _screen(f"busy{width}")

    after = _screen(f"idle_interrupted{width}")
    pane = InterruptPane(tmp_path, "agy", _screen(f"busy{width}"), after, on_capture=next_turn)

    assert await _press(pane) is InterruptOutcome.INTERRUPTED

    assert looks == 3
    assert pane.started is not None


@pytest.mark.parametrize("width", ["", "_50"])
async def test_no_key_while_a_subagent_asks_beside_a_running_turn(tmp_path, width: str) -> None:
    """Put together from two captures: what `Escape` does there was not measured."""
    asking = _screen("subagent_card")
    block = asking[asking.index(" ┃ self:") : list(_BOX.finditer(asking))[-1].start()]
    if width:
        block = "\n".join(row[:50] for row in block.split("\n"))
    running = _screen(f"busy{width}")
    box = list(_BOX.finditer(running))[-1].start()
    pane = InterruptPane(tmp_path, "agy", running[:box] + block + running[box:])

    assert await _press(pane) is InterruptOutcome.ASKING

    assert pane.keys == []


async def test_every_running_screen_takes_the_key(tmp_path) -> None:
    names = sorted(path.stem for path in (FIXTURES / "panes" / "agy").glob("busy*.txt"))
    assert len(names) >= 10
    for number, name in enumerate(names):
        folder = tmp_path / str(number)
        folder.mkdir()
        pane = InterruptPane(folder, "agy", _screen(name))
        await _press(pane)
        assert pane.keys == ([] if name == "busy_menu" else ["Escape"]), name


async def test_a_turn_no_hook_marked_is_offered_nothing(tmp_path) -> None:
    pane = InterruptPane(tmp_path, "agy", _screen("busy"), marked=False)

    assert await pane.terminal.running_turn(pane.session_id) is None
    assert pane.keys == []
