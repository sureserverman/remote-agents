"""A permission change that stopped halfway ends on the stricter of its two modes (DEC-204).

Between two keys the pane can stand in a mode that asks nothing. Whatever stops the change there
-- a cancel, an error, the service going away -- the pane is stepped back once it is idle, the
page names the mode it is really in until then, and nothing is typed into it.
"""

from __future__ import annotations

import asyncio

import pytest
from mode_pane import CLAUDE_CYCLE, CLAUDE_FULL_CYCLE, GROK_CYCLE, ModeChangeRig

from remote_agents.application.permission_apply import (
    permission_state_line,
    permissions_notice,
)
from remote_agents.domain.models import SessionState
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.state_machine import LifecycleEvent
from remote_agents.ports.mode_changes import ModeChange
from remote_agents.ports.terminal import PromptOutcome, PromptReason

ASK = PermissionPreset.ASK
APPROVE = PermissionPreset.APPROVE_FOR_ME
FULL = PermissionPreset.FULL_ACCESS

#: Each change: the agent, its cycle, the mode it starts in, launched with, asked for, the keys
#: it takes, and the mode and preset a stop ends on.
CHANGES = {
    "claude-loosens": ("claude", CLAUDE_CYCLE, "manual_mode", ASK, APPROVE, 3, "manual_mode", ASK),
    "claude-tightens": ("claude", CLAUDE_CYCLE, "auto_mode", APPROVE, ASK, 1, "manual_mode", ASK),
    "claude-from-full": (
        "claude",
        CLAUDE_FULL_CYCLE,
        "bypass_permissions",
        FULL,
        ASK,
        2,
        "manual_mode",
        ASK,
    ),
    "grok-loosens": ("cursor-agent", GROK_CYCLE, "agent", ASK, APPROVE, 3, "agent", ASK),
    "grok-tightens": ("cursor-agent", GROK_CYCLE, "auto_review", APPROVE, ASK, 2, "agent", ASK),
    "grok-from-full": (
        "cursor-agent",
        GROK_CYCLE,
        "always_approve",
        FULL,
        APPROVE,
        4,
        "auto_review",
        APPROVE,
    ),
}
AT_EACH_KEY = [
    pytest.param(name, key, id=f"{name}-{key}")
    for name, change in CHANGES.items()
    for key in range(1, change[5] + 1)
]


@pytest.fixture
def begun(tmp_path):
    """A session with a change asked for, that `stop` interrupts once, after key `key`."""
    made: list[ModeChangeRig] = []

    async def begin(name: str, key: int = 0, stop=None) -> ModeChangeRig:
        profile, cycle, mode, launched, asked, *_ = CHANGES[name]
        rig = ModeChangeRig(tmp_path, profile, cycle, mode)
        made.append(rig)
        await rig.launch(launched)
        await rig.bindings.set_requested(rig.session, asked)

        async def between(presses: int) -> None:
            if presses == key:
                rig.between_keys = None
                stop(rig)

        rig.between_keys = between
        return rig

    yield begin
    for rig in made:
        rig.connection.close()


def _cancel(_rig) -> None:
    raise asyncio.CancelledError


def _break(_rig) -> None:
    raise RuntimeError("tmux went away")


def _type_a_draft(rig) -> None:
    rig.pane.draft = "half a thought"


async def _is_back(rig: ModeChangeRig, name: str) -> None:
    mode, preset = CHANGES[name][6:]
    state = await rig.bindings.state(rig.session)
    assert (rig.pane.mode, state.requested, state.applied, state.failure) == (
        mode,
        preset,
        preset,
        None,
    )
    assert not rig.changes.held(rig.session)
    assert rig.released[-1:] == [rig.session], "what waited goes out now"
    assert (await rig.terminal.send_prompt(rig.session, "go on")).outcome is PromptOutcome.SENT
    assert rig.pane.submitted == [("go on", mode)]


@pytest.mark.parametrize("restarted", [False, True], ids=["cancelled", "service-restarted"])
@pytest.mark.parametrize(("name", "key"), AT_EACH_KEY)
async def test_a_change_cut_off_after_a_key_steps_back(begun, name, key, restarted) -> None:
    rig = await begun(name, key, _cancel)
    with pytest.raises(asyncio.CancelledError):
        await rig.look()
    if restarted:
        rig.start_service()
    refused = await rig.terminal.send_prompt(rig.session, "too early")
    assert refused.reason is PromptReason.MODE_CHANGING

    await rig.look()
    await _is_back(rig, name)
    asked, back = CHANGES[name][4], CHANGES[name][7]
    assert len(rig.told) == (0 if asked is back else 1), "told only when it is not what was asked"
    await rig.look()
    assert len(rig.told) == (0 if asked is back else 1)


@pytest.mark.parametrize(("name", "key"), AT_EACH_KEY)
async def test_an_error_after_a_key_is_told_once_and_stepped_back(begun, name, key) -> None:
    rig = await begun(name, key, _break)
    await rig.look()
    state = await rig.bindings.state(rig.session)
    assert state.failure is not None and "nothing is typed into it until it is on" in state.failure
    assert rig.told == [state.failure]

    await rig.look()
    await _is_back(rig, name)
    assert len(rig.told) == 1


@pytest.mark.parametrize(("name", "key"), AT_EACH_KEY)
async def test_one_brief_refusal_is_tried_again_and_nobody_is_told(begun, name, key) -> None:
    rig = await begun(name, key, _type_a_draft)
    await rig.look()
    assert rig.changes.held(rig.session)
    assert (await rig.bindings.state(rig.session)).failure is None

    rig.pane.draft = ""
    await rig.look()
    state = await rig.bindings.state(rig.session)
    asked = CHANGES[name][4]
    assert (state.requested, state.applied, rig.told) == (asked, asked, [])
    assert not rig.changes.held(rig.session)


async def test_a_waiter_that_looks_at_once_does_not_spend_the_second_try(begun) -> None:
    rig = await begun("claude-loosens", 1, _type_a_draft)
    await rig.apply_pass.run_once()
    await rig.apply_pass.run_once()
    assert (await rig.bindings.state(rig.session)).failure is None and rig.told == []


@pytest.mark.parametrize(
    ("name", "key", "shown"),
    [
        ("claude-loosens", 1, "accept-edits"),
        ("claude-loosens", 2, "plan mode"),
        ("claude-from-full", 1, "auto mode"),
        ("grok-loosens", 1, "in plan"),
        ("grok-tightens", 1, "always-approve"),
    ],
)
async def test_until_it_is_back_the_page_names_the_real_mode(begun, name, key, shown) -> None:
    rig = await begun(name, key, _type_a_draft)
    for _ in range(4):
        await rig.look()
    launched = CHANGES[name][3]
    state = await rig.bindings.state(rig.session)
    page = permission_state_line(launched, state, agent_label="Claude", retries_failure=True)
    assert shown in page
    assert "nothing is typed into it until it is on Ask me" in page

    assert len(rig.told) == 1, "one notice, however long the draft stands"
    notice = permissions_notice(rig.record, "orchard", rig.told[0], held=True)
    assert shown in notice and "keeps its current mode" not in notice

    rig.pane.draft = ""
    assert (await rig.terminal.send_prompt(rig.session, "x")).reason is PromptReason.MODE_CHANGING
    await rig.look()
    await _is_back(rig, name)
    assert len(rig.told) == 1


@pytest.mark.parametrize("name", ["claude-loosens", "grok-loosens"])
@pytest.mark.parametrize("restarted", [False, True])
async def test_a_screen_that_cannot_be_read_keeps_the_hold(begun, name, restarted) -> None:
    def blank(rig) -> None:
        rig.pane.unreadable = True

    rig = await begun(name, 1, blank)
    await rig.look()
    if restarted:
        rig.start_service()
    for _ in range(3):
        await rig.look()
    assert rig.pane.presses == 1 and rig.changes.held(rig.session)
    failure = (await rig.bindings.state(rig.session)).failure
    assert "could not be read" in failure and "nothing is typed into it until" in failure
    assert len(rig.told) == 1

    rig.pane.unreadable = False
    await rig.look()
    await _is_back(rig, name)


async def test_a_service_that_comes_up_on_a_busy_pane_tells_once(begun) -> None:
    rig = await begun("claude-loosens", 1, _cancel)
    with pytest.raises(asyncio.CancelledError):
        await rig.look()
    rig.pane.draft = "half a thought"
    rig.start_service()
    for _ in range(3):
        await rig.look()
    rig.start_service()
    for _ in range(3):
        await rig.look()
    assert len(rig.told) == 1 and "accept-edits" in rig.told[0]


async def test_a_mode_picked_again_after_the_failure_goes_on(begun) -> None:
    rig = await begun("claude-loosens", 1, _type_a_draft)
    await rig.look()
    await rig.look()
    assert len(rig.told) == 1
    await rig.bindings.set_requested(rig.session, APPROVE)
    rig.pane.draft = ""
    await rig.look()
    assert (rig.pane.mode, (await rig.bindings.state(rig.session)).applied) == (
        "auto_mode",
        APPROVE,
    )
    assert not rig.changes.held(rig.session)


async def test_another_mode_picked_after_the_failure_is_the_new_change(begun) -> None:
    rig = await begun("claude-from-full", 1, _type_a_draft)
    await rig.look()
    await rig.look()
    await rig.bindings.set_requested(rig.session, APPROVE)
    await rig.look()
    assert rig.changes.read(rig.session) == ModeChange(ASK, APPROVE)
    rig.pane.draft = ""
    await rig.look()
    assert (rig.pane.mode, (await rig.bindings.state(rig.session)).applied) == (
        "auto_mode",
        APPROVE,
    )


async def test_an_undone_pick_does_not_go_back_to_the_looser_mode(begun) -> None:
    """The surface that asked went away: its undo asks for the earlier, looser mode again."""
    rig = await begun("grok-tightens", 1, _cancel)
    with pytest.raises(asyncio.CancelledError):
        await rig.look()
    assert await rig.bindings.restore_requested(rig.session, APPROVE, replacing=ASK)
    await rig.look()
    await _is_back(rig, "grok-tightens")
    assert len(rig.told) == 1
    notice = permissions_notice(rig.record, "orchard", rig.told[0], held=True)
    assert "stopped halfway" in notice and "Ask me" in notice


async def test_a_change_recorded_but_still_held_only_ends(begun) -> None:
    rig = await begun("claude-loosens")
    rig.between_keys = None
    rig.changes.begin(rig.session, ModeChange(ASK, APPROVE))
    rig.pane.mode = "auto_mode"
    assert await rig.bindings.mark_applied(rig.session, APPROVE, "")
    await rig.look()
    assert (rig.pane.mode, rig.pane.presses, rig.told) == ("auto_mode", 0, [])
    assert not rig.changes.held(rig.session)


async def test_a_step_back_that_cannot_work_waits_for_the_pane_to_be_set_by_hand(begun) -> None:
    rig = await begun("claude-loosens", 1, _cancel)
    with pytest.raises(asyncio.CancelledError):
        await rig.look()
    rig.pane.cycle = ("accept_edits", "plan_mode")
    for _ in range(3):
        await rig.look()
    pressed = rig.pane.presses
    for _ in range(3):
        await rig.look()
    assert rig.pane.presses == pressed, "the keys do not go round for ever"
    assert rig.changes.held(rig.session) and len(rig.told) == 1

    rig.pane.mode = "manual_mode"
    await rig.look()
    await _is_back(rig, "claude-loosens")


async def test_an_ended_session_is_held_no_longer(begun) -> None:
    rig = await begun("claude-loosens", 1, _cancel)
    with pytest.raises(asyncio.CancelledError):
        await rig.look()

    await rig.store.record_event(rig.session, LifecycleEvent.RECONCILED_TERMINAL_MISSING)
    assert (await rig.store.get(rig.session)).state is SessionState.ENDED
    await rig.look()
    assert rig.changes.sessions() == ()


async def test_a_stop_that_does_not_complete_does_not_free_the_pane(begun) -> None:
    """While it is being stopped a session is not among the ones the pass works on; its pane is
    still there, and still in the mode the change stopped in."""
    rig = await begun("claude-loosens", 1, _cancel)
    with pytest.raises(asyncio.CancelledError):
        await rig.look()
    await rig.store.record_event(rig.session, LifecycleEvent.GRACEFUL_STOP_REQUESTED)
    await rig.look()
    assert (await rig.terminal.send_prompt(rig.session, "x")).reason is PromptReason.MODE_CHANGING

    await rig.store.record_event(rig.session, LifecycleEvent.GRACEFUL_STOP_TIMED_OUT)
    assert (await rig.store.get(rig.session)).state is SessionState.RUNNING
    await rig.look()
    await _is_back(rig, "claude-loosens")


async def test_a_session_that_cannot_be_looked_up_stays_held(begun, monkeypatch) -> None:
    rig = await begun("claude-loosens", 1, _cancel)
    with pytest.raises(asyncio.CancelledError):
        await rig.look()
    await rig.store.record_event(rig.session, LifecycleEvent.GRACEFUL_STOP_REQUESTED)

    async def broken(_session_id):
        raise OSError("the store is locked")

    monkeypatch.setattr(rig.apply_pass, "_record_of", broken)
    await rig.look()
    assert rig.changes.held(rig.session)


async def test_the_pick_that_was_stepped_back_is_answered_with_the_mode_it_is_on(begun) -> None:
    rig = await begun("claude-loosens")
    await rig.bindings.set_requested(rig.session, ASK)
    assert await rig.bindings.mark_applied(rig.session, ASK, "")

    async def cut_off(presses: int) -> None:
        if presses == 1:
            raise asyncio.CancelledError

    rig.between_keys = cut_off

    async def serve(_seconds: float) -> None:
        try:
            await rig.look()
        except asyncio.CancelledError:
            rig.start_service()
            rig.between_keys = None

    change = await rig.permissions(serve).change(rig.session, APPROVE)
    assert not change.changed
    assert "did not take" in change.reason and "Ask me" in change.reason
