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
    assert all(cases[name]["capture"] is not None for name in known)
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
