"""Task 5.1: back up what a cutover could change, restore it elsewhere, and compare.

Usage: python3 backup_restore.py <scratch dir>

Backed up (read-only on the source): both SQLite databases through the online backup API, the
user-owned hook files, the alias targets and the `cursor` shim. Restored into <scratch>/restored
and compared: integrity, per-table row counts, file hashes, link targets. Then the restored
database is opened by the installed release and by this candidate, each listing its sessions.
Prints names, counts and short hashes only: no row content, no hook command lines.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

HOME = Path.home()
STATE = HOME / ".local" / "state" / "remote-agents"
DATABASES = ("sessions.sqlite3", "ui.sqlite3")
HOOKS = (
    ".cursor/hooks.json",
    ".claude/settings.json",
    ".codex/hooks.json",
    ".config/opencode/plugin/remote-agents.js",
)
ALIASES = (".local/bin/agent", ".local/bin/cursor-agent", ".local/bin/grok")
SHIM = ".local/bin/cursor"
INSTALLED_PYTHON = HOME / ".local/share/uv/tools/remote-agents/bin/python"
CANDIDATE_PYTHON = Path(__file__).resolve().parents[3] / ".venv/bin/python"


def short(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def counts(path: Path) -> dict[str, int]:
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        assert db.execute("pragma integrity_check").fetchone()[0] == "ok", path
        tables = [r[0] for r in db.execute("select name from sqlite_master where type='table'")]
        return {t: db.execute(f'select count(*) from "{t}"').fetchone()[0] for t in sorted(tables)}


def main() -> int:
    scratch = Path(sys.argv[1]).resolve()
    backup = scratch / "backup"
    restored = scratch / "restored"
    for folder in (backup, restored):
        folder.mkdir(parents=True, exist_ok=False)
    os.chmod(scratch, 0o700)

    manifest: dict[str, object] = {}
    for name in DATABASES:
        source = sqlite3.connect(f"file:{STATE / name}?mode=ro", uri=True)
        target = sqlite3.connect(backup / name)
        source.backup(target)
        target.close()
        source.close()
        manifest[name] = counts(backup / name)
    for relative in HOOKS + (SHIM,):
        src = HOME / relative
        if src.is_file():
            dst = backup / "files" / relative
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            manifest[relative] = short(dst)
        else:
            manifest[relative] = "absent"
    for relative in ALIASES:
        link = HOME / relative
        manifest[relative] = os.readlink(link) if link.is_symlink() else "absent"
    (backup / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    # Restore into a home of its own, as a rollback would into the owner's.
    for name in DATABASES:
        source = sqlite3.connect(backup / name)
        target = sqlite3.connect(restored / name)
        source.backup(target)
        target.close()
        source.close()
    restored_files = restored / "files"
    shutil.copytree(backup / "files", restored_files)
    for relative in ALIASES:
        target = manifest[relative]
        if target != "absent":
            link = restored / relative
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(str(target))

    print("== backup")
    for name in DATABASES:
        tables = manifest[name]
        print(f"{name}: {len(tables)} tables, {sum(tables.values())} rows, integrity ok")
    print("== restore compared")
    for name in DATABASES:
        same = counts(restored / name) == manifest[name]
        print(f"{name}: integrity ok, every table's row count equal: {same}")
    for relative in HOOKS + (SHIM,):
        if manifest[relative] == "absent":
            print(f"{relative}: absent on this host (nothing to keep)")
        else:
            print(
                f"{relative}: hash equal: {short(restored_files / relative) == manifest[relative]}"
            )
    for relative in ALIASES:
        link = restored / relative
        got = os.readlink(link) if link.is_symlink() else "absent"
        where = "absent" if got == "absent" else Path(got).parent.name
        print(f"{relative}: target kept: {got == manifest[relative]} ({where})")

    print("== the restored database, opened by each release")
    probe = (
        "import asyncio,sys;from pathlib import Path;"
        "from remote_agents.adapters.sqlite.database import open_database;"
        "from remote_agents.adapters.sqlite.migrations import MIGRATIONS;"
        "from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore;"
        "c=open_database(Path(sys.argv[1]),migrations=MIGRATIONS);"
        "print(len(asyncio.run(SQLiteSessionStore(c).list())))"
    )
    for label, python in (("installed", INSTALLED_PYTHON), ("candidate", CANDIDATE_PYTHON)):
        copy = scratch / f"opened-by-{label}.sqlite3"
        shutil.copy2(restored / "sessions.sqlite3", copy)
        done = subprocess.run(
            [str(python), "-c", probe, str(copy)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        verdict = done.stdout.strip() if done.returncode == 0 else done.stderr.strip()[-200:]
        print(f"{label} ({python.parent.parent.name}): sessions listed: {verdict}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
