"""The folder a message to Pi is handed over in: the owner's alone, and empty of words after it.

Whoever can write into it can have Pi act as if the owner had asked. That is every program that
runs as the owner, and must be nobody else.
"""

from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path

import pytest
from pi_extension import run_extension, saved

from remote_agents.adapters.agents.pi.message_route import PiMessageRoute
from remote_agents.domain.models import SessionId
from remote_agents.ports.message_inbox import MessageInboxes
from remote_agents.ports.message_route import RouteUnusable
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome

WORDS = "SENTINEL words of the owner's"


@pytest.fixture
def inboxes(tmp_path: Path) -> MessageInboxes:
    return MessageInboxes(tmp_path / "activity" / "pi-inbox")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


@pytest.mark.requires_node
async def test_the_real_extension_takes_a_message_and_no_word_of_it_stays(
    tmp_path: Path, inboxes: MessageInboxes
) -> None:
    session = SessionId.new()
    folder = inboxes.make(session)
    assert folder is not None
    route = PiMessageRoute(inboxes)
    steps = [saved("session_start_startup"), {"wait": 2500}]
    pi = asyncio.create_task(asyncio.to_thread(run_extension, tmp_path, steps, inbox=folder))
    while not (await route.ready(session)).is_ready:
        assert not pi.done()
        await asyncio.sleep(0.02)

    delivery = await route.send(session, WORDS, token="a" * 32)

    assert delivery == PromptDelivery(PromptOutcome.SENT)
    kept = [path for path in inboxes.directory.rglob("*") if path.is_file()]
    assert [path.name for path in kept] == ["ready"]
    assert WORDS not in kept[0].read_text(encoding="utf-8")
    assert (await pi).sent == [[WORDS]]


async def test_a_message_and_its_folders_are_the_owner_s_alone(inboxes: MessageInboxes) -> None:
    before = os.umask(0)
    try:
        session = SessionId.new()
        folder = inboxes.make(session)
        assert folder is not None
        _loaded(folder)
        sending = asyncio.create_task(PiMessageRoute(inboxes).send(session, WORDS, token="a" * 32))
        await asyncio.sleep(0.05)
        (message,) = folder.glob("*.msg")

        assert _mode(message) == 0o600
        assert _mode(folder) == _mode(inboxes.directory) == 0o700
        sending.cancel()
        await asyncio.gather(sending, return_exceptions=True)
    finally:
        os.umask(before)


def _loaded(folder: Path) -> None:
    from remote_agents.adapters.agents.pi.extension import EXTENSION_VERSION

    text = f'{{"pid": {os.getpid()}, "version": "{EXTENSION_VERSION}"}}'
    (folder / "ready").write_text(text, encoding="utf-8")


@pytest.mark.parametrize("planted", ["the session's folder", "the folder above it"])
async def test_a_link_in_place_of_a_folder_is_never_followed(
    tmp_path: Path, inboxes: MessageInboxes, planted: str
) -> None:
    session = SessionId.new()
    elsewhere = tmp_path / "elsewhere"
    target = elsewhere if planted == "the session's folder" else elsewhere / str(session)
    target.mkdir(parents=True)
    _loaded(target)
    if planted == "the session's folder":
        inboxes.directory.mkdir(parents=True, mode=0o700)
        inboxes.folder(session).symlink_to(elsewhere)
    else:
        inboxes.directory.parent.mkdir()
        inboxes.directory.symlink_to(elsewhere)
    route = PiMessageRoute(inboxes)

    assert not (await route.ready(session)).is_ready
    with pytest.raises(RouteUnusable):
        await route.send(session, WORDS, token="a" * 32)
    inboxes.sweep(set())
    inboxes.remove(session)

    assert [path.name for path in target.iterdir()] == ["ready"], "something reached the target"


async def test_a_launch_replaces_a_link_and_refuses_one_above_it(
    tmp_path: Path, inboxes: MessageInboxes
) -> None:
    session = SessionId.new()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "kept").touch()
    inboxes.directory.mkdir(parents=True, mode=0o700)
    inboxes.folder(session).symlink_to(elsewhere)

    made = inboxes.make(session)
    assert made is not None and not made.is_symlink()

    inboxes.remove(session)
    inboxes.directory.rmdir()
    inboxes.directory.symlink_to(elsewhere)
    assert inboxes.make(session) is None
    assert [path.name for path in elsewhere.iterdir()] == ["kept"]


async def test_a_folder_others_can_write_is_not_used(inboxes: MessageInboxes) -> None:
    session = SessionId.new()
    folder = inboxes.make(session)
    assert folder is not None
    _loaded(folder)
    folder.chmod(0o770)

    assert (await PiMessageRoute(inboxes).ready(session)).reason == "no_inbox"
