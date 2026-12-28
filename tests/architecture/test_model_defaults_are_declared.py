"""Each provider's model default declaration matches its record's verdict.

The record `docs/acceptance-model-defaults.md` is the measurement; every descriptor's
declaration is read against the verdict, launch words and effort levels written there.
"""

from __future__ import annotations

import re
from pathlib import Path

from remote_agents.domain.model_defaults import ModelDefaultWay
from remote_agents.domain.profiles import _MODEL_ARGUMENTS

_RECORD = Path(__file__).resolve().parents[2] / "docs" / "acceptance-model-defaults.md"
_NAMES = {
    "Claude": "claude",
    "Grok": "cursor-agent",
    "Pi": "pi",
    "Codex": "codex",
    "OpenCode": "opencode",
    "Antigravity": "agy",
}


def _record_text() -> str:
    return _RECORD.read_text(encoding="utf-8")


def _verdicts() -> dict[str, str]:
    verdicts = dict(re.findall(r"^Verdict \(([^)]+)\): (.+)$", _record_text(), re.MULTILINE))
    assert set(verdicts) == set(_NAMES), "the record must hold one verdict for every agent"
    return verdicts


def _table_cells() -> dict[str, list[str]]:
    rows = {}
    for line in _record_text().splitlines():
        if not line.startswith("| "):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if cells and cells[0] in _NAMES:
            rows[cells[0]] = cells
    assert set(rows) == set(_NAMES), "the record's table must hold a row for every agent"
    return rows


def _launch_efforts(agent: str) -> tuple[str, ...]:
    cell = _table_cells()[agent][2]
    first = cell.split(";")[0]
    levels = tuple(re.findall(r"`([^`]+)`", first))
    assert levels, f"{agent}'s effort levels could not be read off the record"
    return levels


def test_every_descriptor_declaration_matches_its_records_verdict() -> None:
    from remote_agents.adapters.agents.registry import provider_descriptors

    descriptors = {str(descriptor.profile_id): descriptor for descriptor in provider_descriptors()}
    verdicts = _verdicts()
    for agent, profile in _NAMES.items():
        declared = descriptors[profile].model_defaults
        verdict = verdicts[agent]
        if verdict == "told at launch":
            assert declared is not None, f"{profile} declares no model default"
            assert declared.way is ModelDefaultWay.LAUNCH
            assert declared.launch_arguments("model-x", declared.effort_levels[0])
            assert profile in _MODEL_ARGUMENTS
        elif verdict == "told after launch":
            assert declared is not None, f"{profile} declares no model default"
            assert declared.way is ModelDefaultWay.AFTER_LAUNCH
            assert declared.launch_arguments("model-x", None) == ()
            assert profile not in _MODEL_ARGUMENTS
        elif verdict == "not offered":
            assert declared is None
            assert profile not in _MODEL_ARGUMENTS
        else:
            raise AssertionError(f"unknown verdict for {agent}: {verdict!r}")


def test_every_launch_agents_effort_levels_match_its_record() -> None:
    from remote_agents.adapters.agents.registry import provider_descriptors

    descriptors = {str(descriptor.profile_id): descriptor for descriptor in provider_descriptors()}
    for agent, profile in _NAMES.items():
        verdict = _verdicts()[agent]
        if verdict != "told at launch":
            continue
        declared = descriptors[profile].model_defaults
        assert declared is not None
        assert declared.effort_levels == _launch_efforts(agent), (
            f"{profile}'s declared levels differ from the record"
        )


def test_the_word_table_has_no_entry_for_an_agent_told_after_launch() -> None:
    verdicts = _verdicts()
    for agent, profile in _NAMES.items():
        if verdicts[agent] == "told after launch":
            assert profile not in _MODEL_ARGUMENTS
