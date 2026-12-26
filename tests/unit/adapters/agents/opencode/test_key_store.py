"""OpenCode's login store, read for one provider's key and left as it was (DEC-170, DEC-200).

Every store is a scratch one, and the key is synthetic (GDEC-SEC-001).
"""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path

import pytest

from remote_agents.adapters.agents.opencode.key_store import OpenCodeKeyStore

KEY = "key-not-real-store-000"
ENTRY = ("ollama-cloud",)


def store_path(home: Path) -> Path:
    return home / ".local" / "share" / "opencode" / "auth.json"


def home_with(tmp_path: Path, document: object) -> Path:
    path = store_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    return tmp_path


def entry(key: object = KEY) -> dict[str, object]:
    return {"type": "api", "key": key}


def test_the_store_is_opencodes_and_says_so() -> None:
    assert OpenCodeKeyStore(Path("/home/example")).label == "OpenCode's key"


def test_the_first_named_entry_it_holds_answers(tmp_path: Path) -> None:
    home = home_with(tmp_path, {"second": entry("two"), "first": entry("one"), "x": entry("no")})
    store = OpenCodeKeyStore(home)

    assert store.read(("first", "second")) == "one"
    assert store.read(("second", "first")) == "two"
    assert store.read(("absent", "second")) == "two"
    assert store.read(("absent",)) is None
    assert store.read(()) is None


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"ollama-cloud": None},
        {"ollama-cloud": KEY},
        {"ollama-cloud": {"type": "api"}},
        {"ollama-cloud": {"type": "oauth", "access": KEY}},
        ["ollama-cloud"],
        "ollama-cloud",
    ],
)
def test_a_store_without_the_entry_or_its_key_holds_none(tmp_path: Path, document: object) -> None:
    assert OpenCodeKeyStore(home_with(tmp_path, document)).read(ENTRY) is None


@pytest.mark.parametrize(
    "key", ["", 7, None, "!op read secret", "$OLLAMA_KEY", "has space", "line\nbreak", "ключ"]
)
def test_a_value_that_is_no_plain_key_is_none(tmp_path: Path, key: object) -> None:
    """A command, a variable's name, and what no request header can carry."""
    assert OpenCodeKeyStore(home_with(tmp_path, {"ollama-cloud": entry(key)})).read(ENTRY) is None


def test_a_missing_store_holds_none(tmp_path: Path) -> None:
    assert OpenCodeKeyStore(tmp_path / "empty-home").read(ENTRY) is None


def test_a_store_that_is_a_link_is_not_followed(tmp_path: Path) -> None:
    home = home_with(tmp_path, {"ollama-cloud": entry()})
    elsewhere = tmp_path / "elsewhere.json"
    store_path(home).rename(elsewhere)
    store_path(home).symlink_to(elsewhere)

    assert OpenCodeKeyStore(home).read(ENTRY) is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
def test_an_unreadable_store_holds_none(tmp_path: Path) -> None:
    home = home_with(tmp_path, {"ollama-cloud": entry()})
    store_path(home).chmod(0)

    assert OpenCodeKeyStore(home).read(ENTRY) is None


@pytest.mark.parametrize("text", ["not json", "[" * 60_000, "\ud800"])
def test_a_store_that_is_not_its_json_holds_none(tmp_path: Path, text: str) -> None:
    home = home_with(tmp_path, {})
    store_path(home).write_bytes(text.encode("utf-8", "surrogatepass"))

    assert OpenCodeKeyStore(home).read(ENTRY) is None


def test_an_oversized_store_is_not_read_as_a_login(tmp_path: Path) -> None:
    home = home_with(tmp_path, {"ollama-cloud": entry(), "pad": "x" * (64 * 1024)})

    assert OpenCodeKeyStore(home).read(ENTRY) is None


def test_a_pipe_at_the_stores_path_is_refused_without_blocking(tmp_path: Path) -> None:
    path = store_path(tmp_path)
    path.parent.mkdir(parents=True)
    os.mkfifo(path)

    assert OpenCodeKeyStore(tmp_path).read(ENTRY) is None


def test_the_store_is_only_read_and_nothing_of_it_is_kept(tmp_path: Path) -> None:
    home = home_with(tmp_path, {"ollama-cloud": entry()})
    before = store_path(home).read_bytes(), store_path(home).stat().st_mtime_ns
    store = OpenCodeKeyStore(home)

    assert store.read(ENTRY) == KEY
    assert (store_path(home).read_bytes(), store_path(home).stat().st_mtime_ns) == before
    assert KEY not in repr(store) and KEY not in repr(vars(store))


def test_the_store_is_read_again_each_time(tmp_path: Path) -> None:
    store = OpenCodeKeyStore(tmp_path)
    assert store.read(ENTRY) is None

    home_with(tmp_path, {"ollama-cloud": entry()})

    assert store.read(ENTRY) == KEY


@pytest.mark.parametrize("fault", ["a directory", "no status"])
def test_a_store_that_cannot_be_typed_closes_its_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """`fdopen` raises on a directory and keeps the descriptor it was given."""
    if fault == "a directory":
        store_path(tmp_path).mkdir(parents=True)
    else:
        home_with(tmp_path, {"ollama-cloud": entry()})
    opened: list[int] = []
    real_open = os.open

    def recording_open(path: object, flags: int, *args: object) -> int:
        opened.append(real_open(path, flags, *args))  # type: ignore[arg-type]
        return opened[-1]

    def failing_fstat(descriptor: int) -> os.stat_result:
        raise OSError("status unreadable")

    monkeypatch.setattr(os, "open", recording_open)
    if fault == "no status":
        monkeypatch.setattr(os, "fstat", failing_fstat)

    answer = OpenCodeKeyStore(tmp_path).read(ENTRY)

    monkeypatch.undo()
    assert answer is None
    (descriptor,) = opened
    with pytest.raises(OSError):
        fcntl.fcntl(descriptor, fcntl.F_GETFD)
