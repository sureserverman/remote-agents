"""OpenRouter's account: its switch, the entry its key is stored under, and its reader."""

from __future__ import annotations

from remote_agents.adapters.accounts.openrouter.reader import (
    ACCOUNT,
    ENTRY_NAMES,
    NAME,
    OpenRouterReader,
)
from remote_agents.ports.limit_account import AccountDescriptor, RowLayout
from remote_agents.ports.provider_descriptor import LimitsSourceSpec

__all__ = ["ACCOUNT", "OpenRouterReader", "descriptor"]


def descriptor() -> AccountDescriptor:
    return AccountDescriptor(
        id=ACCOUNT,
        name=NAME,
        layout=RowLayout.CELLS,
        # Off is the default. One press moves it and asks nothing (DEC-169), so the label says
        # what is read and who is called.
        switch=LimitsSourceSpec(
            title="OpenRouter limits",
            row="OpenRouter",
            labels={
                "off": "off",
                "on": "on (reads your stored OpenRouter key, calls openrouter.ai)",
            },
            short={"off": "off", "on": "on"},
            cycle=("off", "on"),
            config_key=str(ACCOUNT),
            default="off",
            report={
                "off": "off",
                "on": "on (reads your stored OpenRouter key and calls openrouter.ai)",
            },
        ),
        entry_names=ENTRY_NAMES,
        reader=OpenRouterReader,
    )
