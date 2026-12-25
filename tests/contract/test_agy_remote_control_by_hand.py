"""The runbook's hand command turns *Antigravity sessions start connected* off.

It is what is left when neither the bot nor the console answers, and `sed` says nothing where it
found nothing. So the line is taken out of the runbook and run. It leaves a key alone that is
dotted, in an inline table or in single quotes: the runbook's own check still prints `true` there,
and says to change the word by hand.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from remote_agents.config import read_start_connected

_ROOT = Path(__file__).resolve().parents[2]
_FILE = "~/.config/remote-agents/config.toml"

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the runbook gives it for Linux")


def _off_by_hand(path: Path) -> None:
    runbook = (_ROOT / "docs" / "operator-runbook.md").read_text(encoding="utf-8")
    commands = [row for row in runbook.splitlines() if row.startswith("sed ")]
    (line,) = [command for command in commands if "agy_start_connected" in command]
    assert line.endswith(f" {_FILE}")
    command = line.replace(_FILE, f"'{path}'")
    subprocess.run(["bash", "-c", command], check=True, timeout=20)


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize(
    "line",
    [
        "agy_start_connected = {}",
        "agy_start_connected={}",
        "  agy_start_connected  =  {}",
        "\tagy_start_connected = {} # on for the trip",
        '"agy_start_connected" = {}',
    ],
)
def test_each_spelling_on_a_line_of_its_own_is_turned_off(tmp_path, line, ending) -> None:
    path = tmp_path / "config.toml"
    whole = "[limits]\n\n[remote_control]\n" + line + "\n"
    path.write_text(whole.format("true"), newline=ending)
    assert read_start_connected(path, "agy_start_connected")
    _off_by_hand(path)
    assert not read_start_connected(path, "agy_start_connected")
    assert path.read_bytes() == whole.format("false").replace("\n", ending).encode()


def test_a_linked_file_is_changed_where_it_is(tmp_path) -> None:
    kept = tmp_path / "dotfiles.toml"
    kept.write_text("[remote_control]\nagy_start_connected=true\n")
    path = tmp_path / "config.toml"
    path.symlink_to(kept)
    _off_by_hand(path)
    assert path.is_symlink()
    assert not read_start_connected(kept, "agy_start_connected")
