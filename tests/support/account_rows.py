"""Rows for agents' readings, as a composition with those agents would draw them."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from remote_agents.application.limit_accounts import LimitAccountSetting, agent_account
from remote_agents.application.session_views import (
    BankedView,
    LimitAmount,
    LimitRow,
    LimitWindow,
    limit_rows,
)
from remote_agents.ports.agent_usage import AgentLimits
from remote_agents.ports.limit_account import AccountId, RowLayout


def agent_accounts(
    profiles: Iterable[object],
    names: Mapping[str, str] | None = None,
    switches: Mapping[AccountId, LimitAccountSetting] | None = None,
) -> tuple[LimitAccountSetting, ...]:
    """An account for each agent, in the order given: its real layout, and its switch if stated."""
    from remote_agents.adapters.agents.registry import provider_descriptors

    layouts = {str(d.profile_id): d.limits_layout for d in provider_descriptors()}
    accounts = []
    for profile in map(str, profiles):
        switch = (switches or {}).get(AccountId(profile))
        accounts.append(
            LimitAccountSetting(
                AccountId(profile),
                (names or {}).get(profile, profile),
                layouts.get(profile) or RowLayout.WINDOWS,
                switch.spec if switch else None,
                switch.port if switch else None,
            )
        )
    return tuple(accounts)


def agent_rows(
    limits: Iterable[AgentLimits],
    profiles: Iterable[object] = (),
    names: Mapping[str, str] | None = None,
    *,
    switches: Mapping[AccountId, LimitAccountSetting] | None = None,
) -> tuple[LimitRow, ...]:
    """`limit_rows` for these readings: an account for each profile, or for each reading."""
    readings = tuple(limits)
    wanted = tuple(profiles) or tuple(entry.profile_id for entry in readings)
    return limit_rows(map(agent_account, readings), agent_accounts(wanted, names, switches))


_GO_MONTH = LimitWindow("month", 71, "12d", 61, 10, resets_on="7 Jan", spare_a_day=2.4)

#: Five accounts on the fixed grid, one with a third window that no column holds, and two whose
#: cells are named, the last a count and dollars, as `limit_rows` orders them (DEC-200).
MIXED_ROWS = (
    LimitRow(
        "claude",
        (LimitWindow("5h", 16, "2h"), LimitWindow("week", 25, "5d", 23, 2)),
        "usage API",
        None,
        read="12s",
        banked=BankedView(total=None, unavailable=True),
    ),
    LimitRow(
        "codex",
        (LimitWindow("5h", 0, "4h"), LimitWindow("week", 0, "6d", 0, 0)),
        None,
        None,
        read="12s",
        banked=BankedView(total=2, source="account API", next_in="9d"),
    ),
    LimitRow(
        "agy",
        (LimitWindow("week", 28, "4d", 30, -2),),
        "agy usage",
        None,
        read="12s",
        name="antigravity",
    ),
    LimitRow(
        "ollama-cloud",
        (LimitWindow("5h", 0, "3h"), LimitWindow("week", 68, "2d", 71, -3)),
        "Ollama API",
        None,
        read="12s",
        name="ollama cloud",
        key="OpenCode's key",
    ),
    LimitRow(
        "opencode-go",
        (LimitWindow("5h", 34, "1h"), LimitWindow("week", 48, "3d", 57, -9), _GO_MONTH),
        "OpenCode Go API",
        None,
        read="12s",
        name="opencode go",
    ),
    LimitRow(
        "cursor-agent",
        (
            LimitWindow("5h", 76, "6d", 77, -1, name="Cursor"),
            LimitWindow("week", 0, "6d", 77, -77, name="other"),
        ),
        "Cursor API",
        None,
        read="12s",
        name="grok",
        layout=RowLayout.CELLS,
    ),
    LimitRow(
        "openrouter",
        (
            LimitWindow(
                "free today",
                31,
                "4h",
                counted="312 of 1,000 free requests used today · 688 left",
            ),
        ),
        "OpenRouter API",
        None,
        read="12s",
        name="openrouter",
        layout=RowLayout.CELLS,
        amounts=(
            LimitAmount(
                "credit", "$7.60 left of $10", "$7.60 left", "$7.60 left of $10 · $2.40 spent"
            ),
            LimitAmount("today", "$0.12 spent", "$0.12 spent", "$0.12 spent"),
            LimitAmount("month", "$1.90 spent", "$1.90 spent", "$1.90 spent"),
        ),
        key="Pi's key",
    ),
)
