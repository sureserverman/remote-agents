"""Bounded Git checks for destination routing; never execute envelope text as a command."""

import asyncio
import subprocess
from pathlib import Path

from remote_agents.adapters.workflow.roots import acceptable_root


async def destination_branch(root: Path) -> str | None:
    return await asyncio.to_thread(_branch, root)


def _branch(root: Path) -> str | None:
    if acceptable_root(str(root)) != root:
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        branch = subprocess.run(
            ["git", "-C", str(root), "symbolic-ref", "-q", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = result.stdout.splitlines()
    ref = branch.stdout.strip()
    if result.returncode != 0 or branch.returncode != 0 or len(lines) != 1:
        return None
    if Path(lines[0]).resolve() != root or not ref.startswith("refs/heads/"):
        return None
    return ref.removeprefix("refs/heads/")


async def destination_repository(root: Path) -> Path | None:
    """The main checkout `root` is a linked worktree of, or None (R4).

    `root` must pass the one acceptance rule, and its repository's own `worktree list` must
    name it: a `.git` file alone could point anywhere, so git's record is what decides."""
    return await asyncio.to_thread(_repository, root)


def _repository(root: Path) -> Path | None:
    if acceptable_root(str(root)) != root or not (root / ".git").is_file():
        return None
    try:
        common = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        lines = common.stdout.splitlines()
        if common.returncode != 0 or len(lines) != 1 or Path(lines[0]).name != ".git":
            return None
        main = Path(lines[0]).parent.resolve()
        if main == root:
            return None
        listed = subprocess.run(
            ["git", "-C", str(main), "worktree", "list", "--porcelain", "-z"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if listed.returncode != 0:
        return None
    names = [
        Path(line.removeprefix("worktree ")).resolve()
        for line in listed.stdout.split("\0")
        if line.startswith("worktree ")
    ]
    return main if root in names[1:] else None
