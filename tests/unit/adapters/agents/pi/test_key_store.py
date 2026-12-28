"""Pi's login store, read for one provider's key and left as it was (DEC-200).

Every store is a scratch one, and the key is synthetic (GDEC-SEC-001). The shapes are those Pi
1.11.0 writes and resolves (`dist/core/auth-storage.js`, `dist/core/resolve-config-value.js`).
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

from remote_agents.adapters.agents.pi import descriptor
from remote_agents.adapters.agents.pi.key_store import PiKeyStore

KEY = "key-not-real-store-000"
ENTRY = ("opencode-go",)


def store(home: Path, environment: Mapping[str, str] | None = None) -> PiKeyStore:
    return PiKeyStore(home, environment={} if environment is None else environment)


def file_store(folder: Path, document: object) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "auth.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def home_with(tmp_path: Path, document: object) -> Path:
    file_store(tmp_path / ".pi" / "agent", document)
    return tmp_path


def entry(key: object = KEY) -> dict[str, object]:
    return {"type": "api_key", "key": key}


def test_the_store_is_pis_and_says_so() -> None:
    assert store(Path("/home/example")).label == "Pi's key"
    declared = descriptor(home=Path("/home/example")).key_store
    assert isinstance(declared, PiKeyStore)


def test_the_first_named_entry_it_holds_answers(tmp_path: Path) -> None:
    keys = store(home_with(tmp_path, {"b": entry("two"), "a": entry("one"), "x": entry("no")}))

    assert keys.read(("a", "b")) == "one"
    assert keys.read(("b", "a")) == "two"
    assert keys.read(("absent", "b")) == "two"
    assert keys.read(("absent",)) is None
    assert keys.read(()) is None


@pytest.mark.parametrize("spelled", ["{home}/moved", "~/moved", "~//moved"])
def test_the_folder_pis_variable_names_is_the_one_read(tmp_path: Path, spelled: str) -> None:
    home = home_with(tmp_path, {"opencode-go": entry("left-behind")})
    file_store(home / "moved", {"opencode-go": entry()})
    environment = {"PI_CODING_AGENT_DIR": spelled.format(home=home)}

    assert store(home, environment).read(ENTRY) == KEY


def test_an_empty_variable_leaves_pis_own_folder(tmp_path: Path) -> None:
    home = home_with(tmp_path, {"opencode-go": entry()})

    assert store(home, {"PI_CODING_AGENT_DIR": ""}).read(ENTRY) == KEY


def test_a_relative_folder_is_no_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pi reads it against each session's own folder, so it names no one file."""
    home = home_with(tmp_path, {"opencode-go": entry("left-behind")})
    file_store(tmp_path / "relative", {"opencode-go": entry()})
    monkeypatch.chdir(tmp_path)

    assert store(home, {"PI_CODING_AGENT_DIR": "relative"}).read(ENTRY) is None


def test_the_process_environment_is_read_where_none_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file_store(tmp_path / "moved", {"opencode-go": entry()})
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "moved"))

    assert PiKeyStore(tmp_path).read(ENTRY) == KEY


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"opencode-go": None},
        {"opencode-go": KEY},
        {"opencode-go": {"type": "api_key"}},
        {"opencode-go": {"key": KEY}},
        {"opencode-go": {"type": "oauth", "access": KEY, "refresh": KEY, "expires": 1}},
        {"opencode-go": {"type": "oauth", "key": KEY}},
        ["opencode-go"],
    ],
)
def test_a_store_without_the_entry_or_its_key_holds_none(tmp_path: Path, document: object) -> None:
    assert store(home_with(tmp_path, document)).read(ENTRY) is None


@pytest.mark.parametrize(
    "key",
    [
        "",
        7,
        None,
        "$MY_KEY",
        "${MY_KEY}",
        "prefix-$MY_KEY",
        "prefix-${MY_KEY}",
        "escaped-$$",
        "has space",
        "line\nbreak",
        "ключ",
    ],
)
def test_a_value_pi_would_expand_or_that_is_no_plain_key_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: object
) -> None:
    monkeypatch.setenv("MY_KEY", KEY)

    assert store(home_with(tmp_path, {"opencode-go": entry(key)})).read(ENTRY) is None


def test_a_command_is_never_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pi runs a value that starts with `!`; this reader starts no process."""
    ran = tmp_path / "ran"
    home = home_with(tmp_path, {"opencode-go": entry(f"!touch {ran}"), "x": entry("!echo x")})

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a process was started for a key")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(os, "system", refuse)
    monkeypatch.setattr(os, "posix_spawn", refuse)

    assert store(home).read(("opencode-go", "x")) is None
    assert not ran.exists()


def test_a_missing_store_holds_none(tmp_path: Path) -> None:
    assert store(tmp_path / "empty-home").read(ENTRY) is None


def test_a_store_that_is_a_link_is_not_followed(tmp_path: Path) -> None:
    elsewhere = file_store(tmp_path / "elsewhere", {"opencode-go": entry()})
    folder = tmp_path / ".pi" / "agent"
    folder.mkdir(parents=True)
    (folder / "auth.json").symlink_to(elsewhere)

    assert store(tmp_path).read(ENTRY) is None


@pytest.mark.parametrize("text", ["not json", "[" * 60_000, '{"opencode-go": '])
def test_a_store_that_is_not_its_json_holds_none(tmp_path: Path, text: str) -> None:
    home = home_with(tmp_path, {})
    (home / ".pi" / "agent" / "auth.json").write_text(text, encoding="utf-8")

    assert store(home).read(ENTRY) is None


def test_the_store_is_only_read_and_nothing_of_it_is_kept(tmp_path: Path) -> None:
    home = home_with(tmp_path, {"opencode-go": entry()})
    path = home / ".pi" / "agent" / "auth.json"
    before = path.read_bytes(), path.stat().st_mtime_ns
    keys = store(home)

    assert keys.read(ENTRY) == KEY
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert sorted(entry.name for entry in path.parent.iterdir()) == ["auth.json"]
    assert KEY not in repr(keys) and KEY not in repr(vars(keys))


def test_the_store_is_read_again_each_time(tmp_path: Path) -> None:
    keys = store(tmp_path)
    assert keys.read(ENTRY) is None

    home_with(tmp_path, {"opencode-go": entry()})

    assert keys.read(ENTRY) == KEY
