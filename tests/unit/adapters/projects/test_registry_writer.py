"""Unit tests for the append-only portfolio registry writer."""

from __future__ import annotations

import fcntl
import os
import stat
import threading
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from remote_agents.adapters.projects import registry_writer
from remote_agents.adapters.projects.registry import load_registry
from remote_agents.adapters.projects.registry_writer import RegistryWriteError, append_project

_HEADER = "# Portfolio projects registry\n# Edit through the skill.\n"
_EXISTING = """version: 1
projects:
  - path: /tmp/remote-agents-existing
    name: existing
    area: infra
    enabled: true
    added: 2026-07-30
"""


def _registry(tmp_path: Path, body: str = _HEADER + _EXISTING) -> Path:
    path = tmp_path / "projects-registry.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def _dev_root(tmp_path: Path) -> Path:
    root = tmp_path / "dev"
    root.mkdir(exist_ok=True)
    return root


def _project_directory(tmp_path: Path, area: str = "infra", name: str = "new-project") -> Path:
    directory = _dev_root(tmp_path) / area / name
    directory.mkdir(parents=True)
    return directory


def _append(registry: Path, tmp_path: Path, **overrides: Any) -> Path:
    arguments: dict[str, Any] = {
        "dev_root": _dev_root(tmp_path),
        "name": "new-project",
        "area": "infra",
        "added": date(2026, 8, 4),
    }
    arguments.update(overrides)
    return append_project(registry, **arguments)


def test_append_project_preserves_existing_bytes_as_an_exact_prefix(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    before = registry.read_bytes()
    project = _project_directory(tmp_path)

    _append(registry, tmp_path, project_path=project)

    after = registry.read_bytes()
    assert after.startswith(before)
    assert after != before


def test_append_project_writes_exactly_the_closed_entry_schema(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    project = _project_directory(tmp_path)

    _append(registry, tmp_path, project_path=project)

    appended = registry.read_text(encoding="utf-8")[len(_HEADER + _EXISTING) :]
    assert appended == (
        f"  - path: {project}\n"
        "    name: new-project\n"
        "    area: infra\n"
        "    enabled: true\n"
        "    added: 2026-08-04\n"
    )


def test_append_project_output_round_trips_through_the_reader(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    project = _project_directory(tmp_path)

    _append(registry, tmp_path, project_path=project)

    result = load_registry(registry)
    assert result.error is None
    assert (project.resolve(), "new-project", "infra") in [
        (entry.path, entry.name, entry.area) for entry in result.projects
    ]


def test_append_project_expands_user_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = _registry(tmp_path)
    home = tmp_path / "home"
    project = home / "dev" / "infra" / "new-project"
    project.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))

    _append(
        registry,
        tmp_path,
        dev_root=Path("~/dev"),
        project_path=Path("~/dev/infra/new-project"),
    )

    assert "~" not in registry.read_text(encoding="utf-8")
    assert load_registry(registry).error is None


def test_append_project_rejects_a_project_outside_the_configured_dev_root(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    outside = tmp_path / "elsewhere" / "infra" / "new-project"
    outside.mkdir(parents=True)
    unchanged = registry.read_bytes()

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=outside)

    assert registry.read_bytes() == unchanged


def test_append_project_rejects_a_project_nested_deeper_than_one_area(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    nested = _dev_root(tmp_path) / "big-projects" / "infra" / "new-project"
    nested.mkdir(parents=True)

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=nested)


def test_append_project_rejects_a_dev_root_that_does_not_exist(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    project = _project_directory(tmp_path)

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, dev_root=tmp_path / "missing-root", project_path=project)


def test_append_project_rejects_a_duplicate_canonical_path(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    project = _project_directory(tmp_path)
    _append(registry, tmp_path, project_path=project)
    unchanged = registry.read_bytes()

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=project)

    assert registry.read_bytes() == unchanged


def test_append_project_rejects_a_path_already_held_by_a_disabled_entry(tmp_path: Path) -> None:
    project = _project_directory(tmp_path)
    registry = _registry(
        tmp_path,
        "version: 1\nprojects:\n"
        f"  - path: {project}\n"
        "    name: new-project\n"
        "    area: infra\n"
        "    enabled: false\n"
        "    added: 2026-07-30\n",
    )
    unchanged = registry.read_bytes()

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=project)

    assert registry.read_bytes() == unchanged


def test_append_project_refuses_a_registry_holding_a_relative_disabled_path(tmp_path: Path) -> None:
    """A disabled entry skips the reader's absolute-path rule; dedup must not resolve it by cwd."""
    project = _project_directory(tmp_path)
    registry = _registry(
        tmp_path,
        "version: 1\nprojects:\n"
        "  - path: some/relative/dir\n"
        "    name: relative\n"
        "    area: infra\n"
        "    enabled: false\n"
        "    added: 2026-07-30\n",
    )
    unchanged = registry.read_bytes()

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=project)

    assert registry.read_bytes() == unchanged


def test_append_project_refuses_a_registry_entry_without_a_usable_path(tmp_path: Path) -> None:
    project = _project_directory(tmp_path)
    registry = _registry(
        tmp_path,
        "version: 1\nprojects:\n"
        "  - path: 12345\n"
        "    name: numeric\n"
        "    area: infra\n"
        "    enabled: false\n"
        "    added: 2026-07-30\n",
    )

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=project)


@pytest.mark.parametrize(
    ("name", "area"),
    [
        ("Not-A-Slug", "infra"),
        ("has space", "infra"),
        ("trailing-", "infra"),
        ("", "infra"),
        ("../escape", "infra"),
        ("new-project", "Infra"),
        ("new-project", "in fra"),
        ("new-project", ""),
    ],
)
def test_append_project_rejects_names_and_areas_outside_the_slug_shape(
    tmp_path: Path, name: str, area: str
) -> None:
    registry = _registry(tmp_path)
    project = _project_directory(tmp_path)
    unchanged = registry.read_bytes()

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=project, name=name, area=area)

    assert registry.read_bytes() == unchanged


def test_append_project_rejects_an_ancestor_segment_unsafe_as_a_plain_scalar(
    tmp_path: Path,
) -> None:
    """A colon or space in an ancestor directory would break the appended YAML block."""
    registry = _registry(tmp_path)
    unsafe_root = tmp_path / "weird: root"
    project = unsafe_root / "infra" / "new-project"
    project.mkdir(parents=True)
    unchanged = registry.read_bytes()

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, dev_root=unsafe_root, project_path=project)

    assert registry.read_bytes() == unchanged


def test_append_project_rejects_a_path_that_contradicts_its_name_and_area(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    project = _project_directory(tmp_path, area="infra", name="new-project")

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=project, name="different-name")


def test_append_project_rejects_an_area_directory_that_does_not_exist(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    missing = _dev_root(tmp_path) / "infra" / "new-project"

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=missing)


def test_append_project_rejects_a_project_directory_that_does_not_exist(tmp_path: Path) -> None:
    """Registration follows creation; an entry may never point at an absent directory."""
    registry = _registry(tmp_path)
    area = _dev_root(tmp_path) / "infra"
    area.mkdir(parents=True)

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=area / "new-project")


def test_append_project_rejects_a_project_path_that_is_a_regular_file(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    area = _dev_root(tmp_path) / "infra"
    area.mkdir(parents=True)
    (area / "new-project").write_text("", encoding="utf-8")

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=area / "new-project")


def test_append_project_rejects_a_relative_path(tmp_path: Path) -> None:
    registry = _registry(tmp_path)

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=Path("dev/infra/new-project"))


@pytest.mark.parametrize(
    "name",
    [
        "2026",
        "true",
        "false",
        "no",
        "on",
        "off",
        "0x1f",
        "0755",
        "2026-08-05",
        "2026-02-30",
        "9999-99-99",
        "0000-00-00",
    ],
)
def test_append_project_keeps_a_numeric_or_boolean_name_readable_as_text(
    tmp_path: Path, name: str
) -> None:
    """A slug the reader would parse as a number or a boolean must not degrade the registry."""
    registry = _registry(tmp_path)
    project = _project_directory(tmp_path, name=name)

    _append(registry, tmp_path, project_path=project, name=name)

    result = load_registry(registry)
    assert result.error is None
    assert name in {entry.name for entry in result.projects}


def test_append_project_leaves_an_ordinary_name_unquoted(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    project = _project_directory(tmp_path)

    _append(registry, tmp_path, project_path=project)

    assert "    name: new-project\n" in registry.read_text(encoding="utf-8")


def test_append_project_refuses_when_the_reader_would_reject_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader's verdict on the extended document is what gates publication."""
    registry = _registry(tmp_path)
    project = _project_directory(tmp_path)
    monkeypatch.setattr(registry_writer, "_text_scalar", lambda value: value)
    unchanged = registry.read_bytes()

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=project, name="2026")

    assert registry.read_bytes() == unchanged
    assert load_registry(registry).error is None


@pytest.mark.parametrize(
    "body",
    [
        "version: 1\nprojects: [{path: /tmp/a, name: a, area: infra, enabled: true, added: x}]\n",
        "projects:\n  - path: /tmp/a\n    name: a\n    area: infra\n"
        "    enabled: true\n    added: 2026-07-30\nversion: 1\n",
    ],
)
def test_append_project_refuses_a_shape_the_appended_block_would_corrupt(
    tmp_path: Path, body: str
) -> None:
    """These read cleanly but are not block-style extensible, so the append must not publish.

    **`version: 1\nprojects: []` used to be the first case here and is no longer refused.** It
    was the same YAML fact -- a block item cannot follow a closed flow sequence -- but applied to
    a registry holding *no entries*, where the honest answer is to rewrite the line rather than
    refuse the operator their first project. That was BL-003: it made a fresh host unable to
    reach `healthy: true` by any documented command. It now lives in
    `test_an_empty_registry_accepts_its_first_entry`.

    The two cases left are the ones where refusing is still right, and they are not the same
    thing: a flow sequence that already **holds** an entry would lose it, and a document whose
    `projects` block is followed by `version` would take the appended item outside the sequence
    entirely. Neither is empty, so neither is normalised.
    """
    registry = _registry(tmp_path, body)
    project = _project_directory(tmp_path)
    unchanged = registry.read_bytes()

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=project)

    assert registry.read_bytes() == unchanged
    assert load_registry(registry).error is None


def test_append_project_returns_the_canonical_recorded_path(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    project = _project_directory(tmp_path)

    recorded = _append(registry, tmp_path, project_path=project)

    assert recorded == project.resolve()
    assert f"path: {recorded}" in registry.read_text(encoding="utf-8")


def test_append_project_refuses_to_extend_a_degraded_registry(tmp_path: Path) -> None:
    registry = _registry(tmp_path, "version: 2\nprojects: []\n")
    project = _project_directory(tmp_path)
    unchanged = registry.read_bytes()

    with pytest.raises(RegistryWriteError):
        _append(registry, tmp_path, project_path=project)

    assert registry.read_bytes() == unchanged


def test_append_project_preserves_the_registry_file_mode(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    registry.chmod(0o600)
    project = _project_directory(tmp_path)

    _append(registry, tmp_path, project_path=project)

    assert stat.S_IMODE(registry.stat().st_mode) == 0o600


def test_append_project_refuses_a_read_only_registry(tmp_path: Path) -> None:
    """The append replaces the file through its folder, so it must honour the file's own mark."""
    registry = _registry(tmp_path)
    registry.chmod(0o444)
    unchanged = registry.read_bytes()
    project = _project_directory(tmp_path)

    with pytest.raises(RegistryWriteError, match="read-only"):
        _append(registry, tmp_path, project_path=project)

    assert registry.read_bytes() == unchanged


def test_append_project_writes_through_a_symlinked_registry_path(tmp_path: Path) -> None:
    """A dotfiles-managed registry is usually a symlink; replacing the link orphans the source."""
    target = tmp_path / "dotfiles" / "projects-registry.yaml"
    target.parent.mkdir()
    target.write_text(_HEADER + _EXISTING, encoding="utf-8")
    link = tmp_path / "projects-registry.yaml"
    link.symlink_to(target)
    project = _project_directory(tmp_path)

    _append(link, tmp_path, project_path=project)

    assert link.is_symlink()
    assert "new-project" in target.read_text(encoding="utf-8")


def test_append_project_terminates_an_unterminated_final_line_before_appending(
    tmp_path: Path,
) -> None:
    registry = _registry(tmp_path, _HEADER + _EXISTING.rstrip("\n"))
    project = _project_directory(tmp_path)

    _append(registry, tmp_path, project_path=project)

    assert load_registry(registry).error is None
    assert "added: 2026-07-30\n  - path:" in registry.read_text(encoding="utf-8")


def test_append_project_keeps_every_entry_from_successive_writers(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    first = _project_directory(tmp_path, name="first-project")
    second = _project_directory(tmp_path, name="second-project")

    _append(registry, tmp_path, project_path=first, name="first-project")
    _append(registry, tmp_path, project_path=second, name="second-project")

    result = load_registry(registry)
    assert result.error is None
    assert {entry.name for entry in result.projects} == {
        "existing",
        "first-project",
        "second-project",
    }


def test_append_project_blocks_while_another_writer_holds_the_lock(tmp_path: Path) -> None:
    """Contention, not just sequence: a held lock must stall the second writer until release."""
    registry = _registry(tmp_path)
    project = _project_directory(tmp_path)
    lock_path = registry.resolve().with_name(registry.name + ".lock")
    finished = threading.Event()

    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    worker = threading.Thread(
        target=lambda: (_append(registry, tmp_path, project_path=project), finished.set())
    )
    worker.start()
    try:
        assert not finished.wait(timeout=0.5)
        assert "new-project" not in registry.read_text(encoding="utf-8")
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)

    assert finished.wait(timeout=5)
    worker.join(timeout=5)
    assert "new-project" in registry.read_text(encoding="utf-8")


def test_append_project_locks_beside_the_real_file_for_a_symlinked_registry(
    tmp_path: Path,
) -> None:
    target = tmp_path / "dotfiles" / "projects-registry.yaml"
    target.parent.mkdir()
    target.write_text(_HEADER + _EXISTING, encoding="utf-8")
    link = tmp_path / "projects-registry.yaml"
    link.symlink_to(target)
    project = _project_directory(tmp_path)

    _append(link, tmp_path, project_path=project)

    assert (target.parent / (target.name + ".lock")).exists()
    assert not (link.parent / (link.name + ".lock")).exists()


# --- BL-003: an empty registry must be appendable ------------------------------------------
#
# A host with no projects reported `core: registry_unavailable`, `doctor` said `healthy: false`,
# and `add-project` -- the ONLY approved registry mutation (DEC-005) -- could not create the
# first entry. So a fresh host could not reach `healthy: true` by any documented command. Found
# by the macOS acceptance drill (2026-08-26) and reproduced on Linux; it is not platform-specific.
#
# The trap is narrow and worth stating exactly: this writer appends a YAML **block sequence
# item**, which is well-formed only after an existing block sequence. `projects: []` is a
# *closed flow* sequence, so it is the one empty spelling the reader accepts and the append
# corrupts. `projects:` alone parses as null, which the reader rejects outright.
#
# Both are now normalised before the append. What is deliberately NOT done here is CREATING an
# absent registry -- DEC-058 rejected that, on the grounds that a file fabricated to satisfy a
# detector is indistinguishable from one the operator emptied on purpose. That case still
# refuses, and the refusal is what carries the instruction.


def _empty_dir_entry(tmp_path: Path) -> tuple[Path, Path]:
    root = _dev_root(tmp_path)
    (root / "infra").mkdir(exist_ok=True)
    project = root / "infra" / "fresh"
    project.mkdir(exist_ok=True)
    return root, project


@pytest.mark.parametrize(
    ("label", "body"),
    [
        ("closed flow sequence", "version: 1\nprojects: []\n"),
        ("null projects", "version: 1\nprojects:\n"),
        ("flow sequence with header", _HEADER + "version: 1\nprojects: []\n"),
    ],
)
def test_an_empty_registry_accepts_its_first_entry(tmp_path: Path, label: str, body: str) -> None:
    """Both empty spellings take a first entry and read back cleanly afterwards."""
    registry = _registry(tmp_path, body)
    root, project = _empty_dir_entry(tmp_path)

    recorded = append_project(
        registry,
        dev_root=root,
        project_path=project,
        name="fresh",
        area="infra",
        added=date(2026, 8, 26),
    )

    result = load_registry(registry)
    assert result.error is None, f"{label}: registry did not read back cleanly"
    assert [p.path for p in result.projects] == [recorded]
    assert recorded == project.resolve()


def test_a_second_entry_still_appends_after_the_first_seeded_one(tmp_path: Path) -> None:
    """Normalising the empty form must not break the ordinary append that follows it."""
    registry = _registry(tmp_path, "version: 1\nprojects: []\n")
    root, first = _empty_dir_entry(tmp_path)
    second = root / "infra" / "second"
    second.mkdir()

    append_project(
        registry,
        dev_root=root,
        project_path=first,
        name="fresh",
        area="infra",
        added=date(2026, 8, 26),
    )
    append_project(
        registry,
        dev_root=root,
        project_path=second,
        name="second",
        area="infra",
        added=date(2026, 8, 26),
    )

    result = load_registry(registry)
    assert result.error is None
    assert [p.name for p in result.projects] == ["fresh", "second"]


def test_an_absent_registry_is_created_and_takes_the_first_entry(tmp_path: Path) -> None:
    """DEC-060 (owner, 2026-08-26) supersedes DEC-058's refusal to create this file.

    DEC-058 rejected creation on two grounds. The first -- that it fabricates a record of the
    operator's projects to satisfy a detector -- does not survive the move from `onboard` to
    here: `add-project` creates the file because someone ran a command whose whole purpose is to
    put a project in it, not to quiet a health report. The second -- that absent and
    deliberately-emptied stop being distinguishable -- does survive, and is the accepted cost.

    The mitigation is asserted below rather than described: this path never *leaves* an empty
    registry. Creation and the append happen in one call, so the observable end state has the
    caller's entry in it.
    """
    registry = tmp_path / "nested" / "projects-registry.yaml"
    root, project = _empty_dir_entry(tmp_path)

    recorded = append_project(
        registry,
        dev_root=root,
        project_path=project,
        name="fresh",
        area="infra",
        added=date(2026, 8, 26),
    )

    assert registry.exists(), "the registry was not created"
    result = load_registry(registry)
    assert result.error is None
    assert [p.path for p in result.projects] == [recorded]
    # Never left empty: the whole cost DEC-058 named is bounded by this.
    assert result.projects, "creation must be followed by the append, not left empty"


def test_creating_the_registry_also_creates_its_parent_directory(tmp_path: Path) -> None:
    """A genuinely fresh host may have no `~/.claude` at all.

    Refusing on a missing parent would reinstate the dead end this change removes, one directory
    up -- the operator would be told to run a command that cannot work until they guess which
    directory to make.
    """
    registry = tmp_path / "does" / "not" / "exist" / "projects-registry.yaml"
    root, project = _empty_dir_entry(tmp_path)

    append_project(
        registry,
        dev_root=root,
        project_path=project,
        name="fresh",
        area="infra",
        added=date(2026, 8, 26),
    )

    assert registry.parent.is_dir()
    assert load_registry(registry).error is None


def test_creation_never_clobbers_a_registry_that_appeared_first(tmp_path: Path) -> None:
    """`O_CREAT | O_EXCL`, so a racing creator's file wins rather than being truncated.

    Two `add-project` runs on a fresh host both see no registry. Without the exclusive create the
    second would truncate whatever the first had just written, and the first operator's project
    would vanish with it. Simulated by planting the file between the resolve and the create.
    """
    registry = tmp_path / "projects-registry.yaml"
    root, project = _empty_dir_entry(tmp_path)
    other = root / "infra" / "already-there"
    other.mkdir()
    planted = (
        "version: 1\nprojects:\n"
        f"  - path: {other}\n    name: already-there\n    area: infra\n"
        "    enabled: true\n    added: 2026-08-01\n"
    )
    registry.write_text(planted, encoding="utf-8")

    registry_writer._create_empty_registry(registry)

    assert registry.read_text(encoding="utf-8") == planted, (
        "a racing creator's registry was overwritten"
    )


def test_a_created_registry_is_world_readable_like_the_skill_writes_it(tmp_path: Path) -> None:
    """0644, not 0600. This file is not a secret and the portfolio skill writes it readable;
    creating it tighter would silently change the permissions of a file another tool owns."""
    registry = tmp_path / "projects-registry.yaml"

    registry_writer._create_empty_registry(registry)

    assert stat.S_IMODE(registry.stat().st_mode) == 0o644


@pytest.mark.parametrize(
    ("label", "body"),
    [
        ("unsupported version", "version: 2\nprojects: []\n"),
        ("unknown top-level key", "version: 1\nprojects: []\nextra: 1\n"),
        ("projects is a mapping", "version: 1\nprojects: {}\n"),
        ("not a document at all", "just a string\n"),
    ],
)
def test_a_registry_that_is_broken_rather_than_empty_is_still_refused(
    tmp_path: Path, label: str, body: str
) -> None:
    """Empty is not the same as corrupt, and only empty gets normalised."""
    registry = _registry(tmp_path, body)
    root, project = _empty_dir_entry(tmp_path)
    before = registry.read_bytes()

    with pytest.raises(RegistryWriteError):
        append_project(
            registry,
            dev_root=root,
            project_path=project,
            name="fresh",
            area="infra",
            added=date(2026, 8, 26),
        )

    assert registry.read_bytes() == before, f"{label}: a refused append must change nothing"
