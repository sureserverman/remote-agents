"""A provider account composed as production composes it: its switch, its keys, its reading.

Most tests put a stand-in account in the accounts' registry; the last section has the registered
ones, with a recorded answer where the network is. The file, the stores and `compose_backend` are
the real ones, in a scratch home, and no installed agent program can be found from it.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from email.message import Message
from html import unescape
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from fake_telegram import FakeChat
from loopback_http import LoopbackServer
from textual.widgets import OptionList

from remote_agents.adapters.accounts import http, registry
from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens import LimitsPaneScreen
from remote_agents.adapters.tui.screens.settings import SettingsScreen, limits_row
from remote_agents.application.backend import Backend
from remote_agents.application.limit_accounts import KeysHeld
from remote_agents.application.limit_stops import limit_reset_reader
from remote_agents.application.session_views import LimitRow, limit_rows
from remote_agents.composition.backend import compose_backend
from remote_agents.composition.limit_accounts import rollover_limits
from remote_agents.config import load_config
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import LimitsAbsence, LimitsNote, UsageWindow
from remote_agents.ports.limit_account import (
    AccountDescriptor,
    AccountId,
    AccountLimits,
    KeyFileFault,
    KeySource,
    RowLayout,
)
from remote_agents.ports.provider_descriptor import LimitsSourceSpec
from remote_agents.production import ProductionPaths

#: Synthetic (GDEC-SEC-001).
KEY = "key-not-real-composed-000"

ACCOUNT = AccountId("stand-in")


@dataclass
class StandIn:
    """An account whose reader answers one window, or raises what it is told to."""

    fault: Exception | None = None
    sources: Sequence[KeySource] = ()
    built: int = 0
    keys: list[str | None] = field(default_factory=list)

    def reader(self, sources: Sequence[KeySource]) -> StandIn:
        self.sources = sources
        self.built += 1
        return self

    def limits(self) -> AccountLimits:
        self.keys.append(next(iter(self.sources)).read(("stand-in-entry",)))
        if self.fault is not None:
            raise self.fault
        return AccountLimits(
            ACCOUNT, (UsageWindow("5h", 12.0, None),), observed_at=datetime.now(UTC)
        )

    def descriptor(self) -> AccountDescriptor:
        return AccountDescriptor(
            ACCOUNT,
            "Stand In",
            RowLayout.WINDOWS,
            LimitsSourceSpec(
                title="Stand In limits",
                row="Stand In",
                labels={"off": "off", "on": "on (reads a key, calls nobody)"},
                short={"off": "off", "on": "on"},
                cycle=("off", "on"),
                config_key=str(ACCOUNT),
                default="off",
                report={"off": "off", "on": "on (reads a key, calls nobody)"},
            ),
            ("stand-in-entry",),
            self.reader,
        )


@dataclass
class Composed:
    account: StandIn
    config: Path
    backend: Backend

    async def readings(self) -> dict[AccountId, AccountLimits]:
        return {entry.account: entry for entry in await self.backend.account_limits()}

    async def press(self, value: str) -> None:
        await self.backend.limit_accounts[ACCOUNT].port.write(value)


@contextmanager
def _home(tmp_path: Path, stored: dict[str, object], limits: str = "") -> Iterator[Callable]:
    """A scratch home whose OpenCode store holds `stored`; yields what composes a backend in it."""
    home = tmp_path / "home"
    (home / "dev").mkdir(parents=True)
    store = home / ".local" / "share" / "opencode"
    store.mkdir(parents=True)
    (store / "auth.json").write_text(json.dumps(stored), encoding="utf-8")
    paths = ProductionPaths.for_home(home)
    (home / "registry.yaml").write_text("version: 1\nprojects: []\n", encoding="utf-8")
    path = home / "config.toml"
    path.write_text(
        f'[paths]\ndev_root = "{home / "dev"}"\nregistry_path = "{home / "registry.yaml"}"\n'
        f'database_path = "{paths.database_path}"\n\n[limits]\nmax_label_length = 40\n'
        f"project_page_size = 10\nactivity_poll_seconds = 30\n{limits}",
        encoding="utf-8",
    )
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        yield lambda: (path, compose_backend(load_config(path), connection, paths))
    finally:
        connection.close()


def _key_file(config: Path) -> Path:
    return ProductionPaths.for_home(config.parent).account_keys_path


@pytest.fixture(autouse=True)
def _no_agent_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reading every account would otherwise start the installed Codex."""
    monkeypatch.setenv("PATH", str(tmp_path / "no-programs"))


@pytest.fixture
def composed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Composed]:
    account = StandIn()
    monkeypatch.setattr(registry, "account_descriptors", lambda: (account.descriptor(),))
    with _home(tmp_path, {"stand-in-entry": {"type": "api", "key": KEY}}) as compose:
        yield Composed(account, *compose())


def test_provider_accounts_follow_the_agents_own_plans(composed: Composed) -> None:
    agents = [str(d.profile_id) for d in provider_descriptors() if d.limits_layout is not None]

    assert [str(account) for account in composed.backend.limit_accounts] == [*agents, "stand-in"]
    setting = composed.backend.limit_accounts[ACCOUNT]
    assert (setting.name, setting.layout) == ("Stand In", RowLayout.WINDOWS)
    assert setting.spec.row == "Stand In"


async def test_an_account_is_off_and_unasked_until_it_is_turned_on(composed: Composed) -> None:
    assert await composed.backend.limit_accounts[ACCOUNT].port.read() == "off"

    entry = (await composed.readings())[ACCOUNT]

    assert (entry.absence, entry.note) == (LimitsAbsence.NOT_REPORTED, LimitsNote.OFF)
    assert composed.account.keys == []
    rows = limit_rows([entry], [composed.backend.limit_accounts[ACCOUNT]])
    assert rows == ()


async def test_a_press_is_kept_in_the_accounts_table_and_read_at_the_next_reading(
    composed: Composed,
) -> None:
    before = composed.config.read_text()

    await composed.press("on")

    assert composed.config.read_text() == f'{before}\n[limit_accounts]\nstand-in = "on"\n'
    assert await composed.backend.limit_accounts[ACCOUNT].port.read() == "on"
    assert (await composed.readings())[ACCOUNT].windows[0].used_percent == 12.0

    await composed.press("off")

    assert composed.config.read_text() == f'{before}\n[limit_accounts]\nstand-in = "off"\n'
    assert (await composed.readings())[ACCOUNT].note is LimitsNote.OFF
    assert len(composed.account.keys) == composed.account.built == 1


async def test_a_value_outside_the_cycle_reads_as_the_default_and_is_never_written(
    composed: Composed,
) -> None:
    body = composed.config.read_text() + '\n[limit_accounts]\nstand-in = "later"\n'
    composed.config.write_text(body)

    assert await composed.backend.limit_accounts[ACCOUNT].port.read() == "off"
    assert (await composed.readings())[ACCOUNT].note is LimitsNote.OFF

    await composed.press("sideways")

    assert composed.config.read_text() == body


async def test_an_account_is_handed_the_store_of_every_agent_that_has_one(
    composed: Composed,
) -> None:
    await composed.press("on")
    await composed.readings()

    labels = [source.label for source in composed.account.sources]
    assert labels == ["OpenCode's key", "Pi's key", "own key"]
    assert composed.account.keys == [KEY]
    assert composed.backend.limit_accounts[ACCOUNT].key_labels == tuple(labels)


async def test_the_places_that_hold_a_key_are_named_and_the_first_is_the_one_read(
    composed: Composed,
) -> None:
    setting = composed.backend.limit_accounts[ACCOUNT]
    store = composed.config.parent / ".local/share/opencode/auth.json"
    assert await setting.keys_held() == KeysHeld(("OpenCode's key",))

    await setting.keys.set(ACCOUNT, "key-not-real-own")

    assert await setting.keys_held() == KeysHeld(("OpenCode's key", "own key"))
    assert (await setting.keys_held()).used == "OpenCode's key"

    store.write_text("{}")

    assert (await setting.keys_held()).used == "own key"
    _key_file(composed.config).chmod(0o644)
    assert await setting.keys_held() == KeysHeld((), KeyFileFault.SHARED)
    assert (await setting.keys_held()).used is None


async def test_an_agents_own_plan_takes_no_key(composed: Composed) -> None:
    for account, setting in composed.backend.limit_accounts.items():
        if account != ACCOUNT:
            assert (setting.keys, setting.key_labels, setting.keys_held) == (None, (), None)


async def test_a_reader_that_raises_costs_its_own_row_and_no_other(
    composed: Composed, caplog: pytest.LogCaptureFixture
) -> None:
    others = {k: v for k, v in (await composed.readings()).items() if k != ACCOUNT}
    await composed.press("on")
    composed.account.fault = RuntimeError(KEY)

    with caplog.at_level(logging.DEBUG):
        readings = await composed.readings()

    assert readings.pop(ACCOUNT) == AccountLimits(ACCOUNT, absence=LimitsAbsence.UNREADABLE)
    assert {k: (v.windows, v.absence) for k, v in readings.items()} == {
        k: (v.windows, v.absence) for k, v in others.items()
    }
    assert all(KEY not in record.getMessage() for record in caplog.records)
    assert all(record.exc_info is None for record in caplog.records if "stand-in" in record.msg)


async def test_a_file_that_cannot_be_read_is_told_and_asks_nobody(composed: Composed) -> None:
    await composed.press("on")
    composed.config.write_text("not toml = = =")

    entry = (await composed.readings())[ACCOUNT]

    assert (entry.absence, entry.note) == (LimitsAbsence.UNREADABLE, None)
    assert composed.account.keys == []


async def test_a_stop_and_a_lift_never_see_a_provider_account(composed: Composed) -> None:
    """`Backend.limits` is the agents' own plans (DEC-118)."""
    await composed.press("on")

    assert str(ACCOUNT) not in {str(entry.profile_id) for entry in await composed.backend.limits()}


# --- Ollama Cloud, an account of its own since 0.98.0 -------------------------------------------

OLLAMA = AccountId("ollama-cloud")
OPENCODE = AccountId("opencode")

#: What the owner's file said before 0.98.0 (DEC-170).
LEGACY = 'opencode_limits_source = "ollama-cloud"\n'


@dataclass
class Moved:
    """The registered accounts over a home, with a recorded answer where ollama.com is."""

    config: Path
    backend: Backend
    requests: list[urllib.request.Request]

    async def rows(self) -> dict[str, LimitRow]:
        rows = limit_rows(await self.backend.account_limits(), self.backend.limit_accounts.values())
        return {row.account: row for row in rows}

    async def switches(self) -> tuple[str, str]:
        accounts = self.backend.limit_accounts
        return await accounts[OLLAMA].port.read(), await accounts[OPENCODE].port.read()


@pytest.fixture
def moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[Moved]:
    stored = getattr(request, "param", {"ollama-cloud": {"type": "api", "key": KEY}})
    requests: list[urllib.request.Request] = []

    class Answer:
        status = 200

        def read(self, _amount: int) -> bytes:
            soon = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
            section = {"remaining_percent": 75, "resets_at": soon}
            return json.dumps({"included": {"session": section, "weekly": section}}).encode()

        def close(self) -> None: ...

    def answer(sent: urllib.request.Request, _timeout: float) -> Answer:
        requests.append(sent)
        return Answer()

    monkeypatch.setattr(http, "_open", answer)
    with _home(tmp_path, stored, LEGACY) as compose:
        yield Moved(*compose(), requests)


async def test_after_the_upgrade_ollama_cloud_has_its_own_row_and_opencode_none(
    moved: Moved,
) -> None:
    before = moved.config.read_bytes()

    rows = await moved.rows()

    assert await moved.switches() == ("on", "off")
    assert [window.percent for window in rows["ollama-cloud"].windows] == [25, 25]
    assert rows["ollama-cloud"].name == "ollama cloud"
    assert "opencode" not in rows
    assert [sent.full_url for sent in moved.requests] == ["https://ollama.com/api/balance"]
    assert moved.config.read_bytes() == before, "nothing rewrites the file but a press"


async def test_ollama_cloud_turned_off_leaves_the_pane_and_is_asked_nothing(moved: Moved) -> None:
    await moved.backend.limit_accounts[OLLAMA].port.write("off")

    assert await moved.switches() == ("off", "off")
    assert not {"ollama-cloud", "opencode"} & set(await moved.rows())
    assert moved.requests == []


async def test_opencodes_own_switch_brings_its_row_back_beside_ollama_cloud(moved: Moved) -> None:
    await moved.backend.limit_accounts[OPENCODE].port.write("usage-api")

    assert await moved.switches() == ("on", "usage-api")
    assert {"ollama-cloud", "opencode"} <= set(await moved.rows())
    assert len(moved.requests) == 1


@pytest.mark.parametrize("moved", [{}], indirect=True)
async def test_with_no_ollama_key_the_row_says_so_and_nothing_is_sent(moved: Moved) -> None:
    row = (await moved.rows())["ollama-cloud"]

    assert row.absence == "no key found, set one in Settings"
    assert moved.requests == []


@pytest.mark.parametrize("moved", [{}], indirect=True)
async def test_an_owner_signed_in_from_pi_alone_sees_the_row_filled(
    moved: Moved, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = tmp_path / "pi"
    folder.mkdir()
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(folder))
    entry = {"type": "api_key", "key": "!echo x"}
    (folder / "auth.json").write_text(json.dumps({"ollama-cloud": entry}))
    assert (await moved.rows())["ollama-cloud"].absence == "no key found, set one in Settings"

    (folder / "auth.json").write_text(json.dumps({"ollama-cloud": entry | {"key": KEY}}))

    assert (await moved.rows())["ollama-cloud"].windows
    assert [sent.unredirected_hdrs["Authorization"] for sent in moved.requests] == [f"Bearer {KEY}"]


@pytest.mark.parametrize("moved", [{}], indirect=True)
async def test_a_key_entered_now_is_used_at_the_next_reading(
    moved: Moved, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader keeps an answer for a minute. Red if the answer to the old key outlives it."""
    keys = moved.backend.limit_accounts[OLLAMA].keys
    recorded = http._open

    def only_the_second(sent: urllib.request.Request, timeout: float) -> object:
        answer = recorded(sent, timeout)
        if sent.unredirected_hdrs["Authorization"] == "Bearer key-not-real-old":
            raise urllib.error.HTTPError(sent.full_url, 401, "refused", Message(), None)
        return answer

    monkeypatch.setattr(http, "_open", only_the_second)
    await keys.set(OLLAMA, "key-not-real-old")
    assert (await moved.rows())["ollama-cloud"].absence == "own key was refused"
    assert (await moved.rows())["ollama-cloud"].absence == "own key was refused"
    assert len(moved.requests) == 1, "the same key was asked with again inside the minute"

    await keys.set(OLLAMA, KEY)

    assert (await moved.rows())["ollama-cloud"].windows
    assert len(moved.requests) == 2
    await keys.clear(OLLAMA)
    assert (await moved.rows())["ollama-cloud"].absence == "no key found, set one in Settings"


@pytest.mark.parametrize("moved", [{}], indirect=True)
async def test_a_key_file_open_to_others_is_said_and_not_used(moved: Moved) -> None:
    await moved.backend.limit_accounts[OLLAMA].keys.set(OLLAMA, KEY)
    _key_file(moved.config).chmod(0o644)

    assert (await moved.rows())["ollama-cloud"].absence == "the key file is not private"
    assert moved.requests == []


@pytest.mark.parametrize(
    ("value", "said"),
    [
        ("off", "OpenCode limits is off already. Nothing was changed."),
        ("ollama-cloud", "OpenCode limits no longer has the value that button set."),
    ],
)
async def test_an_old_opencode_button_about_ollama_cloud_changes_nothing_and_says_so(
    moved: Moved, value: str, said: str
) -> None:
    """v0.97.0's row "OpenCode limits: Ollama Cloud" carried `off`. Written now, it would store
    the account as on: the opposite of the press. Red if the file is touched, or if the page
    comes back without a word."""
    from remote_agents.adapters.telegram.service import build_private_bot

    before = moved.config.read_text()
    boundary = build_private_bot(7, 11, backend=moved.backend)
    token = boundary.callbacks.create(
        "settings.opencode_limits.set", value, 7, 11, 1, mutation=True
    )

    reply = await boundary.settings.reply_for("settings.opencode_limits.set", value, token, 1)

    assert reply["text"].split("\n")[1].startswith(said), reply["text"]
    assert "Ollama Cloud limits" in reply["text"]
    assert moved.config.read_text() == before


async def test_an_ollama_reading_starts_and_lifts_no_stop(moved: Moved) -> None:
    """What stops and lifts are decided from holds the agents' plans and asks no account."""
    readings = await moved.backend.limits()

    assert "ollama-cloud" not in {str(entry.profile_id) for entry in readings}
    assert moved.requests == []


async def test_a_rollover_waits_for_a_spent_account_only_where_the_agent_holds_its_key(
    moved: Moved, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OpenCode's switch at `ollama-cloud` held an OpenCode rollover until a full window lifted.
    The plan has a row of its own now and the hold stays: launched before the reset, the
    successor could finish no turn. Red if the rollover pass is handed the agents' plans alone."""
    lifts = datetime.now(UTC) + timedelta(hours=2)
    spent = AccountLimits(OLLAMA, (UsageWindow("5h", 100.0, lifts),), observed_at=datetime.now(UTC))
    home = moved.config.parent

    async def account_limits() -> tuple[AccountLimits, ...]:
        return (AccountLimits(AccountId("claude"), absence=LimitsAbsence.NO_READING), spent)

    reset = limit_reset_reader(
        rollover_limits(provider_descriptors(opencode_home=home), account_limits), None
    )

    assert await reset(ProfileId("opencode"), None) == lifts
    assert await reset(ProfileId("claude"), None) is None

    (home / ".local/share/opencode/auth.json").write_text("{}")
    assert await reset(ProfileId("opencode"), None) is None


async def test_a_spent_month_of_a_provider_account_holds_no_rollover(moved: Moved) -> None:
    """The hold does not ask which model a session runs, so a spent month would stop every
    rollover of the agents that hold the key for weeks. An agent's own month still holds its own:
    that plan is what the agent spends. Red if either is treated as the other."""
    now = datetime.now(UTC)
    week, month = now + timedelta(days=3), now + timedelta(days=20)
    home = moved.config.parent
    spent = {"month"}

    async def account_limits() -> tuple[AccountLimits, ...]:
        def windows(*ends: tuple[str, datetime]) -> tuple[UsageWindow, ...]:
            return tuple(
                UsageWindow(label, 100.0 if label in spent else 40.0, end) for label, end in ends
            )

        return (
            AccountLimits(AccountId("cursor-agent"), windows(("month", month)), observed_at=now),
            AccountLimits(OLLAMA, windows(("week", week), ("month", month)), observed_at=now),
        )

    reset = limit_reset_reader(
        rollover_limits(provider_descriptors(opencode_home=home), account_limits), None
    )

    assert await reset(ProfileId("opencode"), None) is None
    assert await reset(ProfileId("cursor-agent"), None) == month

    spent.add("week")
    assert await reset(ProfileId("opencode"), None) == week


async def test_a_rollover_looks_in_no_login_store_for_an_account_that_is_off() -> None:
    """Nothing is read for an account that is off, a key included. Red if the hold looks up who
    may spend an account before it looks at whether the account answered."""

    class NeverRead:
        label = "a key"

        def read(self, entry_names: tuple[str, ...]) -> str | None:
            raise AssertionError(f"read {entry_names}")

    async def account_limits() -> tuple[AccountLimits, ...]:
        return (AccountLimits(OLLAMA, absence=LimitsAbsence.NOT_REPORTED, note=LimitsNote.OFF),)

    agents = [replace(agent, key_store=NeverRead()) for agent in provider_descriptors()]

    assert await rollover_limits(agents, account_limits)() == ()


def test_the_service_hands_its_rollover_pass_the_accounts_too() -> None:
    """Read from the source: `serve`'s composition starts too much to build here."""
    import ast
    import inspect

    from remote_agents.composition import service

    handed = [
        ast.unparse(call.args[0])
        for call in ast.walk(ast.parse(inspect.getsource(service)))
        if isinstance(call, ast.Call) and ast.unparse(call.func) == "limit_reset_reader"
    ]
    assert handed == ["rollover_limits(descriptors, backend.account_limits)"]


# --- A key of the owner's own, both surfaces, and a host on this machine ----------------------

ROUTER = AccountId("openrouter")
GO = AccountId("opencode-go")


def _later(**ahead: int) -> str:
    """A reset some minutes past `ahead`, so the countdown reads whole however long a test takes."""
    return (datetime.now(UTC) + timedelta(minutes=30, **ahead)).isoformat()


class _Host(BaseHTTPRequestHandler):
    """What each account's host answers, with figures no fixture has."""

    seen: list[str] = []
    answers = {
        "/openrouter.ai/api/v1/key": {
            "data": {
                "usage": 4.25,
                "usage_daily": 0.5,
                "usage_monthly": 3.75,
                "free_model_daily_requests": {"used": 250, "limit": 1000, "remaining": 750},
            }
        },
        "/openrouter.ai/api/v1/credits": {"data": {"total_credits": 25, "total_usage": 4.25}},
        "/opencode.ai/zen/go/v1/usage": {
            "usage": {
                "rolling": {"status": "ok", "percent": 34, "resetsAt": _later(hours=1)},
                "weekly": {"status": "ok", "percent": 48, "resetsAt": _later(days=3)},
                "monthly": {"status": "ok", "percent": 71, "resetsAt": _later(days=12)},
            }
        },
    }

    def do_GET(self) -> None:  # noqa: N802
        self.seen.append(self.path)
        body = json.dumps(self.answers[self.path]).encode()
        allowed = self.headers["Authorization"] == f"Bearer {KEY}"
        self.send_response(200 if allowed else 401)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None: ...


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """The readers' own opener, sent to a server on this machine; yields what it was asked."""
    _Host.seen = []
    server = LoopbackServer(("127.0.0.1", 0), _Host)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = http._open

    def here(request: urllib.request.Request, timeout: float) -> object:
        address = f"http://127.0.0.1:{server.server_port}/{request.host}{request.selector}"
        sent = urllib.request.Request(address, headers=request.headers)
        for name, value in request.unredirected_hdrs.items():
            sent.add_unredirected_header(name, value)
        return real(sent, timeout)

    monkeypatch.setattr(http, "_open", here)
    yield _Host.seen
    server.shutdown()
    server.server_close()


async def _pane(backend: Backend, preferences: Path) -> list[str]:
    """The console's limits pane, drawn by the real screen at the owner's 73 cells."""
    app = RemoteAgentsTui(TuiContext(backend, (), lambda _id: (), preferences_path=preferences))
    async with app.run_test(size=(77, 30)) as pilot:
        await app.push_screen(LimitsPaneScreen())
        pane = app.screen.query_one("#limits-pane", OptionList)
        for _ in range(200):  # the accounts are asked beside the screen
            await pilot.pause(0.02)
            drawn = [str(pane.get_option_at_index(at).prompt) for at in range(pane.option_count)]
            if any("no key found" in line for line in drawn):  # Ollama Cloud's, on with no key
                return drawn
        raise AssertionError(f"the pane drew no reading: {drawn}")


async def _limits(backend: Backend) -> str:
    """The bot's `/limits`, as text."""
    chat = FakeChat()
    await build_private_bot(7, 11, backend=backend).limits_command(
        chat.message_update("/limits"), None
    )
    return unescape(re.sub(r"<[^>]+>", "", "\n".join(m.text for m in chat.bot_messages)))


async def _switch_in_the_console(
    backend: Backend, preferences: Path, account: AccountId = ROUTER
) -> None:
    """Settings, the account's row, and the row of its step that turns it on or off."""
    app = RemoteAgentsTui(TuiContext(backend, (), lambda _id: (), preferences_path=preferences))
    async with app.run_test(size=(120, 40)) as pilot:
        await app.push_screen(SettingsScreen(limits_row(backend.limit_accounts[account])))
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        choices.highlighted = choices.get_option_index("switch")
        await pilot.press("enter")
        await pilot.pause()


async def test_openrouter_turned_on_in_settings_is_the_last_row_of_both_surfaces_and_off_is_silent(
    tmp_path: Path, host: list[str]
) -> None:
    """Red if either surface draws another figure, or an account that is off is asked."""
    limits = '\n[limit_accounts]\nollama-cloud = "on"\n'
    preferences = tmp_path / "preferences.json"
    with _home(tmp_path, {}, limits) as compose:
        config, backend = compose()
        await backend.limit_accounts[ROUTER].keys.set(ROUTER, KEY)
        assert "openrouter" not in "\n".join(await _pane(backend, preferences))
        assert "openrouter" not in await _limits(backend) and host == []

        await _switch_in_the_console(backend, preferences)

        assert 'openrouter = "on"' in config.read_text(encoding="utf-8")
        *_, header, row = await _pane(backend, preferences)
        assert header.split() == ["free", "today", "↻", "credit"], header
        assert row.split()[:3] == ["openrouter", "██░░░░░░", "25%"], row
        assert row.rstrip().endswith("$20.75 left of $25"), row
        said = (await _limits(backend)).split("\n\n")[-1]
        assert "openrouter · via OpenRouter API · own key" in said, said
        assert "free today ██░░░░░░  25%" in said
        assert "250 of 1,000 free requests used today · 750 left" in said
        assert "credit: $20.75 left of $25 · $4.25 spent" in said
        assert "today: $0.50 spent" in said and "month: $3.75 spent" in said
        assert host == [path for path in _Host.answers if path.startswith("/openrouter.ai/")], (
            "two calls, and one reading a minute"
        )

        await _switch_in_the_console(backend, preferences)
        asked = len(host)

        assert 'openrouter = "off"' in config.read_text(encoding="utf-8")
        assert "openrouter" not in "\n".join(await _pane(backend, preferences))
        assert "openrouter" not in await _limits(backend)
        assert len(host) == asked


async def test_opencode_go_follows_ollama_cloud_and_shows_its_month_on_both_surfaces(
    tmp_path: Path, host: list[str]
) -> None:
    """Red if the month, which has no column, is not a line in the pane or a line on the phone."""
    limits = '\n[limit_accounts]\nollama-cloud = "on"\nopenrouter = "on"\n'
    preferences = tmp_path / "preferences.json"
    with _home(tmp_path, {}, limits) as compose:
        config, backend = compose()
        await backend.limit_accounts[GO].keys.set(GO, KEY)
        assert "opencode go" not in "\n".join(await _pane(backend, preferences))
        assert "opencode go" not in await _limits(backend) and host == []

        await _switch_in_the_console(backend, preferences, GO)

        assert 'opencode-go = "on"' in config.read_text(encoding="utf-8")
        drawn = await _pane(backend, preferences)
        named = [line for line in drawn if line.startswith(("ollama", "opencode", "openrouter"))]
        assert [line.split("  ")[0] for line in named] == [
            "ollama cloud",
            "opencode go",
            "openrouter",
        ]
        row = named[1]
        assert "34%" in row and "48%" in row, row
        month = drawn[drawn.index(row) + 1]
        assert re.search(r"^  month +[█┃░]{28,}  71%  12d  [▲▼o]", month), month
        (said,) = [part for part in (await _limits(backend)).split("\n\n") if "opencode go" in part]
        assert said.splitlines()[0] == "opencode go · via OpenCode Go API · own key"
        assert [line.split()[0] for line in said.splitlines()[1:]] == ["5h", "wk", "mo"], said
        assert "71%  ↻ 12d" in said
        assert host == ["/opencode.ai/zen/go/v1/usage"], "one request, and one reading a minute"
