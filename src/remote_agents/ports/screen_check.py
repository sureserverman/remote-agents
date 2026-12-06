"""How to start one agent with no login, so a new version's screens can be checked.

An agent update can change its screen so that no pattern reads it, and then every message to
it is refused (Codex 0.174, 2026-12-04). The screen check starts the installed agent in a
throwaway home, types a draft key by key and reads the screen back, without pressing Enter: no
turn runs and no quota is spent. A `ScreenCheck` is what one agent needs for that, declared in
its own vertical (DEC-070); the running is `adapters/tmux/screen_check.py`'s.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

_NOTHING: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class ScreenCheck:
    """What one agent needs to reach its composer in a throwaway home with no login.

    The literal `{home}` and `{project}` in a file's contents, an environment value or an
    argument are replaced with the throwaway home and project folder -- replaced, not
    `str.format`ted, so a JSON file's own braces need no escaping. Nothing here may name a path
    outside them: a recipe that reached the owner's own home could read or overwrite a real
    login.
    A descriptor declaring `None` says the agent cannot reach its composer without a login,
    so its screens are never checked (Cursor, OD-1).
    """

    files: Mapping[str, str] = field(default_factory=lambda: _NOTHING)
    """Files to write before the start: a path relative to the home, and its contents."""
    environment: Mapping[str, str] = field(default_factory=lambda: _NOTHING)
    """Environment variables set beside the home and XDG folders the check always sets."""
    arguments: tuple[str, ...] = ()
    """Arguments after the agent's executable."""
    shell: bool = False
    """Whether to check shell mode too: `!` and a pasted line read back as a shell command."""
