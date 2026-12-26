"""Ollama Cloud's account: its switch, the entry its key is stored under, and its reader.

A value of OpenCode's limits switch until 0.98.0 (DEC-170), an account of its own since, because
the plan is spent from more than one agent (DEC-200).
"""

from __future__ import annotations

from remote_agents.adapters.accounts.ollama_cloud.reader import (
    ACCOUNT,
    ENTRY_NAMES,
    NAME,
    OllamaCloudReader,
)
from remote_agents.ports.limit_account import AccountDescriptor, RowLayout
from remote_agents.ports.provider_descriptor import LimitsSourceSpec

__all__ = ["ACCOUNT", "OllamaCloudReader", "descriptor"]


def descriptor() -> AccountDescriptor:
    return AccountDescriptor(
        id=ACCOUNT,
        name=NAME,
        layout=RowLayout.WINDOWS,
        # Off is the default. One press moves it and asks nothing (DEC-169), so the label says
        # what is read and who is called.
        switch=LimitsSourceSpec(
            title="Ollama Cloud limits",
            row="Ollama Cloud",
            labels={
                "off": "off",
                "on": "on (reads your stored Ollama Cloud key, calls ollama.com)",
            },
            short={"off": "off", "on": "on"},
            cycle=("off", "on"),
            config_key=str(ACCOUNT),
            default="off",
            report={
                "off": "off",
                "on": (
                    "on (reads the ollama-cloud key in an agent's login store and calls ollama.com)"
                ),
            },
        ),
        entry_names=ENTRY_NAMES,
        reader=OllamaCloudReader,
    )
