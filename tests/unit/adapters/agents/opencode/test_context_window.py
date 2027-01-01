"""An OpenCode session's context window, as OpenCode's own server states it (DEC-061).

The model list and the database are `opencode_models`' fixtures, measured on 2.6.4.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from loopback_http import LoopbackServer
from opencode_models import FLASH, PRO, model_list, opencode_database, service_record

from remote_agents.adapters.agents import opencode
from remote_agents.adapters.agents.opencode import pairing
from remote_agents.adapters.agents.opencode.usage import ModelWindows, OpenCodeUsageReader
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import AgentUsage, ContextWindow, SessionSpend, UsageQuery

LAUNCHED = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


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
        self.status, self.document = status, model_list() if document is None else document
        self.paths: list[str] = []
        self.takes = 0.0

    def __call__(self, address, path: str, timeout: float) -> tuple[int, object]:
        self.paths.append(path)
        time.sleep(self.takes)
        return self.status, self.document


@pytest.fixture
def home(tmp_path: Path) -> Path:
    service_record(tmp_path, "http://127.0.0.1:49374")
    return tmp_path


def _windows(
    home: Path, server, clock: Clock | None = None, *, listens=True, wait=lambda _: None
) -> ModelWindows:
    return ModelWindows(
        home=home, transport=server, now=clock or Clock(), listens=lambda *_: listens, wait=wait
    )


def _context(home: Path, windows: ModelWindows | None, database: Path) -> ContextWindow | None:
    reader = OpenCodeUsageReader(database=database, windows=windows)
    usage = reader.read(UsageQuery(ProfileId("opencode"), home, LAUNCHED, resume_source_id="ses_1"))
    assert usage is not None
    return usage.context


def test_the_count_is_answered_with_the_window_the_server_states(home: Path) -> None:
    server = Server()

    context = _context(home, _windows(home, server), opencode_database(home, (52_428, FLASH)))

    assert context == ContextWindow(52_428, 1_048_576)
    assert not context.limit_declared, "OpenCode published it; nobody declared it"
    assert server.paths == ["/api/model"]


def test_the_window_is_the_servers_figure_and_no_table_of_ours(home: Path) -> None:
    server = Server(document=model_list({FLASH: 777_777}))

    context = _context(home, _windows(home, server), opencode_database(home, (10, FLASH)))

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
    database = opencode_database(home, (100, FLASH), (200, PRO), (None, FLASH))

    assert _context(home, _windows(home, Server()), database) == ContextWindow(200, 262_144)


@pytest.mark.parametrize(
    "model",
    [("ollama-cloud", "unlisted"), ("another-provider", FLASH[1]), None],
    ids=["unlisted", "same-name-elsewhere", "row-names-none"],
)
def test_a_model_the_server_does_not_list_answers_the_count_alone(home: Path, model) -> None:
    context = _context(home, _windows(home, Server()), opencode_database(home, (100, model)))

    assert context == ContextWindow(100)


@pytest.mark.parametrize(
    "server",
    [
        Server(status=0),
        Server(status=401),
        Server(status=500, document=model_list()),
        Server(document="not json"),
        Server(document=[]),
        Server(document={"data": None}),
        Server(document={"data": "rows"}),
        Server(document={"data": [None, 3, {}, {"id": 1, "providerID": 2, "limit": 3}]}),
        *(
            Server(document=model_list({FLASH: context}))
            for context in (None, 0, -1, True, "1048576", 1.5)
        ),
    ],
)
def test_an_unreadable_list_answers_the_count_alone(home: Path, server: Server) -> None:
    context = _context(home, _windows(home, server), opencode_database(home, (100, FLASH)))

    assert context == ContextWindow(100)
    assert set(server.paths) == {"/api/model"} and len(server.paths) <= 7


class Filling(Server):
    """A service that just started: OpenCode 2.6.4 lists one provider after another."""

    def __init__(self, *lists: object) -> None:
        super().__init__(document=lists[0])
        self.lists, self.waited = list(lists), []

    def wait(self, seconds: float) -> None:
        self.waited.append(seconds)
        if len(self.lists) > 1:
            self.lists.pop(0)
        self.document = self.lists[0]


def test_a_list_still_filling_is_followed_until_it_names_the_model(home: Path) -> None:
    """Measured after a start: 0, 31, 41 and 43 models within half a second. A first read that
    found none, or a part without this model, left the row without its bar for minutes."""
    server = Filling(model_list({}), model_list({PRO: 262_144}), model_list())
    windows = _windows(home, server, wait=server.wait)

    context = _context(home, windows, opencode_database(home, (100, FLASH)))

    assert context == ContextWindow(100, 1_048_576)
    assert len(server.waited) == 2 and sum(server.waited) <= 1.5


def test_a_part_of_the_list_that_named_one_model_is_not_the_last_word_on_another(
    home: Path,
) -> None:
    server = Filling(model_list({PRO: 262_144}), model_list())
    windows = _windows(home, server, wait=server.wait)

    assert windows.of(PRO) == 262_144
    assert server.waited == [], "nothing to wait for"
    assert windows.of(FLASH) == 1_048_576


def test_a_model_the_full_list_lacks_is_waited_for_once(home: Path) -> None:
    server, clock = Filling(model_list()), Clock()
    windows = _windows(home, server, clock, wait=server.wait)

    assert windows.of(("ollama-cloud", "unlisted")) is None
    waited = list(server.waited)
    assert waited and sum(waited) <= 1.5

    assert windows.of(("ollama-cloud", "unlisted")) is None, "the same list"
    clock.forward(300)
    assert windows.of(("ollama-cloud", "unlisted")) is None, "asked again, and it is the same"
    assert server.waited == waited

    clock.forward(300)
    server.lists = [model_list({FLASH: 5})]
    server.document = server.lists[0]
    assert windows.of(("ollama-cloud", "unlisted")) is None
    assert len(server.waited) == 2 * len(waited), "another list may still be filling"


def test_a_service_that_stops_answering_while_it_fills_is_not_waited_for(home: Path) -> None:
    server = Filling(model_list({PRO: 262_144}))

    def dies(seconds: float) -> None:
        server.waited.append(seconds)
        server.status = 0

    windows = _windows(home, server, wait=dies)

    assert windows.of(FLASH) is None
    assert len(server.waited) == 1
    assert windows.of(PRO) == 262_144, "what it gave stands"


def test_a_failure_while_the_list_fills_is_asked_again_within_ten_seconds(home: Path) -> None:
    server, clock = Filling(model_list({})), Clock()

    def fails(_seconds: float) -> None:
        server.status = 0

    windows = _windows(home, server, clock, wait=fails)
    assert windows.of(FLASH) is None

    clock.forward(10)
    server.status, server.document = 200, model_list()
    assert windows.of(FLASH) == 1_048_576


def test_a_service_that_answers_slowly_is_not_followed_for_long(home: Path) -> None:
    """Every session's reading waits behind this one."""
    server = Filling(model_list({PRO: 262_144}))
    server.takes = 0.5
    begun = time.monotonic()

    assert _windows(home, server, wait=time.sleep).of(FLASH) is None

    assert time.monotonic() - begun < 3


def test_one_malformed_row_does_not_lose_the_others(home: Path) -> None:
    document = model_list()
    document["data"].insert(0, {"id": FLASH[1], "providerID": FLASH[0], "limit": None})

    context = _context(
        home, _windows(home, Server(document=document)), opencode_database(home, (100, FLASH))
    )

    assert context == ContextWindow(100, 1_048_576)


_CUT_SHORT = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n40\r\n{"


@pytest.fixture(params=[b"not http at all\r\n\r\n", _CUT_SHORT], ids=["garbage", "cut-short"])
def broken_listener(request: pytest.FixtureRequest):
    """A real socket that takes requests and answers each with these bytes, then hangs up."""
    asked: list[bytes] = []
    done = threading.Event()
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            connection, _ = listener.accept()
            with connection:
                if done.is_set():
                    return
                asked.append(connection.recv(4096))
                connection.sendall(request.param)

    serving = threading.Thread(target=serve)
    serving.start()
    yield listener.getsockname()[1], asked
    # One last connection ends the wait; only Linux wakes it when the listener is shut down.
    done.set()
    socket.create_connection(listener.getsockname()).close()
    serving.join()
    listener.close()


def test_an_answer_that_is_not_http_answers_the_count_alone_and_is_kept(
    home: Path, broken_listener
) -> None:
    port, asked = broken_listener
    service_record(home, f"http://127.0.0.1:{port}")
    windows = ModelWindows(home=home, now=Clock(), listens=lambda *_: True)
    database = opencode_database(home, (100, FLASH))

    for _ in range(3):
        assert _context(home, windows, database) == ContextWindow(100)

    assert len(asked) == 1


def test_a_broken_answer_leaves_the_pairing_probe_unreachable(broken_listener) -> None:
    port, _ = broken_listener

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pairing, "holds_listener", lambda *_: True)
        outcome = pairing._probe_identity_sync(
            f"http://127.0.0.1:{port}", "not-real", 4242, "2.6.4", 2.0
        )

    assert outcome is pairing._ProbeOutcome.UNREACHABLE


@pytest.mark.parametrize("port", ["99999", "abc"])
def test_a_record_with_an_impossible_port_answers_the_count_alone(home: Path, port: str) -> None:
    service_record(home, f"http://127.0.0.1:{port}")
    server = Server()

    context = _context(home, _windows(home, server), opencode_database(home, (100, FLASH)))

    assert context == ContextWindow(100) and server.paths == []


def test_a_service_that_comes_back_is_asked_within_ten_seconds(home: Path) -> None:
    record = home / ".local" / "state" / "opencode" / "service.json"
    written, clock, server, there = record.read_text(), Clock(), Server(), [False]
    windows = ModelWindows(home=home, transport=server, now=clock, listens=lambda *_: there[0])
    database = opencode_database(home, (100, FLASH))
    record.unlink()
    assert _context(home, windows, database) == ContextWindow(100), "no record"

    record.write_text(written)
    clock.forward(10)
    assert _context(home, windows, database) == ContextWindow(100), "nobody listening yet"

    there[0] = True
    clock.forward(10)
    assert _context(home, windows, database) == ContextWindow(100, 1_048_576)


def test_a_list_once_given_stands_until_the_service_gives_another(home: Path) -> None:
    server, clock = Server(), Clock()
    windows, database = _windows(home, server, clock), opencode_database(home, (100, FLASH))
    known = ContextWindow(100, 1_048_576)
    assert _context(home, windows, database) == known

    for status, document in ((0, None), (200, model_list({}))):
        clock.forward(300)
        server.status, server.document = status, document
        assert _context(home, windows, database) == known, (status, document)
    assert len(server.paths) == 3, "a list that is known is not waited for"


def test_a_clock_set_back_does_not_hold_an_empty_answer(home: Path) -> None:
    server, clock = Server(document=model_list({})), Clock()
    windows, database = _windows(home, server, clock), opencode_database(home, (100, FLASH))
    assert _context(home, windows, database) == ContextWindow(100)

    clock.forward(-3600)
    server.document = model_list()

    assert _context(home, windows, database) == ContextWindow(100, 1_048_576)


def test_no_service_or_a_stranger_on_its_port_is_sent_nothing(home: Path) -> None:
    server, database = Server(), opencode_database(home, (100, FLASH))

    assert _context(home, _windows(home, server, listens=False), database) == ContextWindow(100)
    assert _context(home, _windows(home, server, listens=None), database) == ContextWindow(100)
    (home / ".local" / "state" / "opencode" / "service.json").unlink()
    assert _context(home, _windows(home, server), database) == ContextWindow(100)
    assert server.paths == []


def test_the_list_is_asked_once_in_five_minutes_however_many_sessions_are_read(home: Path) -> None:
    server, clock, database = Server(), Clock(), opencode_database(home, (100, FLASH))
    windows = _windows(home, server, clock)
    server.takes = 0.05  # long enough for every other reader to arrive while one is asking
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
    server.document = model_list({FLASH: 500_000})
    assert _context(home, windows, database) == ContextWindow(100, 500_000)
    assert len(server.paths) == 2


def test_a_server_that_fails_is_not_asked_again_on_every_read(home: Path) -> None:
    server, clock, database = Server(status=0), Clock(), opencode_database(home, (100, FLASH))
    windows = _windows(home, server, clock)

    for _ in range(5):
        _context(home, windows, database)
        clock.forward(50)
    assert len(server.paths) == 1


def test_an_empty_list_is_a_server_still_starting_and_is_asked_again_soon(home: Path) -> None:
    """Measured on 2.6.4: the first answer after a start held no models, the next held 41."""
    server, clock = Server(document=model_list({})), Clock()
    windows, database = _windows(home, server, clock), opencode_database(home, (100, FLASH))
    assert _context(home, windows, database) == ContextWindow(100)
    asked = len(server.paths)
    assert _context(home, windows, database) == ContextWindow(100)
    assert len(server.paths) == asked, "not on every read either"

    clock.forward(10)
    server.document = model_list()

    assert _context(home, windows, database) == ContextWindow(100, 1_048_576)


def test_a_slow_server_costs_a_bounded_wait_and_answers_the_count_alone(home: Path) -> None:
    release, seen = threading.Event(), []

    class Slow(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append((self.path, self.headers["Authorization"]))
            release.wait(10)

        def log_message(self, *_args) -> None: ...

    listener = LoopbackServer(("127.0.0.1", 0), Slow)
    serving = threading.Thread(target=listener.handle_request)
    serving.start()
    service_record(home, f"http://127.0.0.1:{listener.server_port}")
    windows = ModelWindows(home=home, now=Clock(), listens=lambda *_: True, timeout=0.2)
    try:
        begun = time.monotonic()
        context = _context(home, windows, opencode_database(home, (100, FLASH)))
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
    _context(home, windows, opencode_database(home, (100, FLASH)))

    assert "must-not-be-kept" not in repr(vars(windows))


@pytest.mark.parametrize("switch", [None, lambda: "off"], ids=["no-switch", "switch-off"])
def test_the_shipped_reader_asks_the_service_of_the_home_it_was_given(
    home: Path, switch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever the limits switch says: the window is not an account read."""
    data = home / "data"
    (data / "opencode").mkdir(parents=True)
    opencode_database(home, (100, FLASH)).rename(data / "opencode" / "opencode.db")
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)

    class Listing(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps(model_list()).encode()
            self.send_response(200 if self.path == "/api/model" else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None: ...

    listener = LoopbackServer(("127.0.0.1", 0), Listing)
    serving = threading.Thread(target=listener.serve_forever)
    serving.start()
    # This process really holds the port, so the reader's own check of that runs too.
    service_record(home, f"http://127.0.0.1:{listener.server_port}", pid=os.getpid())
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


#: The record's first turn (docs/acceptance-session-spend.md), its cost in dollars.
_FIRST_TURN = (0.091149, 20_014, 1_402, 202, 6_002, 0)


def _with_spend(database: Path, *rows: tuple[str, str | None, tuple[object, ...]]) -> Path:
    """The same database with the columns 2.6.7 has, and a row for each session named."""
    connection = sqlite3.connect(database)
    for column in ("cost", *(f"tokens_{k}" for k in _KINDS)):
        connection.execute(f"ALTER TABLE session_v2 ADD COLUMN {column} NOT NULL DEFAULT 0")
    for session, parent, spent in rows:
        if session != "ses_1":
            connection.execute(
                "INSERT INTO session_v2 (id, directory, parent_id) VALUES (?, '/x', ?)",
                (session, parent),
            )
        connection.execute(
            "UPDATE session_v2 SET cost = ?, tokens_input = ?, tokens_output = ?,"
            " tokens_reasoning = ?, tokens_cache_read = ?, tokens_cache_write = ? WHERE id = ?",
            (*spent, session),
        )
    connection.commit()
    connection.close()
    return database


_KINDS = ("input", "output", "reasoning", "cache_read", "cache_write")


def _usage(home: Path, database: Path, *, resume: str | None = "ses_1") -> AgentUsage:
    usage = OpenCodeUsageReader(database=database).read(
        UsageQuery(ProfileId("opencode"), home, LAUNCHED, resume_source_id=resume)
    )
    assert usage is not None
    return usage


def test_the_spend_is_the_sessions_own_row_in_dollars(home: Path) -> None:
    """Cache reads are left out; cache writes and reasoning are beside the rest, so are added."""
    spent = (0.5, 20_014, 1_402, 202, 6_002, 30)
    database = _with_spend(opencode_database(home, (10, FLASH)), ("ses_1", None, spent))

    assert _usage(home, database).spend == SessionSpend(20_044, 1_604, 0.5)


def test_every_helper_below_the_session_is_counted_once(home: Path) -> None:
    """A helper's row is not in its parent's, and a helper can have helpers."""
    database = _with_spend(
        opencode_database(home, (10, FLASH)),
        ("ses_1", None, _FIRST_TURN),
        ("ses_2", "ses_1", (0.25, 100, 10, 1, 9, 0)),
        ("ses_3", "ses_2", (0.5, 1_000, 100, 0, 9, 0)),
        ("ses_9", None, (9.0, 9, 9, 9, 9, 9)),
    )

    spend = _usage(home, database).spend

    assert spend is not None
    assert (spend.tokens_in, spend.tokens_out) == (21_114, 1_715)
    assert spend.cost_usd == pytest.approx(0.841149)


def test_a_cost_of_zero_is_no_cost(home: Path) -> None:
    database = _with_spend(
        opencode_database(home, (10, FLASH)), ("ses_1", None, (0, 100, 10, 0, 0, 0))
    )

    assert _usage(home, database).spend == SessionSpend(100, 10)


@pytest.mark.parametrize(
    "spent",
    [None, (0, 0, 0, 0, 0, 0), ("x", "y", "z", "", "", ""), (-1, -5, -5, 0, 0, 0)],
    ids=["an older database", "nothing used", "no numbers", "below zero"],
)
def test_a_row_with_no_figures_leaves_the_context_as_it_was(home: Path, spent) -> None:
    database = opencode_database(home, (10, FLASH))
    if spent is not None:
        _with_spend(database, ("ses_1", None, spent))

    usage = _usage(home, database)

    assert usage.context == ContextWindow(10)
    assert usage.spend is None


def test_a_session_found_by_its_folder_states_the_spend_of_the_one_it_found(home: Path) -> None:
    database = _with_spend(
        opencode_database(home, (10, FLASH)),
        ("ses_1", None, _FIRST_TURN),
        ("ses_9", None, (9.0, 9, 9, 9, 9, 9)),
    )
    connection = sqlite3.connect(database)
    connection.execute("UPDATE session_message SET time_created = time_created + 99999999999999")
    connection.commit()
    connection.close()

    usage = _usage(home, database, resume=None)

    assert usage.context == ContextWindow(10)
    assert usage.spend == SessionSpend(20_014, 1_604, 0.091149)


def test_a_turn_that_has_counted_nothing_yet_still_has_the_sessions_spend(home: Path) -> None:
    database = _with_spend(opencode_database(home, (None, FLASH)), ("ses_1", None, _FIRST_TURN))

    usage = _usage(home, database)

    assert usage.context is None
    assert usage.spend == SessionSpend(20_014, 1_604, 0.091149)
