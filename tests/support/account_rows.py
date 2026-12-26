"""Rows for agents' readings, as a composition with those agents would draw them."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from remote_agents.application.limit_accounts import LimitAccountSetting, agent_account
from remote_agents.application.session_views import LimitRow, limit_rows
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
