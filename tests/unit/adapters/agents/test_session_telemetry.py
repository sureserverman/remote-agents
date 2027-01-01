"""The one private file of what a session's export said last, and of what it added up to."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.agents.session_telemetry import FileTelemetryRecords
from remote_agents.ports.session_telemetry import AgentEvent

NOW = datetime(2027, 1, 1, 12, tzinfo=UTC)


def told(name: str = "api_request", *, after: int = 0, **more: object) -> AgentEvent:
    return AgentEvent(name, NOW + timedelta(seconds=after), **({"conversation": "c1"} | more))


def test_it_adds_up_over_requests_and_restarts(tmp_path: Path) -> None:
    FileTelemetryRecords(tmp_path).add(
        "s1", [told(tokens_in=10, tokens_out=2, cost_usd=0.5), told("tool_result", tool="Bash")]
    )
    FileTelemetryRecords(tmp_path).add("s1", [told(after=3, tokens_in=5, cost_usd=0.25)])
    kept = FileTelemetryRecords(tmp_path).read("s1")
    assert (kept.tokens_in, kept.tokens_out, kept.cost_usd) == (15, 2, 0.75)
    assert (kept.event, kept.tool, kept.at) == ("api_request", "Bash", NOW + timedelta(seconds=3))
    assert kept.is_of("c1") and not kept.is_of("c2") and not kept.is_of(None)


def test_a_new_conversation_starts_from_nothing(tmp_path: Path) -> None:
    records = FileTelemetryRecords(tmp_path)
    records.add("s1", [told(tokens_in=10), told(tokens_in=7, conversation="c2")])
    assert records.read("s1").tokens_in == 7
    assert records.read("s1").is_of("c2")


def test_an_older_event_does_not_take_the_place_of_a_newer(tmp_path: Path) -> None:
    records = FileTelemetryRecords(tmp_path)
    records.add("s1", [told("tool_result", after=9), told("user_prompt", after=2)])
    assert (records.read("s1").event, records.read("s1").at) == (
        "tool_result",
        NOW + timedelta(seconds=9),
    )


@pytest.mark.parametrize("name", ["../s1", "", "-x", "a/b"])
def test_a_name_that_is_no_session_is_nothing(tmp_path: Path, name: str) -> None:
    records = FileTelemetryRecords(tmp_path)
    records.add(name, [told()])
    assert records.read(name) is None
    assert not (tmp_path / "telemetry").exists()


@pytest.mark.parametrize(
    "said",
    [
        b"",
        b"[]",
        b"{",
        b"[" * 1500,
        b'{"event": "x"}',
        b'{"event": "x", "at_ms": 1, "tool": "", "in": -1, "out": 0, "cost": 0, "of": ""}',
        b'{"event": "x", "at_ms": 1, "tool": "", "in": 0, "out": 0, "cost": NaN, "of": ""}',
        b'{"event": "x", "at_ms": 9e99, "tool": "", "in": 0, "out": 0, "cost": 0, "of": ""}',
        b" " * 5000,
    ],
)
def test_a_file_that_makes_no_sense_is_none_and_is_replaced(tmp_path: Path, said: bytes) -> None:
    records = FileTelemetryRecords(tmp_path)
    records.add("s1", [told(tokens_in=10)])
    path = tmp_path / "telemetry" / "s1"
    path.write_bytes(said)
    assert records.read("s1") is None
    records.add("s1", [told(tokens_in=3)])
    assert records.read("s1").tokens_in == 3


def test_a_file_someone_else_can_read_or_a_link_is_none(tmp_path: Path) -> None:
    records = FileTelemetryRecords(tmp_path)
    records.add("s1", [told()])
    path = tmp_path / "telemetry" / "s1"
    os.chmod(path, 0o644)
    assert records.read("s1") is None
    path.chmod(0o600)
    path.rename(tmp_path / "elsewhere")
    path.symlink_to(tmp_path / "elsewhere")
    assert records.read("s1") is None


def test_a_session_that_ended_leaves_nothing(tmp_path: Path) -> None:
    records = FileTelemetryRecords(tmp_path)
    records.forget_except(frozenset())
    for session in ("s1", "s2"):
        records.add(session, [told()])
    abandoned = tmp_path / "telemetry" / ".pending-old"
    abandoned.touch()
    os.utime(abandoned, (0, 0))
    records.forget_except(frozenset({"s2"}))
    assert [path.name for path in (tmp_path / "telemetry").iterdir()] == ["s2"]
