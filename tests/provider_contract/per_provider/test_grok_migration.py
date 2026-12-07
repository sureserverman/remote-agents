"""Replay the two-generation terminal evidence before enabling any Grok controls."""

import json
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.composer import PaneState, classify

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
MATRIX = FIXTURES / "grok_migration" / "terminal.json"
CASES = {
    "signed_out",
    "signed_out_idle",
    "signed_out_draft",
    "trust",
    "idle",
    "draft",
    "busy",
    "permission",
    "cancel",
    "exhaustion",
    "exit_confirm",
    "quoted_prompt",
    "plan_approval",
    "connection_retry",
}


@pytest.fixture(scope="module")
def legacy():
    return next(d for d in provider_descriptors() if str(d.profile_id) == "cursor-agent")


@pytest.mark.parametrize("generation", ("cursor", "grok"))
@pytest.mark.parametrize("size", ("normal", "narrow"))
def test_every_terminal_case_has_evidence_or_a_hold(generation, size, legacy):
    cases = json.loads(MATRIX.read_text())[generation][size]
    assert set(cases) == CASES
    known = {"signed_out"}
    if generation == "grok":
        known.update({"signed_out_idle", "signed_out_draft", "trust", "exit_confirm"})
        # Signed in through the owner's login, bound read-only into a disposable home (DEC-145).
        known.update(
            {"idle", "draft", "busy", "permission", "cancel", "quoted_prompt", "plan_approval"}
        )
        known.add("connection_retry")
    else:
        known.update({"busy", "draft", "idle", "permission", "quoted_prompt", "trust"})
    assert known == {name for name, row in cases.items() if row["capture"] is not None}
    for case, row in cases.items():
        assert row["build"] and row["origin"] and row["action"]
        assert (row["width"] == 50) if size == "narrow" else (row["width"] >= 80)
        if row["capture"] is None:
            assert row["origin"] == "unobserved"
            assert row["action"].startswith(("withhold ", "hold ", "preserve "))
            continue
        assert row["origin"] != "unobserved"
        screen = (FIXTURES / row["capture"]).read_text()
        for marker in row["markers"]:
            assert marker in screen, (generation, size, case, marker)
        assert row["markers"]
        state = classify(screen, legacy)
        if generation == "grok":
            # An old Cursor descriptor seeing a Grok screen must never type into it.
            assert state is not PaneState.IDLE, (case, size)
        if "legacy_state" in row:
            assert state.name == row["legacy_state"], (case, size)


def test_a_quoted_cursor_placeholder_does_not_open_a_grok_composer(legacy):
    screen = (FIXTURES / "grok_migration" / "signed_out_draft_50.txt").read_text()
    transcript = "Earlier output quoted this prompt marker:\n → Add a follow-up\n"
    assert classify(transcript + screen, legacy) is not PaneState.IDLE


# Signed-in lifecycle trace (Task 1.2): allowlisted fields and identity labels only.
# These replay the recorded evidence, not production code: they pin the decision table that
# Task 3.2's Grok licence must reproduce when it replays the same fixture.
LIFECYCLE = FIXTURES / "grok_migration" / "lifecycle.json"
COMPLETED_TURNS = {
    "success-quoted",
    "success-auto-review-tool",
    "success-read-only-tool",
    "success-plan-approval-open",
    "parent-with-child",
    "success-unmanaged",
    "success-B",
    "success-after-resume",
}
NOT_COMPLETED_TURNS = {"permission-rejected", "interrupt", "child", "offline-then-interrupt"}


def _trace():
    return json.loads(LIFECYCLE.read_text())["events"]


def _completes_parent_turn(row):
    """The measured discriminator: a native Stop that ended a turn, outside any subagent."""
    return (
        row["source"] == "grok"
        and row["event"] == "Stop"
        and row["reason"] == "end_turn"
        and not row["subagent"]
    )


def test_end_turn_stop_completes_each_parent_turn_once_and_nothing_else():
    native = [row for row in _trace() if row["source"] == "grok"]
    rows = [row for row in native if _completes_parent_turn(row)]
    assert all(row["turn"] is not None and row["prompt_id"] for row in rows)
    turns = [row["turn"] for row in rows]
    assert sorted(turns) == sorted(COMPLETED_TURNS)
    assert not NOT_COMPLETED_TURNS & set(turns)
    # Each completing Stop carries the promptId of its own turn's submit.
    submits = {row["turn"] for row in native if row["event"] == "UserPromptSubmit"}
    assert set(turns) <= submits
    quits = [row for row in native if row["event"] == "Stop" and row["reason"] == "shutdown"]
    assert quits and not any(_completes_parent_turn(row) for row in quits)
    assert not any(row["prompt_id"] for row in quits)
    # No status field was ever sent; Cursor's `status == "completed"` cannot carry over.
    assert {row["status"] for row in native} == {"absent"}
    # A child never sent a Stop (it ends with SubagentStop), so the subagent clause is a
    # documented guard, not a measured case.
    assert not any(row["event"] == "Stop" and row["subagent"] for row in native)


def test_every_negative_case_ends_without_an_end_turn_stop():
    native = [row for row in _trace() if row["source"] == "grok"]
    ends = {
        row["turn"]: (row["event"], row["reason"])
        for row in native
        if row["event"] in ("Stop", "StopCancelled", "StopFailure", "SubagentStop") and row["turn"]
    }
    assert ends["interrupt"] == ("StopCancelled", "user_interrupt")
    assert ends["offline-then-interrupt"] == ("StopCancelled", "user_interrupt")
    assert ends["permission-rejected"] == ("StopCancelled", "permission_rejected")
    assert ends["child"][0] == "SubagentStop"
    quits = [row for row in native if row["event"] == "Stop" and row["turn"] is None]
    assert quits and all(row["reason"] == "shutdown" for row in quits)
    # StopFailure was not observed: offline turns retried while busy. It stays unlicensed.
    assert not any(row["event"] == "StopFailure" for row in native)


def test_each_pane_hook_carries_its_own_pane_and_session():
    for row in _trace():
        if row["pane_managed_as"] is None:
            assert row["pane"] == "u" and row["session"] == "U"
            continue
        assert row["session"].split("-")[0] == row["pane_managed_as"]
    resumed = {row["session"] for row in _trace() if row["pane"] == "b2"}
    assert resumed == {"B"}


def test_claude_settings_hooks_run_in_grok_panes_unless_disabled():
    """The hazard Stage 3 must close: the session-end Stop reaches Claude-format hooks too."""
    claude = [row for row in _trace() if row["source"] == "claude-settings"]
    assert any(row["event"] == "Stop" and row["reason"] == "shutdown" for row in claude)
    assert not any(row["event"] == "StopCancelled" for row in claude)
    assert not any(row["pane"] == "c" for row in claude)
    assert not any(row["source"] == "cursor-flat" for row in _trace())
