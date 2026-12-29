"""OpenCode Go's three windows, asked of opencode.ai with the owner's stored key.

**OpenCode documents no call for this.** `GET https://opencode.ai/zen/go/v1/usage` with
`Authorization: Bearer <key>` was measured once, on 2026-12-26, and other programs ask it too
(`docs/acceptance-opencode-go-usage.md`). It spends nothing. It may change or stop answering, and
Settings says so before the press that turns the account on.

**The measured answer** is `usage.rolling`, `usage.weekly` and `usage.monthly`, each with a
`status` (`ok`), a `percent` used (0 to 100) and a `resetsAt` (an ISO time). They are the `5h`,
`week` and `month` windows. No window says when it began, so the month's pace is over
the calendar month before its reset (DEC-210).

**A window is drawn as it was measured or not at all.** One that is missing, whose status is not
`ok`, whose percent is not in 0 to 100 or whose reset is no time is left out, and the others stay.
What the service says of a spent window was not seen. An answer with no window that was measured
is `UNREADABLE`, and never a zero.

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
    if not isinstance(section, dict) or section.get("status") != "ok":
        return None
    percent, resets_at = section.get("percent"), section.get("resetsAt")
    if isinstance(percent, bool) or not isinstance(percent, int | float) or not _finite(percent):
        return None
    if not 0 <= percent <= 100 or not isinstance(resets_at, str):
        return None
    instant = _instant(resets_at)
    return None if instant is None else (float(percent), instant)
