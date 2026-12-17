"""Drain the hook identity format that pre-0.84 OpenCode installations cannot read."""

import fcntl
import os
import re
from pathlib import Path

from remote_agents.adapters.agents.hook_identity import (
    inspect_roster,
    publishing_rosters,
    roster_path,
)
from remote_agents.adapters.agents.opencode.server import RECORDS_DIRECTORY
from remote_agents.ports.private_directory import open_private_directory


def prepare_opencode_downgrade(spool: Path) -> None:
    """Retire only a verified empty roster, holding both writers out of the migration."""
    if spool.name != "activity" or spool.resolve() != spool.absolute():
        raise ValueError("Expected the real activity directory under the service state directory.")
    roster = roster_path(spool, "opencode")
    engines = spool.parent / RECORDS_DIRECTORY
    try:
        if not spool.exists() and not engines.exists() and not engines.is_symlink():
            return
        if not spool.is_dir() or roster.parent.is_symlink():
            raise ValueError("Cannot verify the OpenCode activity directory.")
        with publishing_rosters(spool, retiring=True):
            if open_private_directory(engines) is None:
                raise ValueError("Cannot verify the OpenCode engine directory.")
            lock = os.open(engines / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if any(
                    path.is_symlink()
                    or not path.is_file()
                    or (
                        path.name != ".lock"
                        and re.fullmatch(r"[0-9a-f]{32}\.(lock|log)", path.name) is None
                    )
                    for path in engines.iterdir()
                ):
                    raise ValueError(
                        "Drain owned OpenCode engines with the candidate before rollback."
                    )
                entries = inspect_roster(roster)
                if entries is None:
                    return
                if entries != ():
                    raise ValueError(
                        "The OpenCode roster must be trusted and empty before rollback."
                    )
                roster.unlink()
            finally:
                os.close(lock)
    except BlockingIOError as exc:
        raise ValueError(
            "Stop the service and finish OpenCode operations before rollback."
        ) from exc
    except OSError as exc:
        raise ValueError("Cannot safely prepare the OpenCode state for rollback.") from exc
