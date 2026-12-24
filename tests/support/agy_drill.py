"""The care every Antigravity drill takes: the owner's settings go back, and the quota is read.

A throwaway home cannot be used: it opens on pages whose terms only the owner can accept
(`docs/acceptance-agy-screens.md` § Signed out). So a drill runs in the owner's own home, where
trusting a folder writes the owner's `settings.json`.

Files under the temp folder are written without a card, so a drill that expects one sets `TMPDIR`
to another folder (`docs/acceptance-agy-permissions.md`).
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SETTINGS = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
#: One place for every checkout, because they all share the one settings file.
KEPT = Path.home() / ".local" / "state" / "remote-agents-agy-drill"
LEAST_LEFT = 0.2


class SettingsNotRestored(Exception):
    """The owner's settings hold a change the drill did not make, so they were left alone."""


class DrillRunning(Exception):
    """Another drill is using the owner's settings now."""


class QuotaLow(Exception):
    """Too little is left of a limit, or it could not be read."""


@contextmanager
def restored_settings(root: Path) -> Iterator[None]:
    """Give the owner's settings back as they were. The drill may trust folders under `root`.

    One drill at a time on the host. `running` holds the root of one that has not given them back;
    the next drill does that for it.
    """
    settings, saved, running = SETTINGS.resolve(), KEPT / "settings.json", KEPT / "running"
    KEPT.mkdir(parents=True, exist_ok=True)
    KEPT.chmod(0o700)
    with (KEPT / "lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise DrillRunning("another Antigravity drill holds the owner's settings") from error
        if running.exists():
            _restore(settings, saved, Path(running.read_text()), running)
        shutil.copy2(settings, saved)
        running.write_text(str(root.resolve()))
        try:
            yield
        finally:
            _restore(settings, saved, root.resolve(), running)


def settings_unchanged() -> bool:
    """Whether the owner's settings are what the last drill found; true when none has run."""
    saved = KEPT / "settings.json"
    return not saved.exists() or SETTINGS.read_bytes() == saved.read_bytes()


def quota_left() -> float:
    """`share_left`, for a check that spends real turns: `QuotaLow` under a fifth."""
    left = share_left()
    if left < LEAST_LEFT:
        raise QuotaLow(f"{left:.0%} is left of a limit")
    return left


def share_left() -> float:
    """The share left of the lowest limit, from the owner's login. Asking spends nothing.

    The answer's shape is in `docs/acceptance-agy-files.md` § Usage rows.
    """
    try:
        with tempfile.TemporaryDirectory() as folder:
            ran = subprocess.run(
                ["agy", "usage", "--json"],
                cwd=folder,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=40,
            )
        groups = json.loads(ran.stdout)["command"]["data"]["groups"]
        return min(float(row["remaining_fraction"]) for group in groups for row in group["buckets"])
    except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError) as error:
        raise QuotaLow("the limits could not be read") from error


def _restore(settings: Path, saved: Path, root: Path, running: Path) -> None:
    if settings.read_bytes() != saved.read_bytes():
        if _without_trust_under(root, settings) != _without_trust_under(root, saved):
            raise SettingsNotRestored(
                f"{settings} was changed during a drill, so it was left alone. The copy from "
                f"before is {saved}. Take out any folder under {root}, then delete {running}"
            )
        handle, new = tempfile.mkstemp(dir=settings.parent)
        os.close(handle)
        shutil.copy2(saved, new)
        os.replace(new, settings)
    running.unlink()


def _without_trust_under(root: Path, settings: Path) -> object:
    held = json.loads(settings.read_text())
    trusted = held.pop("trustedWorkspaces", None) or []
    return held, [each for each in trusted if not Path(each).is_relative_to(root)]
