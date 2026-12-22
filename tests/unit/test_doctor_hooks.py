"""`doctor` says how each agent's hooks stand: one line each, and what to do about it."""

from __future__ import annotations

import json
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
    for name in ("XDG_CONFIG_HOME", "CODEX_HOME", "GROK_HOME"):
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
    assert set(lines) == set(PROVIDERS) >= {"claude", "codex", "cursor-agent", "opencode"}
    for profile, provider in PROVIDERS.items():
        advice = f"(run remote-agents install-agent-hooks --provider {provider})"
        assert lines[profile] == f"missing {advice}"


@pytest.mark.parametrize("profile", PROVIDERS)
def test_what_the_installer_wrote_reads_installed(tmp_path, monkeypatch, profile) -> None:
    _install(tmp_path, PROVIDERS[profile])
    lines = _lines(tmp_path, monkeypatch)
    assert lines.pop(profile) == "installed"
    assert all(line.startswith("missing ") for line in lines.values())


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
    assert broken["codex"].startswith("unreadable ") and len(broken) == len(PROVIDERS)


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
