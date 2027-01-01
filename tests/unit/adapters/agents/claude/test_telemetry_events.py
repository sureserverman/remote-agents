"""What one event of Claude's export says, in the names measured in the record."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from remote_agents.adapters.agents.claude.telemetry_events import telemetry_event

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def read(name: str, **attributes: object):
    said = {key.replace("__", "."): value for key, value in attributes.items()}
    return telemetry_event(name, NOW, said)


def test_a_tool_that_was_allowed_begins_and_its_result_ends_it() -> None:
    begun = read("tool_decision", tool_name="Bash", tool_use_id="t1", decision="accept")
    ended = read("tool_result", tool_name="Bash", tool_use_id="t1", success="true")
    assert (begun.tool, begun.begins, begun.ends) == ("Bash", "t1", "")
    assert (ended.tool, ended.begins, ended.ends) == ("Bash", "", "t1")


def test_a_tool_that_was_refused_does_not_begin() -> None:
    assert read("tool_decision", tool_name="Bash", tool_use_id="t1", decision="reject").begins == ""


@pytest.mark.parametrize("name", ["tool_decision", "tool_result"])
def test_a_helpers_tool_is_activity_and_not_the_sessions_step(name: str) -> None:
    said = read(name, tool_name="Bash", tool_use_id="t1", decision="accept", agent_id="a1")
    assert (said.name, said.begins, said.ends, said.tool) == (name, "", "", "")


def test_new_input_is_what_was_not_read_from_the_cache() -> None:
    said = read(
        "api_request",
        session__id="c1",
        input_tokens=4,
        cache_creation_tokens=1000,
        cache_read_tokens=50_000,
        output_tokens=42,
        cost_usd=0.5,
        agent_id="a1",
    )
    assert (said.tokens_in, said.tokens_out, said.cost_usd) == (1004, 42, 0.5)
    assert said.conversation == "c1"


@pytest.mark.parametrize("cost", [float("inf"), -0.1, "1", True, None])
def test_a_cost_that_makes_no_sense_is_none_at_all(cost: object) -> None:
    assert read("api_request", cost_usd=cost).cost_usd == 0


@pytest.mark.parametrize(
    "name", ["plugin_loaded", "hook_registered", "hook_execution_start", "skill_activated", "new"]
)
def test_what_is_no_work_says_nothing(name: str) -> None:
    assert read(name) is None


@pytest.mark.parametrize("name", ["Bash", "mcp__git-hub__list_issues", "mcp_tool"])
def test_a_tools_name_is_kept_as_it_is(name: str) -> None:
    assert read("tool_result", tool_name=name).tool == name


@pytest.mark.parametrize("name", ["a b", "x\n", "é", "x" * 129, "", 3, None])
def test_what_is_no_name_is_dropped(name: object) -> None:
    assert read("tool_result", tool_name=name).tool == ""
