"""Nothing is typed into a pane while its permission mode is being changed (DEC-204).

The way from one mode to another can pass one that asks nothing, so a message that lands between
two keys would run there. Every sender goes through the terminal's own send, and that send reads
the hold, a file, so it does not matter which process holds and which one types.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from mode_pane import CLAUDE_CYCLE, CLAUDE_FULL_CYCLE, GROK_CYCLE, ModeChangeRig, terminal_on

from remote_agents.adapters.agents.mode_changes import FileModeChanges
from remote_agents.adapters.sqlite.database import open_ui_database
from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
from remote_agents.adapters.tmux.profiles import bind_thread_line
from remote_agents.application.prompt_delivery import DeliveryVerdict, delivery_verdict
from remote_agents.application.prompt_relay import PromptRelay
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.agent_control import guarded_send
from remote_agents.ports.message_relay import RelayOutcome
from remote_agents.ports.mode_changes import ModeChange
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

ASK = PermissionPreset.ASK
APPROVE = PermissionPreset.APPROVE_FOR_ME
FULL = PermissionPreset.FULL_ACCESS
_HELD = PromptDelivery(PromptOutcome.REFUSED, PromptReason.MODE_CHANGING)

PANES = [
    pytest.param("claude", CLAUDE_FULL_CYCLE, "manual_mode", ASK, APPROVE, id="claude"),
    pytest.param("cursor-agent", GROK_CYCLE, "auto_review", APPROVE, ASK, id="grok"),
]


@pytest.fixture
def rigs(tmp_path):
    made: list[ModeChangeRig] = []

    def make(profile, cycle, mode) -> ModeChangeRig:
        made.append(ModeChangeRig(tmp_path, profile, cycle, mode))
        return made[-1]

    yield make
    for rig in made:
        rig.connection.close()


def _relay(rig: ModeChangeRig, folder: Path) -> PromptRelay:
    return PromptRelay(
        rig.terminal,
        SQLiteQueuedPromptStore(open_ui_database(folder / "ui.sqlite3")),
        rig.store,
        # No "finished" event is needed for this wait: the change's own end delivers it.
        queues_for=lambda _profile: False,
    )


def _guarded(rig: ModeChangeRig):
    """The send a schedule, a rollover, a limit resume and a restart's nudge are handed."""

    async def no_turn(_session_id):
        return False

    return guarded_send(rig.terminal.send_prompt, no_turn, rig.terminal.pane_idle)


async def _automatic(rig: ModeChangeRig, text: str) -> None:
    delivery = await _guarded(rig)(rig.session, text)
    assert delivery == _HELD
    assert delivery_verdict(delivery) is DeliveryVerdict.WAIT, "it is tried again, not given up"


async def _plain(rig: ModeChangeRig, text: str) -> None:
    assert await rig.terminal.send_prompt(rig.session, text) == _HELD


async def _binding(rig: ModeChangeRig, _text: str) -> None:
    line = bind_thread_line(Path("/state/activity"), "a" * 32, "b" * 64)
    assert await rig.terminal.send_binding_line(rig.session, line) == _HELD


@pytest.mark.parametrize("send", [_automatic, _plain, _binding])
@pytest.mark.parametrize(("profile", "cycle", "mode", "launched", "asked"), PANES)
async def test_nothing_is_typed_between_two_keys(
    rigs, send, profile, cycle, mode, launched, asked
) -> None:
    rig = rigs(profile, cycle, mode)
    await rig.launch(launched)
    await rig.bindings.set_requested(rig.session, asked)
    tried = []

    async def arrives(presses: int) -> None:
        await send(rig, "delete the old build")
        assert (rig.pane.draft, rig.pane.submitted) == ("", [])
        tried.append(presses)

    rig.between_keys = arrives
    await rig.look()
    assert len(tried) == rig.pane.presses > 1, "one arrived after every key"
    assert (await rig.bindings.state(rig.session)).applied is asked

    assert not rig.changes.held(rig.session)
    assert (await rig.terminal.send_prompt(rig.session, "go on")).outcome is PromptOutcome.SENT


@pytest.mark.parametrize(("profile", "cycle", "mode", "launched", "asked"), PANES)
async def test_an_owners_message_waits_for_the_change_and_goes_out_after_it(
    rigs, tmp_path, profile, cycle, mode, launched, asked
) -> None:
    rig = rigs(profile, cycle, mode)
    await rig.launch(launched)
    await rig.bindings.set_requested(rig.session, asked)
    relay = _relay(rig, tmp_path)
    results = []

    async def arrives(presses: int) -> None:
        if presses == 1:
            results.append(await relay.submit(rig.session, "and run the tests"))
        else:
            # The waiting one, tried again as a "finished" event would, is held all the same.
            results.append(await relay.retry(rig.session))

    rig.between_keys = arrives
    await rig.look()
    assert {(result.outcome, result.reason) for result in results} == {
        (RelayOutcome.QUEUED, PromptReason.MODE_CHANGING)
    }
    assert rig.pane.submitted == []

    assert rig.released == [rig.session], "the end of the change is what sends it"
    final = rig.pane.mode
    assert (await relay.retry(rig.session)).outcome is RelayOutcome.SENT
    assert rig.pane.submitted == [("and run the tests", final)]


async def test_another_process_sees_the_hold(rigs, tmp_path) -> None:
    rig = rigs("claude", CLAUDE_CYCLE, "manual_mode")
    await rig.launch(ASK)
    await rig.bindings.set_requested(rig.session, APPROVE)
    console = terminal_on(rig.pane, FileModeChanges(tmp_path), keys=tmp_path / "keys")
    seen = []

    async def arrives(_presses: int) -> None:
        seen.append(await console.send_prompt(rig.session, "hello"))

    rig.between_keys = arrives
    await rig.look()
    assert seen and set(seen) == {_HELD}
    assert rig.pane.submitted == []


async def test_a_change_that_cannot_be_recorded_presses_no_key(rigs, tmp_path) -> None:
    rig = rigs("claude", CLAUDE_CYCLE, "manual_mode")
    await rig.launch(ASK)
    (tmp_path / "mode-changes").symlink_to(tmp_path)
    outcome = await rig.live.apply(rig.session, APPROVE)
    assert not outcome.changed and "could not be recorded" in outcome.reason
    assert (rig.pane.presses, rig.pane.mode) == (0, "manual_mode")


async def test_a_change_that_pressed_nothing_holds_nothing(rigs) -> None:
    rig = rigs("claude", CLAUDE_CYCLE, "manual_mode")
    await rig.launch(ASK)
    await rig.bindings.set_requested(rig.session, APPROVE)
    rig.pane.draft = "half a thought"
    await rig.look()
    assert (rig.pane.presses, rig.changes.held(rig.session)) == (0, False)


def test_the_hold_names_both_modes_and_survives_its_writer(tmp_path) -> None:
    session = SessionId.new()
    changes = FileModeChanges(tmp_path)
    assert not changes.held(session) and changes.read(session) is None
    assert changes.begin(session, ModeChange(FULL, ASK))
    assert changes.begin(session, ModeChange(ASK, APPROVE)), "already held, and left as it is"

    again = FileModeChanges(tmp_path)
    assert again.held(session) and again.read(session) == ModeChange(FULL, ASK)
    assert again.sessions() == (session,)
    path = tmp_path / "mode-changes" / str(session)
    assert (path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777) == (0o600, 0o700)

    assert again.replace(session, ModeChange(None, APPROVE))
    assert changes.read(session) == ModeChange(None, APPROVE)
    assert changes.end(session) and changes.end(session)
    assert not again.held(session) and again.sessions() == ()


@pytest.mark.parametrize("planted", ["half", "link", "folder"])
def test_a_hold_that_cannot_be_read_still_holds_and_ends_on_ask(tmp_path, planted) -> None:
    session = SessionId.new()
    changes = FileModeChanges(tmp_path)
    folder = tmp_path / "mode-changes"
    folder.mkdir(mode=0o700)
    if planted == "half":
        (folder / str(session)).write_text('{"earlier": "ask"')
    elif planted == "link":
        os.symlink(tmp_path / "nowhere", folder / str(session))
    else:
        (folder / str(session)).mkdir()
    assert changes.held(session)
    assert changes.read(session).back is ASK


@pytest.mark.parametrize(
    ("earlier", "requested", "back"),
    [
        (ASK, APPROVE, ASK),
        (APPROVE, ASK, ASK),
        (FULL, APPROVE, APPROVE),
        (FULL, ASK, ASK),
        (None, APPROVE, ASK),
    ],
)
def test_a_stopped_change_ends_on_the_stricter_mode(earlier, requested, back) -> None:
    assert ModeChange(earlier, requested).back is back
