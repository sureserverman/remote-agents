"""Ollama Cloud's plan, asked of ollama.com with the key OpenCode stores (BL-168, DEC-170).

Most of the owner's OpenCode sessions spend an Ollama Cloud plan, and OpenCode keeps that
plan's API key in its own login store, `~/.local/share/opencode/auth.json`, under
`ollama-cloud`. Ollama documents one call for what is left of a plan:
`GET https://ollama.com/api/balance` with `Authorization: Bearer <key>` (docs.ollama.com/api/
balance, read 2026-12-18). This reader asks it, with OpenCode's own key.

**This crosses the boundary DEC-061 and DEC-087 draw, twice**, so it is the third opt-in read
behind OpenCode's limits switch (`ollama-cloud`), off by default, and the key is handled the way
`cursor.usage_api` handles Cursor's token: read at call time, held in a local for one request,
sent as an unredirected header on an opener that refuses redirects, never stored on the
instance, never logged, never put in an exception. The store is opened for reading and nothing
else, and never through a link: a store that is a link is not the file OpenCode wrote.

**Two documented answers.** A plan with session and weekly limits answers `included.session`
and `included.weekly`, each with `remaining_percent` (0 to 100) and `resets_at`; they fill the
`5h` and `week` columns (DEC-100), used = 100 - remaining. A plan with a monthly allowance
answers `included.balance_usd`, `allowance_usd` and `period`; it draws one `month` window, used
= (allowance - balance) / allowance, from `period.from` to `period.until`, so its pace is
measured over the period's real length (DEC-117). Purchased credits are not drawn. Anything
else is `UNREADABLE`, never an invented window.

**Strict on purpose.** Each limit the documented shape names must be there, with a percent in
0-100 and a reset time; a balance above its allowance, or a period that ends before it starts,
is not the documented answer. Each is `UNREADABLE` rather than a partial picture, because a
half-read plan drawn as a whole one is the worse failure. `limits` never raises.

**Not live** (DEC-118): the reading is shown, and it starts no limit stop and lifts none. Every
answer is stamped `"Ollama API"` (DEC-061).

**At most one request a minute, whatever the answer**, as Ollama asks ("We recommend polling
once per minute"), and a 429 is not asked again before its `Retry-After`, held to an hour. A
store that could not be read sent nothing, so it is not remembered and is read again at once.

The host and the store's entry are spelled in this module and nowhere else (DEC-070).
"""

from __future__ import annotations

import contextlib
import http.client
import logging
import os
import stat
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import AgentLimits, LimitsAbsence, LimitsNote, UsageWindow
from remote_agents.ports.agent_usage_support import _finite, _instant, _loads, _moment, _window

_LOG = logging.getLogger(__name__)

_BALANCE_URL = "https://ollama.com/api/balance"

#: Named so a reviewer can find what this service calls itself on the wire.
_USER_AGENT = "remote-agents"

#: Where OpenCode keeps its logins, relative to the home it was given, and the entry it files
#: the Ollama Cloud key under.
_STORE_RELATIVE = Path(".local") / "share" / "opencode" / "auth.json"
_ENTRY = "ollama-cloud"

#: The socket timeout, as `cursor.usage_api` and `claude.usage_api` use it.
_REQUEST_TIMEOUT_SECONDS = 5.0

#: The documented answer is a few hundred bytes. A body past this is not that answer.
_MAX_BODY_BYTES = 64 * 1024

#: The most of OpenCode's login store this reader will hold.
_MAX_STORE_BYTES = 64 * 1024

#: How long the answer to one request stands before ollama.com is asked again.
_MEMO_SECONDS = 60.0

#: The longest a `Retry-After` may hold the next request back.
_MAX_RETRY_AFTER_SECONDS = 3600.0

#: What an answer is stamped with, in the owner's words (DEC-061).
_STAMP = "Ollama API"

#: How `doctor` names this source, worded with its cost; the store and the host are spelled
#: in this module and nowhere else in the code.
OLLAMA_CLOUD_DESCRIPTION = (
    "Ollama Cloud (reads the ollama-cloud key OpenCode keeps in "
    "~/.local/share/opencode/auth.json and calls ollama.com)"
)

#: The legacy answer's two limits and the columns they fill (DEC-100).
_LEGACY: tuple[tuple[str, str], ...] = (("session", "5h"), ("weekly", "week"))

_MONTH = "month"


class _Fault(Exception):
    """One of this module's own sentences: the only text a failure may carry to a log."""

    def __init__(
        self,
        sentence: str,
        *,
        sign_in: bool = False,
        asked: bool = True,
        hold: float = _MEMO_SECONDS,
    ) -> None:
        super().__init__(sentence)
        self.sign_in = sign_in
        #: Whether a request went out before this fault. False only for an unreadable store.
        self.asked = asked
        #: How long this answer stands: a minute, or a 429's `Retry-After`.
        self.hold = hold


Opener = Callable[[urllib.request.Request, float], object]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect: following one is the one way the key could leave for another
    host. Answering `None` makes a 3xx surface as an `HTTPError`, filed as a fault."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def _open(request: urllib.request.Request, timeout: float) -> object:
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)


def _request_for(key: str) -> urllib.request.Request:
    """The one request this reader sends, with the key as an *unredirected* header."""
    request = urllib.request.Request(_BALANCE_URL, method="GET")
    request.add_unredirected_header("Authorization", f"Bearer {key}")
    request.add_header("Accept", "application/json")
    request.add_header("User-Agent", _USER_AGENT)
    return request


class OllamaCloudBalanceReader:
    """Read what is left of the Ollama Cloud plan with the key OpenCode stores.

    The sync `limits` is the whole surface; OpenCode's limits router asks it when the owner's
    switch says `ollama-cloud`, and delegates a session's usage elsewhere.
    """

    profiles = frozenset({ProfileId("opencode")})

    limits_profile = ProfileId("opencode")

    def __init__(
        self, *, home: Path | None = None, opener: Opener | None = None, now: object = None
    ) -> None:
        self._store_path = (home if home is not None else Path.home()) / _STORE_RELATIVE
        self._opener: Opener = opener if opener is not None else _open
        self._now = now
        self._remembered: tuple[datetime, float, AgentLimits] | None = None
        #: Held across one whole read, so callers arriving together share one request.
        self._lock = threading.Lock()

    def limits(self) -> AgentLimits:
        """Ask once, map the plan's windows, and date the answer when it was read."""
        with self._lock:
            return self._limits()

    def _limits(self) -> AgentLimits:
        asked_at = _moment(self._now)
        if self._remembered is not None:
            remembered_at, hold, answer = self._remembered
            if timedelta(0) <= asked_at - remembered_at < timedelta(seconds=hold):
                return answer
        hold = _MEMO_SECONDS
        try:
            answer = self._limits_from(self._fetch(), asked_at)
        except _Fault as fault:
            # Neither the chain nor the frames: the frames of `_fetch` and `_key` hold the key
            # and the whole store, and a later log with `exc_info` would reach them.
            fault.__context__ = None
            fault.__traceback__ = None
            _LOG.debug("%s; answering unreadable", fault)
            answer = AgentLimits(
                self.limits_profile,
                absence=LimitsAbsence.UNREADABLE,
                stale_source=_STAMP,
                note=LimitsNote.SIGN_IN if fault.sign_in else None,
                login="Ollama Cloud" if fault.sign_in else None,
            )
            if not fault.asked:
                return answer
            hold = fault.hold
        self._remembered = (asked_at, hold, answer)
        return answer

    def _fetch(self) -> bytes:
        """One request, with the key living only inside this frame."""
        request = _request_for(self._key())
        try:
            response = self._opener(request, _REQUEST_TIMEOUT_SECONDS)
        except urllib.error.HTTPError as error:
            code = error.code
            hold = _retry_after(error.headers) if code == 429 else _MEMO_SECONDS
            with contextlib.suppress(Exception):
                error.close()
            raise _status_fault(code, hold=hold) from None
        except TimeoutError:
            raise _Fault("Ollama API: timed out") from None
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise _Fault("Ollama API: timed out") from None
            raise _Fault("Ollama API: unreachable") from None
        except OSError:
            raise _Fault("Ollama API: unreachable") from None
        except http.client.HTTPException:
            raise _Fault("Ollama API: malformed body") from None
        except Exception:  # noqa: BLE001 -- nothing the transport raises may leave this frame
            # `http.client` refuses a header value by quoting it, so its `ValueError` would
            # carry the key. Whatever else an opener raises is dropped the same way.
            raise _Fault("Ollama API: unreachable") from None
        try:
            status = getattr(response, "status", None)
            if status != 200:
                raise _status_fault(status)
            try:
                body = response.read(_MAX_BODY_BYTES + 1)
            except (OSError, ValueError, http.client.HTTPException):
                raise _Fault("Ollama API: malformed body") from None
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    close()
        if not isinstance(body, bytes | bytearray):
            raise _Fault("Ollama API: malformed body")
        if len(body) > _MAX_BODY_BYTES:
            raise _Fault("Ollama API: oversized body")
        return bytes(body)

    def _key(self) -> str:
        """OpenCode's Ollama Cloud key, read now and kept nowhere past the caller.

        Opened with `O_NOFOLLOW`, so a store that is a link is refused rather than followed, and
        with `O_NONBLOCK`, so a FIFO at its path cannot hold the read; anything but a regular
        file is refused before a byte is read.
        """
        no_key = _Fault("Ollama API: no stored key", sign_in=True, asked=False)
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        try:
            descriptor = os.open(self._store_path, flags)
        except (OSError, ValueError):
            raise no_key from None
        try:
            # Typed on the raw descriptor, which this block alone closes: `fdopen` raises on a
            # directory and keeps the descriptor, and `fstat` can fail before anything owns it.
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise no_key
            with os.fdopen(descriptor, "r", encoding="utf-8", closefd=False) as handle:
                text = handle.read(_MAX_STORE_BYTES + 1)
        except (OSError, ValueError):
            raise no_key from None
        finally:
            os.close(descriptor)
        document = _loads(text) if len(text) <= _MAX_STORE_BYTES else None
        entry = document.get(_ENTRY) if isinstance(document, dict) else None
        key = entry.get("key") if isinstance(entry, dict) else None
        if not isinstance(key, str) or not _header_safe(key):
            raise no_key
        return key

    def _limits_from(self, body: bytes, asked_at: datetime) -> AgentLimits:
        document = _loads(body)
        included = document.get("included") if isinstance(document, dict) else None
        if not isinstance(included, dict):
            raise _Fault("Ollama API: malformed body")
        if "balance_usd" in included:
            windows = _monthly(included, self._now)
        elif "session" in included or "weekly" in included:
            windows = _legacy(included, self._now)
        else:
            raise _Fault("Ollama API: malformed body")
        if not windows:
            return AgentLimits(
                self.limits_profile, absence=LimitsAbsence.NO_READING, stale_source=_STAMP
            )
        return AgentLimits(
            self.limits_profile,
            windows,
            observed_at=asked_at,
            stale_source=_STAMP,
            live=False,
        )


def _legacy(included: dict, now: object) -> tuple[UsageWindow, ...]:
    """`session` and `weekly`, each as used = 100 - remaining; a lapsed one is dropped."""
    windows = []
    for name, label in _LEGACY:
        section = included.get(name)
        if not isinstance(section, dict):
            raise _Fault("Ollama API: malformed body")
        remaining = _number(section.get("remaining_percent"))
        resets_at = _instant(section.get("resets_at"))
        if remaining is None or not 0 <= remaining <= 100 or resets_at is None:
            raise _Fault("Ollama API: malformed body")
        window = _window(label, round(100 - remaining, 4), resets_at, now=now)
        if window is not None:
            windows.append(window)
    return tuple(windows)


def _monthly(included: dict, now: object) -> tuple[UsageWindow, ...]:
    """One `month` window over the allowance's period; a period already ended is dropped."""
    balance = _number(included.get("balance_usd"))
    allowance = _number(included.get("allowance_usd"))
    period = included.get("period")
    if balance is None or allowance is None or allowance <= 0 or not 0 <= balance <= allowance:
        raise _Fault("Ollama API: malformed body")
    starts_at = _instant(period.get("from")) if isinstance(period, dict) else None
    resets_at = _instant(period.get("until")) if isinstance(period, dict) else None
    if starts_at is None or resets_at is None or starts_at >= resets_at:
        raise _Fault("Ollama API: malformed body")
    used = round((allowance - balance) / allowance * 100, 4)
    window = _window(_MONTH, used, resets_at, now=now)
    if window is None:
        return ()
    return (UsageWindow(window.label, window.used_percent, resets_at, starts_at=starts_at),)


def _number(value: object) -> float | None:
    """A finite JSON number, or `None`: a bool, a string, an infinity, or an integer too large
    for a float (JSON admits one of 400 digits) is not one."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not _finite(value):
        return None
    try:
        return float(value)
    except OverflowError:
        return None


def _status_fault(status: object, *, hold: float = _MEMO_SECONDS) -> _Fault:
    """A non-200, in this module's words. A 401 is a key ollama.com refused."""
    code = status if isinstance(status, int) and not isinstance(status, bool) else "unknown"
    return _Fault(f"Ollama API: HTTP {code}", sign_in=code == 401, hold=hold)


def _retry_after(headers: object) -> float:
    """A 429's `Retry-After` in seconds, held between a minute and an hour.

    Only a plain count of seconds is read, as Ollama documents it; anything else waits the
    ordinary minute. The value is never logged.
    """
    get = getattr(headers, "get", None)
    value = get("Retry-After") if callable(get) else None
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 12:
        return min(max(float(value), _MEMO_SECONDS), _MAX_RETRY_AFTER_SECONDS)
    return _MEMO_SECONDS


def _header_safe(key: str) -> bool:
    """Whether a key can be sent as a header value at all: visible ASCII, no spaces.

    Checked here so a control character never reaches `http.client`, whose refusal quotes the
    value it refused.
    """
    return bool(key) and key.isascii() and key.isprintable() and " " not in key
