"""OpenCode's limits switch, as both Settings screens draw it (ARCH-10, DEC-122).

The words are this vertical's: the provider whose account would be read is the one that knows
what turning the read on costs. The value lives in the operator's `config.toml`
(`limits.opencode_limits_source`), read and written by the port the composition root wires;
`usage.py` reads the same switch on every account read.
"""

from __future__ import annotations

from remote_agents.ports.provider_descriptor import LimitsSourceSpec

#: The switch value that turns the read on; every other value is off.
USAGE_API = "usage-api"

#: Named for the provider like its siblings. Off is the default; the on label names both
#: consequences. Turning it on asks first: the question names the unqualified state, then the
#: local service read and the provider call that service would make, because neither is
#: visible after the press.
LIMITS_SOURCE = LimitsSourceSpec(
    title="OpenCode limits",
    labels={
        "off": "off",
        USAGE_API: "on (unqualified: no measured sample; limits stay withheld)",
    },
    cycle=("off", USAGE_API),
    config_key="opencode_limits_source",
    default="off",
    confirm_value=USAGE_API,
    confirm_question=(
        "Turn on OpenCode limits?\n"
        "The OpenCode metered shape has no authorized measured sample yet, so readings remain "
        "unqualified and are withheld from normal decisions. Once qualified, this service would "
        "ask the running OpenCode shared service for your OpenCode Go allowance and Console "
        "budgets, at most once a minute from each surface. That OpenCode service uses the Console "
        "workspace login it already holds and contacts opencode.ai. This service never reads or "
        "copies that login, never starts the shared service, and changes no OpenCode setting. "
        "Nothing is read or sent while this is off."
    ),
    confirm_label="Yes, turn on OpenCode limits",
)
