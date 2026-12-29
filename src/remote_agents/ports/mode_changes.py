"""Which sessions' panes are in the middle of a permission change, and between which modes.

Claude and Grok change mode one `Shift+Tab` at a time, and the way there can pass a mode that
asks nothing. While that lasts nothing may be typed into the pane by anyone, in any process; and
a change that stopped partway must be stepped back even after the service restarted. So the hold
is stored, from before the first key until the final mode was read back and recorded.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import PermissionPreset, stricter

#: What a session can be stepped to in its pane; Full access is a launch choice (DEC-133).
_STEPPED_TO = (PermissionPreset.ASK, PermissionPreset.APPROVE_FOR_ME)


@dataclass(frozen=True, slots=True)
class ModeChange:
    """One change under way. None is a mode that no choice names, or one that cannot be read."""

    earlier: PermissionPreset | None
    requested: PermissionPreset | None

    @property
    def back(self) -> PermissionPreset:
        """Where a change that stopped halfway ends: the stricter of its two modes."""
        if self.earlier is None or self.requested is None:
            return PermissionPreset.ASK
        back = stricter(self.earlier, self.requested)
        return back if back in _STEPPED_TO else PermissionPreset.ASK


class ModeChanges(Protocol):
    """The holds, one per session. None of these raises."""

    def held(self, session_id: SessionId) -> bool:
        """Whether this session's mode is being changed. True on any doubt."""
        ...

    def read(self, session_id: SessionId) -> ModeChange | None:
        """The change that is held, or None when none is."""
        ...

    def begin(self, session_id: SessionId, change: ModeChange) -> bool:
        """Hold the session before the first key. One already held is left as it is. False when
        it could not be stored: then no key may be pressed."""
        ...

    def replace(self, session_id: SessionId, change: ModeChange) -> bool:
        """Hold the session for `change`, whatever was held before. False when not stored."""
        ...

    def end(self, session_id: SessionId) -> bool:
        """Let the session go. False when it is still held."""
        ...

    def sessions(self) -> tuple[SessionId, ...]:
        """Every session that is held."""
        ...
