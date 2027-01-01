"""OpenCode's usage read: the opencode.db message table's token accounting."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

from remote_agents.adapters.agents.opencode.api import model_windows_sync, request_json_sync
from remote_agents.adapters.agents.opencode.server import holds_listener
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import opencode_session_id
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.agent_usage import (
    AgentLimits,
    AgentUsage,
    ContextWindow,
    LimitsAbsence,
    LimitsNote,
    SessionSpend,
    UsageQuery,
    UsageWindow,
)
from remote_agents.ports.agent_usage_support import (
    _START_TOLERANCE,
    _finite,
    _instant,
    _loads,
    _moment,
    _positive_int,
    _resolved,
    _window,
)

_LOG = logging.getLogger(__name__)

#: The one literal that opts OpenCode's account reading in; every other value is off.
USAGE_API = "usage-api"

#: Whether an authorized OD-10 measured sample has qualified the metered shape.
#:
#: Still false: the OD-10 probe was blocked and no live receipt exists. While false, the product
#: path reports `UNQUALIFIED` and makes no account request; only the separate probe
#: (`OpenCodeAccountLimitsReader.probe`) may inspect the documented shape, and its result is
#: never `live` or qualified. Flip only with a sanitized receipt pinning scope, units and
#: reset semantics.
METERED_SHAPE_QUALIFIED = False

#: The documented read-only limits route of OpenCode's own server.
_USAGE_LIMITS_PATH = "/api/experimental/usage/limits"
_INFO_PATH = "/api/info"

#: What an answer is stamped with, in the owner's words (DEC-061).
_STAMP = "OpenCode API"

#: How `doctor` names this source, worded with its cost, in the one module that owns the route.
USAGE_API_DESCRIPTION = (
    "usage API (asks the running shared OpenCode service's read-only limits route for OpenCode "
    "Go allowance and Console budgets; that service uses its existing Console workspace login "
    "and contacts opencode.ai)"
)

#: The state record the running shared service writes, relative to the home.
_STATE_RELATIVE = Path(".local") / "state" / "opencode" / "service.json"

#: Bounds for the state file, HTTP body, request time and memo.
_MAX_STATE_BYTES = 64 * 1024
_MAX_BODY_BYTES = 64 * 1024
_REQUEST_TIMEOUT_SECONDS = 5.0
_MEMO_SECONDS = 60.0

#: How long the model list is kept, and how soon a server that listed nothing is asked again:
#: right after it starts, OpenCode 2.6.4 answers with an empty list.
_MODELS_SECONDS = 300.0
_MODELS_NOT_READY_SECONDS = 10.0
_MODELS_TIMEOUT_SECONDS = 2.0

#: How a list that may still be filling is followed: measured after a start, 2.6.4 listed 0, 31,
#: 41 and then all 43 models within half a second.
_MODELS_FILL_STEP_SECONDS = 0.25
_MODELS_FILL_STEPS = 6

_GO_LABELS = ("rolling", "weekly", "monthly")

#: One assistant row: its count, and the (provider, model) it ran on.
_Counted = tuple[int | None, tuple[str, str] | None]


class ModelWindows:
    """Each model's context window, as the shared OpenCode service states it (DEC-061).

    One list for every session, kept five minutes; a service that has none to give yet is asked
    again after ten seconds. A service that just started lists one provider after another, so a
    model missing from a list not seen before is asked for again, for a second and a half and once
    per list, plus the answer then under way; a model that is there costs no wait. The last list
    given stands until another is: a service that is restarting has not changed its models. Until
    there is one, a session's row keeps its count alone. A session on a private server is answered
    from the same list, since both read the same model catalogue; with no shared service on the
    host there is no list to ask for.

    The list is the host's. A project whose own `opencode.json` gives a model another window is
    measured against the host's figure (2.6.4 answers with the project's only when asked for
    that folder, which would be a request per project).
    """

    def __init__(
        self,
        *,
        home: Path,
        transport: Transport | None = None,
        now: object = None,
        listens: Callable[[int, str, int], bool | None] = holds_listener,
        timeout: float = _MODELS_TIMEOUT_SECONDS,
        wait: Callable[[float], None] = time.sleep,
    ) -> None:
        self._home = home
        self._transport = transport
        self._now = now
        self._listens = listens
        self._timeout = timeout
        self._wait = wait
        self._windows: dict[tuple[str, str], int] = {}
        self._filled: dict[tuple[str, str], int] | None = None
        """The list last waited out: the same one again has nothing more to come."""
        self._may_fill = False
        self._asked: tuple[datetime, timedelta] | None = None
        self._lock = threading.Lock()

    def of(self, model: tuple[str, str]) -> int | None:
        """This (provider, model)'s window, or None when the service does not state one."""
        with self._lock:
            now = _moment(self._now)
            # Both ends, so a clock set back asks again rather than waiting out the difference.
            if self._asked is None or not timedelta(0) <= now - self._asked[0] < self._asked[1]:
                self._read(now)
            until = time.monotonic() + _MODELS_FILL_STEPS * _MODELS_FILL_STEP_SECONDS
            for _ in range(_MODELS_FILL_STEPS):
                if model in self._windows or not self._may_fill:
                    return self._windows.get(model)
                if time.monotonic() >= until:
                    break
                self._wait(_MODELS_FILL_STEP_SECONDS)
                self._read(now)
            if self._may_fill:
                self._filled, self._may_fill = self._windows, False
            return self._windows.get(model)

    def _read(self, now: datetime) -> None:
        given, keep = self._ask()
        if given is None and self._may_fill:
            keep = _MODELS_NOT_READY_SECONDS  # it answered a moment ago: starting, not broken
        self._windows = given or self._windows
        self._asked = (now, timedelta(seconds=keep))
        self._may_fill = given is not None and self._windows != self._filled

    def _ask(self) -> tuple[dict[tuple[str, str], int] | None, float]:
        """What the service lists now, None when it does not answer, and how long that stands."""
        record, _ = _read_service_record(_service_state_path(self._home))
        if record is None:
            return None, _MODELS_NOT_READY_SECONDS
        address = AgentServerAddress(str(record["url"]).rstrip("/"), str(record["password"]))
        parsed = urlparse(address.base_url)
        if not self._listens(int(record["pid"]), parsed.hostname or "", parsed.port or 0):
            return None, _MODELS_NOT_READY_SECONDS
        windows = model_windows_sync(address, self._timeout, self._transport)
        if windows is None:
            _LOG.debug("OpenCode's model list could not be read; contexts keep the count alone")
            return None, _MODELS_SECONDS
        return windows, _MODELS_SECONDS if windows else _MODELS_NOT_READY_SECONDS


class OpenCodeUsageReader:
    """Read one OpenCode session's local token accounting out of the SQLite database it keeps.

    This is **local token accounting**: the count comes from the session's own assistant rows,
    and the window it is measured against from `windows`, when it is given one. Account-wide
    plan limits are a different subject and come from `OpenCodeAccountLimitsReader` through the
    opt-in switch; without that switch this constant reader answers `NOT_REPORTED`, which is
    accurate for the local source it reads.

    The database is opened read-only through a URI, and never with a fallback to read-write:
    this is another program's live database, with a WAL beside it, and the one guarantee worth
    making about touching it is that this cannot be the process that writes to it.
    """

    profiles = frozenset({ProfileId("opencode")})

    limits_profile = ProfileId("opencode")

    def limits(self) -> AgentLimits:
        """The local reader cannot answer account plan limits, and says so distinctly.

        With the opt-in switch wired, `OpenCodeLimitsSource` returns this reader's session read
        unchanged and answers `NOT_REPORTED` with `LimitsNote.OFF` while off. Without a switch,
        the local reader keeps its original windowless answer.
        """
        return AgentLimits(self.limits_profile, absence=LimitsAbsence.NOT_REPORTED)

    def __init__(
        self,
        *,
        database: Path | None = None,
        now: object = None,
        windows: ModelWindows | None = None,
    ) -> None:
        data_home = Path(os.environ.get("XDG_DATA_HOME", ""))
        if not data_home.is_absolute():
            data_home = Path.home() / ".local" / "share"
        self._database = database or data_home / "opencode" / "opencode.db"
        self._now = now
        self._windows = windows

    def read(self, query: UsageQuery) -> AgentUsage | None:
        """This session's context, from the newest assistant message that counted any.

        **The newest message that carries a count, rather than the newest message.** OpenCode
        writes an assistant row as a turn opens and fills its `tokens` in as the turn runs, so
        the newest row is routinely a placeholder — `{"input": 0, "output": 0, "reasoning": 0,
        "cache": {...}}`, with no `total` key at all. Reading only that row reported "not
        reported by this agent" for a session that had counted every turn it ever took, and it
        did so *while the agent was working*, which is exactly when the owner looks. Found on a
        live host whose newest row was that placeholder and whose next one held 10285.

        Skipping such a row is not the same as inventing a reading: a turn that has produced no
        count yet has not produced one, and the previous turn's total is the last thing this
        conversation actually measured. The three outcomes `AgentUsage` distinguishes are all
        still reachable and still mean what they meant — no assistant message at all is `None`
        (no conversation matched), assistant messages that have *never* carried a total is the
        empty reading (matched, publishes nothing), and anything else is the newest count.
        """
        counts, spend = self._assistant_counts(query)
        if not counts:
            return None
        counted = next(((count, model) for count, model in counts if count is not None), None)
        if counted is None:
            return AgentUsage(spend=spend)
        total, model = counted
        window = None if self._windows is None or model is None else self._windows.of(model)
        return AgentUsage(
            context=ContextWindow(total, window), observed_at=_moment(self._now), spend=spend
        )

    def _assistant_counts(self, query: UsageQuery) -> tuple[list[_Counted], SessionSpend | None]:
        """The newest answers of the session asked about, and what that same session used."""
        workspace = str(_resolved(query.workspace))
        floor = int((query.started_at.astimezone(UTC) - _START_TOLERANCE).timestamp() * 1000)
        try:
            connection = sqlite3.connect(self._database.absolute().as_uri() + "?mode=ro", uri=True)
        except sqlite3.Error:
            return [], None
        try:
            if connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='session_v2'"
            ).fetchone():
                source = query.resume_source_id
                if source is None and query.session_id:
                    source = opencode_session_id(query.session_id)
                if source is not None:
                    condition = "s.id = ?"
                    values = (source,)
                else:
                    condition = "s.directory = ? AND m.time_created >= ? AND s.parent_id IS NULL"
                    values = (workspace, floor)
                counts = connection.execute(
                    # `json_valid` per row: one malformed message among the forty used to lose
                    # the whole reading (BL-159). An unreadable row is not a count.
                    "SELECT CASE WHEN json_valid(m.data) "
                    "THEN json_extract(m.data, '$.tokens') END, "
                    "CASE WHEN json_valid(m.data) "
                    "THEN json_extract(m.data, '$.model.providerID') END, "
                    "CASE WHEN json_valid(m.data) THEN json_extract(m.data, '$.model.id') END, "
                    "m.session_id FROM session_message m "
                    "JOIN session_v2 s ON s.id = m.session_id WHERE m.type = 'assistant' AND "
                    + condition
                    + " ORDER BY m.time_created DESC, m.seq DESC LIMIT 40",
                    values,
                ).fetchall()
                if counts:
                    return [
                        (_v2_total(tokens), _model(provider, model))
                        for tokens, provider, model, _ in counts
                    ], _spend(connection, counts[0][3])
                if (
                    source
                    and connection.execute(
                        "SELECT 1 FROM session_v2 WHERE id=?", (source,)
                    ).fetchone()
                ):
                    return [], None
            # The same database can still hold v1 conversations, which state no session's total.
            return _legacy_counts(connection, workspace, floor, query.resume_source_id), None
        except sqlite3.Error:
            return [], None
        finally:
            connection.close()


def _spend(connection: sqlite3.Connection, session: str) -> SessionSpend | None:
    """What a session and every helper below it used, from their own rows.

    The row and never a sum of messages: the requests that name or compact a session are in no
    message. A helper's use is not in its parent's row (docs/acceptance-session-spend.md).
    """
    try:
        cost, read, cached, written, reasoned = connection.execute(
            "WITH RECURSIVE family(id) AS (SELECT ? UNION SELECT s.id FROM session_v2 s "
            "JOIN family f ON s.parent_id = f.id) "
            "SELECT sum(cost), sum(tokens_input), sum(tokens_cache_write), sum(tokens_output), "
            "sum(tokens_reasoning) FROM session_v2 WHERE id IN (SELECT id FROM family)",
            (session,),
        ).fetchone()
    except sqlite3.Error:  # an older database has no such columns, and its context still stands
        return None
    tokens_in = (_positive_int(read) or 0) + (_positive_int(cached) or 0)
    tokens_out = (_positive_int(written) or 0) + (_positive_int(reasoned) or 0)
    if not tokens_in and not tokens_out:
        return None
    priced = isinstance(cost, int | float) and _finite(cost) and cost > 0
    return SessionSpend(tokens_in, tokens_out, float(cost) if priced else None)


def _legacy_counts(
    connection: sqlite3.Connection, workspace: str, floor: int, source: str | None
) -> list[_Counted]:
    if source is not None:
        clause, parameters = "m.session_id = ?", (source,)
    else:
        clause, parameters = "s.directory = ? AND m.time_created >= ?", (workspace, floor)
    rows = connection.execute(
        "SELECT CASE WHEN json_type(m.data, '$.tokens.total') IN ('integer','real') "
        "THEN json_extract(m.data, '$.tokens.total') END, "
        "CASE WHEN json_valid(m.data) THEN json_extract(m.data, '$.providerID') END, "
        "CASE WHEN json_valid(m.data) THEN json_extract(m.data, '$.modelID') END FROM message m "
        "JOIN session s ON s.id=m.session_id WHERE "
        + clause
        + " AND CASE WHEN json_valid(m.data) THEN json_extract(m.data, '$.role') END='assistant' "
        "ORDER BY m.time_created DESC LIMIT 40",
        parameters,
    )
    return [(_positive_int(value), _model(provider, model)) for value, provider, model in rows]


def _model(provider: object, model: object) -> tuple[str, str] | None:
    return (provider, model) if isinstance(provider, str) and isinstance(model, str) else None


def _v2_total(raw: object) -> int | None:
    """Mirror OpenCode's TokenUsage.total for one assistant step."""
    tokens = _loads(raw) if isinstance(raw, str) else None
    if not isinstance(tokens, dict) or not isinstance(cache := tokens.get("cache"), dict):
        return None
    counts = [tokens.get(key) for key in ("input", "output", "reasoning")]
    counts.extend(cache.get(key) for key in ("read", "write"))
    if any(type(value) is not int or value < 0 for value in counts):
        return None
    return sum(counts) or None


# ------------------------------------------------------- opt-in account limits


class LimitsReader(Protocol):
    def limits(self) -> AgentLimits: ...


class SessionReader(Protocol):
    def read(self, query: UsageQuery) -> AgentUsage | None: ...


class OpenCodeLimitsSource:
    """Route the account read by the owner's default-off switch; sessions stay local.

    `usage-api` asks OpenCode's own account, through its shared service. Every other value is
    off.
    """

    profiles = frozenset({ProfileId("opencode")})
    limits_profile = ProfileId("opencode")

    def __init__(
        self,
        read_switch: Callable[[], str],
        api_reader: LimitsReader,
        session_reader: SessionReader,
    ) -> None:
        self._read_switch = read_switch
        self._api = api_reader
        self._sessions = session_reader

    def read(self, query: UsageQuery) -> AgentUsage | None:
        return self._sessions.read(query)

    def limits(self) -> AgentLimits:
        try:
            chosen = self._read_switch()
        except Exception:  # noqa: BLE001 -- nothing is asked, and "off" would state what nobody read
            return AgentLimits(self.limits_profile, absence=LimitsAbsence.UNREADABLE)
        if isinstance(chosen, str) and chosen == USAGE_API:
            answer = self._api.limits()
            if not answer.qualified:
                return AgentLimits(
                    self.limits_profile,
                    absence=LimitsAbsence.UNQUALIFIED,
                    stale_source=answer.stale_source,
                    setting=USAGE_API,
                )
            return replace(answer, setting=USAGE_API)
        return AgentLimits(
            self.limits_profile,
            absence=LimitsAbsence.NOT_REPORTED,
            note=LimitsNote.OFF,
        )


class _LimitsFault(Exception):
    """One of this module's own short sentences; provider text never escapes."""

    def __init__(self, sentence: str, *, asked: bool = True) -> None:
        super().__init__(sentence)
        self.asked = asked


Transport = Callable[[AgentServerAddress, str, float], tuple[int, object]]


def _loopback(url: str) -> bool:
    try:
        parsed = urlparse(url)
        _ = parsed.port  # raises on one that is no port
    except ValueError:
        return False
    return (
        parsed.scheme in ("http", "https")
        and parsed.username is None
        and parsed.password is None
        and parsed.hostname in ("127.0.0.1", "localhost", "::1")
    )


def _service_state_path(home: Path) -> Path:
    """Where the running shared service records itself."""
    declared = os.environ.get("XDG_STATE_HOME")
    if declared and Path(declared).is_absolute():
        return Path(declared) / "opencode" / "service.json"
    return home / _STATE_RELATIVE


def _read_service_record(path: Path) -> tuple[dict[str, object] | None, str]:
    """Return (record, ok|missing|unreadable) without ever exposing its password."""
    try:
        if path.is_symlink():
            return None, "unreadable"
        with path.open("rb") as handle:
            raw = handle.read(_MAX_STATE_BYTES + 1)
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError):
        return None, "unreadable"
    if len(raw) > _MAX_STATE_BYTES:
        return None, "unreadable"
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, "unreadable"
    if not isinstance(document, dict):
        return None, "unreadable"
    service_id = document.get("id")
    version = document.get("version")
    url = document.get("url")
    pid = document.get("pid")
    password = document.get("password")
    if (
        not isinstance(service_id, str)
        or not service_id
        or not isinstance(version, str)
        or not version
        or not isinstance(url, str)
        or not _loopback(url)
        or isinstance(pid, bool)
        or not isinstance(pid, int)
        or pid <= 0
        or not isinstance(password, str)
        or not password
    ):
        return None, "unreadable"
    return document, "ok"


class OpenCodeAccountLimitsReader:
    """Read OpenCode Go allowance and Console budgets through the local service's own route.

    The switch is off by default. When it is on, this asks the **already running** shared
    service's documented read-only limits route; it never starts that service, never reads or
    copies the Console workspace login, and never writes a provider setting. Missing or
    malformed service state is refused before any password is put on a socket, and the URL must
    stay loopback.

    Only the documented shape is mapped. `null` data is "not signed in" (`NO_READING` with
    `LimitsNote.SIGN_IN`); an unknown or partial payload is `UNREADABLE`, never an invented
    allowance or reset; a meter or budget whose reset has already passed is dropped.

    **The shape is not qualified yet.** Until `METERED_SHAPE_QUALIFIED` is true, `limits()`
    answers `LimitsAbsence.UNQUALIFIED` and makes no request, so normal surfaces and decisions
    never see unmeasured windows. The separate `probe()` method still performs the read-only
    check for the OD-10 receipt, marking its parsed result `qualified=False` and `live=False`.
    """

    profiles = frozenset({ProfileId("opencode")})
    limits_profile = ProfileId("opencode")

    def __init__(
        self,
        *,
        home: Path | None = None,
        state_path: Path | None = None,
        transport: Transport | None = None,
        now: object = None,
        listens: Callable[[int, str, int], bool | None] = holds_listener,
    ) -> None:
        self._home = home if home is not None else Path.home()
        self._state_path = state_path
        self._listens = listens
        self._transport: Transport = transport if transport is not None else self._fetch
        self._now = now
        self._remembered: tuple[datetime, bool, AgentLimits] | None = None
        self._lock = threading.Lock()

    def _path(self) -> Path:
        if self._state_path is not None:
            return self._state_path
        return _service_state_path(self._home)

    def _fetch(self, address: AgentServerAddress, path: str, timeout: float) -> tuple[int, object]:
        return request_json_sync(address, path, timeout, max_bytes=_MAX_BODY_BYTES)

    def limits(self) -> AgentLimits:
        """The product route: unqualified until an authorized measured sample qualifies it."""
        if not METERED_SHAPE_QUALIFIED:
            return AgentLimits(self.limits_profile, absence=LimitsAbsence.UNQUALIFIED)
        with self._lock:
            return self._limits(qualified=True)

    def probe(self) -> AgentLimits:
        """The separate OD-10 probe: inspect the documented shape without claiming it live."""
        with self._lock:
            return self._limits(qualified=METERED_SHAPE_QUALIFIED)

    def _limits(self, *, qualified: bool) -> AgentLimits:
        asked_at = _moment(self._now)
        if self._remembered is not None:
            remembered_at, remembered_qualified, answer = self._remembered
            if remembered_qualified is qualified and timedelta(
                0
            ) <= asked_at - remembered_at < timedelta(seconds=_MEMO_SECONDS):
                return answer
        record, state = _read_service_record(self._path())
        if state == "missing":
            return AgentLimits(
                self.limits_profile, absence=LimitsAbsence.NO_READING, stale_source=_STAMP
            )
        if state == "unreadable" or record is None:
            return AgentLimits(
                self.limits_profile, absence=LimitsAbsence.UNREADABLE, stale_source=_STAMP
            )
        try:
            answer = self._limits_from(record, asked_at, qualified=qualified)
        except _LimitsFault as fault:
            fault.__context__ = None
            _LOG.debug("%s; answering unreadable", fault)
            answer = AgentLimits(
                self.limits_profile, absence=LimitsAbsence.UNREADABLE, stale_source=_STAMP
            )
            if not fault.asked:
                return answer
        self._remembered = (asked_at, qualified, answer)
        return answer

    def _limits_from(
        self, record: Mapping[str, object], asked_at: datetime, *, qualified: bool
    ) -> AgentLimits:
        address = AgentServerAddress(str(record["url"]).rstrip("/"), str(record["password"]))
        parsed = urlparse(address.base_url)
        if not self._listens(int(record["pid"]), parsed.hostname or "", parsed.port or 0):
            raise _LimitsFault(
                "OpenCode API: the recorded service could not be confirmed", asked=False
            )
        info_status, info = self._transport(address, _INFO_PATH, _REQUEST_TIMEOUT_SECONDS)
        if info_status != 200 or not isinstance(info, Mapping):
            raise _LimitsFault(f"OpenCode API: info HTTP {info_status}")
        if info.get("pid") != record["pid"] or info.get("version") != record["version"]:
            raise _LimitsFault("OpenCode API: recorded service identity did not answer")
        status, document = self._transport(address, _USAGE_LIMITS_PATH, _REQUEST_TIMEOUT_SECONDS)
        if status != 200 or not isinstance(document, Mapping):
            raise _LimitsFault(f"OpenCode API: usage limits HTTP {status}")
        if "data" not in document:
            raise _LimitsFault("OpenCode API: malformed body")
        data = document.get("data")
        if data is None:
            return AgentLimits(
                self.limits_profile,
                absence=LimitsAbsence.NO_READING,
                stale_source=_STAMP,
                note=LimitsNote.SIGN_IN,
            )
        try:
            windows = _account_windows(data, now=self._now)
        except (TypeError, ValueError, OverflowError):
            raise _LimitsFault("OpenCode API: malformed body") from None
        if not windows:
            return AgentLimits(
                self.limits_profile,
                absence=LimitsAbsence.NO_READING,
                stale_source=_STAMP,
            )
        return AgentLimits(
            self.limits_profile,
            windows,
            observed_at=asked_at,
            stale_source=_STAMP,
            live=qualified,
            qualified=qualified,
        )


def _account_windows(data: object, *, now: object = None) -> tuple[UsageWindow, ...]:
    if not isinstance(data, dict):
        raise ValueError("data must be an object")
    workspace = data.get("workspace")
    if (
        not isinstance(workspace, dict)
        or not isinstance(workspace.get("id"), str)
        or not workspace["id"]
        or not isinstance(workspace.get("usageURL"), str)
    ):
        raise ValueError("workspace scope missing")
    windows: list[UsageWindow] = []
    if "go" in data and data["go"] is not None:
        go = data["go"]
        if not isinstance(go, dict):
            raise ValueError("go must be an object")
        for label in _GO_LABELS:
            if label not in go:
                raise ValueError("go meters incomplete")
            window = _meter_window(label, go[label], now=now)
            if window is not None:
                windows.append(window)
    budgets = data.get("budgets")
    if not isinstance(budgets, list):
        raise ValueError("budgets must be a list")
    for index, budget in enumerate(budgets, start=1):
        label = "Console budget" if len(budgets) == 1 else f"Console budget {index}"
        window = _budget_window(budget, label=label, now=now)
        if window is not None:
            windows.append(window)
    return tuple(windows)


def _meter_window(label: str, meter: object, *, now: object = None) -> UsageWindow | None:
    if not isinstance(meter, dict):
        raise ValueError("meter must be an object")
    percent = meter.get("percent")
    limited = meter.get("limited")
    resets_at = _epoch_millis(meter.get("resetsAt"))
    if (
        isinstance(percent, bool)
        or not isinstance(percent, int | float)
        or not _finite(percent)
        or not 0 <= percent <= 100
        or not isinstance(limited, bool)
        or resets_at is None
    ):
        raise ValueError("meter fields invalid")
    return _window(label, percent, resets_at, now=now)


def _budget_window(budget: object, *, label: str, now: object = None) -> UsageWindow | None:
    if not isinstance(budget, dict):
        raise ValueError("budget must be an object")
    identifier = budget.get("id")
    limit = budget.get("limit")
    spent = budget.get("spent")
    resets_at = _epoch_millis(budget.get("resetsAt"))
    scope = budget.get("scope")
    per = budget.get("per")
    coverage = budget.get("coverage")
    models = budget.get("models")
    vendors = budget.get("vendors")
    picked = budget.get("picked")
    shared = budget.get("shared")
    if (
        not isinstance(identifier, str)
        or not identifier
        or not isinstance(limit, int | float)
        or isinstance(limit, bool)
        or not _finite(limit)
        or limit <= 0
        or not isinstance(spent, int | float)
        or isinstance(spent, bool)
        or not _finite(spent)
        or spent < 0
        or resets_at is None
        or scope not in ("each", "combined")
        or per not in ("set", "model")
        or coverage not in ("all", "models")
        or not isinstance(models, list)
        or not isinstance(vendors, list)
        or not isinstance(picked, bool)
        or not isinstance(shared, bool)
    ):
        raise ValueError("budget fields invalid")
    for model in models:
        if (
            not isinstance(model, dict)
            or not isinstance(model.get("providerID"), str)
            or not isinstance(model.get("modelID"), str)
            or not isinstance(model.get("name"), str)
        ):
            raise ValueError("budget model invalid")
        if "spent" in model and (
            not isinstance(model["spent"], int | float)
            or isinstance(model["spent"], bool)
            or not _finite(model["spent"])
            or model["spent"] < 0
        ):
            raise ValueError("budget model spent invalid")
    if any(not isinstance(vendor, str) for vendor in vendors):
        raise ValueError("budget vendor invalid")
    if "inputPriceAtLeast" in budget and (
        not isinstance(budget["inputPriceAtLeast"], int | float)
        or isinstance(budget["inputPriceAtLeast"], bool)
        or not _finite(budget["inputPriceAtLeast"])
    ):
        raise ValueError("budget input price invalid")
    percent = float(spent) / float(limit) * 100
    if not 0 <= percent <= 100:
        raise ValueError("budget percent out of range")
    return _window(label, percent, resets_at, now=now)


def _epoch_millis(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not _finite(value):
        return None
    try:
        return _instant(value / 1000)
    except (OverflowError, OSError, ValueError):
        return None
