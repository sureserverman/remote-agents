"""What the installer will touch of Antigravity's configuration, and what its hook may say.

`hooks.json` is read by every Antigravity session on the host, the owner's own included. So a file
that is not plainly the owner's is refused, and the command installed there prints nothing: words
on standard output could decide a tool call (DEC-192).
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.hook_settings import HookInstallError
from remote_agents.adapters.agents.registry import (
    default_settings_path,
    hook_state,
    install_agent_hooks,
    remove_agent_hooks,
)
from remote_agents.ports.hook_review import HookState
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

PAYLOADS = Path(__file__).parents[1] / "provider_contract" / "fixtures" / "agy"
EVENTS = sorted(
    path for path in PAYLOADS.glob("*.json") if "hookEventName" in json.loads(path.read_bytes())
)
OWNERS = b'{\n  "bell": {\n    "Stop": []\n  }\n}\n'


@pytest.fixture
def hooks(tmp_path: Path) -> Path:
    path = default_settings_path(tmp_path, provider="agy", environment={})
    path.parent.mkdir(parents=True)
    path.write_bytes(OWNERS)
    return path


def _refused(path: Path, match: str) -> None:
    for act in (install_agent_hooks, remove_agent_hooks):
        with pytest.raises(HookInstallError, match=match):
            act(path, provider="agy")
    assert hook_state("agy", path) is HookState.UNREADABLE


@pytest.mark.parametrize("linked", ["the file", "config", ".gemini"])
def test_a_link_on_the_way_to_the_hooks_is_refused(
    tmp_path: Path, hooks: Path, linked: str
) -> None:
    link = {"the file": hooks, "config": hooks.parent, ".gemini": hooks.parent.parent}[linked]
    link.rename(tmp_path / "elsewhere")
    link.symlink_to(tmp_path / "elsewhere")

    _refused(hooks, "symlink")

    assert link.is_symlink() and hooks.read_bytes() == OWNERS


def test_a_link_to_nothing_is_refused_and_makes_nothing(tmp_path: Path, hooks: Path) -> None:
    hooks.unlink()
    hooks.symlink_to(tmp_path / "nowhere")

    _refused(hooks, "symlink")

    assert not (tmp_path / "nowhere").exists()


def test_a_link_put_there_after_the_check_is_never_written_through(
    tmp_path: Path, hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check and the write are two acts; whatever comes between them, only our file changes."""
    from remote_agents.adapters.agents import named_hook_entry

    target = tmp_path / "somebody"
    target.write_bytes(OWNERS)
    write = named_hook_entry._write_atomically

    def swapped(path: Path, *arguments, **named) -> None:
        path.unlink()
        path.symlink_to(target)
        write(path, *arguments, **named)

    monkeypatch.setattr(named_hook_entry, "_write_atomically", swapped)
    install_agent_hooks(hooks, provider="agy")

    assert target.read_bytes() == OWNERS
    assert not hooks.is_symlink()


@pytest.mark.parametrize("theirs", ["the file", "config", ".gemini"])
def test_what_belongs_to_another_user_is_refused(
    hooks: Path, monkeypatch: pytest.MonkeyPatch, theirs: str
) -> None:
    other = {"the file": hooks, "config": hooks.parent, ".gemini": hooks.parent.parent}[theirs]
    real = Path.stat

    def owned_by_another(self: Path, **options: bool) -> os.stat_result:
        found = real(self, **options)
        if self != other:
            return found
        fields = list(found)
        fields[stat.ST_UID] = found.st_uid + 1
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", owned_by_another)
    _refused(hooks, "belongs to another user")
    monkeypatch.undo()

    assert hooks.read_bytes() == OWNERS


def test_a_pipe_in_its_place_is_refused_and_not_waited_for(hooks: Path) -> None:
    hooks.unlink()
    os.mkfifo(hooks)
    _refused(hooks, "regular")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_a_closed_folder_is_refused(hooks: Path) -> None:
    hooks.parent.chmod(0o000)
    try:
        _refused(hooks, "ermission")
    finally:
        hooks.parent.chmod(0o700)
    assert hooks.read_bytes() == OWNERS


def test_a_file_that_changed_meanwhile_is_left_as_it_is(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from remote_agents.adapters.agents import named_hook_entry

    check = named_hook_entry._refuse_if_changed_since_it_was_read
    newer = OWNERS.replace(b"bell", b"horn")

    def written_first(path: Path, expected: bytes | None) -> None:
        path.write_bytes(newer)
        check(path, expected)

    monkeypatch.setattr(named_hook_entry, "_refuse_if_changed_since_it_was_read", written_first)
    with pytest.raises(HookInstallError, match="changed while"):
        install_agent_hooks(hooks, provider="agy")

    assert hooks.read_bytes() == newer


@pytest.mark.parametrize("managed", [True, False], ids=["our session", "the owner's own"])
@pytest.mark.parametrize("payload", EVENTS, ids=lambda path: path.stem)
def test_the_installed_command_prints_nothing_for_any_event(
    tmp_path: Path, payload: Path, managed: bool
) -> None:
    """Run as Antigravity runs it: the very words of the file, through `sh`."""
    path = default_settings_path(tmp_path, provider="agy", environment={})
    path.parent.mkdir(parents=True)
    install_agent_hooks(path, provider="agy", activity_directory=tmp_path / "spool")
    entry = json.loads(path.read_bytes())["remote-agents"]
    (group,) = entry["PreToolUse"]
    (handler,) = group["hooks"]
    environment = {k: v for k, v in os.environ.items() if k != SESSION_ID_VARIABLE}
    if managed:
        environment[SESSION_ID_VARIABLE] = "s-42"

    ran = subprocess.run(
        ["sh", "-c", handler["command"]],
        input=payload.read_bytes(),
        capture_output=True,
        env=environment,
        timeout=30,
    )

    assert (ran.returncode, ran.stdout, ran.stderr) == (0, b"", b"")


def test_the_licence_never_lets_an_event_wait_for_an_answer() -> None:
    licence = hook_licence("agy")
    assert licence is not None and licence.awaits_answer is None


def test_the_installed_command_is_this_interpreter_s_and_names_nothing_else(hooks: Path) -> None:
    install_agent_hooks(hooks, provider="agy")
    commands = set(_commands(json.loads(hooks.read_bytes())["remote-agents"]))
    assert commands == {f"{sys.executable} -I -m remote_agents agent-event --provider agy"}


def _commands(held: object) -> list[str]:
    if isinstance(held, dict):
        found = [held["command"]] if "command" in held else []
        return found + [each for value in held.values() for each in _commands(value)]
    return [each for value in held for each in _commands(value)] if isinstance(held, list) else []
