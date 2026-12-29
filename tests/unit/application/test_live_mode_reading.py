"""A pick is answered from the pane, never from the record alone (WF-CONT-006).

The owner can change the mode by hand in the pane, and nothing tells the record. So a pick of
the mode the record names is read off the pane first: "it is already Ask me" on a pane that asks
nothing would be the worst answer this service can give.
"""

from __future__ import annotations

import pytest
from mode_pane import CLAUDE_CYCLE, CLAUDE_FULL_CYCLE, GROK_CYCLE, ModeChangeRig

from remote_agents.application.permission_presets import permission_change_sentence
from remote_agents.domain.profiles import PermissionPreset

ASK = PermissionPreset.ASK
APPROVE = PermissionPreset.APPROVE_FOR_ME

CLAUDE = ("claude", CLAUDE_FULL_CYCLE, "manual_mode", "bypass_permissions", "bypass permissions")
GROK = ("cursor-agent", GROK_CYCLE, "agent", "always_approve", "always-approve")


@pytest.fixture
def opened(tmp_path):
    """A session recorded on Ask, whose pane was then set to `by_hand`."""
    made: list[ModeChangeRig] = []

    async def make(agent, *, by_hand: bool = True) -> ModeChangeRig:
        profile, cycle, asks, loose, _word = agent
        rig = ModeChangeRig(tmp_path, profile, cycle, asks)
        made.append(rig)
        await rig.launch(ASK)
        if by_hand:
            rig.pane.mode = loose
        return rig

    yield make
    for rig in made:
        rig.connection.close()


@pytest.mark.parametrize("agent", [CLAUDE, GROK], ids=["claude", "grok"])
async def test_picking_the_recorded_mode_changes_a_pane_that_is_on_another(opened, agent) -> None:
    rig = await opened(agent)
    change = await rig.permissions().change(rig.session, ASK)
    assert rig.pane.mode == agent[2]
    assert permission_change_sentence(change) == "now Ask me"
    assert (await rig.bindings.state(rig.session)).applied is ASK
    assert not rig.changes.held(rig.session)


@pytest.mark.parametrize("agent", [CLAUDE, GROK], ids=["claude", "grok"])
async def test_picking_the_mode_the_pane_is_on_touches_nothing(opened, agent) -> None:
    rig = await opened(agent, by_hand=False)
    before = await rig.bindings.state(rig.session)
    change = await rig.permissions().change(rig.session, ASK)
    assert permission_change_sentence(change) == "not changed: it is already Ask me"
    assert rig.pane.presses == 0
    assert await rig.bindings.state(rig.session) == before


@pytest.mark.parametrize("agent", [CLAUDE, GROK], ids=["claude", "grok"])
async def test_a_pane_that_cannot_be_changed_now_is_answered_with_its_real_mode(
    opened, agent
) -> None:
    rig = await opened(agent)
    rig.pane.draft = "half a thought"
    said = permission_change_sentence(await rig.permissions().change(rig.session, ASK))
    assert said.startswith("not changed: ") and "already" not in said
    assert f"the pane is in {agent[4]}" in said
    assert rig.pane.presses == 0


async def test_a_pane_that_cannot_be_read_is_not_answered_from_the_record(opened) -> None:
    rig = await opened(CLAUDE)
    rig.pane.unreadable = True
    said = permission_change_sentence(await rig.permissions().change(rig.session, ASK))
    assert "already" not in said and "could not be read" in said


async def test_a_mode_set_by_hand_that_is_then_picked_is_recorded(opened) -> None:
    """The other way round: the record is behind, and the pane needs no key."""
    rig = await opened(("claude", CLAUDE_CYCLE, "manual_mode", "auto_mode", ""))
    change = await rig.permissions().change(rig.session, APPROVE)
    assert permission_change_sentence(change) == "now Approve for me"
    assert rig.pane.presses == 0


async def test_a_reading_that_fails_is_not_an_answer(opened, monkeypatch) -> None:
    rig = await opened(CLAUDE)

    async def broken(_session_id, _preset):
        raise RuntimeError("tmux went away")

    monkeypatch.setattr(rig.live, "shows", broken)
    change = await rig.permissions().change(rig.session, ASK)
    assert change.changed and rig.pane.mode == "manual_mode"
