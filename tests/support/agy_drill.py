"""The care every Antigravity drill takes: the owner's settings go back, and the quota is read.

A throwaway home cannot be used: Antigravity takes its login from the system keyring, and with that
out of reach it stops at a sign-in page (`docs/acceptance-agy-screens.md`). So a drill runs in the
owner's own home, where trusting a folder writes the owner's `settings.json`.

Files under the temp folder are written without a card, so a drill that expects one sets `TMPDIR`
to another folder (`docs/acceptance-agy-permissions.md`).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SETTINGS = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
#: Outside any test's own folder: a gate compares with it from another process.
KEPT = Path(__file__).resolve().parents[2] / ".claude" / "agy-drill"
LEAST_LEFT = 0.2


class SettingsNotRestored(Exception):
    """The owner's settings hold a change the drill did not make, so they were left alone."""


class QuotaLow(Exception):
    """Too little is left of a limit, or it could not be read."""


@contextmanager
def restored_settings(root: Path) -> Iterator[None]:
    """Give the owner's settings back as they were. The drill may trust folders under `root`."""
    settings, saved, running = SETTINGS, KEPT / "settings.json", KEPT / "running"
    KEPT.mkdir(parents=True, exist_ok=True)
    KEPT.chmod(0o700)
    if running.exists():
        _restore(settings, saved, Path(running.read_text()))
    shutil.copy2(settings, saved)
    running.write_text(str(root))
    try:
        yield
    finally:
        _restore(settings, saved, root)
        running.unlink()


def settings_unchanged() -> bool:
    """Whether the owner's settings are what the last drill found; true when none has run."""
    saved = KEPT / "settings.json"
    return not saved.exists() or SETTINGS.read_bytes() == saved.read_bytes()


def quota_left() -> float:
    """The share left of the lowest limit, from the owner's login; `QuotaLow` under a fifth.

    The answer's shape is in `docs/acceptance-agy-files.md` § Usage rows.
    """
    with tempfile.TemporaryDirectory() as folder:
        ran = subprocess.run(
            ["agy", "usage", "--json"],
            cwd=folder,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=40,
        )
    try:
        groups = json.loads(ran.stdout)["command"]["data"]["groups"]
        left = min(float(row["remaining_fraction"]) for group in groups for row in group["buckets"])
    except (KeyError, TypeError, ValueError) as error:
        raise QuotaLow("the limits could not be read") from error
    if left < LEAST_LEFT:
        raise QuotaLow(f"{left:.0%} is left of a limit")
    return left


def _restore(settings: Path, saved: Path, root: Path) -> None:
    if settings.read_bytes() == saved.read_bytes():
        return
    if _without_trust_under(root, settings) != json.loads(saved.read_text()):
        raise SettingsNotRestored(f"{settings} was changed; the copy from before is {saved}")
    handle, new = tempfile.mkstemp(dir=settings.parent)
    os.close(handle)
    shutil.copy2(saved, new)
    os.replace(new, settings)


def _without_trust_under(root: Path, settings: Path) -> object:
    held = json.loads(settings.read_text())
    trusted = held.get("trustedWorkspaces", [])
    held["trustedWorkspaces"] = [each for each in trusted if not Path(each).is_relative_to(root)]
    return held
