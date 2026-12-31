import io
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from remote_agents.adapters.agents import registry
from remote_agents.adapters.agents.activity_spool import MAXIMUM_PAYLOAD_BYTES, spool_agent_event
from remote_agents.adapters.agents.cursor.grok_hooks import HOOK_LICENCE
from remote_agents.adapters.agents.turn_markers import FileConversationMarks
from remote_agents.application.activity import drain_activity
from remote_agents.bootstrap import main
from remote_agents.ports.agent_activity import ActivityKind, AgentActivity, BackgroundWork
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE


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


def test_grok_install_and_removal_preserve_claude_and_a_foreign_grok_hook(tmp_path):
    """A home holding Claude's hooks and a foreign Grok hook keeps both byte for byte."""
    home = tmp_path / "home with spaces"
    paths = {
        p: registry.default_settings_path(home, provider=p, environment={})
        for p in ("claude", "grok")
    }
    paths["claude"].parent.mkdir(parents=True, exist_ok=True)
    registry.install_agent_hooks(paths["claude"], provider="claude")
    foreign = paths["grok"].parent / "owner.json"
    foreign.parent.mkdir(parents=True)
    foreign.write_text('{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}}')
    paths["claude"].chmod(0o640)

    def kept():
        files = (paths["claude"], foreign)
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


_EVENTS = {
    "SessionStart",
    "UserPromptSubmit",
    "Stop",
    "StopFailure",
    "StopCancelled",
    "Notification",
}


def test_every_installed_event_is_licensed_and_remove_takes_all_of_them(tmp_path):
    """An installed event with no licence would run a hook on every turn and record nothing."""
    (tmp_path / ".grok").mkdir()
    path = registry.default_settings_path(tmp_path, provider="grok", environment={})
    registry.install_agent_hooks(path, provider="grok")
    assert set(json.loads(path.read_text())["hooks"]) == _EVENTS == set(HOOK_LICENCE.events)
    registry.remove_agent_hooks(path, provider="grok")
    assert not path.exists() or not json.loads(path.read_text()).get("hooks")


# --- a turn that ends while its own work runs ------------------------------------------------

_PAYLOADS = Path(__file__).parents[4] / "provider_contract" / "fixtures" / "cursor"
_PANE = "0b6f2c1e-5d7a-4c3b-9e8f-1a2b3c4d5e6f"
_ENTRY = {"id": "secret-id", "type": "shell", "status": "running", "description": "secret words"}


def _saved(name: str, **changes: object) -> dict[str, object]:
    return {**json.loads((_PAYLOADS / f"{name}.json").read_text("utf-8")), **changes}


def _told(spool: Path, *payloads: dict[str, object]) -> tuple[AgentActivity, ...]:
    spool.mkdir(mode=0o700, exist_ok=True)
    for payload in payloads:
        FileConversationMarks(spool).record(_PANE, str(payload["sessionId"]))
        spool_agent_event(
            io.BytesIO(json.dumps(payload).encode()),
            activity_directory=spool,
            licence=lambda: HOOK_LICENCE,
            environment={SESSION_ID_VARIABLE: _PANE},
        )
    kept = b"".join(path.read_bytes() for path in spool.rglob("*") if path.is_file())
    assert b"secret" not in kept
    return drain_activity(spool)


def test_a_turn_that_leaves_work_running_is_paused_and_its_wake_is_the_finish(tmp_path):
    """The wake sends no `UserPromptSubmit`: its own `Stop`, with another `promptId`, is all."""
    paused, finished = _told(
        tmp_path / "activity", _saved("stop_background"), _saved("stop_after_background")
    )
    assert (paused.kind, paused.background) == (ActivityKind.PAUSED, BackgroundWork(shells=1))
    assert (finished.kind, finished.background) == (ActivityKind.COMPLETED, None)
    assert finished.ends_pause is False


@pytest.mark.parametrize(
    ("kinds", "work"),
    [
        (("subagent",), BackgroundWork(helpers=1)),
        (("shell", "subagent", "monitor"), BackgroundWork(shells=1, helpers=1, other=1)),
    ],
)
def test_a_pause_says_what_runs_by_kind(tmp_path, kinds, work):
    tasks = [{**_ENTRY, "type": kind} for kind in kinds]
    (told,) = _told(tmp_path / "activity", _saved("stop_background", backgroundTasks=tasks))
    assert (told.kind, told.background) == (ActivityKind.PAUSED, work)


@pytest.mark.parametrize("tasks", [[], None, "one", {"type": "shell"}])
def test_a_stop_that_lists_no_work_is_a_finish(tmp_path, tasks):
    (told,) = _told(tmp_path / "activity", _saved("stop_background", backgroundTasks=tasks))
    assert (told.kind, told.background) == (ActivityKind.COMPLETED, None)


def test_a_quit_beside_work_tells_nothing(tmp_path):
    payload = _saved("stop_background", reason="shutdown")
    del payload["promptId"], payload["backgroundTasks"]
    assert _told(tmp_path / "activity", payload) == ()


def test_a_long_answer_does_not_hide_the_work_that_runs(tmp_path):
    """The answer comes before the list, and twice."""
    answer = "x" * MAXIMUM_PAYLOAD_BYTES
    long = {"lastAssistantMessage": answer, "last_assistant_message": answer}
    (told,) = _told(tmp_path / "activity", _saved("stop_background", **long))
    assert told.kind is ActivityKind.PAUSED


def test_an_answer_past_every_bound_is_a_finish_as_before(tmp_path):
    answer = "x" * HOOK_LICENCE.longest_payload
    (told,) = _told(tmp_path / "activity", _saved("stop_background", lastAssistantMessage=answer))
    assert told.kind is ActivityKind.COMPLETED
