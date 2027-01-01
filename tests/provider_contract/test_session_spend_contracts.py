"""An agent that states what a session used is read here, over files it would have written itself.

What each agent states, in which unit, and what "in" and "out" count, was measured in
docs/acceptance-session-spend.md.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from opencode_models import opencode_database

from remote_agents.adapters.agents import agy, claude, codex, cursor, opencode, pi
from remote_agents.adapters.agents.claude.paths import project_directory_name
from remote_agents.adapters.agents.claude.usage import ClaudeUsageReader
from remote_agents.adapters.agents.codex.usage import CodexUsageReader
from remote_agents.adapters.agents.opencode.usage import OpenCodeUsageReader
from remote_agents.adapters.agents.pi.extension import CONTEXT_FILE
from remote_agents.adapters.agents.pi.message_route import INBOX_DIRECTORY
from remote_agents.adapters.agents.pi.reported_context import ReportedContext
from remote_agents.adapters.agents.pi.usage import PiUsageReader
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.ports.agent_usage import AgentUsage, SessionSpend, UsageQuery
from remote_agents.ports.message_inbox import MessageInboxes
from remote_agents.ports.provider_descriptor import ProviderDescriptor

#: What builds a spend: a package that names it states one, and is driven below.
_STATES = "SessionSpend("

#: Each agent that states a spend: its reader over a session written under a folder, the query
#: that names the session, and what the record says that session used.
Written = Callable[[Path], tuple[object, UsageQuery, SessionSpend]]


def _query(profile: str, workspace: Path) -> UsageQuery:
    session = str(SessionId.new())
    return UsageQuery(ProfileId(profile), workspace, datetime.now(UTC), session_id=session)


def _codex_wrote(folder: Path) -> tuple[object, UsageQuery, SessionSpend]:
    query = replace(_query("codex", folder / "project"), resume_source_id="c")
    day = folder / "sessions" / f"{query.started_at:%Y/%m/%d}"
    day.mkdir(parents=True)
    total = {"input_tokens": 1413, "cached_input_tokens": 307, "output_tokens": 264}
    records = (
        {"type": "session_meta", "payload": {"id": "c", "cwd": str(query.workspace)}},
        {
            "type": "event_msg",
            "payload": {"type": "token_count", "info": {"total_token_usage": total}},
        },
    )
    lines = "\n".join(map(json.dumps, records))
    (day / "rollout-c.jsonl").write_text(lines + "\n", encoding="utf-8")
    reader = CodexUsageReader(sessions_root=folder / "sessions")
    return reader, query, SessionSpend(1106, 264)


def _opencode_wrote(folder: Path) -> tuple[object, UsageQuery, SessionSpend]:
    query = replace(_query("opencode", folder), resume_source_id="ses_1")
    database = opencode_database(folder, (10, None))
    connection = sqlite3.connect(database)
    for column, value in (
        ("cost", 0.091149),
        ("tokens_input", 20_014),
        ("tokens_output", 1_402),
        ("tokens_reasoning", 202),
        ("tokens_cache_write", 0),
    ):
        connection.execute(f"ALTER TABLE session_v2 ADD COLUMN {column}")
        connection.execute(f"UPDATE session_v2 SET {column} = ?", (value,))
    connection.commit()
    connection.close()
    return OpenCodeUsageReader(database=database), query, SessionSpend(20_014, 1_604, 0.091149)


def _pi_wrote(folder: Path) -> tuple[object, UsageQuery, SessionSpend]:
    query = _query("pi", folder)
    session = SessionId.parse(query.session_id or "")
    inboxes = MessageInboxes(folder / INBOX_DIRECTORY)
    assert inboxes.make(session) is not None
    left = inboxes.folder(session) / CONTEXT_FILE
    left.write_text('{"input": 412000, "output": 38000, "cost": 1.84}', encoding="utf-8")
    left.chmod(0o600)
    reader = PiUsageReader(ReportedContext(folder))
    return reader, query, SessionSpend(412_000, 38_000, 1.84)


def _claude_wrote(folder: Path) -> tuple[object, UsageQuery, SessionSpend]:
    query = replace(_query("claude", folder / "project"), resume_source_id="conversation")
    transcripts = folder / "projects" / project_directory_name(query.workspace)
    transcripts.mkdir(parents=True)
    usage = {"input_tokens": 1009, "cache_creation_input_tokens": 97, "output_tokens": 211}
    line = {"type": "assistant", "message": {"id": "msg_1", "usage": usage}}
    (transcripts / "conversation.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    records = folder / "records"
    records.mkdir()
    (records / f"{query.session_id}.json").write_text('{"cost_usd": 0.00664785}', encoding="utf-8")
    reader = ClaudeUsageReader(sessions_root=folder / "projects", context_directory=records)
    return reader, query, SessionSpend(1106, 211, 0.00664785, cost_estimated=True)


_WRITTEN: dict[str, Written] = {
    "claude": _claude_wrote,
    "codex": _codex_wrote,
    "opencode": _opencode_wrote,
    "pi": _pi_wrote,
}


def _spend(reader: object, query: UsageQuery) -> SessionSpend | None:
    """What a reader says a session used, refused where no session can have used it."""
    usage: AgentUsage | None = reader.read(query)  # type: ignore[attr-defined]
    spend = None if usage is None else usage.spend
    if spend is not None:
        assert spend.tokens_in >= 0 and spend.tokens_out >= 0
        if spend.cost_usd is not None:
            assert math.isfinite(spend.cost_usd) and spend.cost_usd >= 0
            assert not spend.cost_usd or spend.tokens_in or spend.tokens_out
    return spend


def _states_a_spend(package: Path) -> bool:
    return any(_STATES in path.read_text(encoding="utf-8") for path in package.rglob("*.py"))


def test_an_agent_that_states_a_spend_is_driven_here(descriptor: ProviderDescriptor) -> None:
    (package,) = [
        Path(vertical.__file__).parent
        for vertical in (agy, claude, codex, cursor, opencode, pi)
        if vertical.descriptor().profile_id == descriptor.profile_id
    ]
    assert _states_a_spend(package) is (str(descriptor.profile_id) in _WRITTEN)


@pytest.mark.parametrize("profile", sorted(_WRITTEN))
def test_a_session_used_what_its_agent_wrote(tmp_path: Path, profile: str) -> None:
    reader, query, expected = _WRITTEN[profile](tmp_path)
    assert _spend(reader, query) == expected


@pytest.mark.parametrize(
    "stated",
    [
        (-1, 5, None),
        (5, -1, None),
        (5, 5, -0.01),
        (5, 5, math.nan),
        (5, 5, math.inf),
        (0, 0, 1.84),
    ],
    ids=["in", "out", "cost", "no number", "no end", "a cost with no tokens"],
)
def test_a_reader_that_states_an_impossible_spend_fails(
    tmp_path: Path, stated: tuple[int, int, float | None]
) -> None:
    reader = SimpleNamespace(read=lambda _query: AgentUsage(spend=SessionSpend(*stated)))
    with pytest.raises((ValueError, AssertionError)):
        _spend(reader, _query("pi", tmp_path))


def test_a_reader_that_states_none_passes(tmp_path: Path) -> None:
    for usage in (None, AgentUsage()):
        reader = SimpleNamespace(read=lambda _query, usage=usage: usage)
        assert _spend(reader, _query("pi", tmp_path)) is None
