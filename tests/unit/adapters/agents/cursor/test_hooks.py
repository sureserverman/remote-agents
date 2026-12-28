"""The legacy Cursor hook is installed no more, and an entry an older release wrote is collected.

Cursor's `hooks.json` holds flat entries under each event (`{"command": ...}`), not Claude's
groups, beside whatever hooks its owner has. Releases before 0.89.0 wrote one `stop` entry
there; `install-agent-hooks --provider grok` takes it out, because the installer remembers
every file it has written to (DEC-051).
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from remote_agents.adapters.agents import registry
from remote_agents.adapters.agents.cursor.hooks import GROK_PROVIDER
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.agent_event import HOOK_COMMAND_PROVIDERS, HOOK_PROVIDERS
from remote_agents.bootstrap import main

#: The owner's real file on the measuring host, as it stood on 2026-10-09: the planning
#: plugin's own `stop` and `beforeShellExecution` entries, which must survive every write.
_FOREIGN = {
    "version": 1,
    "hooks": {
        "stop": [
            {
                "type": "command",
                "command": "/home/user/.cursor/plugins/local/planning/hooks/plan-continue.sh",
                "timeout": 10,
                "loop_limit": 25,
            }
        ],
        "beforeShellExecution": [
            {
                "type": "command",
                "command": "/home/user/.cursor/plugins/local/planning/hooks/commit-gate.sh",
                "timeout": 30,
            }
        ],
    },
}

#: Exactly what 0.88.1 and earlier wrote, with an interpreter that has since moved.
_OURS = {"command": "/old/python -m remote_agents agent-event --provider cursor"}


def _render(document: object) -> bytes:
    return (json.dumps(document, indent=2) + "\n").encode()


def _with_ours(document: dict) -> dict:
    hooks = document.get("hooks", {})
    return {**document, "hooks": {**hooks, "stop": [*hooks.get("stop", []), _OURS]}}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a Grok root, which is all `--provider grok` needs to install."""
    (tmp_path / ".grok").mkdir()
    (tmp_path / ".cursor").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GROK_HOME", raising=False)
    return tmp_path


def _legacy(home: Path, content: bytes) -> Path:
    path = home / ".cursor" / "hooks.json"
    path.write_bytes(content)
    path.chmod(0o640)
    return path


@pytest.mark.parametrize("removing", [False, True], ids=["install", "remove"])
def test_the_grok_installer_takes_out_the_entry_an_older_release_wrote(
    home: Path, capsys: pytest.CaptureFixture[str], removing: bool
) -> None:
    path = _legacy(home, _render(_with_ours(_FOREIGN)))
    arguments = ["install-agent-hooks", "--provider", "grok"]

    assert main([*arguments, "--remove"] if removing else arguments) == 0

    assert path.read_bytes() == _render(_FOREIGN), "the owner's own hooks survive byte for byte"
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert str(path) in capsys.readouterr().out, "the removal is named, not silent"
    native = home / ".grok" / "hooks" / "remote-agents.json"
    assert registry.grok_hook_state(native) == ("missing" if removing else "installed")


def test_an_entry_that_was_the_only_hook_leaves_the_file_and_its_version(home: Path) -> None:
    path = _legacy(home, _render(_with_ours({"version": 1})))

    assert main(["install-agent-hooks", "--provider", "grok"]) == 0

    assert json.loads(path.read_text()) == {"version": 1}


@pytest.mark.parametrize(
    "document",
    [
        _FOREIGN,
        {"version": 1, "hooks": {}},
        {"version": 1, "hooks": {"stop": None}},
        # An entry carrying any key but `command` is one the installer did not write.
        {"version": 1, "hooks": {"stop": [{**_OURS, "timeout": 5}]}},
    ],
    ids=["foreign", "empty-hooks", "null-stop", "hand-edited"],
)
def test_a_file_holding_no_entry_of_ours_is_not_rewritten(
    home: Path, capsys: pytest.CaptureFixture[str], document: dict
) -> None:
    path = _legacy(home, _render(document))
    before = path.stat().st_mtime_ns, path.stat().st_ino

    assert main(["install-agent-hooks", "--provider", "grok"]) == 0

    assert path.read_bytes() == _render(document)
    assert (path.stat().st_mtime_ns, path.stat().st_ino) == before
    assert str(path) not in capsys.readouterr().out


def test_a_broken_file_naming_our_command_is_named_and_grok_is_still_installed(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = _render(_with_ours(_FOREIGN))[:-3]
    path = _legacy(home, broken)

    assert main(["install-agent-hooks", "--provider", "grok"]) == 0

    assert path.read_bytes() == broken
    assert f"{path} is not valid JSON" in capsys.readouterr().out
    native = home / ".grok" / "hooks" / "remote-agents.json"
    assert registry.grok_hook_state(native) == "installed"


def test_no_legacy_file_is_created_or_mentioned(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["install-agent-hooks", "--provider", "grok"]) == 0

    assert not (home / ".cursor" / "hooks.json").exists()
    assert ".cursor" not in capsys.readouterr().out


@pytest.mark.parametrize("content", [b"{not json", b'{"hooks":   {"stop": 5}}', b"[]"])
def test_a_hand_written_file_with_nothing_of_ours_costs_no_word(
    home: Path, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    """Only a file that names this project is worth a line on every install."""
    path = _legacy(home, content)

    assert main(["install-agent-hooks", "--provider", "grok"]) == 0

    assert path.read_bytes() == content
    assert str(path) not in capsys.readouterr().out


def test_our_entry_in_a_file_that_cannot_be_put_back_exactly_is_named(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    content = _render(_with_ours(_FOREIGN)).replace(b'"version": 1', b'"version":    1')
    path = _legacy(home, content)

    assert main(["install-agent-hooks", "--provider", "grok"]) == 0

    assert path.read_bytes() == content
    said = capsys.readouterr().out
    assert f"the formatting of {path} cannot be reproduced exactly" in said


def test_a_pipe_where_the_legacy_file_stood_does_not_hang_the_installer(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = home / ".cursor" / "hooks.json"
    os.mkfifo(path)

    assert main(["install-agent-hooks", "--provider", "grok"]) == 0

    assert f"{path} is not a regular file" in capsys.readouterr().out


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads through any mode")
@pytest.mark.parametrize("sealed", ["folder", "file"])
def test_a_legacy_file_this_user_may_not_read_is_named(
    home: Path, capsys: pytest.CaptureFixture[str], sealed: str
) -> None:
    path = _legacy(home, _render(_with_ours(_FOREIGN)))
    target = path.parent if sealed == "folder" else path
    mode = stat.S_IMODE(target.stat().st_mode)
    target.chmod(0)
    try:
        assert main(["install-agent-hooks", "--provider", "grok"]) == 0
    finally:
        target.chmod(mode)

    assert f"cannot read {path}" in capsys.readouterr().out
    assert path.read_bytes() == _render(_with_ours(_FOREIGN))


@pytest.mark.parametrize("other", ["settings", "grok-home", "provider"])
def test_only_the_real_grok_install_touches_the_legacy_file(
    home: Path, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    """A drill names its own file, by option or by `GROK_HOME`, and must not reach the owner's."""
    content = _render(_with_ours(_FOREIGN))
    path = _legacy(home, content)
    elsewhere = home / "elsewhere" / "hooks.json"
    elsewhere.parent.mkdir()
    (home / ".codex").mkdir()
    if other == "grok-home":
        (home / "elsewhere" / "hooks").mkdir()
        monkeypatch.setenv("GROK_HOME", str(home / "elsewhere"))
    arguments = {
        "grok-home": ["--provider", "grok"],
        "settings": ["--provider", "grok", "--settings", str(elsewhere)],
        "provider": ["--provider", "codex"],
    }[other]

    assert main(["install-agent-hooks", *arguments]) == 0

    assert path.read_bytes() == content


@pytest.mark.parametrize("spelled", (["--provider", "cursor"], ["--provider=cursor"]))
def test_the_legacy_provider_is_refused_naming_grok(
    spelled: list[str], home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Told what to run instead: a list of names with `grok` in it does not say which one."""
    with pytest.raises(SystemExit) as stopped:
        main(["install-agent-hooks", *spelled])

    assert stopped.value.code == 2
    said = capsys.readouterr().err
    assert "`grok` replaced it: use --provider grok" in said
    assert not (home / ".grok" / "hooks" / "remote-agents.json").exists()
    assert not (home / ".cursor" / "hooks.json").exists()


def test_the_legacy_provider_records_nothing(home: Path) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["agent-event", "--provider", "cursor"])

    assert stopped.value.code == 2


def test_a_name_that_was_never_a_provider_is_not_told_that_grok_replaced_it(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        main(["install-agent-hooks", "--provider", "some-other"])

    said = capsys.readouterr().err
    assert "replaced" not in said and "some-other" not in said
    # argparse quotes the choices in some releases of 3.14 and not in others.
    assert "choose from claude, codex, opencode, grok" in said.replace("'", "")


def test_every_pin_of_the_closed_hook_provider_set_agrees() -> None:
    """One name list for `agent-event`, `install-agent-hooks` and `session-id`."""
    assert set(HOOK_COMMAND_PROVIDERS) == set(registry._PROVIDERS) == set(HOOK_PROVIDERS)
    assert "cursor" not in registry._PROVIDERS and hook_licence("cursor") is None
    retired = {file.name for file in GROK_PROVIDER.retired_files}
    assert retired == {"cursor"} and not retired & set(registry._PROVIDERS)
