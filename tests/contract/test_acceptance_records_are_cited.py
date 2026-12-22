"""An acceptance record stays in the repository while something here points at it.

A record nobody names is found by nobody, and 30 of them had gathered. Those are in the owner's
notes now; a new one is either named by the code, test or document it supports, or kept there.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_READERS = ("src", "tests", "scripts", "docs", "README.md")


def _files(root: Path) -> list[Path]:
    found: list[Path] = []
    for name in _READERS:
        top = root / name
        found += [top] if top.is_file() else top.rglob("*")
    return [path for path in found if path.is_file() and "__pycache__" not in path.parts]


def _is_record(path: Path, root: Path) -> bool:
    parts = path.relative_to(root).parts
    return parts[0] == "docs" and (parts[1].startswith("acceptance") or parts[1] == "evidence")


def _uncited(root: Path) -> list[str]:
    """Each record no reader leads to, directly or through a record that one leads to."""
    texts = {path: path.read_bytes() for path in _files(root)}
    orphans = {path for path in texts if _is_record(path, root)}
    readers = set(texts) - orphans
    while readers:
        named = {
            record
            for record in orphans
            if any(record.name.encode() in texts[reader] for reader in readers)
        }
        orphans -= named
        readers = named
    return sorted(str(record.relative_to(root)) for record in orphans)


def test_every_acceptance_record_is_named_by_something_in_the_repository() -> None:
    assert any(_is_record(path, _ROOT) for path in _files(_ROOT)), "no record was looked at"
    assert _uncited(_ROOT) == []


def test_an_orphan_record_is_found_and_another_orphan_does_not_save_it(tmp_path: Path) -> None:
    (tmp_path / "docs" / "acceptance").mkdir(parents=True)
    (tmp_path / "docs" / "evidence").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "docs" / "acceptance-cited.md").write_text("see its.log", encoding="utf-8")
    (tmp_path / "docs" / "evidence" / "its.log").write_text("ran", encoding="utf-8")
    (tmp_path / "docs" / "acceptance" / "orphan.md").write_text(
        "orphan.md probe.log", encoding="utf-8"
    )
    (tmp_path / "docs" / "evidence" / "probe.log").write_text("orphan.md", encoding="utf-8")
    (tmp_path / "docs" / "guide.md").write_text("not a record", encoding="utf-8")
    (tmp_path / "src" / "code.py").write_text("# docs/acceptance-cited.md\n", encoding="utf-8")

    assert _uncited(tmp_path) == ["docs/acceptance/orphan.md", "docs/evidence/probe.log"]
