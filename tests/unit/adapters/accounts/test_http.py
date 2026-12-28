"""The one request every provider account's reader sends (DEC-110, DEC-170).

The redirect, the oversized body and the timeout are driven through the real opener against a
server on this machine; the transport's other faults through a fake one.
"""

from __future__ import annotations

import http.client
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from email.message import Message
from http.server import BaseHTTPRequestHandler

import pytest
from loopback_http import LoopbackServer

from remote_agents.adapters.accounts import http as accounts_http
from remote_agents.adapters.accounts.http import MAX_BODY_BYTES, RequestFault, fetch, first_key

#: Synthetic (GDEC-SEC-001).
KEY = "key-not-real-http-000"

URL = "https://provider.invalid/limits"


@pytest.fixture
def server() -> Iterator[tuple[str, list[tuple[str, str | None]]]]:
    seen: list[tuple[str, str | None]] = []
    released = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 -- the base class's name
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path.startswith("/moved"):
                self.send_response(int(self.path.rpartition("/")[2]))
                self.send_header("Location", "/elsewhere")
                self.end_headers()
                return
            if self.path == "/slow":
                released.wait(10)
                return
            body = b"x" * (MAX_BODY_BYTES + (self.path == "/oversized"))
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None: ...

    host = LoopbackServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=host.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{host.server_port}", seen
    released.set()
    host.shutdown()
    thread.join()
    host.server_close()


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_a_redirect_is_refused_and_never_followed(server, code: int) -> None:
    address, seen = server

    with pytest.raises(RequestFault) as refused:
        fetch(f"{address}/moved/{code}", KEY, "Test API")

    assert refused.value.code == code
    assert [path for path, _key in seen] == [f"/moved/{code}"]


def test_a_body_at_the_bound_is_read_and_one_past_it_is_refused(server) -> None:
    address, seen = server

    assert len(fetch(f"{address}/full", KEY, "Test API")) == MAX_BODY_BYTES == 64 * 1024
    with pytest.raises(RequestFault, match="Test API: oversized body"):
        fetch(f"{address}/oversized", KEY, "Test API")
    assert {key for _path, key in seen} == {f"Bearer {KEY}"}


def test_a_host_that_does_not_answer_is_given_up_on(server, monkeypatch) -> None:
    address, _seen = server
    assert accounts_http.TIMEOUT_SECONDS == 5.0
    monkeypatch.setattr(accounts_http, "TIMEOUT_SECONDS", 0.2)

    with pytest.raises(RequestFault, match="Test API: timed out"):
        fetch(f"{address}/slow", KEY, "Test API")


class Response:
    def __init__(self, body: object = b"{}", status: object = 200) -> None:
        self.body, self.status, self.closed = body, status, 0

    def read(self, amount: int) -> object:
        if isinstance(self.body, Exception):
            raise self.body
        return self.body

    def close(self) -> None:
        self.closed += 1


def answering(said: object):
    calls: list[tuple[urllib.request.Request, float]] = []

    def opener(request: urllib.request.Request, timeout: float) -> object:
        calls.append((request, timeout))
        if isinstance(said, Exception):
            raise said
        return said

    return opener, calls


def test_the_key_travels_only_as_an_unredirected_authorization_header() -> None:
    opener, calls = answering(Response())

    assert fetch(URL, KEY, "Test API", opener=opener) == b"{}"

    ((request, timeout),) = calls
    assert (request.full_url, request.get_method(), request.data) == (URL, "GET", None)
    assert request.unredirected_hdrs == {"Authorization": f"Bearer {KEY}"}
    assert KEY not in repr(request.headers)
    assert timeout == 5.0


def http_error(code: int, **headers: str) -> urllib.error.HTTPError:
    message = Message()
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    return urllib.error.HTTPError(URL, code, "refused", message, None)


@pytest.mark.parametrize(
    ("said", "sentence"),
    [
        (http_error(503), "Test API: HTTP 503"),
        (Response(status=204), "Test API: HTTP 204"),
        (Response(status=None), "Test API: HTTP unknown"),
        (TimeoutError(KEY), "Test API: timed out"),
        (urllib.error.URLError(TimeoutError(KEY)), "Test API: timed out"),
        (urllib.error.URLError(KEY), "Test API: unreachable"),
        (ConnectionResetError(KEY), "Test API: unreachable"),
        (http.client.BadStatusLine(KEY), "Test API: malformed body"),
        (ValueError(f"Invalid header value b'Bearer {KEY}'"), "Test API: unreachable"),
        (Response(ConnectionResetError(KEY)), "Test API: malformed body"),
        (Response("text"), "Test API: malformed body"),
    ],
)
def test_a_fault_is_one_sentence_that_holds_nothing_the_transport_said(
    said: object, sentence: str
) -> None:
    """Its frames hold the key, and a log with `exc_info` would reach them: none are kept."""
    opener, _calls = answering(said)

    with pytest.raises(RequestFault) as raised:
        fetch(URL, KEY, "Test API", opener=opener)

    assert str(raised.value) == sentence
    assert KEY not in repr(vars(raised.value))
    fault = raised.value.bare()
    assert fault.__context__ is fault.__cause__ is fault.__traceback__ is None


def test_the_response_is_closed_whatever_it_said() -> None:
    for response in (Response(), Response(status=500), Response(OSError())):
        opener, _calls = answering(response)
        try:
            fetch(URL, KEY, "Test API", opener=opener)
        except RequestFault:
            pass
        assert response.closed == 1


@pytest.mark.parametrize(
    ("code", "said", "hold"),
    [
        (429, "300", 300),
        (429, "10", 60),
        (429, "999999999", 3600),
        (429, "soon", 60),
        (429, "-5", 60),
        (429, None, 60),
        (503, "300", 60),
    ],
)
def test_a_429_says_how_long_to_wait_between_a_minute_and_an_hour(
    code: int, said: str | None, hold: float
) -> None:
    opener, _calls = answering(http_error(code, **({} if said is None else {"Retry_After": said})))

    with pytest.raises(RequestFault) as raised:
        fetch(URL, KEY, "Test API", opener=opener)

    assert raised.value.hold == hold


class Source:
    label = "a source"

    def __init__(self, key: str | None) -> None:
        self.key, self.asked = key, 0

    def read(self, entry_names: tuple[str, ...]) -> str | None:
        assert entry_names == ("entry",)
        self.asked += 1
        return self.key


def test_the_first_source_that_holds_a_key_answers_and_no_later_one_is_read() -> None:
    sources = Source(None), Source(KEY), Source("another")

    assert first_key(sources, ("entry",)) == (KEY, Source.label)
    assert [source.asked for source in sources] == [1, 1, 0]
    assert first_key(sources[:1], ("entry",)) is None
    assert first_key((), ("entry",)) is None
