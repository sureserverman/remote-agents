#!/usr/bin/env bash
# seen.sh — Codex hook (SessionStart, every source): leave a mark that this plugin's hooks run.
#
# WHY. Codex runs a plugin hook only after the user trusts it in /hooks, and says nothing when
# it skips one. Where it keeps that trust is not documented. So the proof that hooks run is that
# one did: this one writes the plugin's version and the time, and scripts/host-check.py reads
# them at a run's Preflight. The mark says that this hook ran, not that each other one is trusted.
#
# WHERE. ${XDG_CACHE_HOME:-$HOME/.cache}/staged-planning/codex-hooks-seen/<session id>, one JSON
# object {"version", "at"}. One file per session: a mark of another session says nothing of this
# one, whose Codex home may not trust the hooks. Marks older than 180 days are removed.
#
# IT PRINTS NOTHING, because a SessionStart hook's stdout goes into the model's context, and it
# always exits 0: a cache that cannot be written leaves the check saying that no hook has run.
SEEN_HOOKS="${BASH_SOURCE[0]%/*}" python3 -I -c '
import datetime, json, os, re, sys, tempfile, time
from pathlib import Path
ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
sid = json.load(sys.stdin)["session_id"]
if not ID.fullmatch(sid):
    sys.exit()
with open(Path(os.environ["SEEN_HOOKS"]).parent / ".codex-plugin" / "plugin.json") as fh:
    version = json.load(fh)["version"]
base = os.environ.get("XDG_CACHE_HOME") or ""
folder = (Path(base) if os.path.isabs(base) else Path.home() / ".cache") / "staged-planning" / "codex-hooks-seen"
folder.mkdir(parents=True, exist_ok=True)
at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
fd, tmp = tempfile.mkstemp(dir=folder, prefix=".new-")
try:
    with os.fdopen(fd, "w") as fh:
        json.dump({"version": version, "at": at}, fh)
    os.replace(tmp, folder / sid)
except BaseException:
    os.unlink(tmp)
    raise
for old in folder.iterdir():
    if ID.fullmatch(old.name) and old.lstat().st_mtime < time.time() - 180 * 86400:
        old.unlink()
' >/dev/null 2>&1
exit 0
