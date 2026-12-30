"""Pi's own way in for a message: a file in the session's inbox, which this project's extension
hands to Pi.

The extension is played here by `Extension`. The real one meets this route in
`tests/security/test_pi_inbox.py`, under node, and in `tests/live/test_pi_message_route.py`.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from remote_agents.adapters.agents.pi.extension import EXTENSION_VERSION, MESSAGE_BYTES
from remote_agents.adapters.agents.pi.message_route import INBOX_DIRECTORY, PiMessageRoute
from remote_agents.adapters.agents.registry import message_inboxes
from remote_agents.adapters.tmux.runtime import LaunchProfile, TmuxTerminal
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.ports.message_inbox import MessageInboxes
from remote_agents.ports.message_route import RouteUnusable
from remote_agents.ports.session_identity import MESSAGE_INBOX_VARIABLE
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

TOKEN = "0123456789abcdef0123456789abcdef"
SENT = PromptDelivery(PromptOutcome.SENT)
UNCONFIRMED = PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)


class Extension:
    """The other end: it says it is there, and answers the first message with `word`."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.taken: list[str] = []

    def loaded(self, *, version: str = EXTENSION_VERSION, pid: object = -2) -> None:
        said = {"pid": os.getpid() if pid == -2 else pid, "version": version}
        (self.folder / "ready").write_text(json.dumps(said), encoding="utf-8")

    async def takes(self, word: str | None, *, after: float = 0.0, kind: str = "msg") -> None:
        message = self.folder / f"{TOKEN}.{kind}"
        while not message.exists():
            await asyncio.sleep(0.005)
        taken = message.rename(message.with_suffix(".taken"))
        self.taken.append(taken.read_text(encoding="utf-8"))
        await asyncio.sleep(after)
        if word is not None:
            (self.folder / f"{TOKEN}.done").write_text(word, encoding="utf-8")


class Rig:
    def __init__(self, root: Path) -> None:
        self.session = SessionId.new()
        self.inboxes = MessageInboxes(root / "pi-inbox")
        made = self.inboxes.make(self.session)
        assert made is not None
        self.folder = made
        self.extension = Extension(made)
        self.extension.loaded()
        self.route = PiMessageRoute(self.inboxes, wait=0.3, grace=0.3)

    async def why_not(self) -> str | None:
        return (await self.route.ready(self.session)).reason

    async def send(self, word: str | None, text: str = "hello\nthere", *, after: float = 0.0):
        other = asyncio.create_task(self.extension.takes(word, after=after))
        try:
            return await self.route.send(self.session, text, token=TOKEN)
        finally:
            other.cancel()

    async def steer(self, word: str | None):
        other = asyncio.create_task(self.extension.takes(word, kind="steer"))
        try:
            return await self.route.steer(self.session, "hello\nthere", token=TOKEN)
        finally:
            other.cancel()

    def left(self) -> set[str]:
        return {each.name for each in self.folder.iterdir()}


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


async def test_it_is_ready_while_this_release_s_extension_runs(rig: Rig) -> None:
    assert await rig.why_not() is None
    assert rig.left() == {"ready"}, "asking whether it is ready left something"


async def test_a_session_started_without_an_inbox_is_typed_into(rig: Rig) -> None:
    rig.inboxes.remove(rig.session)

    assert await rig.why_not() == "no_inbox"


async def test_a_pane_whose_extension_has_not_said_it_is_there_is_typed_into(rig: Rig) -> None:
    (rig.folder / "ready").unlink()

    assert await rig.why_not() == "not_loaded"


async def test_a_pane_on_the_earlier_extension_is_typed_into(rig: Rig) -> None:
    """An upgrade changes the file, and not the Pi that has loaded the old one."""
    rig.extension.loaded(version="an earlier")

    assert await rig.why_not() == "another_extension"


@pytest.mark.parametrize("pid", [4_194_999, 0, -1, True, "1", None])
async def test_the_mark_of_a_pi_that_is_gone_is_not_believed(rig: Rig, pid: object) -> None:
    rig.extension.loaded(pid=pid)

    assert await rig.why_not() in {"gone", "not_loaded"}


@pytest.mark.parametrize("said", ["", "{", "[]", '"x"', "x" * 5000])
async def test_a_mark_that_cannot_be_read_is_not_believed(rig: Rig, said: str) -> None:
    (rig.folder / "ready").write_text(said, encoding="utf-8")

    assert await rig.why_not() == "not_loaded"


async def test_a_message_pi_took_is_sent_and_leaves_nothing_behind(rig: Rig) -> None:
    assert await rig.send("sent") == SENT
    assert rig.extension.taken == ["hello\nthere"]
    assert not [name for name in rig.left() if name.endswith((".msg", ".done", ".part"))]


async def test_a_pi_at_work_refuses_it_as_busy(rig: Rig) -> None:
    assert await rig.send("busy") == PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)


@pytest.mark.parametrize(
    ("word", "delivery"),
    [
        ("sent", SENT),
        ("idle", PromptDelivery(PromptOutcome.REFUSED, PromptReason.NO_TURN)),
        ("busy", PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)),
        (None, UNCONFIRMED),
        ("another word", UNCONFIRMED),
    ],
)
async def test_a_message_for_the_running_turn_is_a_file_of_its_own_name(
    rig: Rig, word: str | None, delivery: PromptDelivery
) -> None:
    assert rig.route.steers
    assert await rig.steer(word) == delivery
    assert rig.extension.taken == ["hello\nthere"]
    assert rig.left() == {"ready", f"{TOKEN}.taken"}, "the extension's own to remove"


async def test_a_message_for_the_turn_that_nobody_took_is_taken_back(rig: Rig) -> None:
    with pytest.raises(RouteUnusable, match="not_taken"):
        await rig.route.steer(rig.session, "hello", token=TOKEN)
    assert rig.left() == {"ready"}


async def test_a_file_the_extension_would_not_take_was_never_sent(rig: Rig) -> None:
    with pytest.raises(RouteUnusable):
        await rig.send("failed")


async def test_a_message_nobody_took_is_taken_back_before_it_is_typed(rig: Rig) -> None:
    """The caller types it then. Were the file still there, Pi would take it as well."""
    with pytest.raises(RouteUnusable, match="not_taken"):
        await rig.route.send(rig.session, "hello", token=TOKEN)

    assert rig.left() == {"ready"}


@pytest.mark.parametrize("word", [None, "something else"])
async def test_a_message_that_was_taken_and_not_answered_is_unconfirmed(
    rig: Rig, word: str | None
) -> None:
    """Never typed after it: Pi may have it."""
    assert await rig.send(word) == UNCONFIRMED


async def test_an_answer_just_after_the_wait_still_counts(rig: Rig) -> None:
    assert await rig.send("sent", after=0.4) == SENT


async def test_a_session_that_ends_meanwhile_leaves_it_unconfirmed(rig: Rig) -> None:
    async def end() -> None:
        await asyncio.sleep(0.05)
        rig.inboxes.remove(rig.session)

    ending = asyncio.create_task(end())
    assert await rig.route.send(rig.session, "hello", token=TOKEN) == UNCONFIRMED
    await ending


async def test_a_send_that_is_stopped_takes_its_message_back(rig: Rig) -> None:
    sending = asyncio.create_task(rig.route.send(rig.session, "hello", token=TOKEN))
    await asyncio.sleep(0.05)
    assert f"{TOKEN}.msg" in rig.left()
    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sending

    assert rig.left() == {"ready"}


@pytest.mark.parametrize(
    "text", ["x" * (MESSAGE_BYTES + 1), "é" * (MESSAGE_BYTES // 2 + 1), "\ud800"]
)
async def test_what_the_extension_could_not_read_is_never_written(rig: Rig, text: str) -> None:
    with pytest.raises(RouteUnusable):
        await rig.route.send(rig.session, text, token=TOKEN)

    assert rig.left() == {"ready"}


async def test_a_route_that_closed_writes_nothing(rig: Rig) -> None:
    rig.extension.loaded(version="an earlier")

    with pytest.raises(RouteUnusable, match="another_extension"):
        await rig.route.send(rig.session, "hello", token=TOKEN)

    assert rig.left() == {"ready"}


def test_a_new_launch_begins_with_an_empty_inbox(rig: Rig) -> None:
    (rig.folder / f"{TOKEN}.msg").write_text("from before", encoding="utf-8")

    assert rig.inboxes.make(rig.session) == rig.folder
    assert rig.left() == set()


def test_the_inboxes_of_ended_sessions_go_and_a_new_one_stays(rig: Rig) -> None:
    """A launch makes the folder before its pane can be listed."""
    ended, starting = SessionId.new(), SessionId.new()
    for session in (ended, starting):
        assert rig.inboxes.make(session) is not None
    long_ago = time.time() - 3600
    for folder in (rig.folder, rig.inboxes.folder(ended)):
        os.utime(folder, (long_ago, long_ago))

    rig.inboxes.sweep({rig.session})

    assert {each.name for each in rig.folder.parent.iterdir()} == {str(rig.session), str(starting)}


def test_there_is_nothing_to_sweep_before_the_first_launch(tmp_path: Path) -> None:
    MessageInboxes(tmp_path / "none").sweep(set())


PI, CLAUDE, PROJECT = ProfileId("pi"), ProfileId("claude"), ProjectId("project")


class _Gateway:
    """Takes a launch no further than its intent, which says what the pane would be started with."""

    def __init__(self, directory: Path) -> None:
        self.intent_directory = directory / "intents"
        self.started: list[tuple[dict[str, str], bool]] = []

    async def launch(self, session_id: SessionId, *_: object) -> None:
        intent = self.intent_directory / f"{session_id}.json"
        environment = json.loads(intent.read_text(encoding="utf-8"))["environment"]
        inbox = environment.get(MESSAGE_INBOX_VARIABLE)
        self.started.append((environment, inbox is not None and Path(inbox).is_dir()))
        raise RuntimeError("far enough")

    async def destroy(self, _session_id: SessionId) -> None:
        pass

    async def inventory(self):
        return SimpleNamespace(managed=())


class _Host:
    def __init__(self, root: Path) -> None:
        self.activity = root / "activity"
        self.inboxes = self.activity / INBOX_DIRECTORY
        self.gateway = _Gateway(root)
        profile = LaunchProfile("/bin/true", ("/bin/true",), {"KEPT": "yes"}, None)
        self.terminal = TmuxTerminal(
            self.gateway,
            {PROJECT: root},
            {},
            startup_timeout=1,
            profile_factories={PI: lambda *_: profile, CLAUDE: lambda *_: profile},
            resume_profile_factories={PI: lambda *_: profile},
            message_inboxes=message_inboxes(self.activity),
        )


@pytest.mark.parametrize("resumed", [False, True], ids=["launch", "resume"])
async def test_the_inbox_is_there_and_named_before_the_pane_starts(
    tmp_path: Path, resumed: bool
) -> None:
    host, session = _Host(tmp_path), SessionId.new()

    if resumed:
        source = ProviderConversationId("01a2c63f")
        await host.terminal.resume(session, PROJECT, PI, source)
    else:
        await host.terminal.launch(session, PROJECT, PI)

    ((environment, was_there),) = host.gateway.started
    named = {"KEPT": "yes", MESSAGE_INBOX_VARIABLE: str(host.inboxes / str(session))}
    assert environment == named and was_there


async def test_an_agent_that_declares_no_inbox_is_given_none(tmp_path: Path) -> None:
    host = _Host(tmp_path)

    await host.terminal.launch(SessionId.new(), PROJECT, CLAUDE)

    assert host.gateway.started == [({"KEPT": "yes"}, False)]
    assert not host.activity.exists()


async def test_an_inbox_that_cannot_be_made_does_not_stop_the_launch(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    host.activity.mkdir()
    host.inboxes.symlink_to(tmp_path)

    await host.terminal.launch(SessionId.new(), PROJECT, PI)

    assert host.gateway.started == [({"KEPT": "yes"}, False)]


async def test_a_stop_removes_the_inbox_and_so_does_the_pass_after_a_crash(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    stopped, crashed, running = (SessionId.new() for _ in range(3))
    for session in (stopped, crashed, running):
        await host.terminal.launch(session, PROJECT, PI)
        os.utime(host.inboxes / str(session), (0, 0))

    await host.terminal.cleanup(stopped)
    assert not (host.inboxes / str(stopped)).exists()

    await host.terminal.sweep_servers(None)
    assert len(list(host.inboxes.iterdir())) == 2, "an unreadable list is not an empty one"
    await host.terminal.sweep_servers({running})
    assert [each.name for each in host.inboxes.iterdir()] == [str(running)]
