"""OpenCode's limits switch, as both Settings screens draw it (ARCH-10, DEC-122).

The words are this vertical's: the provider whose account would be read is the one that knows
what turning the read on costs. The value lives in the operator's `config.toml`
(`limits.opencode_limits_source`), read and written by the port the composition root wires;
`usage.py` reads the same switch on every account read.
"""

from __future__ import annotations

from remote_agents.adapters.agents.opencode.ollama_usage import OLLAMA_CLOUD_DESCRIPTION
from remote_agents.adapters.agents.opencode.usage import (
    OLLAMA_CLOUD,
    USAGE_API,
    USAGE_API_DESCRIPTION,
)
from remote_agents.ports.provider_descriptor import LimitsSourceSpec

#: Named for the provider like its siblings. Off is the default. One press moves it and asks
#: nothing (DEC-169), so each reading value's label carries what it reads and where it calls:
#: the local service read, the call that service makes, and that its readings stay withheld
#: while unqualified; or the Ollama key OpenCode stores and ollama.com (DEC-170).
LIMITS_SOURCE = LimitsSourceSpec(
    title="OpenCode limits",
    row="OpenCode",
    labels={
        "off": "off",
        USAGE_API: (
            "on (reads the OpenCode service, which calls opencode.ai; unqualified, so withheld)"
        ),
        OLLAMA_CLOUD: "Ollama Cloud (reads the Ollama key OpenCode stores, calls ollama.com)",
    },
    short={"off": "off", USAGE_API: "OpenCode service", OLLAMA_CLOUD: "Ollama Cloud"},
    cycle=("off", USAGE_API, OLLAMA_CLOUD),
    config_key="opencode_limits_source",
    default="off",
    report={
        "off": "off",
        USAGE_API: USAGE_API_DESCRIPTION,
        OLLAMA_CLOUD: OLLAMA_CLOUD_DESCRIPTION,
    },
)
