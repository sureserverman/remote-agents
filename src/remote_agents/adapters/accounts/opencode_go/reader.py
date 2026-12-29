"""OpenCode Go's three windows, asked of opencode.ai with the owner's stored key.

**OpenCode documents this call** (<https://opencode.ai/docs/go/>, read 2026-12-29) at
`GET https://opencode.ai/inference/go/v1/usage`. This reader still asks the address measured on
2026-12-26, before the page was read, `GET https://opencode.ai/zen/go/v1/usage` with
`Authorization: Bearer <key>` (`docs/acceptance-opencode-go-usage.md`). It spends nothing.

**The answer** is `usage.rolling`, `usage.weekly` and `usage.monthly`, each with a `status`, a
`percent` used (0 to 100) and a `resetsAt` (an ISO time). They are the `5h`, `week` and `month`
windows. The status is `ok`, or `rate-limited` once the limit is used up. No window says when it
began, so the month's pace is over the calendar month before its reset (DEC-210).

**A spent window is drawn, and as spent.** `rate-limited` is a hundred percent, whatever share
stands beside it: the page's example says 100, and a limit that refuses work is not 99% used.
Left out, the one window that stops the owner was the one the row did not have.

**Any other window is drawn as it was measured or not at all.** One that is missing, whose status
is neither word, whose percent is not in 0 to 100 or whose reset is no time is left out, and the
others stay. An answer with no window left is `UNREADABLE`, and never a zero.

**This crosses the boundary DEC-061 and DEC-087 draw**, so it is opt-in and off by default.
`accounts/http.py` reads the key, sends it and keeps to one request a minute. **Not live**
(DEC-118): the reading starts no limit stop and lifts none. Every answer is stamped
`"OpenCode Go API"` (DEC-061).
"""

from __future__ import annotations

from datetime import datetime

from remote_agents.adapters.accounts.http import Ask, KeyedReader, RequestFault
from remote_agents.ports.agent_usage import LimitsAbsence
from remote_agents.ports.agent_usage_support import _finite, _instant, _loads, _window
from remote_agents.ports.limit_account import AccountId, AccountLimits

ACCOUNT = AccountId("opencode-go")
NAME = "OpenCode Go"

#: The names the key is stored under, in any store: the provider's id in OpenCode and in Pi.
ENTRY_NAMES = ("opencode-go",)

_USAGE_URL = "https://opencode.ai/zen/go/v1/usage"

#: What an answer is stamped with, in the owner's words (DEC-061).
_STAMP = "OpenCode Go API"

#: What a window's status says once its limit is used up.
_SPENT = "rate-limited"

#: The answer's windows and what they are called here.
_WINDOWS = (("rolling", "5h"), ("weekly", "week"), ("monthly", "month"))


class OpenCodeGoReader(KeyedReader):
    """Read how much of the OpenCode Go plan is used."""

    account = ACCOUNT
    entry_names = ENTRY_NAMES
    stamp = _STAMP

    def _reading(self, ask: Ask, asked_at: datetime) -> AccountLimits:
        document = _loads(ask(_USAGE_URL))
        usage = document.get("usage") if isinstance(document, dict) else None
        if not isinstance(usage, dict):
            raise RequestFault(f"{_STAMP}: malformed body")
        measured = [
            (label, *figures)
            for name, label in _WINDOWS
            if (figures := _measured(usage.get(name))) is not None
        ]
        if not measured:
            raise RequestFault(f"{_STAMP}: no window as it was measured")
        windows = tuple(
            window
            for label, percent, resets_at in measured
            if (window := _window(label, percent, resets_at, now=self._now)) is not None
        )
        if not windows:  # each has been set back since
            return AccountLimits(ACCOUNT, absence=LimitsAbsence.NO_READING, stale_source=_STAMP)
        return AccountLimits(ACCOUNT, windows, observed_at=asked_at, stale_source=_STAMP)


def _measured(section: object) -> tuple[float, datetime] | None:
    """A window's percent and reset, or None for one that is not what was measured."""
    if not isinstance(section, dict) or section.get("status") not in ("ok", _SPENT):
        return None
    percent, resets_at = section.get("percent"), section.get("resetsAt")
    if section["status"] == _SPENT:
        percent = 100.0
    if isinstance(percent, bool) or not isinstance(percent, int | float) or not _finite(percent):
        return None
    if not 0 <= percent <= 100 or not isinstance(resets_at, str):
        return None
    instant = _instant(resets_at)
    if instant is None:
        return None
    return float(percent), instant
