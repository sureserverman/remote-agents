"""OpenRouter's two documented answers, asked of openrouter.ai with the key a source holds.

Nothing here touches the network or a login store. The answers are
`tests/account_contract/fixtures/openrouter/`, the documented shapes with made-up figures
(openrouter.ai/docs/api/api-reference, read 2026-12-26). What every account's reader owes, the key's
one header and a refused key among it, is `tests/account_contract`'s.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from remote_agents.adapters.accounts.openrouter import ACCOUNT, OpenRouterReader
from remote_agents.ports.agent_usage import LimitsAbsence, LimitsNote
from remote_agents.ports.limit_account import AccountLimits, Count, Money

#: Synthetic (GDEC-SEC-001): shaped like nothing OpenRouter would issue.
KEY = "key-not-real-router-000"
NOW = datetime(2026, 12, 26, 19, 30, tzinfo=UTC)
MIDNIGHT = datetime(2026, 12, 27, tzinfo=UTC)
KEY_URL = "https://openrouter.ai/api/v1/key"
CREDITS_URL = "https://openrouter.ai/api/v1/credits"

_FIXTURES = Path(__file__).resolve().parents[4] / "account_contract/fixtures/openrouter"


def _document(name: str = "bought") -> dict[str, dict]:
    return deepcopy(json.loads((_FIXTURES / f"{name}.json").read_text())["answers"])


class _Source:
    label = "a test's key"

    def read(self, _entry_names: tuple[str, ...]) -> str:
        return KEY


class _Response:
    status = 200

    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self, amount: int) -> bytes:
        return self._body[:amount]

    def close(self) -> None: ...


class _Host:
    """Answers each address with its body, or raises the fault put in its place."""

    def __init__(self, answers: dict[str, object]) -> None:
        self.answers = answers
        self.asked: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request, _timeout: float) -> object:
        self.asked.append(request)
        said = self.answers[request.full_url]
        if isinstance(said, Exception):
            raise said
        return _Response(said if isinstance(said, bytes) else json.dumps(said).encode())


def _refused(code: int, **headers: str) -> urllib.error.HTTPError:
    message = Message()
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    return urllib.error.HTTPError("https://openrouter.ai", code, f"no, {KEY}", message, None)


def _read(host: _Host, at: datetime = NOW) -> AccountLimits:
    return OpenRouterReader((_Source(),), opener=host, now=lambda: at).limits()


def test_the_documented_answers_are_a_count_and_dollars() -> None:
    host = _Host(_document())

    answer = _read(host)

    assert answer == AccountLimits(
        ACCOUNT,
        figures=(
            Count("free today", 312, 1000, MIDNIGHT, "free requests used today"),
            Money("credit", 2.4, 10.0),
            Money("today", 0.12, None),
            Money("month", 1.9, None),
        ),
        observed_at=NOW,
        stale_source="OpenRouter API",
        key_label="a test's key",
    )
    assert not answer.live and not answer.windows
    assert [request.full_url for request in host.asked] == [KEY_URL, CREDITS_URL]
    assert {request.get_method() for request in host.asked} == {"GET"}
    assert {urlsplit(request.full_url).hostname for request in host.asked} == {"openrouter.ai"}


@pytest.mark.parametrize(
    "at, resets_at",
    [
        (datetime(2026, 12, 26, 0, 0, tzinfo=UTC), MIDNIGHT),
        (datetime(2026, 12, 26, 23, 59, 59, tzinfo=UTC), MIDNIGHT),
        (datetime(2026, 12, 31, 12, 0, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)),
        # Ten in the evening of the 26th there is the 27th in UTC.
        (
            datetime(2026, 12, 26, 22, 0, tzinfo=timezone(timedelta(hours=-5))),
            datetime(2026, 12, 28, tzinfo=UTC),
        ),
    ],
)
def test_the_count_is_set_back_at_the_next_midnight_utc(at: datetime, resets_at: datetime) -> None:
    assert _read(_Host(_document()), at).figures[0].resets_at == resets_at


@pytest.mark.parametrize("code", [401, 403])
def test_a_refused_balance_leaves_the_count_and_what_was_spent(code: int) -> None:
    host = _Host({**_document(), CREDITS_URL: _refused(code)})

    answer = _read(host)

    assert answer.absence is None and answer.note is None
    assert [figure.label for figure in answer.figures] == ["free today", "credit", "today", "month"]
    assert answer.figures[1] == Money("credit", 2.4, None)


def test_a_refused_key_is_said_and_the_balance_is_not_asked() -> None:
    host = _Host({**_document(), KEY_URL: _refused(401)})

    answer = _read(host)

    assert (answer.absence, answer.note) == (LimitsAbsence.UNREADABLE, LimitsNote.KEY_REFUSED)
    assert answer.key_label == "a test's key" and not answer.figures
    assert [request.full_url for request in host.asked] == [KEY_URL]


@pytest.mark.parametrize("url", [KEY_URL, CREDITS_URL])
@pytest.mark.parametrize(
    "fault",
    [
        _refused(429),
        _refused(500),
        _refused(302, Location="https://elsewhere.example/"),
        TimeoutError(),
        urllib.error.URLError("no route"),
        b"<html>",
        b"[]",
        {"data": None},
        {"data": {}},
    ],
    ids=lambda fault: getattr(fault, "code", None) or repr(fault)[:24],
)
def test_a_call_that_fails_is_an_absence_and_no_half_of_a_reading(url: str, fault: object) -> None:
    answer = _read(_Host({**_document(), url: fault}))

    assert answer.absence is LimitsAbsence.UNREADABLE and answer.note is None
    assert not answer.figures and answer.observed_at is None


@pytest.mark.parametrize("url", [KEY_URL, CREDITS_URL])
def test_a_429_of_either_call_is_waited_out(url: str) -> None:
    host = _Host({**_document(), url: _refused(429, Retry_After="600")})
    at = [NOW]
    reader = OpenRouterReader((_Source(),), opener=host, now=lambda: at[0])
    reader.limits()
    asked = len(host.asked)

    at[0] = NOW + timedelta(seconds=599)
    reader.limits()
    assert len(host.asked) == asked
    at[0] = NOW + timedelta(seconds=600)
    reader.limits()
    assert len(host.asked) > asked


@pytest.mark.parametrize(
    "count",
    [
        None,
        [],
        {},
        {"used": 1200, "limit": 1000, "remaining": 0},
        {"used": -1, "limit": 1000, "remaining": 1001},
        {"used": 0, "limit": 0, "remaining": 0},
        {"used": 312, "limit": 1000, "remaining": 500},
        {"used": 312.0, "limit": 1000, "remaining": 688},
        {"used": True, "limit": 1000, "remaining": 999},
        {"used": "312", "limit": "1000", "remaining": "688"},
    ],
)
def test_a_count_that_is_not_the_documented_one_is_left_out_and_the_dollars_stay(count) -> None:
    said = _document()
    said[KEY_URL]["data"]["free_model_daily_requests"] = count

    answer = _read(_Host(said))

    assert answer.absence is None
    assert [figure.label for figure in answer.figures] == ["credit", "today", "month"]


@pytest.mark.parametrize("value", [None, "2.4", True, -0.01, float("nan"), float("inf"), 10**400])
@pytest.mark.parametrize(
    "url, name",
    [
        (KEY_URL, "usage"),
        (KEY_URL, "usage_daily"),
        (KEY_URL, "usage_monthly"),
        (CREDITS_URL, "total_credits"),
        (CREDITS_URL, "total_usage"),
    ],
)
def test_dollars_that_are_no_amount_are_not_drawn(url: str, name: str, value: object) -> None:
    said = _document()
    said[url]["data"][name] = value

    answer = _read(_Host(said))

    assert answer.absence is LimitsAbsence.UNREADABLE and not answer.figures


def test_a_grant_is_not_added_to_the_credit() -> None:
    said = _document()
    said[CREDITS_URL]["data"] |= {"grant_credits": 250, "grant_usage": 102.43}

    assert _read(_Host(said)).figures[1] == Money("credit", 2.4, 10.0)


def test_no_fault_carries_the_key_to_a_log(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        for url in (KEY_URL, CREDITS_URL):
            for fault in (_refused(500), _refused(429, Retry_After=KEY), OSError(KEY), b"{"):
                answer = _read(_Host({**_document(), url: fault}))
                assert KEY not in repr(answer)
    assert caplog.records and KEY not in caplog.text
    assert not any(record.exc_info for record in caplog.records)
