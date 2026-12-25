"""Whether a new Antigravity session starts connected: declared here, kept in `config.toml`.

Antigravity has no setting for it. `--remote-control` connects the one session it is given to and
leaves its `settings.json` as it was (`docs/acceptance-agy-remote-control.md` § Launch connected),
so the choice is this project's to keep, and there is no "as the agent decides" beside on and off.
The composition root builds the port over the file, since an adapter may not import
`remote_agents.config`.
"""

from __future__ import annotations

from remote_agents.domain.remote_control import RemoteControlDefault
from remote_agents.ports.provider_descriptor import RemoteControlDefaultSpec

REMOTE_CONTROL_DEFAULT = RemoteControlDefaultSpec(
    title="Antigravity sessions start connected",
    config_key="agy_start_connected",
    states=(RemoteControlDefault.ON, RemoteControlDefault.OFF),
)
