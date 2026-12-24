"""OpenCode's opt-in account limits: the switch, the local service route, and strict parsing.

The transport is faked, so no test touches a real service or owner login. The fixture is the
documented OpenAPI shape for 2.5.1 with every identifier replaced; the live metered receipt is
qualified separately under OD-10 because this local suite cannot claim a measured payload.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from remote_agents.adapters.agents import opencode
from remote_agents.adapters.agents.opencode.usage import (
    OpenCodeAccountLimitsReader,
    OpenCodeLimitsSource,
    OpenCodeUsageReader,
)
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.agent_usage import (
    AgentLimits,
    AgentUsage,
    LimitsAbsence,
    LimitsNote,
    UsageQuery,
    UsageWindow,
)

OPENCODE = ProfileId("opencode")
NOW = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
PASSWORD = "service-password-not-real"
_FIXTURE = (
    Path(__file__).resolve().parents[4]
    / "provider_contract"
    / "fixtures"
    / "opencode"
    / "usage_limits.json"
)


def _fixture() -> dict[str, Any]:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


def _state(home: Path, **overrides: object) -> Path:
    path = home / ".local" / "state" / "opencode" / "service.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    document: dict[str, object] = {
        "id": "service-synthetic",
        "version": "2.5.1",
        "url": "http://127.0.0.1:49374",
        "pid": 4242,
        "password": PASSWORD,
    }
    document.update(overrides)
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


class Transport:
    """Scripted route answers keyed by path, recording each request's address and path."""

    def __init__(self, answers: dict[str, tuple[int, object]] | None = None) -> None:
        self.answers = answers or {
            "/api/info": (200, {"pid": 4242, "version": "2.5.1"}),
            "/api/experimental/usage/limits": (200, _fixture()),
        }
        self.calls: list[tuple[AgentServerAddress, str, float]] = []

    def __call__(
        self, address: AgentServerAddress, path: str, timeout: float
    ) -> tuple[int, object]:
        self.calls.append((address, path, timeout))
        return self.answers.get(path, (404, None))


class SessionStub:
    def __init__(self) -> None:
        self.calls: list[UsageQuery] = []

    def read(self, query: UsageQuery) -> AgentUsage | None:
        self.calls.append(query)
        return AgentUsage()


def _reader(
    tmp_path: Path, transport: Transport, *, now: object = None
) -> OpenCodeAccountLimitsReader:
    return OpenCodeAccountLimitsReader(
        home=tmp_path,
        transport=transport,
        now=now if now is not None else (lambda: NOW),
        listens=lambda pid, host, port: True,
    )


def test_off_makes_zero_account_calls_and_still_delegates_session_reads(tmp_path: Path) -> None:
    _state(tmp_path)
    transport = Transport()
    sessions = SessionStub()
    source = OpenCodeLimitsSource(lambda: "off", _reader(tmp_path, transport), sessions)

    assert source.limits() == AgentLimits(
        OPENCODE, absence=LimitsAbsence.NOT_REPORTED, note=LimitsNote.OFF
    )
    query = UsageQuery(OPENCODE, tmp_path, NOW)
    assert source.read(query) == AgentUsage()
    assert transport.calls == []
    assert sessions.calls == [query]


@pytest.mark.parametrize("value", ["", "status-line", "Usage-Api", "on", None, 1, True])
def test_every_value_but_the_one_literal_is_off(tmp_path: Path, value: object) -> None:
    _state(tmp_path)
    transport = Transport()
    source = OpenCodeLimitsSource(lambda: value, _reader(tmp_path, transport), SessionStub())  # type: ignore[arg-type, return-value]

    answer = source.limits()

    assert answer.absence is LimitsAbsence.NOT_REPORTED and answer.note is LimitsNote.OFF
    assert transport.calls == []


def test_a_switch_that_cannot_be_read_asks_nothing_and_is_not_called_off(tmp_path: Path) -> None:
    def broken() -> str:
        raise OSError("config went away")

    transport = Transport()
    source = OpenCodeLimitsSource(broken, _reader(tmp_path, transport), SessionStub())

    answer = source.limits()
    assert (answer.absence, answer.note) == (LimitsAbsence.UNREADABLE, None)
    assert transport.calls == []


def test_the_documented_sample_round_trips_with_scope_units_and_resets(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _state(tmp_path)
    transport = Transport()
    with caplog.at_level(logging.DEBUG):
        answer = _reader(tmp_path, transport).probe()

    assert answer.absence is None
    assert answer.stale_source == "OpenCode API"
    assert answer.live is False
    assert answer.qualified is False
    assert answer.observed_at == NOW
    assert [window.label for window in answer.windows] == [
        "rolling",
        "weekly",
        "monthly",
        "Console budget",
    ]
    assert [window.used_percent for window in answer.windows] == [12.5, 61.0, 40.0, 25.0]
    assert answer.windows[0].resets_at == datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    assert answer.windows[3].resets_at == datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
    assert [call[1] for call in transport.calls] == [
        "/api/info",
        "/api/experimental/usage/limits",
    ]
    assert all(call[2] == 5.0 for call in transport.calls)
    assert transport.calls[0][0].base_url == "http://127.0.0.1:49374"
    assert transport.calls[0][0].password == PASSWORD
    assert PASSWORD not in repr(answer)
    assert PASSWORD not in caplog.text
    text = _FIXTURE.read_text(encoding="utf-8")
    assert PASSWORD not in text and "token" not in text.lower() and "auth" not in text.lower()


def test_null_data_is_not_signed_in_and_is_not_an_invented_window(tmp_path: Path) -> None:
    _state(tmp_path)
    transport = Transport(
        {
            "/api/info": (200, {"pid": 4242, "version": "2.5.1"}),
            "/api/experimental/usage/limits": (200, {"location": {}, "data": None}),
        }
    )

    answer = _reader(tmp_path, transport).probe()

    assert answer.windows == ()
    assert answer.absence is LimitsAbsence.NO_READING
    assert answer.note is LimitsNote.SIGN_IN
    assert answer.stale_source == "OpenCode API"
    assert answer.observed_at is None


@pytest.mark.parametrize(
    "data",
    [
        "not an object",
        {"go": {}, "budgets": []},
        {"workspace": {"id": "w"}, "budgets": []},
        {
            "workspace": {"id": "w", "usageURL": "https://example.invalid"},
            "go": {"rolling": {"percent": 1, "limited": False, "resetsAt": 1797415200000}},
            "budgets": [],
        },
        {
            "workspace": {"id": "w", "usageURL": "https://example.invalid"},
            "go": {
                "rolling": {"percent": 101, "limited": False, "resetsAt": 1797415200000},
                "weekly": {"percent": 1, "limited": False, "resetsAt": 1797584400000},
                "monthly": {"percent": 1, "limited": False, "resetsAt": 1798275600000},
            },
            "budgets": [],
        },
        {
            "workspace": {"id": "w", "usageURL": "https://example.invalid"},
            "go": None,
            "budgets": [{"id": "b", "limit": 10, "spent": 20}],
        },
        {
            "workspace": {"id": "w", "usageURL": "https://example.invalid"},
            "go": None,
            "budgets": "not a list",
        },
    ],
)
def test_unknown_or_partial_payloads_are_unreadable_and_invent_nothing(
    tmp_path: Path, data: object
) -> None:
    _state(tmp_path)
    transport = Transport(
        {
            "/api/info": (200, {"pid": 4242, "version": "2.5.1"}),
            "/api/experimental/usage/limits": (200, {"location": {}, "data": data}),
        }
    )

    answer = _reader(tmp_path, transport).probe()

    assert answer.windows == ()
    assert answer.absence is LimitsAbsence.UNREADABLE
    assert answer.stale_source == "OpenCode API"


def test_a_lapsed_meter_is_dropped_and_all_lapsed_is_no_reading(tmp_path: Path) -> None:
    _state(tmp_path)
    document = _fixture()
    document["data"]["go"]["rolling"]["resetsAt"] = 1797411300000
    transport = Transport(
        {
            "/api/info": (200, {"pid": 4242, "version": "2.5.1"}),
            "/api/experimental/usage/limits": (200, document),
        }
    )
    answer = _reader(tmp_path, transport).probe()
    assert [window.label for window in answer.windows] == [
        "weekly",
        "monthly",
        "Console budget",
    ]

    for meter in document["data"]["go"].values():
        meter["resetsAt"] = 1797411300000
    document["data"]["budgets"][0]["resetsAt"] = 1797411300000
    lapsed = _reader(
        tmp_path,
        Transport(
            {
                "/api/info": (200, {"pid": 4242, "version": "2.5.1"}),
                "/api/experimental/usage/limits": (200, document),
            }
        ),
    ).probe()
    assert lapsed.windows == ()
    assert lapsed.absence is LimitsAbsence.NO_READING


@pytest.mark.parametrize(
    ("limits_status", "limits_body"),
    [(0, None), (401, None), (403, None), (503, None), (200, "not json")],
)
def test_timeout_denied_and_service_faults_are_unreadable(
    tmp_path: Path, limits_status: int, limits_body: object
) -> None:
    _state(tmp_path)
    transport = Transport(
        {
            "/api/info": (200, {"pid": 4242, "version": "2.5.1"}),
            "/api/experimental/usage/limits": (limits_status, limits_body),
        }
    )

    answer = _reader(tmp_path, transport).probe()

    assert answer.windows == ()
    assert answer.absence is LimitsAbsence.UNREADABLE


@pytest.mark.parametrize("status", [0, 401, 403, 500])
def test_an_unavailable_or_wrong_service_identity_never_queries_limits(
    tmp_path: Path, status: int
) -> None:
    _state(tmp_path)
    transport = Transport(
        {
            "/api/info": (status, {"pid": 4242, "version": "2.5.1"}),
            "/api/experimental/usage/limits": (200, _fixture()),
        }
    )

    answer = _reader(tmp_path, transport).probe()

    assert answer.absence is LimitsAbsence.UNREADABLE
    assert [call[1] for call in transport.calls] == ["/api/info"]

    mismatch = Transport(
        {
            "/api/info": (200, {"pid": 9999, "version": "2.5.1"}),
            "/api/experimental/usage/limits": (200, _fixture()),
        }
    )
    assert _reader(tmp_path, mismatch).probe().absence is LimitsAbsence.UNREADABLE
    assert [call[1] for call in mismatch.calls] == ["/api/info"]


def test_missing_malformed_or_non_loopback_service_state_makes_no_request(
    tmp_path: Path,
) -> None:
    transport = Transport()
    missing = _reader(tmp_path / "absent", transport).probe()
    assert missing.absence is LimitsAbsence.NO_READING and transport.calls == []

    unreadable_home = tmp_path / "bad"
    path = _state(unreadable_home)
    path.write_text("{broken", encoding="utf-8")
    assert _reader(unreadable_home, transport).probe().absence is LimitsAbsence.UNREADABLE
    assert transport.calls == []

    remote_home = tmp_path / "remote"
    _state(remote_home, url="https://example.invalid:49374")
    assert _reader(remote_home, transport).probe().absence is LimitsAbsence.UNREADABLE
    assert transport.calls == []


def test_answers_are_memoized_for_a_minute_and_follow_the_clock(tmp_path: Path) -> None:
    _state(tmp_path)
    transport = Transport()
    clock = [NOW]
    reader = _reader(tmp_path, transport, now=lambda: clock[0])

    assert reader.probe().windows
    assert reader.probe().windows
    assert len(transport.calls) == 2
    clock[0] = NOW + timedelta(seconds=61)
    assert reader.probe().windows
    assert len(transport.calls) == 4


def test_the_descriptor_wires_the_router_only_when_a_switch_is_given() -> None:
    assert isinstance(opencode.descriptor().usage, OpenCodeUsageReader)
    usage = opencode.descriptor(limits_switch=lambda: "off").usage
    assert isinstance(usage, OpenCodeLimitsSource)
    assert usage.limits().note is LimitsNote.OFF


def test_the_on_switch_reports_unqualified_and_makes_no_account_call(tmp_path: Path) -> None:
    _state(tmp_path)
    transport = Transport()
    source = OpenCodeLimitsSource(lambda: "usage-api", _reader(tmp_path, transport), SessionStub())

    answer = source.limits()

    assert answer.windows == ()
    assert answer.absence is LimitsAbsence.UNQUALIFIED
    assert answer.live is False
    assert transport.calls == []


def test_the_product_router_withholds_unqualified_windows_from_a_reader() -> None:
    from remote_agents.ports.agent_usage import UsageWindow

    class UnqualifiedApi:
        def limits(self) -> AgentLimits:
            return AgentLimits(
                OPENCODE,
                (UsageWindow("rolling", 12.5),),
                observed_at=NOW,
                stale_source="OpenCode API",
                live=False,
                qualified=False,
            )

    source = OpenCodeLimitsSource(lambda: "usage-api", UnqualifiedApi(), SessionStub())
    answer = source.limits()
    assert answer.windows == ()
    assert answer.absence is LimitsAbsence.UNQUALIFIED
    assert answer.stale_source == "OpenCode API"


# --- the third value: Ollama Cloud (DEC-170, BL-168) -----------------------------------------


class OllamaStub:
    """Stands in for `OllamaCloudBalanceReader`, counting how often it is asked."""

    def __init__(self) -> None:
        self.asked = 0

    def limits(self) -> AgentLimits:
        self.asked += 1
        return AgentLimits(
            OPENCODE,
            (UsageWindow("5h", 25.0, NOW + timedelta(hours=2)),),
            observed_at=NOW,
            stale_source="Ollama API",
        )


def test_ollama_cloud_asks_the_ollama_reader_and_never_the_opencode_service(
    tmp_path: Path,
) -> None:
    _state(tmp_path)
    transport = Transport()
    ollama = OllamaStub()
    source = OpenCodeLimitsSource(
        lambda: "ollama-cloud", _reader(tmp_path, transport), SessionStub(), ollama=ollama
    )

    answer = source.limits()

    assert answer.stale_source == "Ollama API"
    assert [window.label for window in answer.windows] == ["5h"]
    assert ollama.asked == 1
    assert transport.calls == []


def test_ollama_cloud_never_reads_the_opencode_service_record() -> None:
    """Red if `service.json` is opened: the OpenCode account reader is not asked at all."""

    class Refusing:
        def limits(self) -> AgentLimits:
            raise AssertionError("the OpenCode account reader was asked")

    source = OpenCodeLimitsSource(
        lambda: "ollama-cloud", Refusing(), SessionStub(), ollama=OllamaStub()
    )

    assert source.limits().windows


def test_usage_api_never_asks_the_ollama_reader(tmp_path: Path) -> None:
    _state(tmp_path)
    ollama = OllamaStub()
    source = OpenCodeLimitsSource(
        lambda: "usage-api", _reader(tmp_path, Transport()), SessionStub(), ollama=ollama
    )

    source.limits()

    assert ollama.asked == 0


def test_off_asks_neither_reader(tmp_path: Path) -> None:
    _state(tmp_path)
    transport = Transport()
    ollama = OllamaStub()
    source = OpenCodeLimitsSource(
        lambda: "off", _reader(tmp_path, transport), SessionStub(), ollama=ollama
    )

    assert source.limits().note is LimitsNote.OFF
    assert ollama.asked == 0
    assert transport.calls == []


def test_the_descriptor_routes_ollama_cloud_to_the_real_reader_with_its_home(
    tmp_path: Path,
) -> None:
    """No store under the scratch home: the real reader asks for a sign-in and sends nothing."""
    usage = opencode.descriptor(limits_switch=lambda: "ollama-cloud", home=tmp_path).usage

    answer = usage.limits()

    assert answer.stale_source == "Ollama API"
    assert answer.note is LimitsNote.SIGN_IN
