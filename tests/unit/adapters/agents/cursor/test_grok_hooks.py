import json
import os
import stat
import sys
from pathlib import Path

import pytest

from remote_agents.adapters.agents import registry
from remote_agents.bootstrap import main


def test_grok_native_hook_round_trip(tmp_path):
    path = tmp_path / "directory with spaces" / "hooks.json"
    path.parent.mkdir()
    foreign = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}}
    original = json.dumps(foreign, indent=2) + "\n"
    path.write_text(original)
    path.chmod(0o640)
    args = ["install-agent-hooks", "--provider", "grok", "--settings", str(path)]
    assert registry.grok_hook_state(path) == "missing"
    assert main(args) == 0
    first = path.read_bytes()
    assert main(args) == 0
    assert first == path.read_bytes()
    assert registry.grok_hook_state(path) == "installed"
    assert len(json.loads(first)["hooks"]["Stop"]) == 2
    assert main([*args, "--remove"]) == 0
    assert main([*args, "--remove"]) == 0
    assert path.read_text() == original
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_upgrade_and_interrupted_write_preserve_owned_and_foreign_files(tmp_path, monkeypatch):
    path = tmp_path / "hooks.json"
    sibling = tmp_path / "foreign.json"
    sibling.write_bytes(b"{}\n")
    registry.install_agent_hooks(path, executable=Path("/retired/python"), provider="grok")
    assert registry.grok_hook_state(path) == "unusable"
    before = path.read_bytes()
    with monkeypatch.context() as patch:

        def interrupted(*args):
            raise OSError("interrupted replace")

        patch.setattr(os, "replace", interrupted)
        with pytest.raises(registry.HookInstallError, match="interrupted replace"):
            registry.install_agent_hooks(path, provider="grok")
    assert path.read_bytes() == before
    registry.install_agent_hooks(path, provider="grok")
    assert "/retired/python" not in path.read_text()
    assert sys.executable in path.read_text()
    assert sibling.read_bytes() == b"{}\n"
    assert not list(tmp_path.glob("*.tmp")) and not list(tmp_path.glob(".*.tmp"))


def test_a_linked_hook_file_is_never_followed(tmp_path):
    target = tmp_path / "foreign.json"
    target.write_text('{"hooks": {}}\n')
    link = tmp_path / "hooks.json"
    link.symlink_to(target)
    assert registry.grok_hook_state(link) == "unusable"
    with pytest.raises(registry.HookInstallError, match="symlink"):
        registry.install_agent_hooks(link, provider="grok")
    assert link.is_symlink()
    assert target.read_text() == '{"hooks": {}}\n'


def test_bad_json_is_never_replaced(tmp_path):
    path = tmp_path / "hooks.json"
    path.write_text("broken json")
    assert registry.grok_hook_state(path) == "unusable"
    with pytest.raises(registry.HookInstallError):
        registry.install_agent_hooks(path, provider="grok")
    assert path.read_text() == "broken json"


def test_a_link_above_the_grok_root_is_allowed(tmp_path):
    """A symlinked `/tmp`, `/var` or home sits above the root this installer owns."""
    real = tmp_path / "real home"
    (real / ".grok").mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    path = registry.default_settings_path(alias, provider="grok", environment={})
    registry.install_agent_hooks(path, provider="grok")
    assert registry.grok_hook_state(path) == "installed"
    registry.remove_agent_hooks(path, provider="grok")


@pytest.mark.parametrize("linked", [".grok", ".grok/hooks"])
def test_grok_rejects_ancestor_links_without_creating_files(tmp_path, linked):
    elsewhere = tmp_path / "unrelated"
    elsewhere.mkdir()
    link = tmp_path / linked
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(elsewhere, target_is_directory=True)
    path = registry.default_settings_path(tmp_path, provider="grok")
    assert registry.grok_hook_state(path) == "unusable"
    with pytest.raises(registry.HookInstallError, match="symlink"):
        registry.install_agent_hooks(path, provider="grok")
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize("fields", [{}, {"type": "http"}, {"type": "command", "timeout": 30}])
def test_remove_preserves_owner_entries_with_a_matching_command(tmp_path, fields):
    path = tmp_path / "hooks.json"
    entry = {
        **fields,
        "command": registry.agent_event_command(Path(sys.executable), provider="grok"),
    }
    original = json.dumps({"hooks": {"Stop": [{"hooks": [entry]}]}}, indent=2) + "\n"
    path.write_text(original)
    registry.install_agent_hooks(path, provider="grok")
    registry.remove_agent_hooks(path, provider="grok")
    assert path.read_text() == original


def test_native_grok_stop_has_no_licensed_effect_in_a_managed_pane(tmp_path):
    import subprocess

    spool = tmp_path / "activity"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "remote_agents",
            "agent-event",
            "--provider",
            "grok",
            "--activity-dir",
            str(spool),
        ],
        input=b'{"hook_event_name":"Stop","session_id":"root","status":"completed"}',
        capture_output=True,
        env={**os.environ, "REMOTE_AGENTS_SESSION_ID": "managed-root"},
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert not list(spool.rglob("*.json"))
    # The positive control: the same hook machinery, Claude's licence, Claude's own payload.
    control = subprocess.run(
        [
            sys.executable,
            "-m",
            "remote_agents",
            "agent-event",
            "--provider",
            "claude",
            "--activity-dir",
            str(spool),
        ],
        input=b'{"hook_event_name":"Stop","session_id":"root","last_assistant_message":"ok"}',
        capture_output=True,
        env={**os.environ, "REMOTE_AGENTS_SESSION_ID": "managed-root"},
        timeout=5,
    )
    assert control.returncode == 0, control.stderr
    assert [json.loads(p.read_text())["kind"] for p in spool.glob("*.json")] == ["completed"]


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_grouped_providers_own_entry_with_a_hand_added_timeout_is_still_ours(tmp_path, provider):
    """The exact-entry rule binds the dedicated Grok file only, not Claude's or Codex's."""
    path = registry.default_settings_path(tmp_path, provider=provider, environment={})
    path.parent.mkdir(parents=True, exist_ok=True)
    registry.install_agent_hooks(path, provider=provider)
    document = json.loads(path.read_text())
    for groups in document["hooks"].values():
        for group in groups:
            for entry in group["hooks"]:
                entry["timeout"] = 30
    path.write_text(json.dumps(document))
    registry.install_agent_hooks(path, provider=provider)
    assert path.read_text().count("agent-event") == json.dumps(document).count("agent-event")
    registry.remove_agent_hooks(path, provider=provider)
    assert "agent-event" not in path.read_text()


def test_grok_install_and_removal_preserve_claude_and_keep_legacy_cursor_working(tmp_path):
    """A home holding Claude, flat Cursor and a foreign Grok hook keeps all three byte for byte."""
    import shlex
    import subprocess

    home = tmp_path / "home with spaces"
    paths = {
        p: registry.default_settings_path(home, provider=p, environment={})
        for p in ("claude", "cursor", "grok")
    }
    for provider in ("claude", "cursor"):
        paths[provider].parent.mkdir(parents=True, exist_ok=True)
        registry.install_agent_hooks(paths[provider], provider=provider)
    foreign = paths["grok"].parent / "owner.json"
    foreign.parent.mkdir(parents=True)
    foreign.write_text('{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}}')
    paths["cursor"].chmod(0o640)

    def kept():
        files = (paths["claude"], paths["cursor"], foreign)
        return [(f.read_bytes(), stat.S_IMODE(f.stat().st_mode)) for f in files]

    before = kept()
    assert registry.grok_hook_state(paths["grok"]) == "missing"
    for _ in range(2):
        registry.install_agent_hooks(paths["grok"], provider="grok")
    assert registry.grok_hook_state(paths["grok"]) == "installed"
    assert [len(g["hooks"]) for g in json.loads(paths["grok"].read_text())["hooks"]["Stop"]] == [1]
    for _ in range(2):
        registry.remove_agent_hooks(paths["grok"], provider="grok")
    assert registry.grok_hook_state(paths["grok"]) == "missing"
    assert kept() == before
    # Legacy still works: the flat Cursor entry, run as written, records a completed stop.
    spool = tmp_path / "activity"
    [entry] = json.loads(paths["cursor"].read_text())["hooks"]["stop"]
    result = subprocess.run(
        [*shlex.split(entry["command"]), "--activity-dir", str(spool)],
        input=b'{"hook_event_name":"stop","status":"completed","conversation_id":"c"}',
        capture_output=True,
        env={**os.environ, "REMOTE_AGENTS_SESSION_ID": "legacy-root"},
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert [json.loads(p.read_text())["kind"] for p in spool.glob("*.json")] == ["completed"]


def test_the_installed_grok_hook_sends_every_event_its_licence_reads(tmp_path):
    from remote_agents.adapters.agents.hook_licences import hook_licence

    path = registry.default_settings_path(tmp_path, provider="grok", environment={})
    path.parent.parent.mkdir()
    registry.install_agent_hooks(path, provider="grok")
    installed = json.loads(path.read_text())["hooks"]
    assert set(installed) == set(hook_licence("grok").events)
    assert registry.grok_hook_state(path) == "installed"
    del installed["UserPromptSubmit"]
    path.write_text(json.dumps({"hooks": installed}))
    assert registry.grok_hook_state(path) == "unusable"
