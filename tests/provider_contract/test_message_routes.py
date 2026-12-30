"""What every declared message route holds to, driven over each one the registry has.

`application.message_delivery` pastes a message only while a route is not ready, and the relay
queues and sends again what a route REFUSED. So a route that says REFUSED after its request left,
or that posts while the agent works, sends a message twice or into the wrong turn.

A provider that declares a route adds its rig to `RIGS`: its real route over a fake of the one
thing it talks to.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Protocol

import pytest
from kit import drive_or_skip

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import opencode_session_id
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.message_route import (
    MessageRoute,
    MessageRouteContext,
    RouteState,
    RouteUnusable,
)
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

TOKEN = "0123456789abcdef0123456789abcdef"


class Rig(Protocol):
    session: SessionId
    route: MessageRoute
    sent: list[tuple[str, str]]
    """Each message that reached the agent's side: its id and its text."""
    asks: bool
    """Whether the agent asks questions of its own while a session runs."""

    def unusable(self) -> None: ...
    def ask(self) -> None: ...
    def work(self) -> None: ...
    def finish(self) -> None:
        """The turn that `work` began is over."""

    def answer(self, how: str) -> None:
        """How the next message is answered: `taken`, `other` (an answer that names no such
        message) or `lost` (no answer)."""


class _Servers:
    def __init__(self) -> None:
        self.running = True

    async def address(self, session_id: SessionId) -> AgentServerAddress | None:
        del session_id
        return AgentServerAddress("http://127.0.0.1:9", "pw") if self.running else None

    async def conversation(self, session_id: SessionId) -> str:
        return opencode_session_id(str(session_id))


class _OpenCodeRig:
    asks = True

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from remote_agents.adapters.agents.opencode.api import OpenCodeApi

        self.session = SessionId.new()
        self.sent: list[tuple[str, str]] = []
        self._own = opencode_session_id(str(self.session))
        self._servers = _Servers()
        self._asking = self._working = False
        self._how = "taken"

        async def request(_api, method: str, path: str, body=None, **_bounds):
            return self._answered(method, path, body)

        monkeypatch.setattr(OpenCodeApi, "_request", request)

        async def pane_title(session_id: SessionId) -> str:
            assert session_id == self.session
            return "OC | Fix the tabs"

        async def pane_screen(session_id: SessionId) -> str:
            assert session_id == self.session
            return "  ┃\n  ┃\n  ┃  Build · Drill One Drill\n  ╹▀▀▀▀▀▀▀▀\n"

        async def present(session_id: SessionId) -> None:
            del session_id

        (declared,) = (
            each.message_route
            for each in provider_descriptors()
            if str(each.profile_id) == "opencode"
        )
        self.route = declared(
            MessageRouteContext(
                tmp_path, present, {"opencode": self._servers}, pane_title, pane_screen
            )
        )

    def _answered(self, method: str, path: str, body):
        own = f"/api/session/{self._own}"
        row = {
            "id": self._own,
            "title": "Fix the tabs",
            "agent": "build",
            "model": {"id": "one", "providerID": "drill", "variant": "default"},
            "location": {"directory": "/project"},
        }
        named = {
            "/api/model": {"id": "one", "providerID": "drill", "name": "Drill One"},
            "/api/provider": {"id": "drill", "name": "Drill"},
        }
        if (method, path) == ("POST", f"{own}/prompt"):
            self.sent.append((body["id"], body["text"]))
            item = {"id": body["id"], "sessionID": self._own, "type": "user"}
            return {
                "taken": (200, {"data": item}),
                "other": (200, {"data": item | {"sessionID": "ses_another"}}),
                "lost": (0, None),
            }[self._how]
        assert method == "GET", (method, path)
        if path == own:
            return 200, {"data": row}
        if path.partition("?")[0] in named:
            return 200, {"data": [named[path.partition("?")[0]]]}
        if path.startswith("/api/session?"):
            return 200, {"data": [row]}
        if path == "/api/session/active":
            return 200, {"data": {self._own: {"type": "running"}} if self._working else {}}
        if path in (f"{own}/permission", f"{own}/form"):
            asked = self._asking and path.endswith("permission")
            return 200, {"data": [{"id": "per_1"}] if asked else []}
        raise AssertionError(path)

    def unusable(self) -> None:
        self._servers.running = False

    def ask(self) -> None:
        self._asking = self._working = True

    def work(self) -> None:
        self._working = True

    def finish(self) -> None:
        self._working = False

    def answer(self, how: str) -> None:
        self._how = how


class _CodexRig:
    """Its shared daemon, on a real socket. It is up only while the route is asked something,
    since each call here has an event loop of its own."""

    asks = True

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from codex_daemon import THREAD, ThreadsDaemon, _version

        from remote_agents.adapters.agents.codex import thread_settings
        from remote_agents.adapters.agents.codex.remote_control import CommandResult

        self.session = SessionId.new()
        self.sent: list[tuple[str, str]] = []
        self._daemon_class, self._running, self._how = ThreadsDaemon, True, "taken"
        self._status: dict[str, object] = {"type": "idle"}
        rig = self

        class Probe:
            async def run(self, argv, *, timeout):
                del argv, timeout
                return _version(rig._path) if rig._running else CommandResult(1, "", "")

        monkeypatch.setattr(thread_settings, "AsyncCommandRunner", Probe)

        async def pane_title(session_id: SessionId) -> str:
            assert session_id == self.session
            return "Fix the tabs | project"

        async def pane_screen(session_id: SessionId) -> str:
            raise AssertionError("its daemon says what its pane shows")

        async def present(session_id: SessionId) -> str:
            assert session_id == self.session
            return THREAD

        (declared,) = (
            each.message_route for each in provider_descriptors() if str(each.profile_id) == "codex"
        )
        self._route = declared(MessageRouteContext(tmp_path, present, {}, pane_title, pane_screen))
        self.route, self.words, self.steers = self, self._route.words, self._route.steers

    async def ready(self, session_id: SessionId) -> RouteState:
        async with self._daemon():
            return await self._route.ready(session_id)

    async def send(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        async with self._daemon() as daemon:
            try:
                return await self._route.send(session_id, text, token=token)
            finally:
                self._reached(daemon.started)

    async def steer(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        async with self._daemon() as daemon:
            try:
                return await self._route.steer(session_id, text, token=token)
            finally:
                self._reached(daemon.steered)

    def _reached(self, requests: list[dict]) -> None:
        self.sent += [(each["clientUserMessageId"], each["input"][0]["text"]) for each in requests]

    @contextlib.asynccontextmanager
    async def _daemon(self):
        async with self._daemon_class() as daemon:
            daemon.thread(status=self._status)
            daemon.how, self._path = self._how, daemon.path
            yield daemon

    def unusable(self) -> None:
        self._running = False

    def ask(self) -> None:
        self._status = {"type": "active", "activeFlags": ["waitingOnApproval"]}

    def work(self) -> None:
        self._status = {"type": "active", "activeFlags": []}

    def finish(self) -> None:
        self._status = {"type": "idle"}

    def answer(self, how: str) -> None:
        self._how = how


class _PiRig:
    """Its extension, which takes a message from the session's inbox while the route waits. Pi's one
    question, project trust, comes before it loads."""

    asks = False

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from remote_agents.adapters.agents.pi.extension import EXTENSION_VERSION
        from remote_agents.adapters.agents.registry import message_inboxes

        del monkeypatch
        self.session = SessionId.new()
        self.sent: list[tuple[str, str]] = []
        self._how, self._working = "taken", False
        ((_profile, inboxes),) = message_inboxes(tmp_path).items()
        folder = inboxes.make(self.session)
        assert folder is not None
        self._folder = folder
        said = {"pid": os.getpid(), "version": EXTENSION_VERSION}
        (folder / "ready").write_text(json.dumps(said), encoding="utf-8")

        async def nothing(session_id: SessionId) -> str:
            raise AssertionError("its extension says what its pane shows")

        (declared,) = (
            each.message_route for each in provider_descriptors() if str(each.profile_id) == "pi"
        )
        self._route = declared(MessageRouteContext(tmp_path, nothing, {}, nothing, nothing))
        self._route._wait = self._route._grace = 0.2
        self.route, self.words, self.steers = self, self._route.words, self._route.steers

    async def ready(self, session_id: SessionId) -> RouteState:
        return await self._route.ready(session_id)

    async def send(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        return await self._beside_the_extension(self._route.send(session_id, text, token=token))

    async def steer(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        return await self._beside_the_extension(self._route.steer(session_id, text, token=token))

    async def _beside_the_extension(self, asked: Awaitable[PromptDelivery]) -> PromptDelivery:
        extension = asyncio.create_task(self._extension())
        try:
            return await asked
        finally:
            extension.cancel()

    async def _extension(self) -> None:
        while not (waiting := [*self._folder.glob("*.msg"), *self._folder.glob("*.steer")]):
            await asyncio.sleep(0.005)
        (message,) = waiting
        text = message.read_text(encoding="utf-8")
        message.unlink()
        refusal = {(".msg", True): "busy", (".steer", False): "idle"}.get(
            (message.suffix, self._working)
        )
        if refusal is None:
            self.sent.append((message.stem, text))
        word = refusal or {"taken": "sent", "other": "another word"}.get(self._how)
        if word is not None:
            message.with_suffix(".done").write_text(word, encoding="utf-8")

    def unusable(self) -> None:
        (self._folder / "ready").unlink()

    def ask(self) -> None:
        raise AssertionError("it asks nothing")

    def work(self) -> None:
        self._working = True

    def finish(self) -> None:
        self._working = False

    def answer(self, how: str) -> None:
        self._how = how


RIGS: dict[str, Callable[[Path, pytest.MonkeyPatch], Rig]] = {
    "codex": _CodexRig,
    "opencode": _OpenCodeRig,
    "pi": _PiRig,
}


@pytest.fixture(params=sorted(RIGS))
def rig(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return RIGS[request.param](tmp_path, monkeypatch)


def _send(rig: Rig, text: str = "hello\nthere") -> PromptDelivery:
    return asyncio.run(rig.route.send(rig.session, text, token=TOKEN))


def test_every_declared_route_has_a_rig(descriptor) -> None:
    drive_or_skip(descriptor, "message_route")
    assert str(descriptor.profile_id) in RIGS, "a route no claim here is checked on"


def test_a_route_is_ready_only_while_it_can_be_used(rig: Rig) -> None:
    assert asyncio.run(rig.route.ready(rig.session)).is_ready
    rig.unusable()

    state = asyncio.run(rig.route.ready(rig.session))

    assert not state.is_ready and state.reason
    assert rig.sent == [], "asking whether it is ready sent something"


def test_a_route_that_closes_before_the_message_leaves_says_so(rig: Rig) -> None:
    """The chooser types the message then, which only this answer makes safe."""
    rig.unusable()

    with pytest.raises(RouteUnusable):
        _send(rig)
    assert rig.sent == []


def test_a_question_and_a_running_turn_are_refused_before_anything_is_sent(rig: Rig) -> None:
    rig.work()
    assert _send(rig) == PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)
    if rig.asks:
        rig.ask()
        assert _send(rig) == PromptDelivery(PromptOutcome.REFUSED, PromptReason.DIALOG)
    assert rig.sent == []


def test_an_answer_that_names_the_message_is_sent(rig: Rig) -> None:
    assert _send(rig) == PromptDelivery(PromptOutcome.SENT)
    assert [text for _id, text in rig.sent] == ["hello\nthere"]


@pytest.mark.parametrize("how", ["other", "lost"])
def test_any_other_answer_is_unconfirmed_and_never_refused(rig: Rig, how: str) -> None:
    """REFUSED here would make the relay queue the message and send it a second time."""
    rig.answer(how)

    assert _send(rig) == PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
    assert len(rig.sent) == 1


def _steer(rig: Rig) -> PromptDelivery:
    if not rig.route.steers:
        pytest.skip("this route puts nothing into a running turn")
    return asyncio.run(rig.route.steer(rig.session, "hello\nthere", token=TOKEN))


def test_a_steered_message_goes_into_the_turn_that_runs_once(rig: Rig) -> None:
    rig.work()

    assert _steer(rig) == PromptDelivery(PromptOutcome.SENT)
    ((identity, text),) = rig.sent
    assert TOKEN in identity and text == "hello\nthere"


def test_with_no_turn_running_nothing_is_steered(rig: Rig) -> None:
    """The relay sends it as a new message on this word, so it must mean that nothing left."""
    assert _steer(rig) == PromptDelivery(PromptOutcome.REFUSED, PromptReason.NO_TURN)
    rig.work()
    rig.finish()
    assert _steer(rig) == PromptDelivery(PromptOutcome.REFUSED, PromptReason.NO_TURN)
    assert rig.sent == []


def test_a_turn_that_waits_on_a_question_is_not_steered(rig: Rig) -> None:
    if rig.asks:
        rig.ask()
        assert _steer(rig) == PromptDelivery(PromptOutcome.REFUSED, PromptReason.DIALOG)
    assert rig.sent == []


@pytest.mark.parametrize("how", ["other", "lost"])
def test_any_other_answer_to_a_steer_is_unconfirmed(rig: Rig, how: str) -> None:
    rig.work()
    rig.answer(how)

    assert _steer(rig) == PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
    assert len(rig.sent) == 1


def test_a_route_that_closed_steers_nothing(rig: Rig) -> None:
    rig.work()
    rig.unusable()

    with pytest.raises(RouteUnusable):
        _steer(rig)
    assert rig.sent == []


def test_the_message_is_known_by_the_caller_s_token(rig: Rig) -> None:
    _send(rig)

    ((identity, _text),) = rig.sent
    assert TOKEN in identity


def test_a_route_says_how_a_message_travels(rig: Rig) -> None:
    assert rig.route.words and rig.route.words == rig.route.words.strip().rstrip(".")
