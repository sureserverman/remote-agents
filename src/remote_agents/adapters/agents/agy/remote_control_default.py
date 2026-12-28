"""Whether a new Antigravity session starts connected: declared here, kept in `config.toml`.

Antigravity has no setting for it. `--remote-control` connects the one session it is given to and
leaves its `settings.json` as it was (`docs/acceptance-agy-remote-control.md` § Launch connected),
so the choice is this project's to keep, and there is no "as the agent decides" beside on and off.
The composition root builds the port over the file, since an adapter may not import
`remote_agents.config`.
"""

from __future__ import annotations

from types import MappingProxyType

from remote_agents.domain.remote_control import RemoteControlDefault
from remote_agents.ports.provider_descriptor import RemoteControlDefaultSpec

REMOTE_CONTROL_DEFAULT = RemoteControlDefaultSpec(
    title="Antigravity sessions start connected",
    row="Antigravity · new sessions",
    config_key="agy_start_connected",
    states=(RemoteControlDefault.ON, RemoteControlDefault.OFF),
    cautions=MappingProxyType(
        {
            RemoteControlDefault.ON: (
                "Whoever is signed in to your Google account can then use each session that is "
                "started or resumed here, from Antigravity's app or website, until it ends."
            ),
            RemoteControlDefault.OFF: (
                "New and resumed sessions then start without it. Sessions that were started "
                "connected stay reachable until they end."
            ),
        }
    ),
    holds_for=(
        "It holds for sessions started or resumed from now on. "
        "Those that are running do not change."
    ),
)
