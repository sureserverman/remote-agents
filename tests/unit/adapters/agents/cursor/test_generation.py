"""Whether a live `cursor-agent` pane runs Grok Build, read from the process itself.

Measured on 2026-12-07 (Stage 2 premise worksheet): a Grok pane's argv[0] is the alias name, so
only its executable can say what it is: `/proc/<pid>/exe --version`. Anything else is
unverified, and gets no keys (DEC-177).
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from mac_processes import mac_process

from remote_agents.adapters.agents.cursor.generation import GROK as GROK_PROGRAM
from remote_agents.adapters.agents.cursor.generation import read_process_generation

#: A pane of the program the alias ran before Grok: a node process whose `exe` is root-owned.
_OTHER_CMDLINE = (
    "/home/owner/.local/bin/cursor-agent",
    "--disable-sigusr1",
    "--use-system-ca",
    "/home/owner/.local/share/cursor-agent/versions/2026.12.04-3564be9/index.js",
)
_GROK_VERSION = "grok 2.0.13 (c886b8920efa, public 1.0.104) [unified]"


def _process(proc: Path, pid: int, cmdline: tuple[str, ...], exe: Path | None) -> Path:
    directory = proc / str(pid)
    directory.mkdir(parents=True)
    (directory / "cmdline").write_bytes(b"".join(arg.encode() + b"\0" for arg in cmdline))
    if exe is not None:
        (directory / "exe").symlink_to(exe)
    return directory


def _program(tmp_path: Path, name: str, body: str) -> Path:
    program = tmp_path / name
    program.write_text(f"#!/bin/sh\n{body}\n")
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    return program


def test_a_pane_of_the_program_before_grok_is_unverified(tmp_path) -> None:
    # No exe link: the real one is root-owned, and nothing may be read off its cmdline.
    _process(tmp_path / "proc", 41, _OTHER_CMDLINE, exe=None)

    assert read_process_generation(41, proc=tmp_path / "proc") is None


def test_a_grok_pane_reads_as_grok_from_its_executable(tmp_path) -> None:
    grok = _program(tmp_path, "agent-host", f'echo "{_GROK_VERSION}"')
    _process(tmp_path / "proc", 42, ("cursor-agent",), exe=grok)

    assert read_process_generation(42, proc=tmp_path / "proc") == GROK_PROGRAM


def test_an_unrecognized_version_is_unverified(tmp_path) -> None:
    other = _program(tmp_path, "other", 'echo "2026.12.04-3564be9"')
    _process(tmp_path / "proc", 43, ("cursor-agent",), exe=other)

    assert read_process_generation(43, proc=tmp_path / "proc") is None


def test_a_grok_word_that_is_not_the_version_line_is_unverified(tmp_path) -> None:
    other = _program(tmp_path, "other", 'echo "not grok 2.0.13"')
    _process(tmp_path / "proc", 44, ("cursor-agent",), exe=other)

    assert read_process_generation(44, proc=tmp_path / "proc") is None


def test_a_gone_process_is_unverified(tmp_path) -> None:
    (tmp_path / "proc").mkdir()

    assert read_process_generation(45, proc=tmp_path / "proc") is None


def test_an_unreadable_executable_is_unverified(tmp_path) -> None:
    _process(tmp_path / "proc", 46, ("cursor-agent",), exe=tmp_path / "missing-binary")

    assert read_process_generation(46, proc=tmp_path / "proc") is None


def test_an_executable_that_hangs_is_unverified_within_the_bound(tmp_path) -> None:
    stuck = _program(tmp_path, "stuck", "sleep 30")
    _process(tmp_path / "proc", 47, ("cursor-agent",), exe=stuck)

    assert read_process_generation(47, proc=tmp_path / "proc", timeout=0.5) is None


@pytest.mark.parametrize("pid", [0, -1])
def test_a_non_positive_pid_is_unverified(tmp_path, pid) -> None:
    assert read_process_generation(pid, proc=tmp_path) is None


def test_the_probe_runs_with_an_empty_environment(tmp_path) -> None:
    """The probe is diagnosis (DEC-002): nothing of the service's environment reaches it."""
    leak = tmp_path / "leak"
    grok = _program(tmp_path, "agent-host", f'env > {leak}\necho "{_GROK_VERSION}"')
    _process(tmp_path / "proc", 49, ("cursor-agent",), exe=grok)
    os.environ["RA_TEST_SECRET_SHOULD_NOT_PASS"] = "1"
    try:
        assert read_process_generation(49, proc=tmp_path / "proc") == GROK_PROGRAM
    finally:
        del os.environ["RA_TEST_SECRET_SHOULD_NOT_PASS"]
    assert "RA_TEST_SECRET_SHOULD_NOT_PASS" not in leak.read_text()


def test_a_grok_pane_on_macos_reads_as_grok_from_the_process_table(tmp_path, monkeypatch) -> None:
    """BL-208: macOS has no `/proc`, so no pane was ever verified and no press could work."""
    grok = _program(tmp_path, "agent-host", f'echo "{_GROK_VERSION}"')
    proc = mac_process(monkeypatch, tmp_path, 51, grok)

    assert read_process_generation(51, proc=proc) == GROK_PROGRAM
    assert "-p 51 " in (tmp_path / "lsof.asked").read_text()


@pytest.mark.parametrize("case", ("another", "replaced", "deleted", "gone", "no-lsof"))
def test_a_macos_process_that_cannot_be_verified_is_not_grok(tmp_path, monkeypatch, case) -> None:
    grok = _program(tmp_path, "agent-host", f'echo "{_GROK_VERSION}"')
    other = _program(tmp_path, "other", 'echo "2026.10.22-27dcf5f"')
    running = {"another": other, "gone": None}.get(case, grok)
    proc = mac_process(monkeypatch, tmp_path, 52, running)
    if case == "replaced":
        # The name now leads to another file, which is not what the pane runs.
        newer = _program(tmp_path, "newer", f'echo "{_GROK_VERSION}"')
        newer.replace(grok)
    if case == "deleted":
        grok.unlink()
    if case == "no-lsof":
        (tmp_path / "lsof").unlink()

    assert read_process_generation(52, proc=proc) is None


def test_linux_still_reads_proc_and_asks_no_process_table(tmp_path, monkeypatch) -> None:
    grok = _program(tmp_path, "agent-host", f'echo "{_GROK_VERSION}"')
    mac_process(monkeypatch, tmp_path, 53, grok)
    _process(tmp_path / "proc", 54, ("cursor-agent",), exe=grok)

    assert read_process_generation(54, proc=tmp_path / "proc") == GROK_PROGRAM
    assert read_process_generation(53, proc=tmp_path / "proc") is None
    assert not (tmp_path / "lsof.asked").exists()
