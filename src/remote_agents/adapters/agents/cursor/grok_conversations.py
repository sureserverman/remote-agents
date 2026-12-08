"""Whether Grok Build still holds a conversation for a folder: the check before an exact resume.

Measured on Grok 2.0.13 on 2026-12-08 (sandboxed home, private tmux, no prompt sent):

- `--session-id <uuid>` writes `~/.grok/agent-host/sessions/<uuid>/meta.json` before any
  turn, with `sessionId` and `workspacePaths` (the folder it was started in).
- `--resume <uuid>` reopens that conversation **in its own recorded folder**, whatever folder
  it is started from, and warns when another window has it open.
- An unknown id, or any text (resume also takes a title), opens Grok's "Resume session"
  picker in the pane rather than failing. A nudge typed after the resume would land in its
  search box.

So a restart resume of a managed Grok session (Task 4.2) goes ahead only when all three hold:
the `cursor-agent` alias runs Grok now, the id is a lower-case UUID, and Grok's own record of
that id names the folder the session is resumed in. Anything else -- a legacy alias, a
missing or unreadable record, a record that names another folder or another id, a linked
file -- is "not held", and the session is skipped with nothing launched.

The record is opened without following a final link, as a regular file, bounded, and only
its two fields are read. Nothing is written.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Callable
from pathlib import Path

from remote_agents.adapters.agents.cursor.grok_usage import _GROK_VERSION, _locate, _run

#: Grok's session ids as it writes them (`uuid4`, lower case). Never a title, never a flag.
_SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

_SESSIONS = Path(".grok") / "agent-host" / "sessions"

#: The measured record is a few hundred bytes.
_MAX_RECORD_BYTES = 64 * 1024

_VERSION_SECONDS = 2.0


class GrokConversations:
    """Grok's own record of its sessions under `home`, read for one question at a time."""

    def __init__(
        self, home: Path | None = None, *, alias_is_grok: Callable[[], bool] | None = None
    ):
        self._home = home if home is not None else Path.home()
        self._alias_is_grok = alias_is_grok

    def alias_is_grok(self) -> bool:
        """Whether `cursor-agent` on the service's PATH says it is Grok, right now."""
        if self._alias_is_grok is not None:
            return self._alias_is_grok()
        try:
            program = _locate()
            if program is None:
                return False
            code, out, _ = _run(
                (program, "--version"),
                _VERSION_SECONDS,
                {"HOME": str(self._home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            )
        except Exception:  # noqa: BLE001 -- a program that cannot say what it is, is not Grok
            return False
        lines = out.decode("utf-8", "replace").splitlines()
        return code == 0 and bool(lines) and bool(_GROK_VERSION.match(lines[0].strip()))

    def holds(self, conversation_id: str, folder: Path) -> bool:
        """Whether Grok would reopen `conversation_id` in `folder` (module docstring)."""
        if not isinstance(conversation_id, str) or not _SESSION_ID.fullmatch(conversation_id):
            return False
        if not self.alias_is_grok():
            return False
        record = _read_record(self._home / _SESSIONS / conversation_id / "meta.json")
        if not isinstance(record, dict) or record.get("sessionId") != conversation_id:
            return False
        paths = record.get("workspacePaths")
        if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
            return False
        try:
            wanted = folder.resolve()
            return any(Path(path).resolve() == wanted for path in paths)
        except (OSError, RuntimeError, ValueError):
            return False


def _read_record(path: Path) -> object:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None
        data = os.read(descriptor, _MAX_RECORD_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(descriptor)
    if len(data) > _MAX_RECORD_BYTES:
        return None
    try:
        return json.loads(data)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
