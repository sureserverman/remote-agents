"""Whether Grok Build still holds a conversation for a folder: the check before an exact resume.

Measured on Grok 2.0.13 on 2026-12-08 (sandboxed home, private tmux, no prompt sent):

- `--session-id <uuid>` writes `~/.grok/agent-host/sessions/<uuid>/meta.json` before any
  turn, with `sessionId` and `workspacePaths` (the folder it was started in).
- `--resume <uuid>` reopens that conversation **in its own recorded folder**, whatever folder
  it is started from, and warns when another window has it open.
- An unknown id, or any text (resume also takes a title), opens Grok's "Resume session"
  picker in the pane rather than failing. A nudge typed after the resume would land in its
  search box.

Measured again at the Stage 4 gate (`proof/.../stage-4/drill_mark.py`): a plain launch, with
no `--session-id`, records through the native hook a conversation mark equal to the directory
name of Grok's one session record, and `--resume <mark>` reopens it in that folder, no picker.

So a restart resume of a managed Grok session (Task 4.2) goes ahead only when all three hold:
the `cursor-agent` alias runs Grok now, the id is a lower-case UUID, and Grok's own record of
that id names exactly one folder, absolute, and it is the folder the session is resumed in. A
record naming several folders is not held: only a one-folder record was measured, and Grok
would reopen it in a folder of its choosing.

The alias is the file a launch would run (`resolve_profile_executable`), asked at most every
`_ALIAS_MEMO_SECONDS`. The answer is for that moment: an alias switched between the check and
the launch is not seen. The worst case is the legacy CLI given `--resume <uuid>`, which shows
its own error or picker in the pane; nothing is resumed into another folder.

Anything else -- a legacy alias, a missing or unreadable record, a record that names another
folder, several folders, a relative one or another id, a linked file -- is "not held", and
the session is skipped with nothing launched.

The record is opened without following a final link, as a regular file, bounded, and only
its two fields are read. Nothing is written.
"""

from __future__ import annotations

import json
import os
import re
import stat
import threading
import time
from collections.abc import Callable
from pathlib import Path

from remote_agents.adapters.agents.cursor.grok_usage import _GROK_VERSION, _locate, _run

#: Grok's session ids as it writes them (`uuid4`, lower case). Never a title, never a flag.
_SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

_SESSIONS = Path(".grok") / "agent-host" / "sessions"

#: The measured record is a few hundred bytes.
_MAX_RECORD_BYTES = 64 * 1024

_VERSION_SECONDS = 2.0

#: A capability read (the Telegram launch menu, doctor, the restart snapshot) asks the alias;
#: a switch is rare, and each ask may take up to `_VERSION_SECONDS`.
_ALIAS_MEMO_SECONDS = 30.0


class GrokConversations:
    """Grok's own record of its sessions under `home`, read for one question at a time."""

    def __init__(
        self, home: Path | None = None, *, alias_is_grok: Callable[[], bool] | None = None
    ):
        self._home = home if home is not None else Path.home()
        self._alias_is_grok = alias_is_grok
        self._known: tuple[float, bool] | None = None
        self._lock = threading.Lock()

    def alias_is_grok(self) -> bool:
        """Whether the `cursor-agent` a launch would run says it is Grok, as of the last
        `_ALIAS_MEMO_SECONDS`."""
        if self._alias_is_grok is not None:
            return self._alias_is_grok()
        with self._lock:
            known = self._known
        if known is not None and 0 <= time.monotonic() - known[0] < _ALIAS_MEMO_SECONDS:
            return known[1]
        answer = self._ask_alias()
        with self._lock:
            self._known = (time.monotonic(), answer)
        return answer

    def _ask_alias(self) -> bool:
        try:
            program = _locate(self._home)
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
        if not isinstance(paths, list) or len(paths) != 1 or not isinstance(paths[0], str):
            return False
        recorded = Path(paths[0])
        if not recorded.is_absolute():
            return False
        try:
            return recorded.resolve() == folder.resolve()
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
