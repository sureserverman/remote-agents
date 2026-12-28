"""Ollama Cloud's plan, asked of ollama.com with the owner's stored key (BL-168, DEC-170).

Ollama documents one call for what is left of a plan: `GET https://ollama.com/api/balance` with
`Authorization: Bearer <key>` (docs.ollama.com/api/balance, read 2026-12-18). This reader asks
it, with the key of the first place that holds one.

**This crosses the boundary DEC-061 and DEC-087 draw**, so it is opt-in and off by default.
`accounts/http.py` reads the key, sends it and keeps to one request a minute, as Ollama asks ("We
recommend polling once per minute").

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
"""

from __future__ import annotations

from datetime import datetime

from remote_agents.adapters.accounts.http import Ask, KeyedReader, RequestFault
from remote_agents.ports.agent_usage import LimitsAbsence, UsageWindow
from remote_agents.ports.agent_usage_support import _finite, _instant, _loads, _window
from remote_agents.ports.limit_account import AccountId, AccountLimits

ACCOUNT = AccountId("ollama-cloud")
NAME = "Ollama Cloud"

#: The names the key is stored under, in any store.
ENTRY_NAMES = ("ollama-cloud",)

_BALANCE_URL = "https://ollama.com/api/balance"

#: What an answer is stamped with, in the owner's words (DEC-061).
_STAMP = "Ollama API"

_MALFORMED = f"{_STAMP}: malformed body"

#: The legacy answer's two limits and the columns they fill (DEC-100).
_LEGACY: tuple[tuple[str, str], ...] = (("session", "5h"), ("weekly", "week"))

_MONTH = "month"


class OllamaCloudReader(KeyedReader):
    """Read what is left of the Ollama Cloud plan."""

    account = ACCOUNT
    entry_names = ENTRY_NAMES
    stamp = _STAMP

    def _reading(self, ask: Ask, asked_at: datetime) -> AccountLimits:
        document = _loads(ask(_BALANCE_URL))
        included = document.get("included") if isinstance(document, dict) else None
        if not isinstance(included, dict):
            raise RequestFault(_MALFORMED)
        if "balance_usd" in included:
            windows = _monthly(included, self._now)
        elif "session" in included or "weekly" in included:
            windows = _legacy(included, self._now)
        else:
            raise RequestFault(_MALFORMED)
        if not windows:
            return AccountLimits(ACCOUNT, absence=LimitsAbsence.NO_READING, stale_source=_STAMP)
        return AccountLimits(ACCOUNT, windows, observed_at=asked_at, stale_source=_STAMP)


def _legacy(included: dict, now: object) -> tuple[UsageWindow, ...]:
    """`session` and `weekly`, each as used = 100 - remaining; a lapsed one is dropped."""
    windows = []
    for name, label in _LEGACY:
        section = included.get(name)
        if not isinstance(section, dict):
            raise RequestFault(_MALFORMED)
        remaining = _number(section.get("remaining_percent"))
        resets_at = _instant(section.get("resets_at"))
        if remaining is None or not 0 <= remaining <= 100 or resets_at is None:
            raise RequestFault(_MALFORMED)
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
        raise RequestFault(_MALFORMED)
    starts_at = _instant(period.get("from")) if isinstance(period, dict) else None
    resets_at = _instant(period.get("until")) if isinstance(period, dict) else None
    if starts_at is None or resets_at is None or starts_at >= resets_at:
        raise RequestFault(_MALFORMED)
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
