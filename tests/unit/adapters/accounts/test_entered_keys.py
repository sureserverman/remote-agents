"""The file of the keys the owner entered: private, whole, and never read back to a frontend.

Every file is a scratch one, and every key is synthetic (GDEC-SEC-001).
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import threading
from pathlib import Path

import pytest

from remote_agents.adapters.accounts import entered_keys
from remote_agents.adapters.accounts.entered_keys import EnteredKeyFile
from remote_agents.ports.limit_account import (
    AccountId,
    KeyFileFault,
    KeyFileRefused,
    KeyNotAccepted,
    KeyNotStored,
)
from remote_agents.production import ProductionPaths

KEY = "key-not-real-entered-000"
ONE = AccountId("one")
TWO = AccountId("two")


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return ProductionPaths.for_home(tmp_path).account_keys_path


def stored(path: Path, document: object, mode: int = 0o600) -> EnteredKeyFile:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    path.chmod(mode)
    return EnteredKeyFile(path)


def left_beside(path: Path) -> set[str]:
    """What is in the folder besides the file and its lock."""
    return {entry.name for entry in path.parent.iterdir()} - {path.name, f".{path.name}.lock"}


def test_the_file_is_beside_the_bots_credential(tmp_path: Path) -> None:
    paths = ProductionPaths.for_home(tmp_path)

    assert paths.account_keys_path == paths.environment_path.with_name("account-keys.json")


async def test_a_key_is_stored_privately_and_read_by_its_account_alone(path: Path) -> None:
    file = EnteredKeyFile(path)

    await file.owner_side().set(ONE, KEY)

    assert json.loads(path.read_text()) == {"one": KEY}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert left_beside(path) == set()
    assert file.source(ONE).label == "own key"
    assert file.source(ONE).read(("any", "name")) == KEY
    assert file.source(TWO).read(("one",)) is None


async def test_the_owners_side_says_whether_and_never_what(path: Path) -> None:
    file = EnteredKeyFile(path)
    keys = file.owner_side()
    assert await keys.held(ONE) is False

    await keys.set(ONE, KEY)

    assert await keys.held(ONE) is True
    assert await keys.held(TWO) is False
    assert {name for name in dir(keys) if not name.startswith("_")} == {"held", "set", "clear"}
    for each in (file, keys, file.source(ONE)):
        assert KEY not in repr(each) and KEY not in repr(getattr(each, "__dict__", ""))


async def test_clearing_removes_one_and_keeps_the_others(path: Path) -> None:
    file = stored(path, {"one": KEY, "two": "key-not-real-other"})
    keys = file.owner_side()

    await keys.clear(ONE)

    assert json.loads(path.read_text()) == {"two": "key-not-real-other"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    await keys.clear(ONE)
    assert json.loads(path.read_text()) == {"two": "key-not-real-other"}

    await keys.clear(TWO)
    assert not path.exists()
    await keys.clear(TWO)
    assert left_beside(path) == set()


async def test_a_second_key_replaces_the_first(path: Path) -> None:
    file = stored(path, {"one": "key-not-real-old", "two": "key-not-real-other"})

    await file.owner_side().set(ONE, KEY)

    assert json.loads(path.read_text()) == {"one": KEY, "two": "key-not-real-other"}


@pytest.mark.parametrize(
    "key",
    [
        "",
        " ",
        "x" * 513,
        "line\nbreak",
        "tab\there",
        "nul\0",
        "\x7f",
        "has space",
        "ключ",
        "\ud800",
    ],
)
async def test_what_no_request_could_carry_is_not_accepted(path: Path, key: str) -> None:
    file = stored(path, {"one": KEY})

    with pytest.raises(KeyNotAccepted) as refused:
        await file.owner_side().set(ONE, key)

    assert str(refused.value)
    assert not key.strip() or key not in str(refused.value)
    assert json.loads(path.read_text()) == {"one": KEY}


async def test_the_longest_key_is_accepted(path: Path) -> None:
    await EnteredKeyFile(path).owner_side().set(ONE, "x" * 512)

    assert json.loads(path.read_text()) == {"one": "x" * 512}


def _linked(path: Path) -> None:
    elsewhere = path.with_name("elsewhere.json")
    path.rename(elsewhere)
    path.symlink_to(elsewhere)


@pytest.mark.parametrize(
    ("spoil", "fault"),
    [
        (_linked, KeyFileFault.LINK),
        (lambda path: path.chmod(0o644), KeyFileFault.SHARED),
        (lambda path: path.chmod(0o640), KeyFileFault.SHARED),
        (lambda path: path.chmod(0o602), KeyFileFault.SHARED),
        (lambda path: path.write_text("not json"), KeyFileFault.UNREADABLE),
        (lambda path: path.write_text('["one"]'), KeyFileFault.UNREADABLE),
        (lambda path: path.write_text('{"one": "' + "x" * 70_000 + '"}'), KeyFileFault.UNREADABLE),
        (lambda path: (path.unlink(), path.mkdir()), KeyFileFault.UNREADABLE),
        (lambda path: (path.unlink(), os.mkfifo(path, 0o600)), KeyFileFault.UNREADABLE),
    ],
)
async def test_a_file_that_is_not_private_is_not_read_and_not_replaced(
    path: Path, spoil, fault: KeyFileFault
) -> None:
    file = stored(path, {"one": KEY})
    spoil(path)
    before = os.lstat(path)

    with pytest.raises(KeyFileRefused) as refused:
        file.source(ONE).read(("one",))

    assert refused.value.fault is fault
    assert KEY not in str(refused.value)
    keys = file.owner_side()
    assert await keys.held(ONE) is False
    for change in (keys.set(ONE, "key-not-real-new"), keys.clear(ONE)):
        with pytest.raises(KeyNotStored, match=fault.value):
            await change
    after = os.lstat(path)
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert left_beside(path) <= {"elsewhere.json"}


def test_a_file_of_another_users_is_not_read(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = stored(path, {"one": KEY})
    monkeypatch.setattr(os, "geteuid", lambda: os.getuid() + 1)

    with pytest.raises(KeyFileRefused) as refused:
        file.source(ONE).read(("one",))

    assert refused.value.fault is KeyFileFault.NOT_OWNED


def test_a_private_file_of_another_users_says_whose_it_is(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Root's own 0600 file is refused by the kernel before its owner can be asked of it."""
    file = stored(path, {"one": KEY})

    def denied(*_args: object, **_kwargs: object) -> int:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(entered_keys.os, "open", denied)
    monkeypatch.setattr(os, "geteuid", lambda: os.getuid() + 1)

    with pytest.raises(KeyFileRefused) as refused:
        file.source(ONE).read(("one",))

    assert refused.value.fault is KeyFileFault.NOT_OWNED


async def test_what_a_killed_writer_left_goes_with_the_next_write(path: Path) -> None:
    file = stored(path, {"one": KEY})
    left = path.with_name(f".{path.name}.0a1b2c.tmp")
    left.write_text(KEY)

    await file.owner_side().clear(ONE)

    assert not left.exists()


def test_each_refusal_has_a_reason_of_its_own() -> None:
    assert len({fault.value for fault in KeyFileFault}) == len(KeyFileFault) == 4


def test_no_file_holds_no_key(path: Path) -> None:
    assert EnteredKeyFile(path).source(ONE).read(("one",)) is None


@pytest.mark.parametrize("value", [7, None, "", "has space", "line\nbreak", {"key": KEY}])
def test_an_entry_edited_into_no_key_is_none(path: Path, value: object) -> None:
    assert stored(path, {"one": value}).source(ONE).read(("one",)) is None


@pytest.mark.parametrize("call", ["fsync", "replace"])
async def test_a_failed_write_leaves_the_old_file_and_nothing_beside_it(
    path: Path, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    file = stored(path, {"one": "key-not-real-old"})

    def full(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device", KEY)

    monkeypatch.setattr(entered_keys.os, call, full)
    with pytest.raises(KeyNotStored, match="No space left on device") as failed:
        await file.owner_side().set(ONE, KEY)
    monkeypatch.undo()

    assert KEY not in str(failed.value)
    assert failed.value.__cause__ is None and failed.value.__suppress_context__
    assert json.loads(path.read_text()) == {"one": "key-not-real-old"}
    assert left_beside(path) == set()


async def test_a_folder_that_is_a_link_is_not_written_through(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "linked").symlink_to(elsewhere)

    with pytest.raises(KeyNotStored):
        await EnteredKeyFile(tmp_path / "linked" / "keys.json").owner_side().set(ONE, KEY)

    assert list(elsewhere.iterdir()) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes a read-only folder")
async def test_a_folder_nobody_may_write_is_said(path: Path) -> None:
    file = stored(path, {"one": "key-not-real-old"})
    path.with_name(f".{path.name}.lock").symlink_to("/nowhere")

    with pytest.raises(KeyNotStored):
        await file.owner_side().set(ONE, KEY)

    assert json.loads(path.read_text()) == {"one": "key-not-real-old"}


def test_writers_at_once_leave_every_key(path: Path) -> None:
    """Each is a file object of its own, as the bot's process and the console's are."""
    accounts = [AccountId(f"account-{number}") for number in range(12)]
    ready = threading.Barrier(len(accounts))

    def write(account: AccountId) -> None:
        ready.wait()
        asyncio.run(EnteredKeyFile(path).owner_side().set(account, f"key-not-real-{account}"))

    threads = [threading.Thread(target=write, args=(account,)) for account in accounts]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert json.loads(path.read_text()) == {
        str(account): f"key-not-real-{account}" for account in accounts
    }
    assert left_beside(path) == set()


async def test_the_files_mark_differs_after_every_change(path: Path) -> None:
    """What tells a reader that the answer it keeps is older than the key it would now use."""
    file = EnteredKeyFile(path)
    marks = [file.mark()]
    for key in (KEY, KEY[::-1]):
        await file.owner_side().set(ONE, key)
        marks.append(file.mark())
    assert file.mark() == marks[-1]
    await file.owner_side().clear(ONE)
    marks.append(file.mark())

    assert marks[0] is None and marks[-1] is None
    assert len(set(marks)) == 3
