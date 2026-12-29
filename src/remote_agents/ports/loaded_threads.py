"""What a provider's shared server says about the threads it has loaded.

A sign that a conversation exists, and never whose it is: a pane's own thread and one the owner
started by hand in the same folder read the same (`docs/acceptance-codex-rebinding.md`).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True)
class LoadedThread:
    folder: Path
    parent: str | None = None
    """The thread that spawned this one: a sub-agent's or a reviewer's, never a pane's own."""
    in_a_terminal: bool = True
    """Whether a pane may be showing it. False for one the agent opened for its own use, such as
    to title a conversation. One started from the phone counts: only the panes can deny it."""


class LoadedThreads(Protocol):
    """Both raise when the server could not be read."""

    async def loaded_threads(self) -> frozenset[str]: ...

    async def thread_about(self, thread_id: str) -> LoadedThread: ...
