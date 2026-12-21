"""An OpenCode session's context window, as OpenCode's own server states it (DEC-061).

The model list is the shape 2.6.4 answered `GET /api/model` with on 2026-12-21, cut to the
fields this project reads and the ones it must not keep.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from remote_agents.adapters.agents import opencode
from remote_agents.adapters.agents.opencode.usage import ModelWindows, OpenCodeUsageReader
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import ContextWindow, UsageQuery

LAUNCHED = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
FLASH = ("ollama-cloud", "deepseek-v4.1-flash:1214")
PRO = ("ollama-cloud", "deepseek-v4-pro")
WINDOWS = {FLASH: 1_048_576, PRO: 262_144}


def _row(provider: str, model: str, context: object) -> dict:
    return {
        "id": model,
        "modelID": model,
        "providerID": provider,
        "settings": {"apiKey": "must-not-be-kept"},
        "limit": {"context": context, "output": 32_000},
    }


def _list(windows: dict[tuple[str, str], object] = WINDOWS) -> dict:
    return {
        "location": {"directory": "/somewhere"},
        "data": [_row(provider, model, context) for (provider, model), context in windows.items()],
    }


class Clock:
    def __init__(self) -> None:
        self.now = LAUNCHED

    def __call__(self) -> datetime:
        return self.now

    def forward(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class Server:
    """OpenCode's model route, answered from a script."""

    def __init__(self, status: int = 200, document: object = None) -> None:
        self.status, self.document = status, _list() if document is None else document
        self.paths: list[str] = []

    def __call__(self, address, path: str, timeout: float) -> tuple[int, object]:
        self.paths.append(path)
        return self.status, self.document


@pytest.fixture
def home(tmp_path: Path) -> Path:
    _record(tmp_path, "http://127.0.0.1:49374")
    return tmp_path


def _record(home: Path, url: str, *, pid: int = 4242) -> None:
    path = home / ".local" / "state" / "opencode" / "service.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {"id": "svc", "version": "2.6.4", "url": url, "pid": pid, "password": "not-real"}
    path.write_text(json.dumps(document), encoding="utf-8")


def _windows(home: Path, server, clock: Clock | None = None, *, listens=True) -> ModelWindows:
    return ModelWindows(
        home=home, transport=server, now=clock or Clock(), listens=lambda *_: listens
    )


def _database(home: Path, *turns: tuple[int | None, tuple[str, str] | None]) -> Path:
    """One v2 session whose assistant rows, oldest first, carry these counts and models."""
    path = home / "opencode.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE session_v2 (id TEXT, directory TEXT, parent_id TEXT);"
        "CREATE TABLE session_message (session_id TEXT, type TEXT, time_created INTEGER,"
        " seq INTEGER, data TEXT);"
    )
    connection.execute("INSERT INTO session_v2 VALUES ('ses_1', ?, NULL)", (str(home),))
    for seq, (count, model) in enumerate(turns):
        data: dict = {}
        if count is not None:
            data["tokens"] = {
                "input": count,
                "output": 0,
                "reasoning": 0,
                "cache": {"read": 0, "write": 0},
            }
        if model is not None:
            data["model"] = {"id": model[1], "providerID": model[0], "variant": "high"}
        connection.execute(
            "INSERT INTO session_message VALUES ('ses_1', 'assistant', 1, ?, ?)",
            (seq, json.dumps(data)),
        )
    connection.commit()
    connection.close()
    return path


def _context(home: Path, windows: ModelWindows | None, database: Path) -> ContextWindow | None:
    reader = OpenCodeUsageReader(database=database, windows=windows)
    usage = reader.read(UsageQuery(ProfileId("opencode"), home, LAUNCHED, resume_source_id="ses_1"))
    assert usage is not None
    return usage.context


def test_the_count_is_answered_with_the_window_the_server_states(home: Path) -> None:
    server = Server()

    context = _context(home, _windows(home, server), _database(home, (52_428, FLASH)))

    assert context == ContextWindow(52_428, 1_048_576)
    assert not context.limit_declared, "OpenCode published it; nobody declared it"
    assert server.paths == ["/api/model"]


def test_the_window_is_the_servers_figure_and_no_table_of_ours(home: Path) -> None:
    server = Server(document=_list({FLASH: 777_777}))

    context = _context(home, _windows(home, server), _database(home, (10, FLASH)))

    assert context == ContextWindow(10, 777_777)


def test_an_older_conversation_names_its_model_the_older_way(home: Path) -> None:
    path = home / "v1.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE session (id TEXT, directory TEXT);"
        "CREATE TABLE message (session_id TEXT, time_created INTEGER, data TEXT);"
    )
    connection.execute("INSERT INTO session VALUES ('ses_1', ?)", (str(home),))
    data = {
        "role": "assistant",
        "providerID": PRO[0],
        "modelID": PRO[1],
        "tokens": {"total": 9_000},
    }
    connection.execute("INSERT INTO message VALUES ('ses_1', 1, ?)", (json.dumps(data),))
    connection.commit()
    connection.close()

    assert _context(home, _windows(home, Server()), path) == ContextWindow(9_000, 262_144)


def test_a_session_that_switched_models_uses_its_newest_counted_row(home: Path) -> None:
    """The newest row of all is a turn still opening: it has a model and no count."""
    database = _database(home, (100, FLASH), (200, PRO), (None, FLASH))

    assert _context(home, _windows(home, Server()), database) == ContextWindow(200, 262_144)


@pytest.mark.parametrize(
    "model",
    [("ollama-cloud", "unlisted"), ("another-provider", FLASH[1]), None],
    ids=["unlisted", "same-name-elsewhere", "row-names-none"],
)
def test_a_model_the_server_does_not_list_answers_the_count_alone(home: Path, model) -> None:
    context = _context(home, _windows(home, Server()), _database(home, (100, model)))

    assert context == ContextWindow(100)


@pytest.mark.parametrize(
    "server",
    [
        Server(status=0),
        Server(status=401),
        Server(status=500, document=_list()),
        Server(document="not json"),
        Server(document=[]),
        Server(document={"data": None}),
        Server(document={"data": "rows"}),
        Server(document={"data": [None, 3, {}, {"id": 1, "providerID": 2, "limit": 3}]}),
        *(
            Server(document=_list({FLASH: context}))
            for context in (None, 0, -1, True, "1048576", 1.5)
        ),
    ],
)
def test_an_unreadable_list_answers_the_count_alone(home: Path, server: Server) -> None:
    context = _context(home, _windows(home, server), _database(home, (100, FLASH)))

    assert context == ContextWindow(100)
    assert server.paths == ["/api/model"]


def test_one_malformed_row_does_not_lose_the_others(home: Path) -> None:
    document = _list()
    document["data"].insert(0, {"id": FLASH[1], "providerID": FLASH[0], "limit": None})

    context = _context(
        home, _windows(home, Server(document=document)), _database(home, (100, FLASH))
    )

    assert context == ContextWindow(100, 1_048_576)


def test_no_service_or_a_stranger_on_its_port_is_sent_nothing(home: Path) -> None:
    server, database = Server(), _database(home, (100, FLASH))

    assert _context(home, _windows(home, server, listens=False), database) == ContextWindow(100)
    assert _context(home, _windows(home, server, listens=None), database) == ContextWindow(100)
    (home / ".local" / "state" / "opencode" / "service.json").unlink()
    assert _context(home, _windows(home, server), database) == ContextWindow(100)
    assert server.paths == []


def test_the_list_is_asked_once_in_five_minutes_however_many_sessions_are_read(home: Path) -> None:
    server, clock, database = Server(), Clock(), _database(home, (100, FLASH))
    windows = _windows(home, server, clock)
    start = threading.Barrier(8)

    def read() -> None:
        start.wait()
        assert _context(home, windows, database) == ContextWindow(100, 1_048_576)

    readers = [threading.Thread(target=read) for _ in range(8)]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join()
    clock.forward(299)
    _context(home, windows, database)
    assert server.paths == ["/api/model"]

    clock.forward(1)
    server.document = _list({FLASH: 500_000})
    assert _context(home, windows, database) == ContextWindow(100, 500_000)
    assert len(server.paths) == 2


def test_a_server_that_fails_is_not_asked_again_on_every_read(home: Path) -> None:
    server, clock, database = Server(status=0), Clock(), _database(home, (100, FLASH))
    windows = _windows(home, server, clock)

    for _ in range(5):
        _context(home, windows, database)
        clock.forward(50)
    assert len(server.paths) == 1


def test_an_empty_list_is_a_server_still_starting_and_is_asked_again_soon(home: Path) -> None:
    """Measured on 2.6.4: the first answer after a start held no models, the next held 41."""
    server, clock = Server(document=_list({})), Clock()
    windows, database = _windows(home, server, clock), _database(home, (100, FLASH))
    assert _context(home, windows, database) == ContextWindow(100)
    assert _context(home, windows, database) == ContextWindow(100)
    assert len(server.paths) == 1, "not on every read either"

    clock.forward(10)
    server.document = _list()

    assert _context(home, windows, database) == ContextWindow(100, 1_048_576)


def test_a_slow_server_costs_a_bounded_wait_and_answers_the_count_alone(home: Path) -> None:
    release, seen = threading.Event(), []

    class Slow(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append((self.path, self.headers["Authorization"]))
            release.wait(10)

        def log_message(self, *_args) -> None: ...

    listener = HTTPServer(("127.0.0.1", 0), Slow)
    serving = threading.Thread(target=listener.handle_request)
    serving.start()
    _record(home, f"http://127.0.0.1:{listener.server_port}")
    windows = ModelWindows(home=home, now=Clock(), listens=lambda *_: True, timeout=0.2)
    try:
        begun = time.monotonic()
        context = _context(home, windows, _database(home, (100, FLASH)))
        took = time.monotonic() - begun
    finally:
        release.set()
        serving.join()
        listener.server_close()

    assert context == ContextWindow(100)
    assert took < 5
    assert [path for path, _ in seen] == ["/api/model"] and seen[0][1].startswith("Basic ")


def test_nothing_but_the_ids_and_the_windows_is_kept(home: Path) -> None:
    windows = _windows(home, Server())
    _context(home, windows, _database(home, (100, FLASH)))

    assert "must-not-be-kept" not in repr(vars(windows))


@pytest.mark.parametrize("switch", [None, lambda: "off"], ids=["no-switch", "switch-off"])
def test_the_shipped_reader_asks_the_service_of_the_home_it_was_given(
    home: Path, switch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever the limits switch says: the window is not an account read."""
    data = home / "data"
    (data / "opencode").mkdir(parents=True)
    _database(home, (100, FLASH)).rename(data / "opencode" / "opencode.db")
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)

    class Listing(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps(_list()).encode()
            self.send_response(200 if self.path == "/api/model" else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None: ...

    listener = HTTPServer(("127.0.0.1", 0), Listing)
    serving = threading.Thread(target=listener.serve_forever)
    serving.start()
    # This process really holds the port, so the reader's own check of that runs too.
    _record(home, f"http://127.0.0.1:{listener.server_port}", pid=os.getpid())
    reader = opencode.descriptor(limits_switch=switch, home=home).usage
    try:
        usage = reader.read(
            UsageQuery(ProfileId("opencode"), home, LAUNCHED, resume_source_id="ses_1")
        )
    finally:
        listener.shutdown()
        serving.join()
        listener.server_close()

    assert usage is not None and usage.context == ContextWindow(100, 1_048_576)
