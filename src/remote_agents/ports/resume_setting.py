"""Whether a limit-stopped session is sent the resume nudge after its limit lifts, as a switch.

`ports/limits_source.py`'s shape with a bool: a stored intention in this project's own
`config.toml` (`limits.resume_after_limit`), read afresh and written through the one
`[limits]` writer (DEC-088). On by default -- the owner asked for the nudge unless they
switch it off.

`read` answers the default for a file that is absent or holds a non-bool, and raises for one that
cannot be read: the Settings rows draw it, and say so instead of stating a value. The service does
not read the switch through this port -- it reads the file itself with
`read_resume_after_limit(when_unsure= False)`, so a half-edited file is off to the service. A
failed `write` is one log line, and the read-back is what reports it.
"""

from __future__ import annotations

from typing import Protocol


class ResumeSettingPort(Protocol):
    """What the stored resume switch can be asked."""

    async def read(self) -> bool:
        """The switch as the file states it now, or on where it states none."""
        ...

    async def write(self, value: bool) -> None:
        """Record the owner's choice. Never raises; the read-back reports a refused write."""
        ...
