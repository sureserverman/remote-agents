"""A provider account's key is used for one request and kept nowhere (DEC-061, DEC-110, DEC-200).

Every registered account is driven through the real composition, with a store that holds a
synthetic key and a network that fails in each way a transport can. Then everything the service
says or keeps is searched for the key: log records with their tracebacks, the readings, the
backend's own objects, the config file and `doctor`'s report.
"""

from __future__ import annotations

import gc
import json
import logging
import urllib.error
from collections.abc import Callable
from email.message import Message
from pathlib import Path

import pytest

from remote_agents.adapters.accounts import http
from remote_agents.adapters.accounts.registry import account_descriptors
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.composition.backend import compose_backend
from remote_agents.config import load_config
from remote_agents.production import ProductionPaths

#: Synthetic (GDEC-SEC-001).
KEY = "key-not-real-kept-000"


def _refusal(code: int) -> urllib.error.HTTPError:
    headers = Message()
    headers["Retry-After"] = KEY
    return urllib.error.HTTPError(f"https://x.invalid/{KEY}", code, KEY, headers, None)


class _Echo:
    status = 200

    def read(self, _amount: int) -> bytes:
        return KEY.encode()

    def close(self) -> None: ...


_FAULTS: dict[str, Callable[[], object]] = {
    "refused": lambda: _refusal(401),
    "limited": lambda: _refusal(429),
    "redirected": lambda: _refusal(302),
    "unreachable": lambda: urllib.error.URLError(KEY),
    "a header value quoted": lambda: ValueError(f"Invalid header value b'Bearer {KEY}'"),
    "anything else": lambda: RuntimeError(KEY),
    "echoed": _Echo,
}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scratch home whose OpenCode store has a key for every account, each turned on."""
    monkeypatch.setenv("PATH", str(tmp_path / "no-programs"))
    root = tmp_path / "home"
    (root / "dev").mkdir(parents=True)
    store = root / ".local" / "share" / "opencode"
    store.mkdir(parents=True)
    accounts = account_descriptors()
    assert accounts, "no account is registered; this file proves nothing"
    entries = {name: {"type": "api", "key": KEY} for a in accounts for name in a.entry_names}
    (store / "auth.json").write_text(json.dumps(entries), encoding="utf-8")
    (root / "registry.yaml").write_text("version: 1\nprojects: []\n", encoding="utf-8")
    switched = "\n".join(f'{a.id} = "{a.switch.cycle[-1]}"' for a in accounts)
    (root / "config.toml").write_text(
        f'[paths]\ndev_root = "{root / "dev"}"\nregistry_path = "{root / "registry.yaml"}"\n'
        f'database_path = "{root / "sessions.sqlite3"}"\n\n[limits]\nmax_label_length = 40\n'
        f"project_page_size = 10\nactivity_poll_seconds = 30\n\n[limit_accounts]\n{switched}\n",
        encoding="utf-8",
    )
    return root


@pytest.mark.parametrize("fault", _FAULTS)
async def test_no_log_reading_or_file_holds_a_key(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fault: str
) -> None:
    asked: list[str] = []

    def answer(request, _timeout):  # noqa: ANN001, ANN202
        asked.append(request.full_url)
        said = _FAULTS[fault]()
        if isinstance(said, Exception):
            raise said
        return said

    monkeypatch.setattr(http, "_open", answer)
    config = home / "config.toml"
    before = config.read_bytes()
    connection = open_database(home / "sessions.sqlite3")
    try:
        backend = compose_backend(load_config(config), connection, ProductionPaths.for_home(home))
        with caplog.at_level(logging.DEBUG):
            readings = await backend.account_limits()
    finally:
        connection.close()

    ids = {account.id for account in account_descriptors()}
    assert len(asked) >= len(ids), "an account was not asked, so its handling was not driven"
    assert all(entry.absence is not None for entry in readings if entry.account in ids)
    assert KEY not in repr(readings)
    formatter = logging.Formatter()
    assert all(KEY not in formatter.format(record) for record in caplog.records)
    assert config.read_bytes() == before


async def test_no_reader_keeps_a_key_after_its_reading(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Searched among the live objects of the accounts' and the stores' own classes, so that a
    key put on an instance is found whatever the attribute is called."""

    def answer(_request, _timeout):  # noqa: ANN001, ANN202
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(http, "_open", answer)
    connection = open_database(home / "sessions.sqlite3")
    try:
        backend = compose_backend(
            load_config(home / "config.toml"), connection, ProductionPaths.for_home(home)
        )
        await backend.account_limits()
        kept = [
            each
            for each in gc.get_objects()
            if str(type(each).__module__).startswith(
                ("remote_agents.adapters.accounts", "remote_agents.adapters.agents.opencode")
            )
        ]
        assert any(type(each).__name__.endswith("Reader") for each in kept)
        assert all(KEY not in repr(getattr(each, "__dict__", "")) for each in kept)
    finally:
        connection.close()


def test_no_doctor_line_holds_a_key(home: Path) -> None:
    from remote_agents.bootstrap import _limits_source_lines

    lines = _limits_source_lines(load_config(home / "config.toml"))

    assert {f"limit_accounts.{account.id}" for account in account_descriptors()} <= set(lines)
    assert KEY not in json.dumps(lines)
