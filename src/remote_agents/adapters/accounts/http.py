"""The one request a provider account's reader sends, and the key it is sent with.

The key is a secret of the owner's: it goes to the address it is asked for and nowhere else, as
an unredirected header on an opener that refuses every redirect (DEC-110, DEC-170). It is held in
a local for one request, and no fault raised here carries a word of what the transport said,
since `http.client` quotes a header value it refuses.
"""

from __future__ import annotations

import contextlib
import http.client
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence

from remote_agents.ports.limit_account import KeySource

TIMEOUT_SECONDS = 5.0

#: A documented answer is a few hundred bytes. A body past this is not that answer.
MAX_BODY_BYTES = 64 * 1024

#: How long an answer stands before its host is asked again, and the most a `Retry-After` adds.
HOLD_SECONDS = 60.0
_MAX_RETRY_AFTER_SECONDS = 3600.0

#: Named so a reviewer can find what this service calls itself on the wire.
_USER_AGENT = "remote-agents"

Opener = Callable[[urllib.request.Request, float], object]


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


def first_key(sources: Sequence[KeySource], entry_names: tuple[str, ...]) -> str | None:
    """The key of the first source that holds one; no later source is read."""
    for source in sources:
        key = source.read(entry_names)
        if key is not None:
            return key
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
