"""Fixtures proving the prohibited-control-surface sweep fails for each defect class."""

from __future__ import annotations

from pathlib import Path

import pytest
from check_surface import scan


@pytest.mark.parametrize(
    ("relative_path", "content", "expected"),
    (
        (
            "src/remote_agents/remote.py",
            "def send_keystroke(): pass\n",
            "prohibited remote surface",
        ),
        (
            "src/remote_agents/remote.py",
            "import subprocess\nsubprocess.run('x', shell=True)\n",
            "shell subprocess invocation",
        ),
        ("src/remote_agents/remote.py", "import os\nos.system('x')\n", "legacy shell invocation"),
        (
            "src/remote_agents/remote.py",
            "import asyncio\nasyncio.create_subprocess_shell('x')\n",
            "async shell invocation",
        ),
        ("config/telegram.env", "REMOTE_AGENTS_TELEGRAM_BOT_TOKEN=secret\n", "secret literal"),
        ("config/config.toml", "bot_token = 'secret'\n", "secret literal"),
        ("systemd/remote-agents.service", "ExecStart=x --yolo\n", "prohibited remote surface"),
    ),
)
def test_surface_sweep_rejects_every_prohibited_defect_class(
    tmp_path, relative_path: str, content: str, expected: str
) -> None:
    path = tmp_path / relative_path
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")

    findings = scan(tmp_path)

    assert any(expected in finding.reason for finding in findings)


def test_current_repository_exposes_only_the_approved_remote_surface() -> None:
    assert scan(Path(__file__).parents[2]) == ()


_REVIEWED = """_PERMISSION_ARGUMENTS: Mapping[str, object] = MappingProxyType(
    {
        "agy": MappingProxyType(
            {
                PermissionPreset.FULL_ACCESS: ("--dangerously-skip-permissions",),
            }
        ),
    }
)
"""
_FLAG = '"--dangerously-skip-permissions"'
#: The same words to Python, over two lines, with another flag beside the first.
_SPLIT = '"--dangerously-skip-"  # --yolo\n' + " " * 90 + '"permissions"'


@pytest.mark.parametrize(
    ("where", "changed"),
    (
        ("src/remote_agents/remote.py", _REVIEWED),
        ("src/remote_agents/other/domain/profiles.py", _REVIEWED),
        ("src/remote_agents/domain/profiles.py", _REVIEWED.replace("FULL_ACCESS", "ASK")),
        ("src/remote_agents/domain/profiles.py", _REVIEWED.replace('"agy"', '"claude"')),
        ("src/remote_agents/domain/profiles.py", _REVIEWED.replace("_PERMISSION", "_OTHER")),
        ("src/remote_agents/domain/profiles.py", _REVIEWED.replace(",),", ', "--more"),')),
        ("src/remote_agents/domain/profiles.py", _REVIEWED + f"MORE = ({_FLAG},)\n"),
        ("src/remote_agents/domain/profiles.py", _REVIEWED.replace(",),", ",),  # " + _FLAG)),
        ("src/remote_agents/domain/profiles.py", _REVIEWED + _REVIEWED),
        ("src/remote_agents/domain/profiles.py", _REVIEWED + "FLAG = '--yolo'\n"),
        ("src/remote_agents/domain/profiles.py", _REVIEWED.replace(_FLAG, _SPLIT)),
    ),
    ids=(
        "another file",
        "a file of that name",
        "another choice",
        "another agent",
        "another table",
        "one more argument",
        "a second place",
        "a comment beside it",
        "a second table",
        "another flag",
        "a flag in two parts",
    ),
)
def test_the_one_reviewed_flag_is_allowed_on_its_row_alone(tmp_path, where, changed) -> None:
    reviewed = tmp_path / "good" / "src/remote_agents/domain/profiles.py"
    path = tmp_path / "bad" / where
    for file, content in ((reviewed, _REVIEWED), (path, changed)):
        file.parent.mkdir(parents=True)
        file.write_text(content, encoding="utf-8")

    assert scan(tmp_path / "good") == ()
    assert any("prohibited remote surface" in one.reason for one in scan(tmp_path / "bad"))


def test_no_other_permission_bypass_literal_is_allowed_in_the_profiles_module(tmp_path):
    """Codex's left with the flag (v0.70.0): it is told its preset after the launch."""
    path = tmp_path / "src/remote_agents/domain/profiles.py"
    path.parent.mkdir(parents=True)
    path.write_text('FLAGS = {"codex": ("--dangerously-bypass-approvals-and-sandbox",)}\n')
    assert any("prohibited remote surface" in finding.reason for finding in scan(tmp_path))
