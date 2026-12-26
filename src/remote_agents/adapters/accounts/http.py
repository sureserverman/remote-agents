"""The one request a provider account's reader sends, the key it is sent with, and how often.

The key is a secret of the owner's: it goes to the address it is asked for and nowhere else, as
an unredirected header on an opener that refuses every redirect (DEC-110, DEC-170). It is held in
a local for one request, and no fault raised here carries a word of what the transport said,
since `http.client` quotes a header value it refuses.

`KeyedReader` is what every account's reader is: the place the key comes from, the minute an
answer stands and what a failure is said to be are one rule for all of them, and an account's
own module maps its documented answers.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import http.client
import logging
import secrets
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import ClassVar

from remote_agents.ports.agent_usage import LimitsAbsence, LimitsNote
from remote_agents.ports.agent_usage_support import _moment
from remote_agents.ports.limit_account import (
    AccountId,
    AccountLimits,
    KeyFileFault,
    KeyFileRefused,
    KeySource,
)

_LOG = logging.getLogger(__name__)

TIMEOUT_SECONDS = 5.0

#: A documented answer is a few hundred bytes. A body past this is not that answer.
MAX_BODY_BYTES = 64 * 1024

#: How long an answer stands before its host is asked again, and the most a `Retry-After` adds.
HOLD_SECONDS = 60.0
_MAX_RETRY_AFTER_SECONDS = 3600.0

#: Named so a reviewer can find what this service calls itself on the wire.
_USER_AGENT = "remote-agents"

Opener = Callable[[urllib.request.Request, float], object]

#: `GET` an address with the account's key: its body, or a `RequestFault`.
Ask = Callable[[str], bytes]


class RequestFault(Exception):
    """One of this module's own sentences: the only text a failed request may carry to a log."""

    def __init__(self, sentence: str, *, code: int | None = None, hold: float = HOLD_SECONDS):
        super().__init__(sentence)
        self.code = code
        """The status the host answered, where it answered one that is no reading."""
        self.hold = hold
        """How long this answer stands: a minute, or a 429's `Retry-After`."""

    def bare(self) -> RequestFault:
        """This fault with neither chain nor frames: the frames hold the key, and a log with
        `exc_info` would reach them."""
        self.__context__ = self.__cause__ = None
        return self.with_traceback(None)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect: following one is the one way the key could leave for another
    host. Answering `None` makes a 3xx surface as an `HTTPError`, filed as a fault."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def _open(request: urllib.request.Request, timeout: float) -> object:
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)


class KeyedReader:
    """Reads one provider account with the key of the first source that holds one.

    The key is read at call time, held in a local for one reading, and never stored on the
    instance, logged or put in an exception. `limits` never raises on anything a request does.

    **At most one reading a minute, whatever the answer**, and a 429 is not asked again before
    its `Retry-After`, held to an hour. With no key nothing was sent, so that answer is not
    remembered and the sources are read again at once.
    """

    account: ClassVar[AccountId]
    entry_names: ClassVar[tuple[str, ...]]
    """The names the key is stored under, in any store."""
    stamp: ClassVar[str]
    """What an answer is stamped with, in the owner's words (DEC-061)."""

    def __init__(
        self, sources: Sequence[KeySource], *, opener: Opener | None = None, now: object = None
    ) -> None:
        self._sources = tuple(sources)
        self._opener = opener
        self._now = now
        self._remembered: tuple[datetime, float, AccountLimits] | None = None
        #: Held across one whole read, so callers arriving together share one request.
        self._lock = threading.Lock()

    def _reading(self, ask: Ask, asked_at: datetime) -> AccountLimits:
        """What the account answers, mapped. A `RequestFault` is an answer that is no reading."""
        raise NotImplementedError

    def limits(self) -> AccountLimits:
        """Ask once, map the answer, and date it when it was read."""
        with self._lock:
            return self._limits()

    def _limits(self) -> AccountLimits:
        asked_at = _moment(self._now)
        if self._remembered is not None:
            remembered_at, hold, answer = self._remembered
            if timedelta(0) <= asked_at - remembered_at < timedelta(seconds=hold):
                return answer
        try:
            held = first_key(self._sources, self.entry_names)
        except KeyFileRefused as refused:
            return self._unread(key_fault=refused.fault)
        if held is None:
            return self._unread(note=LimitsNote.NO_KEY)
        key, label = held
        hold = HOLD_SECONDS
        try:
            answer = self._reading(
                lambda url: fetch(url, key, self.stamp, opener=self._opener), asked_at
            )
        except RequestFault as fault:
            _LOG.debug("%s; answering unreadable", fault.bare())
            answer = self._unread(note=LimitsNote.KEY_REFUSED if fault.code == 401 else None)
            hold = fault.hold
        answer = replace(answer, key_label=label, key_mark=_mark(key))
        self._remembered = (asked_at, hold, answer)
        return answer

    def _unread(
        self, *, note: LimitsNote | None = None, key_fault: KeyFileFault | None = None
    ) -> AccountLimits:
        return AccountLimits(
            self.account,
            absence=LimitsAbsence.UNREADABLE,
            stale_source=self.stamp,
            note=note,
            key_fault=key_fault,
        )


#: Made anew in each process and kept nowhere, so a mark says nothing outside it.
_MARK_SECRET = secrets.token_bytes(32)


def _mark(key: str) -> str:
    """The same for the same key, and no way back to it (`AccountLimits.key_mark`)."""
    return hmac.new(_MARK_SECRET, key.encode("utf-8", "replace"), hashlib.sha256).hexdigest()


def first_key(sources: Sequence[KeySource], entry_names: tuple[str, ...]) -> tuple[str, str] | None:
    """The key of the first source that holds one, and that source's label; no later one is read."""
    for source in sources:
        key = source.read(entry_names)
        if key is not None:
            return key, source.label
    return None


def fetch(url: str, key: str, stamp: str, *, opener: Opener | None = None) -> bytes:
    """`GET url` with `key`, or a `RequestFault` whose sentence starts with `stamp`."""
    request = urllib.request.Request(url, method="GET")
    request.add_unredirected_header("Authorization", f"Bearer {key}")
    request.add_header("Accept", "application/json")
    request.add_header("User-Agent", _USER_AGENT)
    try:
        response = (opener or _open)(request, TIMEOUT_SECONDS)
    except urllib.error.HTTPError as error:
        code = error.code
        hold = _retry_after(error.headers) if code == 429 else HOLD_SECONDS
        with contextlib.suppress(Exception):
            error.close()
        raise RequestFault(f"{stamp}: HTTP {code}", code=code, hold=hold) from None
    except TimeoutError:
        raise RequestFault(f"{stamp}: timed out") from None
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise RequestFault(f"{stamp}: timed out") from None
        raise RequestFault(f"{stamp}: unreachable") from None
    except http.client.HTTPException:
        raise RequestFault(f"{stamp}: malformed body") from None
    except Exception:  # noqa: BLE001 -- nothing the transport raises may leave this frame
        raise RequestFault(f"{stamp}: unreachable") from None
    try:
        status = getattr(response, "status", None)
        if status != 200:
            code = status if isinstance(status, int) else None
            raise RequestFault(f"{stamp}: HTTP {code or 'unknown'}", code=code)
        try:
            body = response.read(MAX_BODY_BYTES + 1)
        except (OSError, ValueError, http.client.HTTPException):
            raise RequestFault(f"{stamp}: malformed body") from None
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            with contextlib.suppress(Exception):
                close()
    if not isinstance(body, bytes | bytearray):
        raise RequestFault(f"{stamp}: malformed body")
    if len(body) > MAX_BODY_BYTES:
        raise RequestFault(f"{stamp}: oversized body")
    return bytes(body)


def _retry_after(headers: object) -> float:
    """A 429's `Retry-After` in seconds, held between a minute and an hour.

    Only a plain count of seconds is read; anything else waits the ordinary minute. The value is
    never logged.
    """
    get = getattr(headers, "get", None)
    value = get("Retry-After") if callable(get) else None
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 12:
        return min(max(float(value), HOLD_SECONDS), _MAX_RETRY_AFTER_SECONDS)
    return HOLD_SECONDS
