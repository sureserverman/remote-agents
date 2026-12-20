"""A plan run handing off into a branch its successor will create, in another repository
(BL-161, R3). Real git repositories, not fakes: the check is git's own answer.

The four refusals mirror staged-planning's `git_identity(allow_absent=...)` case by case: the
destination is the source's own root, the checkout is detached, a ref of that name's prefix
(or under it) exists, and the name is not one git accepts for a branch.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from remote_agents.adapters.workflow.destinations import (
    destination_branch,
    destination_branch_creatable,
)
from remote_agents.application.rollover_destinations import (
    DestinationRefused,
    RolloverDestinations,
)
from remote_agents.domain.models import ProjectId
from remote_agents.ports.handoff_envelopes import HandoffDestination


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
        timeout=20,
    )


def _repository(root: Path) -> Path:
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "commit", "-q", "--allow-empty", "-m", "init")
    return root.resolve()


@pytest.fixture(autouse=True)
def _own_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's global git config (hooks, templates) never reaches these repositories."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def pair(tmp_path: Path) -> tuple[Path, Path]:
    return _repository(tmp_path / "source"), _repository(tmp_path / "destination")


def _destinations(source: Path, destination: Path) -> RolloverDestinations:
    return RolloverDestinations(
        {ProjectId("source"): source, ProjectId("destination"): destination},
        destination_branch,
        branch_creatable=destination_branch_creatable,
    )


def _resolve(pair: tuple[Path, Path], root: Path, branch: str):
    """Resolve a handoff out of the pair's source into `root`, one of the pair's two roots."""
    source, destination = pair
    frozen = HandoffDestination(root, branch, "docs/plans/p-plan.md", "Task 1.1", None)
    return asyncio.run(_destinations(source, destination).resolve(frozen, source_root=source))


def _refused(pair: tuple[Path, Path], root: Path, branch: str) -> DestinationRefused:
    with pytest.raises(DestinationRefused) as refused:
        _resolve(pair, root, branch)
    return refused.value


def test_an_absent_branch_in_another_repository_resolves_and_keeps_the_frozen_name(pair) -> None:
    source, destination = pair

    resolved = _resolve(pair, destination, "feature/next")

    assert resolved.project_id == ProjectId("destination")
    assert resolved.destination.branch == "feature/next"


def test_an_absent_branch_in_the_source_s_own_root_is_a_mismatch(pair) -> None:
    source, _ = pair

    assert _refused(pair, source, "feature/next").code == "branch-mismatch"


def test_a_detached_destination_is_a_mismatch(pair) -> None:
    source, destination = pair
    _git(destination, "checkout", "-q", "--detach")

    assert _refused(pair, destination, "feature/next").code == "branch-mismatch"


@pytest.mark.parametrize(("existing", "named"), [("a", "a/b"), ("a/b", "a")])
def test_a_branch_that_collides_with_an_existing_ref_is_a_mismatch(pair, existing, named) -> None:
    source, destination = pair
    _git(destination, "branch", existing)

    assert _refused(pair, destination, named).code == "branch-mismatch"


@pytest.mark.parametrize("named", ["bad..name", "ends.lock", "-leading", "has space"])
def test_a_name_git_would_not_create_is_a_mismatch(pair, named) -> None:
    source, destination = pair

    assert _refused(pair, destination, named).code == "branch-mismatch"


def test_an_existing_other_branch_is_still_a_mismatch(pair) -> None:
    source, destination = pair
    _git(destination, "branch", "other")

    refused = _refused(pair, destination, "other")

    assert (refused.code, refused.branch) == ("branch-mismatch", "main")


def test_once_the_successor_made_the_branch_the_second_resolve_agrees(pair) -> None:
    source, destination = pair
    first = _resolve(pair, destination, "feature/next")
    _git(destination, "checkout", "-q", "-b", "feature/next")

    second = _resolve(pair, destination, "feature/next")

    assert second == first
