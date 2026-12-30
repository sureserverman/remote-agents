"""The folder a session's messages are handed over in, for an agent that takes them from files.

One private folder per session, `<directory>/<session id>/`. `adapters/tmux` makes it before the
pane starts and names it to the pane (`MESSAGE_INBOX_VARIABLE`). The agent's route writes a message
into it, and the code this project put in the agent takes it out. The two sides may not import each
other, so what both need of the folder is here.

Whoever can write into it speaks as the owner, so it is 0700, and a link in its place or above it is
never followed.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import time
from collections.abc import Collection, Iterator
from pathlib import Path

from remote_agents.domain.models import SessionId
from remote_agents.ports.private_directory import open_private_directory

_STARTING_SECONDS = 120.0
"""How new an inbox may be that belongs to no live session: a launch makes it before its pane."""


class MessageInboxes:
    """Every session's inbox under one directory."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def folder(self, session_id: SessionId) -> Path:
        return self.directory / str(session_id)

    def make(self, session_id: SessionId) -> Path | None:
        """An empty inbox for a pane about to start, or None when none can be made safely."""
        if open_private_directory(self.directory) is None:
            return None
        self.remove(session_id)
        return open_private_directory(self.folder(session_id))

    def remove(self, session_id: SessionId) -> None:
        if not self.directory.is_symlink():
            _remove(self.folder(session_id))

    def sweep(self, live: Collection[SessionId]) -> None:
        """Remove the inboxes of sessions that are gone, however they ended."""
        kept = {str(session_id) for session_id in live}
        with contextlib.suppress(OSError):
            if self.directory.is_symlink():
                return
            for folder in list(self.directory.iterdir()):
                new = time.time() - folder.lstat().st_mtime < _STARTING_SECONDS
                if folder.name not in kept and not new:
                    _remove(folder)

    @contextlib.contextmanager
    def opened(self, session_id: SessionId) -> Iterator[int | None]:
        """The session's inbox as a descriptor, or None for one that is missing or not private.

        Files are then named from the descriptor, so what is put in the folder's place meanwhile
        is never written to.
        """
        above = inbox = -1
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            try:
                above = os.open(self.directory, flags)
                inbox = os.open(str(session_id), flags, dir_fd=above)
                about = os.fstat(inbox)
                private = about.st_uid == os.getuid() and stat.S_IMODE(about.st_mode) == 0o700
            except OSError:
                private = False
            yield inbox if private else None
        finally:
            for descriptor in (above, inbox):
                if descriptor >= 0:
                    os.close(descriptor)


def _remove(folder: Path) -> None:
    with contextlib.suppress(OSError):
        if folder.is_symlink() or not folder.is_dir():
            folder.unlink()
        else:
            shutil.rmtree(folder)
