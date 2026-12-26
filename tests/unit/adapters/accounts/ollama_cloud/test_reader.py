"""Ollama Cloud's plan, asked of ollama.com with the key a source holds (BL-168, DEC-170).

Nothing here touches the network or a login store: every reader is built with a key source that
holds `KEY`, synthetic by construction (GDEC-SEC-001), and a fake `opener` that records the
`Request` it was handed and answers from a script. The answers are
`tests/account_contract/fixtures/ollama_cloud/`: Ollama's two documented examples
(docs.ollama.com/api/balance, read 2026-12-18). The owner's account answered the legacy shape on
2026-12-19.

The key is under test as much as the parse: the last section drives every fault and asserts the
key reaches no log record, no answer and no attribute of the reader. How OpenCode's store is read
is `tests/unit/adapters/agents/opencode/test_key_store.py`'s, and the shared request
`tests/unit/adapters/accounts/test_http.py`'s.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.accounts.ollama_cloud import ACCOUNT, OllamaCloudReader
from remote_agents.ports.agent_usage import LimitsAbsence, LimitsNote, UsageWindow
from remote_agents.ports.limit_account import AccountLimits

#: Synthetic (GDEC-SEC-001): shaped like nothing Ollama would ever issue.
KEY = "key-not-real-ollama-000"

NOW = datetime(2026, 9, 30, 12, 0, tzinfo=UTC)

STAMP = "Ollama API"

URL = "https://ollama.com/api/balance"

LABEL = "a test's key"

UNREADABLE = AccountLimits(
    ACCOUNT, absence=LimitsAbsence.UNREADABLE, stale_source=STAMP, key_label=LABEL
)

NO_KEY = AccountLimits(
    ACCOUNT, absence=LimitsAbsence.UNREADABLE, stale_source=STAMP, note=LimitsNote.NO_KEY
)

REFUSED = AccountLimits(
    ACCOUNT,
    absence=LimitsAbsence.UNREADABLE,
    stale_source=STAMP,
    note=LimitsNote.KEY_REFUSED,
    key_label=LABEL,
)

_FIXTURES = Path(__file__).resolve().parents[4] / "account_contract/fixtures/ollama_cloud"


def document(shape: str) -> dict[str, object]:
    recorded = json.loads((_FIXTURES / f"{shape}.json").read_text(encoding="utf-8"))
    return recorded["answers"][URL]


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


class Source:
    """A key source that holds `key`, or nothing."""

    label = LABEL

    def __init__(self, key: str | None = KEY) -> None:
        self.key = key
        self.asked: list[tuple[str, ...]] = []

    def read(self, entry_names: tuple[str, ...]) -> str | None:
        self.asked.append(entry_names)
        return self.key


def reader(*script: object, source: Source | None = None, clock: Clock | None = None):
    opener = Opener(list(script) or [FakeResponse(200, body())])
    api = OllamaCloudReader((source or Source(),), opener=opener, now=clock or Clock())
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


def test_a_plan_with_session_and_weekly_limits_fills_the_5h_and_week_columns() -> None:
    api, opener = reader()

    assert api.limits() == AccountLimits(
        ACCOUNT,
        (
            UsageWindow("5h", 25.0, datetime(2026, 10, 1, 7, 0, tzinfo=UTC)),
            UsageWindow("week", 60.0, datetime(2026, 10, 5, 0, 0, tzinfo=UTC)),
        ),
        observed_at=NOW,
        stale_source=STAMP,
        live=False,
        key_label=LABEL,
    )
    assert len(opener.requests) == 1


def test_a_monthly_allowance_draws_one_month_window_from_its_period() -> None:
    api, _ = reader(FakeResponse(200, body("monthly")))

    assert api.limits() == AccountLimits(
        ACCOUNT,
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
        key_label=LABEL,
    )


def test_a_decimal_remaining_percent_is_read_as_measured() -> None:
    """The owner's account answered `45.49`, not an integer (2026-12-19)."""
    session = {"remaining_percent": 45.49, "resets_at": "2026-10-01T07:00:00Z"}
    api, _ = reader(FakeResponse(200, body(session=session)))

    window = api.limits().windows[0]

    assert window.label == "5h"
    assert window.used_percent == pytest.approx(54.51)


def test_a_zero_allowance_is_unreadable_and_divides_nothing() -> None:
    api, _ = reader(FakeResponse(200, body("monthly", allowance_usd=0)))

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
def test_a_monthly_answer_out_of_its_own_bounds_is_unreadable(included: dict[str, object]) -> None:
    api, _ = reader(FakeResponse(200, body("monthly", **included)))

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
def test_a_legacy_answer_out_of_its_own_bounds_is_unreadable(session: object) -> None:
    api, _ = reader(FakeResponse(200, body(session=session)))

    assert api.limits() == UNREADABLE


@pytest.mark.parametrize(
    "answer",
    [b"not json", b"[]", b"{}", json.dumps({"included": {"other": 1}}).encode()],
)
def test_a_third_shape_is_unreadable(answer: bytes) -> None:
    api, _ = reader(FakeResponse(200, answer))

    assert api.limits() == UNREADABLE


def test_purchased_credits_are_not_drawn() -> None:
    api, _ = reader(FakeResponse(200, body("monthly")))

    assert [window.label for window in api.limits().windows] == ["month"]


def test_a_window_that_has_already_reset_is_dropped_and_the_other_kept() -> None:
    lapsed = {"remaining_percent": 75, "resets_at": "2026-09-01T00:00:00Z"}
    api, _ = reader(FakeResponse(200, body(session=lapsed)))

    assert [window.label for window in api.limits().windows] == ["week"]


def test_a_period_that_has_already_ended_is_no_reading() -> None:
    period = {"from": "2026-08-15T09:30:00Z", "until": "2026-09-15T09:30:00Z"}
    api, _ = reader(FakeResponse(200, body("monthly", period=period)))

    assert api.limits() == AccountLimits(
        ACCOUNT, absence=LimitsAbsence.NO_READING, stale_source=STAMP, key_label=LABEL
    )


# --- the key --------------------------------------------------------------------------


def test_the_request_carries_the_stored_key_as_an_unredirected_bearer_header() -> None:
    api, opener = reader()

    api.limits()

    (request,) = opener.requests
    assert request.full_url == URL
    assert request.get_method() == "GET"
    assert request.data is None
    assert request.unredirected_hdrs["Authorization"] == f"Bearer {KEY}"
    assert "Authorization" not in request.headers
    assert opener.timeouts == [5.0]


def test_with_no_key_the_row_says_so_and_no_connection_is_opened() -> None:
    source = Source(None)
    api, opener = reader(source=source)

    assert api.limits() == NO_KEY
    assert opener.requests == []
    assert source.asked == [("ollama-cloud",)]


def test_a_missing_key_is_not_remembered_so_a_new_login_is_read_at_once() -> None:
    source = Source(None)
    api, opener = reader(source=source)
    assert api.limits() == NO_KEY

    source.key = KEY

    assert api.limits().windows
    assert len(opener.requests) == 1


# --- refusals --------------------------------------------------------------------------------


def test_a_refused_key_is_said_with_where_it_came_from() -> None:
    api, _ = reader(http_error(401))

    assert api.limits() == REFUSED


@pytest.mark.parametrize("code", [400, 403, 404, 500, 503, 302])
def test_any_other_status_is_unreadable(code: int) -> None:
    api, _ = reader(http_error(code))

    assert api.limits() == UNREADABLE


def test_a_non_200_success_is_unreadable() -> None:
    api, _ = reader(FakeResponse(204, b""))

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
def test_a_transport_fault_is_unreadable(fault: BaseException) -> None:
    api, _ = reader(fault)

    assert api.limits() == UNREADABLE


def test_an_oversized_body_is_unreadable() -> None:
    api, _ = reader(FakeResponse(200, b" " * (64 * 1024) + body()))

    assert api.limits() == UNREADABLE


def test_the_response_is_closed() -> None:
    response = FakeResponse(200, body())
    api, _ = reader(response)

    api.limits()

    assert response.closed == 1


# --- at most one request a minute ------------------------------------------------------------


def test_two_calls_inside_a_minute_open_one_connection() -> None:
    clock = Clock()
    api, opener = reader(clock=clock)

    first = api.limits()
    clock.moment += timedelta(seconds=59)
    second = api.limits()
    clock.moment += timedelta(seconds=2)
    api.limits()

    assert first == second
    assert len(opener.requests) == 2


def test_a_failure_stands_for_a_minute_too() -> None:
    clock = Clock()
    api, opener = reader(http_error(503), FakeResponse(200, body()), clock=clock)

    assert api.limits() == UNREADABLE
    clock.moment += timedelta(seconds=30)
    assert api.limits() == UNREADABLE
    clock.moment += timedelta(seconds=31)

    assert api.limits().windows
    assert len(opener.requests) == 2


def test_a_429_is_not_asked_again_before_its_retry_after() -> None:
    clock = Clock()
    api, opener = reader(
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
def test_a_429_with_no_usable_retry_after_still_waits_its_minute(value: str | None) -> None:
    clock = Clock()
    headers = {} if value is None else {"Retry-After": value}
    api, opener = reader(http_error(429, headers), FakeResponse(200, body()), clock=clock)

    api.limits()
    clock.moment += timedelta(seconds=59)
    api.limits()
    assert len(opener.requests) == 1
    clock.moment += timedelta(seconds=2)
    api.limits()
    assert len(opener.requests) == 2


def test_a_huge_retry_after_is_held_to_an_hour() -> None:
    clock = Clock()
    api, opener = reader(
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
    caplog: pytest.LogCaptureFixture, answer: object
) -> None:
    api, _ = reader(answer)

    with caplog.at_level(logging.DEBUG):
        limits = api.limits()

    assert KEY not in repr(limits)
    assert all(KEY not in record.getMessage() for record in caplog.records)
    assert all(record.exc_info is None for record in caplog.records)
    # The fake opener's own script carries the key on purpose; the reader's state may not.
    assert KEY not in repr({name: value for name, value in vars(api).items() if name != "_opener"})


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
    shape: str, included: dict[str, object]
) -> None:
    api, _ = reader(FakeResponse(200, body(shape, **included)))

    assert api.limits() == UNREADABLE


def test_a_fault_carries_no_traceback_that_could_reach_the_key(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from remote_agents.adapters.accounts import http as module

    seen: list[BaseException] = []
    original = module._LOG.debug

    def capture(message: str, *args: object, **kwargs: object) -> None:
        seen.extend(arg for arg in args if isinstance(arg, BaseException))
        original(message, *args, **kwargs)

    monkeypatch.setattr(module._LOG, "debug", capture)
    for answer in (http_error(503), TimeoutError(KEY), FakeResponse(200, b"no")):
        api, _ = reader(answer)
        with caplog.at_level(logging.DEBUG):
            api.limits()

    assert len(seen) == 3
    assert all(fault.__traceback__ is None and fault.__context__ is None for fault in seen)
