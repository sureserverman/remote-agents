"""Drive every registered provider account against its recorded answers (ARCH-10).

`pytest_generate_tests` walks `adapters/accounts/registry.py`, so a new account is driven the day
its line lands there. Its answers are `fixtures/<package>/*.json`, each a whole reading: `read_at`,
the moment it is read, and `answers`, the documented body for each address the reader asks.

The network is replaced at `accounts/http.py`'s one opener, and nowhere else: a reader that sent a
request of its own would not be answered here.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path

import pytest

from remote_agents.adapters.accounts import http
from remote_agents.adapters.accounts.registry import account_descriptors
from remote_agents.ports import agent_usage_support
from remote_agents.ports.limit_account import AccountDescriptor, AccountLimits

FIXTURES = Path(__file__).resolve().parent / "fixtures"

#: Synthetic (GDEC-SEC-001): shaped like nothing a provider would issue.
KEY = "key-not-real-account-000"


@dataclass(frozen=True)
class Recorded:
    """One recorded reading: when it is read, and what each address answers."""

    name: str
    read_at: datetime
    answers: Mapping[str, bytes]


def recorded(descriptor: AccountDescriptor) -> tuple[Recorded, ...]:
    folder = FIXTURES / str(descriptor.id).replace("-", "_")
    readings = []
    for path in sorted(folder.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        readings.append(
            Recorded(
                path.stem,
                datetime.fromisoformat(document["read_at"]),
                {url: json.dumps(body).encode() for url, body in document["answers"].items()},
            )
        )
    return tuple(readings)


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "reading" in metafunc.fixturenames:
        cases = [(account, each) for account in account_descriptors() for each in recorded(account)]
        metafunc.parametrize(
            ("account", "reading"), cases, ids=[f"{a.id}-{r.name}" for a, r in cases]
        )
    elif "account" in metafunc.fixturenames:
        accounts = account_descriptors()
        metafunc.parametrize("account", accounts, ids=[str(account.id) for account in accounts])


class HeldKey:
    """A key source that holds `key`, and records the names it was asked for."""

    label = "a test's key"

    def __init__(self, key: str | None = KEY) -> None:
        self._key = key
        self.asked: list[tuple[str, ...]] = []

    def read(self, entry_names: tuple[str, ...]) -> str | None:
        self.asked.append(entry_names)
        return self._key


@dataclass
class Response:
    body: bytes
    status: int = 200

    def read(self, amount: int | None = None) -> bytes:
        return self.body if amount is None else self.body[:amount]

    def close(self) -> None: ...


def refusal(url: str, code: int, headers: Mapping[str, str] | None = None) -> Exception:
    message = Message()
    for name, value in (headers or {}).items():
        message[name] = value
    return urllib.error.HTTPError(url, code, "refused", message, None)


@dataclass
class Host:
    """What stands where the network is: `answer` maps an address to a body or a fault."""

    answer: Callable[[str], bytes | Exception]
    requests: list[urllib.request.Request] = field(default_factory=list)

    def __call__(self, request: urllib.request.Request, _timeout: float) -> object:
        self.requests.append(request)
        said = self.answer(request.full_url)
        if isinstance(said, Exception):
            raise said
        return Response(said)


def read(
    monkeypatch: pytest.MonkeyPatch,
    account: AccountDescriptor,
    host: Host,
    *sources: HeldKey,
    at: datetime | None = None,
) -> AccountLimits:
    """One reading of `account` through its declared factory, with `host` for a network."""
    moment = at or datetime(2026, 12, 26, 12, 0, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: ANN001, ANN206
            return moment

    monkeypatch.setattr(http, "_open", host)
    monkeypatch.setattr(agent_usage_support, "datetime", Clock)
    return account.reader(sources or (HeldKey(),)).limits()


def key_places(request: urllib.request.Request) -> Iterator[str]:
    """Where in a request the key stands."""
    if KEY in request.full_url:
        yield "address"
    if request.data is not None and KEY.encode() in bytes(request.data):  # type: ignore[arg-type]
        yield "body"
    for name, value in request.headers.items():
        if KEY in value:
            yield f"redirected {name}"
    for name, value in request.unredirected_hdrs.items():
        if KEY in value:
            yield name
