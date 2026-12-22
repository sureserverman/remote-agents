"""Grok Build's hook configuration: which file, which events, which shape — the machinery lives in
`adapters.agents.hook_settings` and asks this value (DEC-067).

Releases before 0.89.0 also drove the older Cursor program and wrote a `stop` entry into its
`~/.cursor/hooks.json`, directly under the event rather than inside a group. That file is on the
provider's retired list, so installing or removing Grok's hooks takes the entry out (DEC-051).
"""

from __future__ import annotations

from pathlib import Path

from remote_agents.adapters.agents.hook_settings import _HookProvider

_LEGACY_CURSOR = _HookProvider(
    "cursor", Path(".cursor/hooks.json"), (), retired_events=("stop",), flat=True
)

# The unified CLI scans individual JSON files, so the file is this installer's alone. The events
# are the ones `grok_hooks.HOOK_LICENCE` reads: a session starts; a turn starts, ends, fails or is
# cancelled; and Grok wants the owner.
GROK_PROVIDER = _HookProvider(
    "grok",
    Path(".grok/hooks/remote-agents.json"),
    ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "StopCancelled", "Notification"),
    root_variable="GROK_HOME",
    dedicated_file=True,
    retired_files=(_LEGACY_CURSOR,),
)
