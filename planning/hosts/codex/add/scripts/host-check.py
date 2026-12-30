#!/usr/bin/env python3
"""Say what this Codex session's sandbox will refuse a plan run, and whether the hooks run.

Three lines, one each, with what to do beside any that is off:

  git folder    Codex's workspace-write sandbox keeps a repo's git folder read-only, so each
                commit, each change of the run state (<git folder>/plan-state-runs/) and each
                proof asks for approval. The line names each folder that is closed: a linked
                worktree commits into its own folder and the shared one, and Codex opens the
                first only when it is listed itself.
  records home  plans, the backlog and the decisions, where lib/records_home.py says they are.
                Outside the project it is read-only until config.toml lists it.
  hooks         the mark hooks/seen.sh leaves when it runs, for this session ($CODEX_THREAD_ID)
                and this version of the plugin. A hook that ran and could not write its cache
                folder reads as one that did not run.

A folder is writable when a file can be made there and removed again: nothing is read from a
config, so the answer is this session's, whatever set its sandbox. Run it as the run will run
its commands, without asking for approval. It leaves nothing behind and exits 0: none of the
three stops a run.
"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKS = "codex-hooks-seen"
THREAD = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
GIT_IDENTITY = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")


def flat(text):
    """A message on one line. Never used on a path, whose spaces are its own."""
    return " ".join(str(text).split())


def writable(folder):
    """Whether a file can be made in `folder`, or in the nearest folder above it that exists."""
    folder = Path(folder)
    while not folder.is_dir() and folder != folder.parent:
        folder = folder.parent
    try:
        fd, name = tempfile.mkstemp(dir=folder, prefix=".host-check-")
        os.close(fd)
        os.unlink(name)
        return True
    except OSError:
        return False


def quoted(path):
    return json.dumps(path, ensure_ascii=False)


def root_advice(folders):
    """What opens folders outside the project. Codex skips a root that does not exist
    (codex-cli 0.179.0)."""
    names = ", ".join(map(quoted, folders))
    step = f"add {names}" if all(map(os.path.isdir, folders)) else f"create {names} yourself, then add it"
    return f"{step} to [sandbox_workspace_write] writable_roots in config.toml, and start a new session"


def closed_project(project):
    """What to do first when the project itself cannot be written: the rest depends on it."""
    return (f"start Codex in {quoted(project)}; if it was started there, its sandbox is read-only, "
            "and a plan needs `codex --sandbox workspace-write`")


def git_line(project):
    # Exported, these would name another repository than the project's.
    env = {k: v for k, v in os.environ.items() if k not in GIT_IDENTITY}
    r = subprocess.run(["git", "-C", project, "rev-parse", "--git-dir", "--git-common-dir"], timeout=10,
                       capture_output=True, text=True, env={**env, "LC_ALL": "C"})
    if r.returncode != 0:
        # "not a git repository: <path>" is a worktree whose main repository is gone or moved.
        if "not a git repository (or any" in r.stderr:
            return "none: the project is not in a git repository"
        return f"not checked — {flat(r.stderr)}"
    folders = dict.fromkeys(os.path.realpath(os.path.join(project, f)) for f in r.stdout.splitlines())
    closed = [f for f in folders if not writable(f)]
    if not writable(project):
        return ("read-only — so is the project: " if closed else "writable, but the project is not: ") + closed_project(project)
    if not closed:
        return "writable"
    return ("read-only — commits, run state and proofs will each ask for approval; approve them, or "
            f"{root_advice(closed)}. Read README.md § Sandbox and hooks of this plugin first: that "
            "opens the repo to every Codex session")


def records_line(project):
    if not os.path.isdir(project):
        return f"not checked — there is no folder {quoted(project)}"
    spec = importlib.util.spec_from_file_location("records_home", ROOT / "lib" / "records_home.py")
    resolver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(resolver)
    code, home, message = resolver.resolve(project)
    if code == 2 or not home:
        return f"not found — {flat(message)}"
    if writable(home):
        return "writable"
    inside = Path(os.path.realpath(home)).is_relative_to(os.path.realpath(project))
    if inside and not writable(project):
        return f"read-only — so is the project: {closed_project(project)}"
    return f"read-only — {root_advice([home])}"


def hooks_line():
    thread = os.environ.get("CODEX_THREAD_ID") or ""
    if not THREAD.fullmatch(thread):
        return "not checked — CODEX_THREAD_ID names no session: run this from a Codex session"
    with open(ROOT / ".codex-plugin" / "plugin.json", encoding="utf-8") as fh:
        version = json.load(fh)["version"]
    base = os.environ.get("XDG_CACHE_HOME") or ""
    cache = Path(base) if os.path.isabs(base) else Path.home() / ".cache"
    try:
        mark = json.loads((cache / "staged-planning" / MARKS / thread).read_text("utf-8"))
        if mark["version"] == version and isinstance(mark["at"], str):
            return f"ran for {version} at {flat(mark['at'])}"
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return (f"no plugin hook has run for {version} in this session — trust them in /hooks, "
            "and start a new session")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", required=True, help="the repo the plan runs in")
    project = os.path.abspath(ap.parse_args().project)
    sys.dont_write_bytecode = True              # the resolver is loaded from the plugin's folder
    sys.stdout.reconfigure(errors="backslashreplace")
    for name, line in (("git folder", lambda: git_line(project)),
                       ("records home", lambda: records_line(project)), ("hooks", hooks_line)):
        try:
            said = line()
        except Exception as e:                  # one line that cannot be told hides no other
            said = f"not checked — {type(e).__name__}: {flat(e)}"
        print(f"{name}: {said}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
