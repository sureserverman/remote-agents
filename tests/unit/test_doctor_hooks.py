"""`doctor` says how each agent's hooks stand: one line each, and what to do about it."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from remote_agents import bootstrap
from remote_agents.adapters.agents import registry
from remote_agents.adapters.agents.codex.hook_review import pending_hooks
from remote_agents.adapters.agents.registry import default_settings_path, install_agent_hooks
from remote_agents.production import ProductionPaths

PROVIDERS = {
    str(descriptor.profile_id): str(descriptor.hooks)
    for descriptor in registry.provider_descriptors()
    if descriptor.hooks is not None
}


@pytest.fixture(autouse=True)
def _own_home(monkeypatch) -> None:
    for name in ("XDG_CONFIG_HOME", "CODEX_HOME", "GROK_HOME", "PI_CODING_AGENT_DIR"):
        monkeypatch.delenv(name, raising=False)


def _install(home: Path, provider: str) -> Path:
    path = default_settings_path(home, provider=provider)
    path.parent.mkdir(parents=True, exist_ok=True)
    install_agent_hooks(path, provider=provider)
    return path


def _lines(home: Path, monkeypatch, waiting=0) -> dict[str, str]:
    """`waiting` is what Codex's daemon says; no test here asks a real one."""

    async def said(_folder):
        if isinstance(waiting, Exception):
            raise waiting
        return waiting

    def faked(descriptor):
        composer = descriptor.composer
        if composer is None or composer.hook_review is None:
            return descriptor
        review = replace(composer.hook_review, waiting=said)
        return replace(descriptor, composer=replace(composer, hook_review=review))

    built = tuple(faked(descriptor) for descriptor in registry.provider_descriptors())
    with monkeypatch.context() as patch:
        patch.setattr(registry, "provider_descriptors", lambda: built)
        return bootstrap._hooks_lines(ProductionPaths.for_home(home))


def test_every_curated_agent_that_takes_hooks_has_a_line(tmp_path, monkeypatch) -> None:
    lines = _lines(tmp_path, monkeypatch)
    assert (
        set(lines) == set(PROVIDERS) >= {"claude", "codex", "cursor-agent", "opencode", "pi", "agy"}
    )
    for profile, provider in PROVIDERS.items():
        advice = f"(run remote-agents install-agent-hooks --provider {provider})"
        assert lines[profile] == f"missing {advice}"


@pytest.mark.parametrize("profile", PROVIDERS)
def test_what_the_installer_wrote_reads_installed(tmp_path, monkeypatch, profile) -> None:
    _install(tmp_path, PROVIDERS[profile])
    lines = _lines(tmp_path, monkeypatch)
    assert lines.pop(profile) == "installed"
    assert all(line.startswith("missing ") for line in lines.values())


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
@pytest.mark.parametrize("profile", PROVIDERS)
def test_a_closed_folder_reads_unreadable_and_logs_no_error(
    tmp_path, monkeypatch, caplog, profile
) -> None:
    folder = _install(tmp_path, PROVIDERS[profile]).parent
    folder.chmod(0o000)
    try:
        line = _lines(tmp_path, monkeypatch)[profile]
    finally:
        folder.chmod(0o700)
    assert line.startswith("unreadable ")
    assert caplog.records == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_the_lines_beside_it_agree_that_a_closed_folder_cannot_be_read(
    tmp_path, monkeypatch, caplog
) -> None:
    grok, opencode = _install(tmp_path, "grok"), _install(tmp_path, "opencode")
    (plugin,) = (item for item in opencode.parent.iterdir() if item.is_dir())
    for closed in (grok.parent, plugin):
        closed.chmod(0o000)
    try:
        assert registry.grok_hook_state(grok) == "unusable"
        said = bootstrap._opencode_plugin_state(ProductionPaths.for_home(tmp_path))
        assert _lines(tmp_path, monkeypatch)["opencode"].startswith("unreadable ")
    finally:
        for closed in (grok.parent, plugin):
            closed.chmod(0o700)
    assert said is not None and said.startswith("OpenCode plugin could not be read: ")
    assert "Permission denied" in said
    assert caplog.records == []


def test_a_folder_variable_the_installer_refuses_says_so(tmp_path, monkeypatch, caplog) -> None:
    """Advice to run the installer would only meet the same refusal."""
    monkeypatch.setenv("PI_CODING_AGENT_DIR", "moved")
    line = _lines(tmp_path, monkeypatch)["pi"]
    assert line.startswith("unreadable (PI_CODING_AGENT_DIR is 'moved'; ")
    assert "install-agent-hooks" not in line
    assert caplog.records == []


def _drop_an_event(document) -> None:
    del document["hooks"]["PermissionRequest"]


def _another_program(document) -> None:
    entry = document["hooks"]["Stop"][0]["hooks"][0]
    entry["command"] = "/gone/bin/python " + entry["command"].split(" ", 1)[1]


def _twice(document) -> None:
    document["hooks"]["Stop"] *= 2


@pytest.mark.parametrize("change", [_drop_an_event, _another_program, _twice])
@pytest.mark.parametrize("profile", ["claude", "codex"])
def test_hooks_this_build_would_not_write_are_stale(tmp_path, monkeypatch, profile, change) -> None:
    path = _install(tmp_path, PROVIDERS[profile])
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(json.dumps(document), encoding="utf-8")

    provider = PROVIDERS[profile]
    line = _lines(tmp_path, monkeypatch, waiting=3)[profile]
    assert line == f"stale (run remote-agents install-agent-hooks --provider {provider})"

    install_agent_hooks(path, provider=provider)
    assert _lines(tmp_path, monkeypatch)[profile] == "installed", "the advice works"


def test_grok_hooks_of_another_install_are_stale(tmp_path, monkeypatch) -> None:
    path = _install(tmp_path, "grok")
    document = json.loads(path.read_text(encoding="utf-8"))
    _another_program(document)
    path.write_text(json.dumps(document), encoding="utf-8")
    assert _lines(tmp_path, monkeypatch)["cursor-agent"].startswith("stale ")
    install_agent_hooks(path, provider="grok")
    assert _lines(tmp_path, monkeypatch)["cursor-agent"] == "installed"


def _older(text: str) -> str:
    return text + "// older\n"


def _of_another_install(text: str) -> str:
    return text.replace(json.dumps(sys.executable), '"/gone/bin/python"')


def _cut_short(text: str) -> str:
    return text.splitlines()[0] + "\n"


@pytest.mark.parametrize("change", [_older, _of_another_install, _cut_short])
def test_pi_s_extension_of_another_release_or_install_is_stale(
    tmp_path, monkeypatch, change
) -> None:
    path = _install(tmp_path, "pi")
    path.write_text(change(path.read_text(encoding="utf-8")), encoding="utf-8")
    assert _lines(tmp_path, monkeypatch)["pi"] == (
        "stale (run remote-agents install-agent-hooks --provider pi)"
    )
    install_agent_hooks(path, provider="pi")
    assert _lines(tmp_path, monkeypatch)["pi"] == "installed"


def _opencode_plugin(settings: Path) -> Path:
    (plugin,) = (p for p in settings.parent.rglob("*.mjs") if p.is_file())
    return plugin


def test_an_opencode_plugin_of_another_release_is_stale(tmp_path, monkeypatch) -> None:
    path = _install(tmp_path, "opencode")
    plugin = _opencode_plugin(path)
    plugin.write_text(plugin.read_text(encoding="utf-8") + "// older\n", encoding="utf-8")
    assert _lines(tmp_path, monkeypatch)["opencode"].startswith("stale ")
    install_agent_hooks(path, provider="opencode")
    assert _lines(tmp_path, monkeypatch)["opencode"] == "installed"


def test_an_opencode_plugin_nothing_names_is_missing(tmp_path, monkeypatch) -> None:
    path = _install(tmp_path, "opencode")
    document = json.loads(path.read_text(encoding="utf-8"))
    (key,) = (key for key, value in document.items() if isinstance(value, list))
    del document[key]
    path.write_text(json.dumps(document), encoding="utf-8")
    assert _opencode_plugin(path).is_file()
    assert _lines(tmp_path, monkeypatch)["opencode"].startswith("missing ")
    install_agent_hooks(path, provider="opencode")
    assert _lines(tmp_path, monkeypatch)["opencode"] == "installed"


def test_a_file_that_is_not_ours_under_our_name_is_not_called_stale(tmp_path, monkeypatch) -> None:
    """The installer refuses both, so its advice for a stale file would not work."""
    plugin = _opencode_plugin(_install(tmp_path, "opencode"))
    plugin.write_text("export default 1\n", encoding="utf-8")
    grok = _install(tmp_path, "grok")
    grok.rename(grok.with_suffix(".kept"))
    grok.symlink_to(grok.with_suffix(".kept"))
    _install(tmp_path, "pi").write_text("export default 1\n", encoding="utf-8")
    lines = _lines(tmp_path, monkeypatch)
    assert lines["opencode"].startswith("unreadable ")
    assert lines["cursor-agent"].startswith("unreadable ")
    assert lines["pi"].startswith("unreadable ")


@pytest.mark.parametrize("profile", ["claude", "codex", "cursor-agent"])
def test_a_layout_the_installer_would_not_rewrite_still_reads_installed(
    tmp_path, monkeypatch, profile
) -> None:
    path = _install(tmp_path, PROVIDERS[profile])
    document = json.loads(path.read_text(encoding="utf-8"))
    by_hand = '{ "by_hand": ["a",   "b"],\n' + json.dumps(document).lstrip("{")
    path.write_text(by_hand, encoding="utf-8")
    assert json.loads(by_hand)["hooks"] == document["hooks"]
    assert _lines(tmp_path, monkeypatch)[profile] == "installed"


def _narrowed(group) -> None:
    group["matcher"] = "Bash"


def _wrapped(group) -> None:
    entry = group["hooks"][0]
    entry["command"] = f"sh -c '{entry['command']}'"


def _shared(group) -> None:
    group["hooks"].append({"type": "command", "command": "node /x/hook.mjs"})


@pytest.mark.parametrize("change", [_narrowed, _wrapped, _shared])
@pytest.mark.parametrize("profile", ["claude", "codex", "cursor-agent"])
def test_our_command_in_an_edited_group_is_not_called_missing(
    tmp_path, monkeypatch, profile, change
) -> None:
    """It still runs, and installing over it would run it twice."""
    provider = PROVIDERS[profile]
    path = _install(tmp_path, provider)
    document = json.loads(path.read_text(encoding="utf-8"))
    for groups in document["hooks"].values():
        change(groups[0])
    path.write_text(json.dumps(document), encoding="utf-8")
    assert _lines(tmp_path, monkeypatch)[profile] == (
        f"changed by hand (take the agent-event entry out of the {provider} settings, then run "
        f"remote-agents install-agent-hooks --provider {provider})"
    )


def test_codex_s_hooks_are_read_where_codex_reads_them(tmp_path, monkeypatch) -> None:
    moved = tmp_path / "moved"
    monkeypatch.setenv("CODEX_HOME", str(moved))
    assert _install(tmp_path, "codex") == moved / "hooks.json"
    assert _lines(tmp_path, monkeypatch)["codex"] == "installed"


def test_somebody_else_s_hooks_are_not_ours(tmp_path, monkeypatch) -> None:
    path = default_settings_path(tmp_path, provider="codex")
    path.parent.mkdir(parents=True)
    group = {"hooks": [{"type": "command", "command": "node /x/hook.mjs"}]}
    path.write_text(json.dumps({"hooks": {"Stop": [group]}}), encoding="utf-8")
    assert _lines(tmp_path, monkeypatch)["codex"].startswith("missing ")


@pytest.mark.parametrize("content", ["broken json", '{"hooks": 5}', "[]"])
def test_a_settings_file_that_cannot_be_read_is_said(tmp_path, monkeypatch, content) -> None:
    path = default_settings_path(tmp_path, provider="codex")
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")
    assert _lines(tmp_path, monkeypatch)["codex"].startswith("unreadable ")


@pytest.mark.parametrize(
    ("waiting", "how_many"), [(1, "1 new or changed hook"), (3, "3 new or changed hooks")]
)
def test_hooks_codex_asks_about_wait_for_the_owner(
    tmp_path, monkeypatch, waiting, how_many
) -> None:
    _install(tmp_path, "codex")
    assert _lines(tmp_path, monkeypatch, waiting=waiting)["codex"] == (
        f"installed, waiting for you: {how_many}, from any source, will not run until you trust "
        'them (open a codex session and answer "Hooks need review")'
    )


def test_a_daemon_that_does_not_say_is_not_reported_as_reviewed(tmp_path, monkeypatch) -> None:
    _install(tmp_path, "codex")
    assert "could not be read" in _lines(tmp_path, monkeypatch, waiting=None)["codex"]
    broken = _lines(tmp_path, monkeypatch, waiting=RuntimeError("no"))
    assert broken["codex"] == "installed (whether any wait for your review could not be read)"
    assert len(broken) == len(PROVIDERS)


def test_only_enabled_untrusted_hooks_wait() -> None:
    folder = Path("/workspace")

    def hook(key: str, status: str, enabled: bool = True) -> dict[str, object]:
        digest = "sha256:" + "a" * 64
        return {"key": key, "trustStatus": status, "enabled": enabled, "currentHash": digest}

    hooks = [
        hook("new", "untrusted"),
        hook("changed", "modified"),
        hook("fine", "trusted"),
        hook("off", "untrusted", enabled=False),
    ]
    entry = {"cwd": str(folder), "errors": [], "warnings": [], "hooks": hooks}
    pending = pending_hooks({"data": [entry]}, folder)
    assert pending is not None and set(pending) == {"new", "changed"}
    assert pending_hooks({"data": []}, folder) is None


def test_antigravity_s_entry_says_when_it_is_old_or_edited(tmp_path, monkeypatch) -> None:
    path = _install(tmp_path, "agy")
    ours = json.loads(path.read_text(encoding="utf-8"))
    advice = "(run remote-agents install-agent-hooks --provider agy)"

    without_stop = {name: held for name, held in ours["remote-agents"].items() if name != "Stop"}
    path.write_text(json.dumps({"remote-agents": without_stop}), encoding="utf-8")
    assert _lines(tmp_path, monkeypatch)["agy"] == f"stale {advice}"

    switched_off = {"remote-agents": {**ours["remote-agents"], "enabled": False}}
    path.write_text(json.dumps(switched_off), encoding="utf-8")
    assert _lines(tmp_path, monkeypatch)["agy"].startswith(
        "changed by hand (take the agent-event entry out of the agy settings"
    )

    path.write_text("not json", encoding="utf-8")
    assert _lines(tmp_path, monkeypatch)["agy"].startswith("unreadable ")
