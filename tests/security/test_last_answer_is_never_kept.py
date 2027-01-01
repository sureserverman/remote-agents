"""An agent's last answer is read, handed to the one who asked, and kept nowhere.

It is the agent's own words in full, which no other part of this project holds: not in the state
folder, not in a row of the store, not in a line of the log.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from codex_daemon import THREAD, AnsweringDaemon, _client, refused, said, turn
from loopback_http import ThreadingLoopbackServer

from remote_agents.adapters.agents.codex.last_answer import CodexLastAnswer
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.last_answer import OpenCodeLastAnswer
from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.application.last_answer import LastAnswers
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.last_answer import AnswerState, LastAnswerReader

_MARKER = "zq-answer-91ab04-never-kept"


@contextlib.asynccontextmanager
async def _codex(*, refuses: bool) -> AsyncIterator[LastAnswerReader]:
    async with AnsweringDaemon() as daemon:
        daemon.thread()
        daemon.turns[THREAD] = [turn(said(_MARKER))]
        daemon.refusal = refused(f"no: {_MARKER}") if refuses else None

        async def proven(_session: SessionId) -> str | None:
            return THREAD

        async def title(_session: SessionId) -> str:
            return "Fix the tabs | project"

        yield CodexLastAnswer(_client(daemon.path)[0], proven, title)


@contextlib.asynccontextmanager
async def _opencode(*, refuses: bool) -> AsyncIterator[LastAnswerReader]:
    """Over a real server on this computer, since it is the client's own read that is looked at."""
    content = [{"type": "text", "text": _MARKER}]
    page = {"data": [{"type": "assistant", "finish": "stop", "content": content}]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:
            pass

        def do_GET(self) -> None:
            path = self.path.partition("?")[0]
            told = {"data": [{"id": "ses_own", "title": "Fix the tabs"}]}
            if path.endswith("/message"):
                told = {"message": _MARKER} if refuses else page
            elif path != "/api/session":
                told = {"data": {"title": "Fix the tabs"}}
            body = json.dumps(told).encode()
            self.send_response(500 if refuses else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class Servers:
        async def address(self, _session: SessionId) -> AgentServerAddress:
            return AgentServerAddress(f"http://127.0.0.1:{server.server_port}", "pw")

        async def conversation(self, _session: SessionId) -> str:
            return "ses_own"

    async def title(_session: SessionId) -> str:
        return "OC | Fix the tabs"

    with ThreadingLoopbackServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield OpenCodeLastAnswer(OpenCodeControl(Servers()), title)
        finally:
            server.shutdown()


#: Each agent whose answer is read, over a stand-in whose last answer, or refusal, holds the marker.
_READERS: dict[str, Callable[..., contextlib.AbstractAsyncContextManager[LastAnswerReader]]] = {
    "codex": _codex,
    "opencode": _opencode,
}


def _files_with_the_marker(root: Path) -> list[str]:
    return sorted(
        str(path.relative_to(root))
        for path in root.rglob("*")
        if path.is_file() and _MARKER.encode() in path.read_bytes()
    )


def test_every_agent_with_a_reader_is_looked_at_here() -> None:
    declared = {str(each.profile_id) for each in provider_descriptors() if each.last_answer}
    assert declared == set(_READERS)


@pytest.mark.parametrize("refuses", [False, True])
@pytest.mark.parametrize("profile", sorted(_READERS))
async def test_a_read_leaves_no_word_of_the_answer(
    profile: str,
    refuses: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    # Every place a file could go unasked: the home and the temporary folder are looked at too.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    connection = open_database(tmp_path / "state.sqlite3", migrations=MIGRATIONS)
    store = SQLiteSessionStore(connection)
    record = SessionRecord(
        SessionId.new(),
        ProjectId("project"),
        ProfileId(profile),
        SessionDisplayIdentity("project", profile, "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )
    await store.save(record)

    async with _READERS[profile](refuses=refuses) as reader:
        answers = LastAnswers(store, {record.profile_id: reader})
        shown = await answers.read(record.session_id, max_lines=500, max_bytes=128 * 1024)

    if refuses:
        assert shown.state is AnswerState.UNREACHABLE
    else:
        assert shown.text == _MARKER, "the answer was not read, so nothing was looked at"
    assert _MARKER not in repr(shown)
    assert _files_with_the_marker(tmp_path) == []
    assert _MARKER not in "\n".join(connection.iterdump())
    assert _MARKER not in caplog.text
    connection.close()
