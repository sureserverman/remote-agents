"""OpenCode Go's measured answer, asked of opencode.ai with the key a source holds.

Nothing here touches the network or a login store. The answer is
`tests/account_contract/fixtures/opencode_go/measured.json`: the shape measured on 2026-12-26
(`docs/acceptance-opencode-go-usage.md`) with made-up figures. What every account's reader owes,
the key's one header among it, is `tests/account_contract`'s.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from remote_agents.adapters.accounts.opencode_go import ACCOUNT, OpenCodeGoReader
from remote_agents.ports.agent_usage import LimitsAbsence, LimitsNote, UsageWindow
from remote_agents.ports.limit_account import AccountLimits

#: Synthetic (GDEC-SEC-001): shaped like nothing OpenCode would issue.
KEY = "key-not-real-go-000"
NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
URL = "https://opencode.ai/zen/go/v1/usage"

_FIXTURE = (
    Path(__file__).resolve().parents[4] / "account_contract/fixtures/opencode_go/measured.json"
)
_LABELS = {"rolling": "5h", "weekly": "week", "monthly": "month"}


def _document() -> dict[str, dict]:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))["answers"][URL]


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


def _read(said: object, *, at: datetime = NOW, asked: list | None = None) -> AccountLimits:
    def opener(request: urllib.request.Request, _timeout: float) -> object:
        if asked is not None:
            asked.append(request)
        if isinstance(said, Exception):
            raise said
        return _Response(said if isinstance(said, bytes) else json.dumps(said).encode())

    return OpenCodeGoReader((_Source(),), opener=opener, now=lambda: at).limits()


def _refused(code: int, **headers: str) -> urllib.error.HTTPError:
    message = Message()
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    return urllib.error.HTTPError(URL, code, f"no, {KEY}", message, None)


def test_the_measured_answer_is_three_windows() -> None:
    asked: list[urllib.request.Request] = []

    answer = _read(_document(), asked=asked)

    assert answer == AccountLimits(
        ACCOUNT,
        (
            UsageWindow("5h", 34.0, datetime(2026, 12, 26, 13, 20, tzinfo=UTC)),
            UsageWindow("week", 48.0, datetime(2026, 12, 29, tzinfo=UTC)),
            UsageWindow("month", 71.0, datetime(2027, 1, 7, 9, 15, tzinfo=UTC)),
        ),
        observed_at=NOW,
        stale_source="OpenCode Go API",
        key_label="a test's key",
    )
    assert not answer.live
    (request,) = asked
    assert (request.get_method(), request.full_url) == ("GET", URL)
    assert urlsplit(request.full_url).hostname == "opencode.ai"


@pytest.mark.parametrize("name", list(_LABELS))
@pytest.mark.parametrize(
    "change",
    [
        {"status": "paused"},
        {"status": ["ok"]},
        {"status": None},
        {"percent": 143},
        {"percent": -1},
        {"percent": True},
        {"percent": "34"},
        {"percent": None},
        {"percent": float("nan")},
        {"percent": 10**400},
        {"resetsAt": None},
        {"resetsAt": "soon"},
        {"resetsAt": 1798290000},
    ],
    ids=str,
)
def test_a_window_that_is_not_what_was_measured_is_left_out_and_the_others_stay(
    name: str, change: dict[str, object]
) -> None:
    """Red if a share of 143 is drawn, or cut to a hundred."""
    said = _document()
    said["usage"][name] |= change

    answer = _read(said)

    assert answer.absence is None
    assert [window.label for window in answer.windows] == [
        label for each, label in _LABELS.items() if each != name
    ]


@pytest.mark.parametrize("name", list(_LABELS))
@pytest.mark.parametrize("instead", ["gone", None, [], 34])
def test_a_missing_window_costs_no_other(name: str, instead: object) -> None:
    said = _document()
    if instead == "gone":
        del said["usage"][name]
    else:
        said["usage"][name] = instead

    assert len(_read(said).windows) == 2


@pytest.mark.parametrize("name", list(_LABELS))
@pytest.mark.parametrize("percent", [100, 99, 101, None])
def test_a_window_whose_limit_is_used_up_is_drawn_as_spent(name: str, percent: int | None) -> None:
    """OpenCode's page: a spent window's status is `rate-limited`. Red if it is left out, which
    took the one window that stops the owner off the row."""
    said = _document()
    said["usage"][name] |= {"status": "rate-limited", "percent": percent}

    windows = {window.label: window.used_percent for window in _read(said).windows}

    assert set(windows) == set(_LABELS.values())
    assert windows[_LABELS[name]] == 100


@pytest.mark.parametrize("percent", [0, 0.5, 100])
def test_every_share_from_nothing_to_all_is_a_reading(percent: float) -> None:
    said = _document()
    said["usage"]["rolling"]["percent"] = percent

    assert _read(said).windows[0].used_percent == percent


def test_a_window_set_back_since_the_answer_is_not_drawn() -> None:
    later = NOW + timedelta(days=4)

    assert [window.label for window in _read(_document(), at=later).windows] == ["month"]
    gone = _read(_document(), at=NOW + timedelta(days=40))
    assert (gone.absence, gone.windows) == (LimitsAbsence.NO_READING, ())


@pytest.mark.parametrize(
    "fault",
    [
        _refused(403),
        _refused(404),
        _refused(429),
        _refused(500),
        _refused(302, Location="https://elsewhere.example/"),
        TimeoutError(),
        urllib.error.URLError("no route"),
        b"<html>",
        b"[]",
        {},
        {"usage": None},
        {"usage": {}},
        {"usage": {"rolling": {"status": "ok"}}},
        {"access": {"meters": {}}},
    ],
    ids=lambda fault: str(getattr(fault, "code", None) or repr(fault)[:32]),
)
def test_an_answer_that_is_not_the_measured_one_is_an_absence(fault: object) -> None:
    answer = _read(fault)

    assert answer.absence is LimitsAbsence.UNREADABLE and answer.note is None
    assert not answer.windows and answer.observed_at is None


def test_a_refused_key_is_said() -> None:
    answer = _read(_refused(401))

    assert (answer.absence, answer.note) == (LimitsAbsence.UNREADABLE, LimitsNote.KEY_REFUSED)
    assert answer.key_label == "a test's key" and not answer.windows


def test_no_fault_carries_the_key_to_a_log(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        for fault in (_refused(500), _refused(429, Retry_After=KEY), OSError(KEY), b"{"):
            assert KEY not in repr(_read(fault))
    assert caplog.records and KEY not in caplog.text
    assert not any(record.exc_info for record in caplog.records)
