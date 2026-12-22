"""Ollama Cloud's plan, asked of ollama.com with the key OpenCode stores (BL-168, DEC-170).

Nothing here touches the network or the owner's home: every reader is built with a scratch
`home` and a fake `opener` that records the `Request` it was handed and answers from a script.
The key is `KEY` below, synthetic by construction (GDEC-SEC-001). The answers are
`tests/provider_contract/fixtures/opencode/ollama_balance_legacy.json` and
`ollama_balance_monthly.json`: Ollama's two documented examples (docs.ollama.com/api/balance,
read 2026-12-18). The owner's account answered the legacy shape on 2026-12-19.

The key is under test as much as the parse: the failure section drives every fault the reader
wraps and asserts the key reaches no log record, no answer and no attribute of the reader.
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.agents.opencode.ollama_usage import OllamaCloudBalanceReader
from remote_agents.adapters.agents.opencode.usage import OLLAMA_CLOUD, OpenCodeLimitsSource
from remote_agents.adapters.telegram.limits_block import limits_pages
from remote_agents.adapters.tui.rows import limit_rows_content
from remote_agents.application.session_views import limit_rows
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import AgentLimits, LimitsAbsence, LimitsNote, UsageWindow

#: Synthetic (GDEC-SEC-001): shaped like nothing Ollama would ever issue.
KEY = "key-not-real-ollama-000"

OPENCODE = ProfileId("opencode")

NOW = datetime(2026, 9, 30, 12, 0, tzinfo=UTC)

STAMP = "Ollama API"

URL = "https://ollama.com/api/balance"

UNREADABLE = AgentLimits(OPENCODE, absence=LimitsAbsence.UNREADABLE, stale_source=STAMP)

SIGN_IN = AgentLimits(
    OPENCODE,
    absence=LimitsAbsence.UNREADABLE,
    stale_source=STAMP,
    note=LimitsNote.SIGN_IN,
    login="Ollama Cloud",
)

_FIXTURES = Path(__file__).resolve().parents[4] / "provider_contract" / "fixtures" / "opencode"


def document(shape: str) -> dict[str, object]:
    return json.loads((_FIXTURES / f"ollama_balance_{shape}.json").read_text(encoding="utf-8"))


def body(shape: str = "legacy", **included: object) -> bytes:
    answer = document(shape)
    if included:
        section = dict(answer["included"])  # type: ignore[arg-type]
        section.update(included)
        answer["included"] = section
    return json.dumps(answer).encode("utf-8")


@dataclass
class FakeResponse:
    status: int
    body: bytes
    closed: int = 0

    def read(self, amount: int | None = None) -> bytes:
        return self.body if amount is None else self.body[:amount]

    def close(self) -> None:
        self.closed += 1


@dataclass
class Opener:
    """Answers each request from `script`, in order; a raised item is raised."""

    script: list[object] = field(default_factory=list)
    requests: list[urllib.request.Request] = field(default_factory=list)
    timeouts: list[float] = field(default_factory=list)

    def __call__(self, request: urllib.request.Request, timeout: float) -> object:
        self.requests.append(request)
        self.timeouts.append(timeout)
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, BaseException):
            raise item
        return item


class Clock:
    def __init__(self, moment: datetime = NOW) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment


def home_with_a_key(tmp_path: Path, entry: object = None) -> Path:
    home = tmp_path / "home"
    store = home / ".local" / "share" / "opencode"
    store.mkdir(parents=True)
    stored = {"ollama-cloud": {"type": "api", "key": KEY}} if entry is None else entry
    (store / "auth.json").write_text(json.dumps(stored), encoding="utf-8")
    return home


def reader(tmp_path: Path, *script: object, home: Path | None = None, clock: Clock | None = None):
    opener = Opener(list(script) or [FakeResponse(200, body())])
    api = OllamaCloudBalanceReader(
        home=home if home is not None else home_with_a_key(tmp_path),
        opener=opener,
        now=clock or Clock(),
    )
    return api, opener


def http_error(code: int, headers: dict[str, str] | None = None) -> urllib.error.HTTPError:
    message = email_message(headers or {})
    return urllib.error.HTTPError(URL, code, "refused", message, None)


def email_message(headers: dict[str, str]):  # noqa: ANN201
    from email.message import Message

    message = Message()
    for name, value in headers.items():
        message[name] = value
    return message


# --- the two documented shapes ---------------------------------------------------------------


def test_a_plan_with_session_and_weekly_limits_fills_the_5h_and_week_columns(
    tmp_path: Path,
) -> None:
    api, opener = reader(tmp_path)

    assert api.limits() == AgentLimits(
        OPENCODE,
        (
            UsageWindow("5h", 25.0, datetime(2026, 10, 1, 7, 0, tzinfo=UTC)),
            UsageWindow("week", 60.0, datetime(2026, 10, 5, 0, 0, tzinfo=UTC)),
        ),
        observed_at=NOW,
        stale_source=STAMP,
        live=False,
    )
    assert len(opener.requests) == 1


def test_the_plan_reaches_both_surfaces_through_the_switch(tmp_path: Path) -> None:
    api, _ = reader(tmp_path)

    class Unasked:
        def limits(self) -> AgentLimits:
            raise AssertionError("one account at a time (DEC-170)")

        def read(self, _query: object) -> None: ...

    source = OpenCodeLimitsSource(lambda: OLLAMA_CLOUD, Unasked(), Unasked(), ollama=api)
    rows = limit_rows((source.limits(),), (OPENCODE,))
    pane = "\n".join(content.plain for content in limit_rows_content(rows, 38))
    opened = "\n".join(
        content.plain for content in limit_rows_content(rows, 38, expanded="opencode")
    )
    bot = "\n".join(limits_pages(rows))

    for drawn in (pane, bot):
        assert re.search(r"5h +██░░░░░░ +25%", drawn), drawn
        assert re.search(r"(?:wk|week) +█████░░░ +60%", drawn), drawn
    assert "via Ollama API" in opened and "via Ollama API" in bot


def test_a_monthly_allowance_draws_one_month_window_from_its_period(tmp_path: Path) -> None:
    api, _ = reader(tmp_path, FakeResponse(200, body("monthly")))

    assert api.limits() == AgentLimits(
        OPENCODE,
        (
            UsageWindow(
                "month",
                27.5,
                datetime(2026, 10, 15, 9, 30, tzinfo=UTC),
                starts_at=datetime(2026, 9, 15, 9, 30, tzinfo=UTC),
            ),
        ),
        observed_at=NOW,
        stale_source=STAMP,
        live=False,
    )


def test_a_decimal_remaining_percent_is_read_as_measured(tmp_path: Path) -> None:
    """The owner's account answered `45.49`, not an integer (2026-12-19)."""
    session = {"remaining_percent": 45.49, "resets_at": "2026-10-01T07:00:00Z"}
    api, _ = reader(tmp_path, FakeResponse(200, body(session=session)))

    window = api.limits().windows[0]

    assert window.label == "5h"
    assert window.used_percent == pytest.approx(54.51)


def test_a_zero_allowance_is_unreadable_and_divides_nothing(tmp_path: Path) -> None:
    api, _ = reader(tmp_path, FakeResponse(200, body("monthly", allowance_usd=0)))

    assert api.limits() == UNREADABLE


@pytest.mark.parametrize(
    "included",
    [
        {"balance_usd": 120, "allowance_usd": 100},
        {"balance_usd": -1, "allowance_usd": 100},
        {"balance_usd": "72.5"},
        {"balance_usd": True},
        {"allowance_usd": float("inf")},
        {"period": {"from": "yesterday", "until": "2026-10-15T09:30:00Z"}},
        {"period": {"from": "2026-10-16T00:00:00Z", "until": "2026-10-15T09:30:00Z"}},
    ],
)
def test_a_monthly_answer_out_of_its_own_bounds_is_unreadable(
    tmp_path: Path, included: dict[str, object]
) -> None:
    api, _ = reader(tmp_path, FakeResponse(200, body("monthly", **included)))

    assert api.limits() == UNREADABLE


@pytest.mark.parametrize(
    "session",
    [
        {"remaining_percent": 101, "resets_at": "2026-10-01T07:00:00Z"},
        {"remaining_percent": -1, "resets_at": "2026-10-01T07:00:00Z"},
        {"remaining_percent": "75", "resets_at": "2026-10-01T07:00:00Z"},
        {"remaining_percent": True, "resets_at": "2026-10-01T07:00:00Z"},
        {"resets_at": "2026-10-01T07:00:00Z"},
        "75",
    ],
)
def test_a_legacy_answer_out_of_its_own_bounds_is_unreadable(
    tmp_path: Path, session: object
) -> None:
    api, _ = reader(tmp_path, FakeResponse(200, body(session=session)))

    assert api.limits() == UNREADABLE


@pytest.mark.parametrize(
    "answer",
    [b"not json", b"[]", b"{}", json.dumps({"included": {"other": 1}}).encode()],
)
def test_a_third_shape_is_unreadable(tmp_path: Path, answer: bytes) -> None:
    api, _ = reader(tmp_path, FakeResponse(200, answer))

    assert api.limits() == UNREADABLE


def test_purchased_credits_are_not_drawn(tmp_path: Path) -> None:
    api, _ = reader(tmp_path, FakeResponse(200, body("monthly")))

    assert [window.label for window in api.limits().windows] == ["month"]


def test_a_window_that_has_already_reset_is_dropped_and_the_other_kept(tmp_path: Path) -> None:
    lapsed = {"remaining_percent": 75, "resets_at": "2026-09-01T00:00:00Z"}
    api, _ = reader(tmp_path, FakeResponse(200, body(session=lapsed)))

    assert [window.label for window in api.limits().windows] == ["week"]


def test_a_period_that_has_already_ended_is_no_reading(tmp_path: Path) -> None:
    period = {"from": "2026-08-15T09:30:00Z", "until": "2026-09-15T09:30:00Z"}
    api, _ = reader(tmp_path, FakeResponse(200, body("monthly", period=period)))

    assert api.limits() == AgentLimits(
        OPENCODE, absence=LimitsAbsence.NO_READING, stale_source=STAMP
    )


# --- the stored key --------------------------------------------------------------------------


def test_the_request_carries_the_stored_key_as_an_unredirected_bearer_header(
    tmp_path: Path,
) -> None:
    api, opener = reader(tmp_path)

    api.limits()

    (request,) = opener.requests
    assert request.full_url == URL
    assert request.get_method() == "GET"
    assert request.data is None
    assert request.unredirected_hdrs["Authorization"] == f"Bearer {KEY}"
    assert "Authorization" not in request.headers
    assert opener.timeouts == [5.0]


@pytest.mark.parametrize(
    "entry",
    [
        {},
        {"ollama-cloud": None},
        {"ollama-cloud": {"type": "api"}},
        {"ollama-cloud": {"type": "api", "key": ""}},
        {"ollama-cloud": {"type": "api", "key": 7}},
        {"ollama-cloud": {"type": "api", "key": "has space"}},
        {"ollama-cloud": {"type": "api", "key": "line\nbreak"}},
        {"ollama-cloud": {"type": "api", "key": "ключ"}},
        ["ollama-cloud"],
    ],
)
def test_a_store_with_no_usable_key_asks_for_a_sign_in_and_opens_no_connection(
    tmp_path: Path, entry: object
) -> None:
    api, opener = reader(tmp_path, home=home_with_a_key(tmp_path, entry))

    assert api.limits() == SIGN_IN
    assert opener.requests == []


def test_a_missing_store_asks_for_a_sign_in_and_opens_no_connection(tmp_path: Path) -> None:
    api, opener = reader(tmp_path, home=tmp_path / "empty-home")

    assert api.limits() == SIGN_IN
    assert opener.requests == []


def test_a_store_that_is_a_link_is_not_followed(tmp_path: Path) -> None:
    home = home_with_a_key(tmp_path)
    store = home / ".local" / "share" / "opencode" / "auth.json"
    elsewhere = tmp_path / "elsewhere.json"
    store.rename(elsewhere)
    store.symlink_to(elsewhere)
    api, opener = reader(tmp_path, home=home)

    assert api.limits() == SIGN_IN
    assert opener.requests == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
def test_an_unreadable_store_asks_for_a_sign_in_and_opens_no_connection(tmp_path: Path) -> None:
    home = home_with_a_key(tmp_path)
    store = home / ".local" / "share" / "opencode" / "auth.json"
    store.chmod(0)
    try:
        api, opener = reader(tmp_path, home=home)
        assert api.limits() == SIGN_IN
        assert opener.requests == []
    finally:
        store.chmod(0o600)


def test_an_oversized_store_is_not_read_as_a_login(tmp_path: Path) -> None:
    padding = {"ollama-cloud": {"type": "api", "key": KEY}, "pad": "x" * (64 * 1024)}
    api, opener = reader(tmp_path, home=home_with_a_key(tmp_path, padding))

    assert api.limits() == SIGN_IN
    assert opener.requests == []


def test_a_store_read_fault_is_not_remembered_so_a_new_login_is_read_at_once(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    api, opener = reader(tmp_path, home=home)
    assert api.limits() == SIGN_IN

    home_with_a_key(tmp_path)

    assert api.limits().windows
    assert len(opener.requests) == 1


def test_the_store_is_only_read(tmp_path: Path) -> None:
    home = home_with_a_key(tmp_path)
    store = home / ".local" / "share" / "opencode" / "auth.json"
    before = store.read_bytes(), store.stat().st_mtime_ns
    api, _ = reader(tmp_path, home=home)

    api.limits()

    assert (store.read_bytes(), store.stat().st_mtime_ns) == before


# --- refusals --------------------------------------------------------------------------------


def test_a_refused_key_asks_for_a_sign_in(tmp_path: Path) -> None:
    api, _ = reader(tmp_path, http_error(401))

    assert api.limits() == SIGN_IN


@pytest.mark.parametrize("code", [400, 403, 404, 500, 503, 302])
def test_any_other_status_is_unreadable(tmp_path: Path, code: int) -> None:
    api, _ = reader(tmp_path, http_error(code))

    assert api.limits() == UNREADABLE


def test_a_non_200_success_is_unreadable(tmp_path: Path) -> None:
    api, _ = reader(tmp_path, FakeResponse(204, b""))

    assert api.limits() == UNREADABLE


@pytest.mark.parametrize(
    "fault",
    [
        TimeoutError(),
        urllib.error.URLError(TimeoutError()),
        urllib.error.URLError("no route"),
        ConnectionResetError(),
        ValueError(f"Invalid header value b'Bearer {KEY}'"),
    ],
)
def test_a_transport_fault_is_unreadable(tmp_path: Path, fault: BaseException) -> None:
    api, _ = reader(tmp_path, fault)

    assert api.limits() == UNREADABLE


def test_an_oversized_body_is_unreadable(tmp_path: Path) -> None:
    api, _ = reader(tmp_path, FakeResponse(200, b" " * (64 * 1024) + body()))

    assert api.limits() == UNREADABLE


def test_the_response_is_closed(tmp_path: Path) -> None:
    response = FakeResponse(200, body())
    api, _ = reader(tmp_path, response)

    api.limits()

    assert response.closed == 1


# --- at most one request a minute ------------------------------------------------------------


def test_two_calls_inside_a_minute_open_one_connection(tmp_path: Path) -> None:
    clock = Clock()
    api, opener = reader(tmp_path, clock=clock)

    first = api.limits()
    clock.moment += timedelta(seconds=59)
    second = api.limits()
    clock.moment += timedelta(seconds=2)
    api.limits()

    assert first == second
    assert len(opener.requests) == 2


def test_a_failure_stands_for_a_minute_too(tmp_path: Path) -> None:
    clock = Clock()
    api, opener = reader(tmp_path, http_error(503), FakeResponse(200, body()), clock=clock)

    assert api.limits() == UNREADABLE
    clock.moment += timedelta(seconds=30)
    assert api.limits() == UNREADABLE
    clock.moment += timedelta(seconds=31)

    assert api.limits().windows
    assert len(opener.requests) == 2


def test_a_429_is_not_asked_again_before_its_retry_after(tmp_path: Path) -> None:
    clock = Clock()
    api, opener = reader(
        tmp_path,
        http_error(429, {"Retry-After": "300"}),
        FakeResponse(200, body()),
        clock=clock,
    )

    assert api.limits() == UNREADABLE
    clock.moment += timedelta(seconds=299)
    assert api.limits() == UNREADABLE
    assert len(opener.requests) == 1
    clock.moment += timedelta(seconds=2)

    assert api.limits().windows
    assert len(opener.requests) == 2


@pytest.mark.parametrize("value", [None, "soon", "-5", "10"])
def test_a_429_with_no_usable_retry_after_still_waits_its_minute(
    tmp_path: Path, value: str | None
) -> None:
    clock = Clock()
    headers = {} if value is None else {"Retry-After": value}
    api, opener = reader(tmp_path, http_error(429, headers), FakeResponse(200, body()), clock=clock)

    api.limits()
    clock.moment += timedelta(seconds=59)
    api.limits()
    assert len(opener.requests) == 1
    clock.moment += timedelta(seconds=2)
    api.limits()
    assert len(opener.requests) == 2


def test_a_huge_retry_after_is_held_to_an_hour(tmp_path: Path) -> None:
    clock = Clock()
    api, opener = reader(
        tmp_path,
        http_error(429, {"Retry-After": "999999999"}),
        FakeResponse(200, body()),
        clock=clock,
    )

    api.limits()
    clock.moment += timedelta(hours=1, seconds=1)
    api.limits()

    assert len(opener.requests) == 2


# --- the key never leaves the request --------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        FakeResponse(200, body()),
        FakeResponse(200, b"not json " + KEY.encode()),
        http_error(401),
        http_error(429, {"Retry-After": KEY}),
        TimeoutError(KEY),
        urllib.error.URLError(KEY),
        ValueError(f"Invalid header value b'Bearer {KEY}'"),
        RuntimeError(KEY),
    ],
)
def test_no_answer_log_or_attribute_holds_the_key(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, answer: object
) -> None:
    api, _ = reader(tmp_path, answer)

    with caplog.at_level(logging.DEBUG):
        limits = api.limits()

    assert KEY not in repr(limits)
    assert all(KEY not in record.getMessage() for record in caplog.records)
    assert all(record.exc_info is None for record in caplog.records)
    # The fake opener's own script carries the key on purpose; the reader's state may not.
    assert KEY not in repr({name: value for name, value in vars(api).items() if name != "_opener"})


def test_the_reader_refuses_to_follow_a_redirect_at_all() -> None:
    from remote_agents.adapters.agents.opencode.ollama_usage import _NoRedirect

    request = urllib.request.Request(URL, method="GET")
    for code in (301, 302, 303, 307, 308):
        assert (
            _NoRedirect().redirect_request(request, None, code, "Moved", {}, "https://elsewhere/")
            is None
        )


def test_the_readers_own_opener_is_built_with_the_redirect_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from remote_agents.adapters.agents.opencode import ollama_usage as module

    built: list[tuple[object, ...]] = []
    opened: list[tuple[object, float]] = []

    class Built:
        def open(self, request: object, timeout: float) -> str:
            opened.append((request, timeout))
            return "response"

    def build_opener(*handlers: object) -> Built:
        built.append(handlers)
        return Built()

    monkeypatch.setattr(urllib.request, "build_opener", build_opener)

    assert module._open("request", 5.0) == "response"  # type: ignore[arg-type]
    assert built == [(module._NoRedirect,)]
    assert opened == [("request", 5.0)]
    assert OllamaCloudBalanceReader()._opener is module._open


def test_the_reader_names_its_profile() -> None:
    assert OllamaCloudBalanceReader.profiles == frozenset({OPENCODE})
    assert OllamaCloudBalanceReader.limits_profile == OPENCODE


# --- review round (Tier-1, 2026-12-19) -------------------------------------------------------


@pytest.mark.parametrize(
    ("shape", "included"),
    [
        ("monthly", {"balance_usd": 10**400}),
        ("monthly", {"allowance_usd": 10**400}),
        (
            "legacy",
            {"session": {"remaining_percent": 10**400, "resets_at": "2026-10-01T07:00:00Z"}},
        ),
    ],
)
def test_an_integer_too_large_for_a_float_is_unreadable_and_never_raises(
    tmp_path: Path, shape: str, included: dict[str, object]
) -> None:
    api, _ = reader(tmp_path, FakeResponse(200, body(shape, **included)))

    assert api.limits() == UNREADABLE


def test_a_store_that_is_not_a_regular_file_is_refused_without_blocking(tmp_path: Path) -> None:
    """A FIFO at the store's path would block a plain `open()` for good."""
    home = tmp_path / "home"
    store = home / ".local" / "share" / "opencode"
    store.mkdir(parents=True)
    os.mkfifo(store / "auth.json")
    api, opener = reader(tmp_path, home=home)

    assert api.limits() == SIGN_IN
    assert opener.requests == []


def test_a_fault_carries_no_traceback_that_could_reach_the_key(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from remote_agents.adapters.agents.opencode import ollama_usage as module

    seen: list[BaseException] = []
    original = module._LOG.debug

    def capture(message: str, *args: object, **kwargs: object) -> None:
        seen.extend(arg for arg in args if isinstance(arg, BaseException))
        original(message, *args, **kwargs)

    monkeypatch.setattr(module._LOG, "debug", capture)
    for answer in (http_error(503), TimeoutError(KEY), FakeResponse(200, b"no")):
        api, _ = reader(tmp_path / str(len(seen)), answer)
        with caplog.at_level(logging.DEBUG):
            api.limits()

    assert len(seen) == 3
    assert all(fault.__traceback__ is None and fault.__context__ is None for fault in seen)


def test_a_store_whose_status_cannot_be_read_closes_its_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red if `fstat` failing leaves the opened store's descriptor open (Stage 2 review S4)."""
    import fcntl

    opened: list[int] = []
    real_open = os.open

    def recording_open(path: object, flags: int, *args: object) -> int:
        descriptor = real_open(path, flags, *args)  # type: ignore[arg-type]
        opened.append(descriptor)
        return descriptor

    def failing_fstat(descriptor: int) -> os.stat_result:
        raise OSError("status unreadable")

    api, opener = reader(tmp_path)
    monkeypatch.setattr(os, "open", recording_open)
    monkeypatch.setattr(os, "fstat", failing_fstat)

    answer = api.limits()

    monkeypatch.undo()
    assert answer == SIGN_IN
    assert opener.requests == []
    assert len(opened) == 1
    with pytest.raises(OSError):
        fcntl.fcntl(opened[0], fcntl.F_GETFD)


def test_a_store_that_is_a_directory_closes_its_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red if a directory at the store's path leaves its descriptor open: `fdopen` raises on
    one and keeps the descriptor it was given."""
    import fcntl

    home = tmp_path / "home"
    (home / ".local" / "share" / "opencode" / "auth.json").mkdir(parents=True)
    opened: list[int] = []
    real_open = os.open

    def recording_open(path: object, flags: int, *args: object) -> int:
        descriptor = real_open(path, flags, *args)  # type: ignore[arg-type]
        opened.append(descriptor)
        return descriptor

    api, opener = reader(tmp_path, home=home)
    monkeypatch.setattr(os, "open", recording_open)

    answer = api.limits()

    monkeypatch.undo()
    assert answer == SIGN_IN
    assert opener.requests == []
    assert len(opened) == 1
    with pytest.raises(OSError):
        fcntl.fcntl(opened[0], fcntl.F_GETFD)
