"""OpenCode Go's account: its switch, the entry its key is stored under, and its reader."""

from __future__ import annotations

from remote_agents.adapters.accounts.opencode_go.reader import (
    ACCOUNT,
    ENTRY_NAMES,
    NAME,
    OpenCodeGoReader,
)
from remote_agents.ports.limit_account import AccountDescriptor, RowLayout
from remote_agents.ports.provider_descriptor import LimitsSourceSpec

__all__ = ["ACCOUNT", "OpenCodeGoReader", "descriptor"]


def descriptor() -> AccountDescriptor:
    return AccountDescriptor(
        id=ACCOUNT,
        name=NAME,
        layout=RowLayout.WINDOWS,
        # Off is the default. One press moves it and asks nothing (DEC-169), so the label says
        # what is read, who is called, and that nobody promised the answer.
        switch=LimitsSourceSpec(
            title="OpenCode Go limits",
            row="OpenCode Go",
            labels={
                "off": "off",
                "on": (
                    "on (reads your stored OpenCode Go key, calls opencode.ai, "
                    "which does not document this call and may stop answering)"
                ),
            },
            short={"off": "off", "on": "on"},
            cycle=("off", "on"),
            config_key=str(ACCOUNT),
            default="off",
            report={
                "off": "off",
                "on": "on (reads your stored OpenCode Go key and calls opencode.ai)",
            },
        ),
        entry_names=ENTRY_NAMES,
        reader=OpenCodeGoReader,
    )
