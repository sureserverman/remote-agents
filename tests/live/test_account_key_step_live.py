"""Live drill: the owner enters a key in the real console, and it is stored privately (WF-LIM-003).

Headless, `tests/unit/adapters/tui/test_account_key_step.py` drives the step over fakes. What it
cannot show is the real program over the real file: the key's bytes and the file's mode, and that
neither the terminal nor tmux's own buffers ever held the key.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). The server is `scripts/dev/drill_tmux.sh`'s, with a
throwaway HOME and TMUX_TMPDIR, so nothing of the owner's is read or written. The key is made up
and its account stays off, so nothing is sent to a provider. No bot token, no agent.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_PYTHON = _ROOT / ".venv" / "bin" / "python3"
#: Synthetic (GDEC-SEC-001).
KEY = "key-not-real-live-000"
_ACCOUNT = "Ollama Cloud limits: "
_CONFIG = """[paths]
dev_root = "{home}/dev"
registry_path = "{home}/registry.yaml"
database_path = "{home}/.local/state/remote-agents/sessions.sqlite3"

[limits]
max_label_length = 40
project_page_size = 10
activity_poll_seconds = 30
activity_quiet_polls = 3
"""


def _home(root: Path) -> Path:
    home = root / "home"
    for folder in ("dev", ".config/remote-agents", ".local/state/remote-agents"):
        (home / folder).mkdir(parents=True)
    (home / "registry.yaml").write_text("version: 1\nprojects: []\n", encoding="utf-8")
    (home / ".config/remote-agents/config.toml").write_text(
        _CONFIG.format(home=home), encoding="utf-8"
    )
    return home


def test_a_key_entered_in_the_real_console_is_stored_privately_and_never_shown(
    tmp_path: Path,
) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    if shutil.which("tmux") is None:
        pytest.skip("BLOCKED: tmux is not installed")
    sockets = tmp_path / "s"
    sockets.mkdir()
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("REMOTE_AGENTS_", "TMUX", "PI_"))
    }
    env |= {"HOME": str(_home(tmp_path)), "TMUX_TMPDIR": str(sockets)}
    done = subprocess.run(
        [str(_ROOT / "scripts/dev/drill_tmux.sh"), "key", sys.executable, __file__],
        env=env,
        capture_output=True,
        text=True,
        timeout=150,
        check=False,
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"
    assert KEY not in done.stdout + done.stderr


# --- run by the drill, with its server in $RA_DRILL_SOCKET -----------------------------------


def _tmux(*argv: str, given: str | None = None) -> str:
    return subprocess.run(
        ["tmux", "-L", os.environ["RA_DRILL_SOCKET"], *argv],
        check=True,
        capture_output=True,
        text=True,
        input=given,
    ).stdout


def _screen() -> str:
    return _tmux("capture-pane", "-p", "-t", "drill:")


def _said() -> str:
    return " ".join(_screen().split())


def _until(text: str, seconds: float = 30.0) -> str:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if text in (said := _said()):
            return said
        time.sleep(0.2)
    raise SystemExit(f"{text!r} was never drawn:\n{_screen()}")


def _key(*keys: str) -> None:
    for key in keys:
        _tmux("send-keys", "-t", "drill:", key)
        time.sleep(0.5)


def _strip() -> str:
    """What is under the rule below the list."""
    return " ".join(re.split(r"─{6,}", _screen())[-1].split())


def _open_the_account() -> None:
    for _ in range(40):
        if _strip().startswith(_ACCOUNT):
            break
        _key("Down")
    if not _strip().startswith(_ACCOUNT):
        raise SystemExit(f"no row of the account:\n{_screen()}")
    _key("Enter")
    _until("WHERE ITS KEY IS LOOKED FOR")


def _drill() -> None:
    home = Path(os.environ["HOME"])
    stored = home / ".config/remote-agents/account-keys.json"
    _tmux("resize-window", "-t", "drill:", "-x", "110", "-y", "45")
    _tmux("send-keys", "-t", "drill:", f"exec {_PYTHON} -m remote_agents tui", "Enter")
    _until("Limits", 60.0)
    time.sleep(1.5)
    _key(",")
    _until("USAGE LIMITS")

    # Escape in the field keeps nothing.
    _open_the_account()
    _key("Down", "Enter")
    _until("then press enter")
    _tmux("send-keys", "-t", "drill:", "-l", KEY)
    time.sleep(0.5)
    assert KEY not in _screen() and "•" * len(KEY) in _screen(), _screen()
    _key("Escape")
    _until("USAGE LIMITS")
    assert not stored.exists()

    # A paste of two lines is refused whole, and one of one line is taken.
    _open_the_account()
    _key("Down", "Enter")
    _until("then press enter")
    for text, answer in ((f"{KEY}\nmore", "was not accepted"), (KEY, "•" * len(KEY))):
        _tmux("load-buffer", "-b", "pasted", "-", given=text)
        _tmux("paste-buffer", "-p", "-d", "-b", "pasted", "-t", "drill:")
        _until(answer)
        assert not stored.exists()
    _key("Enter")
    _until("Your own key is stored. This account is off.")
    assert json.loads(stored.read_text(encoding="utf-8")) == {"ollama-cloud": KEY}
    assert stat.S_IMODE(stored.stat().st_mode) == 0o600
    assert re.search(r"own key\s+read when this is on", _screen()), _screen()
    assert KEY not in _tmux("capture-pane", "-p", "-S", "-", "-t", "drill:")
    assert KEY not in _tmux("list-buffers")

    # And it is removed on one press.
    _key("Down", "Enter")
    _until("Your own key was removed.")
    assert not stored.exists()
    config = (home / ".config/remote-agents/config.toml").read_text(encoding="utf-8")
    assert "limit_accounts" not in config, "the account was turned on"
    _key("C-q")


if __name__ == "__main__":
    _drill()
