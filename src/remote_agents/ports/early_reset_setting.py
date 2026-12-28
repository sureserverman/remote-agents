"""Whether an early limits reset is told, and for how long, as a stored choice.

`ports/restart_resume_setting.py`'s shape: a stored intention in this project's own
`config.toml` (`limits.early_reset_notice`), read afresh and written through the one config
writer (DEC-088). One of `off`, `1h`, `6h`; `1h` by default.

A read answers the default for a file that is absent, and raises for one that cannot be read, so
that no Settings row states a value nobody read. The watch takes that for the default. A failed
`write` is one log line, and the read-back is what reports it, but over a file
that cannot be read, where it raises.
"""

from __future__ import annotations

from typing import Protocol


class EarlyResetSettingPort(Protocol):
    """What the stored early-reset notice choice can be asked."""

    async def read(self) -> str:
        """The choice as the file states it now. Raises where the file cannot be read."""
        ...

    async def write(self, value: str) -> None:
        """Record the owner's choice. The read-back reports a refused write.

        It raises only where the file cannot be read: the read-back would then state the default
        for what the file holds."""
        ...
