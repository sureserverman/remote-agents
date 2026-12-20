"""Which CLI generation a live `cursor-agent` pane runs, read from the process itself.

The shapes are the ones measured on 2026-12-07 (Stage 2 premise worksheet): a legacy Cursor
pane is a non-dumpable node process whose `environ` and `exe` are root-owned, and whose
cmdline names `…/cursor-agent/versions/<build>/index.js`. A Grok pane's argv[0] is the alias
name, so only its executable can say what it is: `/proc/<pid>/exe --version`.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from remote_agents.adapters.agents.cursor.generation import CURSOR as CURSOR_PROGRAM
from remote_agents.adapters.agents.cursor.generation import GROK as GROK_PROGRAM
from remote_agents.adapters.agents.cursor.generation import read_process_generation

_LEGACY_CMDLINE = (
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


def test_a_legacy_cursor_pane_reads_as_cursor_from_its_cmdline_alone(tmp_path) -> None:
    # No exe link at all: the real one is root-owned, so the reader must not need it.
    _process(tmp_path / "proc", 41, _LEGACY_CMDLINE, exe=None)

    assert read_process_generation(41, proc=tmp_path / "proc") == CURSOR_PROGRAM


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


def test_an_index_js_outside_cursor_versions_is_not_legacy_evidence(tmp_path) -> None:
    other = _program(tmp_path, "node", 'echo "v22.11.0"')
    _process(tmp_path / "proc", 48, ("node", "/srv/app/index.js"), exe=other)

    assert read_process_generation(48, proc=tmp_path / "proc") is None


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
