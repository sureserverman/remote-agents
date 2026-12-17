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
from remote_agents.adapters.agents.opencode.shared import BINDINGS_DIRECTORY
from remote_agents.ports.private_directory import open_private_directory


def prepare_opencode_downgrade(spool: Path) -> None:
    """Retire only a verified empty roster, holding both writers out of the migration."""
    if spool.name != "activity" or spool.resolve() != spool.absolute():
        raise ValueError("Expected the real activity directory under the service state directory.")
    roster = roster_path(spool, "opencode")
    engines = spool.parent / RECORDS_DIRECTORY
    bindings = spool.parent / BINDINGS_DIRECTORY
    try:
        if not any(map(os.path.lexists, (spool, engines, bindings))):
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
                locks = _drained_bindings(bindings)
                entries = inspect_roster(roster)
                if entries is not None:
                    if entries != ():
                        raise ValueError(
                            "The OpenCode roster must be trusted and empty before rollback."
                        )
                    roster.unlink()
                if locks is not None:
                    for path in locks:
                        path.unlink()
                    bindings.rmdir()
            finally:
                os.close(lock)
    except BlockingIOError as exc:
        raise ValueError(
            "Stop the service and finish OpenCode operations before rollback."
        ) from exc
    except OSError as exc:
        raise ValueError("Cannot safely prepare the OpenCode state for rollback.") from exc


def _drained_bindings(directory: Path) -> list[Path] | None:
    """The lock files of a bindings folder that holds nothing else, or None when there is none.

    The older build knows nothing of a binding. It would open a second engine on a conversation
    the shared service still runs, so one that is left, whole or half-written, refuses.
    """
    if not os.path.lexists(directory):
        return None
    if open_private_directory(directory) is None:
        raise ValueError("Cannot verify the OpenCode bindings directory.")
    paths = list(directory.iterdir())
    if any(
        path.is_symlink()
        or not path.is_file()
        or re.fullmatch(r"([0-9a-f]{32})?\.lock", path.name) is None
        for path in paths
    ):
        raise ValueError(
            "End the OpenCode sessions on the shared service with the candidate before rollback."
        )
    return paths
