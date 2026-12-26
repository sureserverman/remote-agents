"""A provider account's key is used for one request and kept nowhere (DEC-061, DEC-110, DEC-200).

Every registered account is driven through the real composition, with each place in turn alone in
holding a synthetic key, and a network that fails in each way a transport can. Then everything the
service says or keeps is searched for the key: log records with their tracebacks, the readings,
the backend's own objects, the config file and `doctor`'s report.
"""

from __future__ import annotations

import gc
import json
import logging
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from email.message import Message
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from fake_telegram import FakeChat
from loopback_http import LoopbackServer
from tui_feedback import announcements

from remote_agents.adapters.accounts import http
from remote_agents.adapters.accounts.entered_keys import EnteredKeyFile
from remote_agents.adapters.accounts.registry import account_descriptors
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.settings import SettingsScreen, limits_row
from remote_agents.composition.backend import compose_backend
from remote_agents.config import load_config
from remote_agents.ports.agent_usage import LimitsAbsence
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


def _entries(kind: str) -> str:
    names = [name for account in account_descriptors() for name in account.entry_names]
    return json.dumps({name: {"type": kind, "key": KEY} for name in names})


def _in_opencode(home: Path) -> None:
    (home / ".local/share/opencode/auth.json").write_text(_entries("api"), encoding="utf-8")


def _in_pi(home: Path) -> None:
    (home / "pi-agent/auth.json").write_text(_entries("api_key"), encoding="utf-8")


def _entered(home: Path) -> None:
    file = EnteredKeyFile(ProductionPaths.for_home(home).account_keys_path)
    for account in account_descriptors():
        file._change(account.id, KEY)


#: Every place a key may be kept, by the label its reading names it with.
_PLACES = {"OpenCode's key": _in_opencode, "Pi's key": _in_pi, "own key": _entered}


@pytest.fixture(params=_PLACES)
def place(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str) -> Path:
    """A scratch home where `place` alone has a key for every account, each turned on."""
    root = _scratch_home(tmp_path, monkeypatch)
    _PLACES[place](root)
    return root


def _scratch_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One with every account turned on and no key for any."""
    monkeypatch.setenv("PATH", str(tmp_path / "no-programs"))
    root = tmp_path / "home"
    (root / "dev").mkdir(parents=True)
    (root / ".local" / "share" / "opencode").mkdir(parents=True)
    (root / "pi-agent").mkdir()
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(root / "pi-agent"))
    accounts = account_descriptors()
    assert accounts, "no account is registered; this file proves nothing"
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
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: str,
    place: str,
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
            held = {k: await s.keys_held() for k, s in backend.limit_accounts.items() if s.keys}
    finally:
        connection.close()

    ids = {account.id for account in account_descriptors()}
    assert len(asked) >= len(ids), "an account was not asked, so its handling was not driven"
    assert all(entry.absence is not None for entry in readings if entry.account in ids)
    assert {entry.key_label for entry in readings if entry.account in ids} == {place}
    assert {keys.used for keys in held.values()} == {place}
    assert KEY not in repr(readings) and KEY not in repr(held)
    assert KEY not in repr(backend.limit_accounts)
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
                (
                    "remote_agents.adapters.accounts",
                    "remote_agents.adapters.agents.opencode",
                    "remote_agents.adapters.agents.pi",
                    "remote_agents.application.limit_accounts",
                )
            )
        ]
        assert any(type(each).__name__.endswith("Reader") for each in kept)
        assert all(KEY not in repr(getattr(each, "__dict__", "")) for each in kept)
    finally:
        connection.close()


def test_a_doctor_line_names_the_place_and_never_the_key(home: Path, place: str) -> None:
    from remote_agents.bootstrap import _limits_source_lines

    lines = _limits_source_lines(load_config(home / "config.toml"), ProductionPaths.for_home(home))

    for account in account_descriptors():
        assert lines[f"limit_accounts.{account.id}"].endswith(f" · uses {place}")
    assert KEY not in json.dumps(lines)


# --- The whole route: typed in the console, stored, and read by the account's reader ----------


_FIXTURES = Path(__file__).resolve().parents[1] / "account_contract" / "fixtures"


class _StandIn(BaseHTTPRequestHandler):
    """Every account's host, on this machine: its documented answers, and what it was sent."""

    answers: dict[str, object] = {}
    seen: list[tuple[str, dict[str, str]]] = []

    def do_GET(self) -> None:  # noqa: N802
        address = "https:/" + self.path
        self.seen.append((address, dict(self.headers)))
        answer = json.dumps(self.answers[address]).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *_args: object) -> None: ...


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> Iterator[type[_StandIn]]:
    """The readers' own opener, sent to a server on this machine."""
    recorded = (json.loads(f.read_text(encoding="utf-8")) for f in _FIXTURES.rglob("*.json"))
    _StandIn.answers = {url: said for each in recorded for url, said in each["answers"].items()}
    _StandIn.seen = []
    server = LoopbackServer(("127.0.0.1", 0), _StandIn)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = http._open

    def here(request: urllib.request.Request, timeout: float) -> object:
        address = f"http://127.0.0.1:{server.server_port}/{request.host}{request.selector}"
        sent = urllib.request.Request(address, headers=request.headers)
        for name, value in request.unredirected_hdrs.items():
            sent.add_unredirected_header(name, value)
        return real(sent, timeout)

    monkeypatch.setattr(http, "_open", here)
    yield _StandIn
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("account", account_descriptors(), ids=lambda account: str(account.id))
async def test_a_typed_key_is_in_its_file_and_its_requests_and_nowhere_else(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    stand_in: type[_StandIn],
    account,
) -> None:
    from remote_agents.bootstrap import _limits_source_lines

    home = _scratch_home(tmp_path, monkeypatch)
    paths = ProductionPaths.for_home(home)
    connection = open_database(home / "sessions.sqlite3")
    shown: list[str] = []
    try:
        config = load_config(home / "config.toml")
        backend = compose_backend(config, connection, paths)
        context = TuiContext(
            backend=backend,
            profiles=(),
            attach_argv=lambda _session: (),
            preferences_path=home / "preferences.json",
        )
        with caplog.at_level(logging.DEBUG):
            app = RemoteAgentsTui(context)
            async with app.run_test(size=(120, 40)) as pilot:
                await app.push_screen(
                    SettingsScreen(limits_row(backend.limit_accounts[account.id]))
                )
                await pilot.pause()
                for keys in (["enter"], ["enter"], [*KEY], ["enter"], ["escape"]):
                    await pilot.press(*keys)
                    await pilot.pause()
                    shown.append(app.export_screenshot())
                shown += announcements(app)
            readings = await backend.account_limits()
            bot = build_private_bot(7, 11, backend=backend)
            chat = FakeChat()
            await bot.limits_command(chat.message_update("/limits"), None)
            page = await bot.settings.limits()
            shown += [m.text for m in chat.bot_messages] + [page.text]
            shown += [button.text for row in page.keyboard for button in row]
        shown.append(json.dumps(_limits_source_lines(config, paths)))
        rows = [str(line) for line in connection.iterdump()]
    finally:
        connection.close()

    reading = next(entry for entry in readings if entry.account == account.id)
    # The recorded answers are of a day gone by, so a window may read as lapsed.
    assert reading.absence is not LimitsAbsence.UNREADABLE and reading.key_label == "own key"
    assert json.loads(paths.account_keys_path.read_text()) == {str(account.id): KEY}
    assert stand_in.seen, "no request was made"
    for address, headers in stand_in.seen:
        assert headers.pop("Authorization") == f"Bearer {KEY}"
        assert KEY not in address and KEY not in repr(headers)

    formatter = logging.Formatter()
    shown += [formatter.format(record) for record in caplog.records]
    assert len(shown) > 8 and all(KEY not in said for said in shown)
    assert KEY not in repr(readings) and all(KEY not in row for row in rows)
    kept = [
        path for path in home.rglob("*") if path.is_file() and KEY.encode() in path.read_bytes()
    ]
    assert kept == [paths.account_keys_path]
