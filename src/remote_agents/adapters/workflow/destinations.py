"""Bounded Git checks for destination routing; never execute envelope text as a command."""

import asyncio
import subprocess
from pathlib import Path

from remote_agents.adapters.workflow.roots import acceptable_root


async def destination_branch(root: Path) -> str | None:
    """The branch checked out at `root`; `""` for a detached HEAD there (R3); None when
    `root` is no readable git top level this user owns."""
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
    if result.returncode != 0 or len(lines) != 1 or Path(lines[0]).resolve() != root:
        return None
    # `symbolic-ref -q` exits 1, silent, on a detached HEAD; anything else is unreadable.
    if branch.returncode == 1 and not ref:
        return ""
    if branch.returncode != 0 or not ref.startswith("refs/heads/"):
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


async def destination_branch_creatable(root: Path, branch: str) -> bool:
    """Whether `root` has no local `branch` yet and git could create it there (R3).

    The writer's own rule (staged-planning `handoff_destination.git_identity`, allow_absent):
    a name `check-ref-format --branch` keeps as it is, no `refs/heads/<branch>`, and no ref
    it would collide with (`a/b` beside `a`, `a` beside `a/b`); a sibling `a/c` is none."""
    return await asyncio.to_thread(_creatable, root, branch)


def _creatable(root: Path, branch: str) -> bool:
    if acceptable_root(str(root)) != root or not branch:
        return False

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def absent(ref: str) -> bool:
        found = git("rev-parse", "--verify", "--quiet", ref)
        return found.returncode == 1 and not found.stdout.strip()

    try:
        named = git("check-ref-format", "--branch", branch)
        if named.returncode != 0 or named.stdout.strip() != branch:
            return False
        if not absent(f"refs/heads/{branch}"):
            return False
        below = git("for-each-ref", "--format=%(refname)", f"refs/heads/{branch}/")
        if below.returncode != 0 or below.stdout.strip():
            return False
        parts = branch.split("/")
        return all(absent("refs/heads/" + "/".join(parts[:i])) for i in range(1, len(parts)))
    except (OSError, subprocess.TimeoutExpired):
        return False
