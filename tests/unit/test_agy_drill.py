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
    settings.chmod(0o600)
    monkeypatch.setattr(agy_drill, "SETTINGS", settings)
    return settings


def _trust(settings: Path, folder: Path) -> None:
    held = json.loads(settings.read_text())
    held["trustedWorkspaces"].append(str(folder))
    settings.write_text(json.dumps(held))


def test_the_owners_file_comes_back_byte_for_byte(owned: Path, tmp_path: Path) -> None:
    with agy_drill.restored_settings(tmp_path / "drill"):
        _trust(owned, tmp_path / "drill" / "project")
        assert not agy_drill.settings_unchanged()
    assert owned.read_text() == OWNERS
    assert owned.stat().st_mode & 0o777 == 0o600
    assert agy_drill.settings_unchanged()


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


def test_a_change_of_the_owners_own_is_never_overwritten(owned: Path, tmp_path: Path) -> None:
    with (
        pytest.raises(agy_drill.SettingsNotRestored),
        agy_drill.restored_settings(tmp_path / "drill"),
    ):
        held = json.loads(owned.read_text())
        held["model"] = "b"
        owned.write_text(json.dumps(held))
    assert json.loads(owned.read_text())["model"] == "b"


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
