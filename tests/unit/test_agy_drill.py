"""The drill's care for the owner's Antigravity settings, on throwaway files."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import agy_drill
import pytest

OWNERS = '{\n  "model": "a",\n  "trustedWorkspaces": [\n    "/home/me/work"\n  ]\n}\n'


@pytest.fixture
def owned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(agy_drill, "KEPT", tmp_path / "kept")
    settings = tmp_path / "antigravity" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(OWNERS)
    settings.chmod(0o640)
    monkeypatch.setattr(agy_drill, "SETTINGS", settings)
    return settings


def _trust(settings: Path, folder: Path) -> None:
    held = json.loads(settings.read_text())
    held.setdefault("trustedWorkspaces", []).append(str(folder))
    settings.write_text(json.dumps(held))


def test_the_owners_file_comes_back_byte_for_byte(owned: Path, tmp_path: Path) -> None:
    with agy_drill.restored_settings(tmp_path / "drill"):
        _trust(owned, tmp_path / "drill" / "project")
        assert not agy_drill.settings_unchanged()
    assert owned.read_text() == OWNERS
    assert owned.stat().st_mode & 0o777 == 0o640
    assert agy_drill.settings_unchanged()
    assert not (agy_drill.KEPT / "running").exists()


def test_a_file_that_named_no_folder_comes_back(owned: Path, tmp_path: Path) -> None:
    owned.write_text('{"model": "a"}\n')
    with agy_drill.restored_settings(tmp_path / "drill"):
        _trust(owned, tmp_path / "drill" / "project")
    assert owned.read_text() == '{"model": "a"}\n'


def test_a_linked_file_stays_a_link(owned: Path, tmp_path: Path) -> None:
    real = owned.rename(tmp_path / "real.json")
    owned.symlink_to(real)
    with agy_drill.restored_settings(tmp_path / "drill"):
        _trust(owned, tmp_path / "drill" / "project")
    assert owned.is_symlink()
    assert real.read_text() == OWNERS


def test_a_second_drill_is_refused_and_the_first_still_restores(
    owned: Path, tmp_path: Path
) -> None:
    with agy_drill.restored_settings(tmp_path / "drill"):
        _trust(owned, tmp_path / "drill" / "project")
        with (
            pytest.raises(agy_drill.DrillRunning),
            agy_drill.restored_settings(tmp_path / "other"),
        ):
            pass
        assert not agy_drill.settings_unchanged()
    assert owned.read_text() == OWNERS


def test_every_checkout_keeps_the_copy_in_the_same_place() -> None:
    assert not agy_drill.KEPT.is_relative_to(Path(agy_drill.__file__).resolve().parents[2])


def test_it_comes_back_after_a_failure_too(owned: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError), agy_drill.restored_settings(tmp_path / "drill"):
        _trust(owned, tmp_path / "drill" / "project")
        raise ValueError
    assert owned.read_text() == OWNERS


def test_a_run_that_died_is_put_right_by_the_next(owned: Path, tmp_path: Path) -> None:
    agy_drill.KEPT.mkdir()
    (agy_drill.KEPT / "settings.json").write_text(OWNERS)
    (agy_drill.KEPT / "running").write_text(str(tmp_path / "drill"))
    _trust(owned, tmp_path / "drill" / "project")

    with agy_drill.restored_settings(tmp_path / "other"):
        assert owned.read_text() == OWNERS
    assert owned.read_text() == OWNERS


@pytest.mark.parametrize("change", [{"model": "b"}, {"trustedWorkspaces": ["/home/me/new"]}])
def test_a_change_of_the_owners_own_is_never_overwritten(
    change: dict[str, object], owned: Path, tmp_path: Path
) -> None:
    changed = json.dumps(json.loads(OWNERS) | change)
    for _ in range(2):
        with (
            pytest.raises(agy_drill.SettingsNotRestored, match="running"),
            agy_drill.restored_settings(tmp_path / "drill"),
        ):
            owned.write_text(changed)
        assert owned.read_text() == changed
        assert (agy_drill.KEPT / "settings.json").read_text() == OWNERS, "the first copy is kept"


def test_nothing_saved_reads_as_unchanged(owned: Path) -> None:
    assert agy_drill.settings_unchanged()


@pytest.mark.parametrize(("left", "refused"), [(1, False), (0.2, False), (0.19, True)])
def test_a_low_quota_is_refused(
    left: float, refused: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [{"remaining_fraction": 1}, {"remaining_fraction": left}]
    said = json.dumps({"command": {"data": {"groups": [{"buckets": rows}]}}})
    monkeypatch.setattr(
        agy_drill.subprocess,
        "run",
        lambda argv, **_: subprocess.CompletedProcess(argv, 0, said, ""),
    )
    if refused:
        with pytest.raises(agy_drill.QuotaLow):
            agy_drill.quota_left()
    else:
        assert agy_drill.quota_left() == left


@pytest.mark.parametrize("said", ["", "{}", '{"command": {"data": {"groups": []}}}'])
def test_a_quota_that_cannot_be_read_is_refused(said: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        agy_drill.subprocess,
        "run",
        lambda argv, **_: subprocess.CompletedProcess(argv, 0, said, ""),
    )
    with pytest.raises(agy_drill.QuotaLow):
        agy_drill.quota_left()
