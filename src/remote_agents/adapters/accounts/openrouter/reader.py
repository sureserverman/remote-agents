"""OpenRouter's free requests and credit, asked of openrouter.ai with the owner's stored key.

Two documented calls (openrouter.ai/docs/api/api-reference, read 2026-12-26), each a `GET` with
`Authorization: Bearer <key>`, and neither sends a prompt:

- `/api/v1/key` answers `data.free_model_daily_requests` (`used`, `limit`, `remaining`), counted
  for the account and set back at midnight UTC, and the dollars this key has spent: `usage`,
  `usage_daily`, `usage_monthly`.
- `/api/v1/credits` answers `data.total_credits` and `data.total_usage`, the dollars bought and
  used. It may refuse a key that `/key` answers: an organization's needs a management key.

**A refused balance is no failure.** The row then has the count and what the key spent, with no
"left of". Any other fault of either call is the whole reading's: the balance that timed out is
not said as if there were none.

**A count is drawn as it is documented or not at all.** An account that is exempt from the limit
may have used more than it, and `remaining` is then no figure of its own; such a count is left
out and the dollars stay. Dollars that are not numbers from zero up are not the documented answer
(`UNREADABLE`). Grants are not added to the credit: they may expire or hold for some models only.
The limit of 20 free requests a minute is not reported, and so is not drawn.

**This crosses the boundary DEC-061 and DEC-087 draw**, so it is opt-in and off by default.
`accounts/http.py` reads the key, sends it and keeps to one reading a minute. **Not live**
(DEC-118): the reading starts no limit stop and lifts none. Every answer is stamped
`"OpenRouter API"` (DEC-061).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from remote_agents.adapters.accounts.http import Ask, KeyedReader, RequestFault
from remote_agents.ports.agent_usage_support import _finite, _loads
from remote_agents.ports.limit_account import AccountId, AccountLimits, Count, Money

ACCOUNT = AccountId("openrouter")
NAME = "OpenRouter"

#: The names the key is stored under, in any store.
ENTRY_NAMES = ("openrouter",)

_KEY_URL = "https://openrouter.ai/api/v1/key"
_CREDITS_URL = "https://openrouter.ai/api/v1/credits"

#: What an answer is stamped with, in the owner's words (DEC-061).
_STAMP = "OpenRouter API"

#: What a host says to a key that may not ask.
_REFUSALS = (401, 403)


class OpenRouterReader(KeyedReader):
    """Read the free requests used today and the credit that is left."""

    account = ACCOUNT
    entry_names = ENTRY_NAMES
    stamp = _STAMP

    def _reading(self, ask: Ask, asked_at: datetime) -> AccountLimits:
        key = _data(ask(_KEY_URL))
        spent = _dollars(key, "usage")
        today, month = _dollars(key, "usage_daily"), _dollars(key, "usage_monthly")
        try:
            credits = _data(ask(_CREDITS_URL))
        except RequestFault as fault:
            if fault.code not in _REFUSALS:
                raise
            credit = Money("credit", spent, None)
        else:
            bought = _dollars(credits, "total_credits")
            credit = Money("credit", _dollars(credits, "total_usage"), bought)
        count = _count(key.get("free_model_daily_requests"), asked_at)
        return AccountLimits(
            ACCOUNT,
            figures=(
                *((count,) if count is not None else ()),
                credit,
                Money("today", today, None),
                Money("month", month, None),
            ),
            observed_at=asked_at,
            stale_source=_STAMP,
        )


def _data(body: bytes) -> dict:
    document = _loads(body)
    data = document.get("data") if isinstance(document, dict) else None
    if not isinstance(data, dict):
        raise RequestFault(f"{_STAMP}: malformed body")
    return data


def _dollars(section: dict, name: str) -> float:
    """A finite amount from zero up. A bool, a string or an integer too large for a float is
    none."""
    value = section.get(name)
    if not isinstance(value, bool) and isinstance(value, int | float) and _finite(value):
        try:
            amount = float(value)
        except OverflowError:
            amount = -1.0
        if amount >= 0:
            return amount
    raise RequestFault(f"{_STAMP}: malformed body")


def _count(section: object, asked_at: datetime) -> Count | None:
    """The free requests of this UTC day, or None where the three numbers do not fit together."""
    if not isinstance(section, dict):
        return None
    used, limit, remaining = (section.get(name) for name in ("used", "limit", "remaining"))
    if not all(type(number) is int for number in (used, limit, remaining)):
        return None
    if limit < 1 or not 0 <= used <= limit or remaining != limit - used:
        return None
    today = asked_at.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return Count("free today", used, limit, today + timedelta(days=1), "free requests used today")
