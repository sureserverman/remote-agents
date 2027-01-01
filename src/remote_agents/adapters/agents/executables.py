"""Where an agent's executable is found: the one rule a launch and every probe of it share.

In order: `~/.local/bin/<name>`, then each nvm Node's `bin/<name>` in sorted order, then the
service's PATH. A probe that asks a program what it is (`cursor-agent --version`) must ask
the program a launch would run, or its answer describes another file (Stage 4 review,
2026-12-08: the Grok probes used PATH alone while launches prefer `~/.local/bin`).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def resolve_profile_executable(
    executable: str, home: Path, *, path: str | None = None
) -> Path | None:
    """The file a launch of `executable` runs for the owner at `home`, or None.

    `path` is another process's PATH to ask with; None asks with this one's."""
    for candidate in (
        home / ".local" / "bin" / executable,
        *sorted((home / ".nvm" / "versions" / "node").glob(f"*/bin/{executable}")),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    resolved = shutil.which(executable, path=path)
    return Path(resolved) if resolved is not None else None
