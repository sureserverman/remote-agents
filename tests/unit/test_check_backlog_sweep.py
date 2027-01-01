"""`scripts/dev/check_backlog_sweep.py`: every entry a sweep names is gone or carries its stamp."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "dev" / "check_backlog_sweep.py"
_SWEEP = "2026-12-31"

_REGISTER = """# Backlog

The highest heading ever allocated is **BL-262**. *(Was BL-261 until BL-262.)*

---

## BL-250 — Opened by the sweep

- **Opened:** 2026-12-31
- **Source:** the sweep of 2026-12-31 (agent-state Sub-plan 2)
- **Reason:** Found on the way.

---

## BL-225 — Stamped

- **Source:** `plans/one-plan.md`
- **Re-verified:** 2027-01-01 (sweep of 2026-12-31) — the record left one part open.
- **Re-verified:** 2026-12-26 (sweep of 2026-12-26) — still holds.

---

## BL-203 — Left as it was

- **Source:** `plans/one-plan.md`
- **Reason:** It says sweep of 2026-12-31 here, where that is no stamp.
- **Re-verified:** 2026-12-26 (sweep of 2026-12-26) — still holds.

---

## BL-SP-091 — Of the closed series

- **Source:** a handoff
- **Re-verified:** 2027-01-01 (sweep of 2026-12-31) — needs a plan of its own.
"""


@pytest.fixture
def register(tmp_path: Path) -> Path:
    path = tmp_path / "backlog.md"
    path.write_text(_REGISTER, encoding="utf-8")
    return path


def _check(*arguments: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--sweep", _SWEEP, *map(str, arguments)],
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_an_entry_that_is_gone_or_stamped_passes(register: Path) -> None:
    done = _check("--entries", "BL-210,BL-225,BL-SP-091,BL-SP-090", register)
    assert done.returncode == 0, done.stdout + done.stderr


def test_an_entry_left_as_it_was_is_named(register: Path) -> None:
    done = _check("--entries", "BL-225,BL-203,BL-210", register)
    assert done.returncode == 1
    assert "BL-203" in done.stdout
    assert "BL-225" not in done.stdout and "BL-210" not in done.stdout


def test_an_entry_the_sweep_opened_is_passed_over_by_all_and_not_by_name(register: Path) -> None:
    done = _check("--all", register)
    assert done.returncode == 1
    assert "BL-203" in done.stdout and "BL-250" not in done.stdout
    assert _check("--entries", "BL-250", register).returncode == 1
    register.write_text(
        _REGISTER.replace("2026-12-26 (sweep of 2026-12-26)", "2027-01-01 (sweep of 2026-12-31)")
    )
    assert _check("--all", register).returncode == 0


def test_another_sweeps_stamp_is_not_this_ones(register: Path) -> None:
    done = subprocess.run(
        [sys.executable, str(_SCRIPT), "--sweep", "2026-12-26", "--entries", "BL-203", register],
        capture_output=True,
        timeout=60,
    )
    assert done.returncode == 0


@pytest.mark.parametrize("unknown", ["BL-263", "BL-000", "BL-SP-099", "BL-2O3", "", "DEC-203"])
def test_an_id_that_never_existed_is_an_error_and_not_a_pass(register: Path, unknown: str) -> None:
    done = _check("--entries", f"BL-210,{unknown}", register)
    assert done.returncode == 2
    assert done.stderr.strip()


@pytest.mark.parametrize("content", [None, "", "# Something else\n", b"\xff\xfe\x00"])
def test_a_file_that_is_no_readable_register_is_an_error(tmp_path: Path, content) -> None:
    path = tmp_path / "backlog.md"
    if content is not None:
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
    done = _check("--all", path)
    assert done.returncode == 2
    assert "Traceback" not in done.stderr


def test_it_wants_entries_or_all_and_a_date(register: Path) -> None:
    assert _check(register).returncode == 2
    assert _check("--all", "--entries", "BL-203", register).returncode == 2
    done = subprocess.run(
        [sys.executable, str(_SCRIPT), "--sweep", "lately", "--all", str(register)],
        capture_output=True,
        timeout=60,
    )
    assert done.returncode == 2


def test_it_reads_and_never_writes(register: Path) -> None:
    register.chmod(0o400)
    register.parent.chmod(0o500)
    try:
        before = (register.read_bytes(), register.stat().st_mtime_ns)
        _check("--all", register)
        assert (register.read_bytes(), register.stat().st_mtime_ns) == before
        assert [path.name for path in register.parent.iterdir()] == ["backlog.md"]
    finally:
        register.parent.chmod(0o700)
