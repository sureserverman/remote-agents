"""What Claude's export adds up to is the session's spend, where it heard everything."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.agents.claude.paths import project_directory_name
from remote_agents.adapters.agents.claude.usage import ClaudeUsageReader
from remote_agents.adapters.agents.session_telemetry import FileTelemetryRecords
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import SessionSpend, UsageQuery
from remote_agents.ports.session_telemetry import AgentEvent

NOW = datetime(2027, 1, 1, tzinfo=UTC)
WRITTEN = SessionSpend(1106, 211, 0.25, cost_estimated=True)


class Files:
    """A conversation of one answer, the status line's cost, and what the export said."""

    def __init__(self, folder: Path, *, cost: float | None = 0.25) -> None:
        self.folder, self.records = folder, FileTelemetryRecords(folder / "activity")
        transcripts = folder / "projects" / project_directory_name(folder / "work")
        transcripts.mkdir(parents=True)
        usage = {"input_tokens": 1009, "cache_creation_input_tokens": 97, "output_tokens": 211}
        line = {"type": "assistant", "message": {"id": "msg_1", "usage": usage}}
        (transcripts / "conversation.jsonl").write_text(json.dumps(line) + "\n")
        (folder / "hop").mkdir()
        (folder / "hop" / "s1.json").write_text(json.dumps({"cost_usd": cost}))

    def export(self, tokens_in: int, tokens_out: int, cost: float, of: str = "conversation"):
        event = AgentEvent(
            "api_request",
            NOW,
            of,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
        )
        self.records.add("s1", [event])

    def spend(self, records: object = ...) -> SessionSpend | None:
        reader = ClaudeUsageReader(
            sessions_root=self.folder / "projects",
            context_directory=self.folder / "hop",
            telemetry=self.records if records is ... else records,
        )
        query = UsageQuery(
            ProfileId("claude"), self.folder / "work", NOW, "conversation", session_id="s1"
        )
        return reader.read(query).spend


def test_the_exports_totals_take_the_place_of_the_status_lines_cost(tmp_path: Path) -> None:
    files = Files(tmp_path)
    assert files.spend() == WRITTEN
    files.export(1400, 260, 0.31)
    assert files.spend() == SessionSpend(1400, 260, 0.31, cost_estimated=True)


def test_an_export_alone_states_the_cost(tmp_path: Path) -> None:
    files = Files(tmp_path, cost=None)
    files.export(1106, 211, 0.3)
    assert files.spend() == SessionSpend(1106, 211, 0.3, cost_estimated=True)


@pytest.mark.parametrize(
    "heard",
    [(1105, 300, 0.5), (2000, 210, 0.5), (2000, 300, 0.24)],
    ids=["new input", "answers", "cost"],
)
def test_an_export_that_missed_something_is_not_the_spend(tmp_path: Path, heard) -> None:
    """A service that was stopped, or a conversation that was resumed: the sums are too low."""
    files = Files(tmp_path)
    files.export(*heard)
    assert files.spend() == WRITTEN


def test_the_sums_of_another_conversation_are_not_this_ones(tmp_path: Path) -> None:
    files = Files(tmp_path)
    files.export(9000, 9000, 9.0, of="before the clear")
    assert files.spend() == WRITTEN


def test_an_export_that_cannot_be_read_costs_nothing(tmp_path: Path) -> None:
    files = Files(tmp_path)
    for records in (None, FileTelemetryRecords(tmp_path / "nowhere")):
        assert files.spend(records) == WRITTEN
