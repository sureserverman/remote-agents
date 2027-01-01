"""`MessageDelivery` chooses, for every sender, between an agent's own route and the paste.

The one rule that costs money when it breaks: once a message may have left by the route, the
paste is never tried after it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from remote_agents.application.message_delivery import MessageDelivery
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.ports.message_route import RouteState, RouteUnusable
from remote_agents.ports.terminal import (
    PromptDelivery,
    PromptOutcome,
    PromptReason,
    TerminalObservation,
)

_ROUTED = ProfileId("codex")
_PASTED = PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.DRAFT_NOT_SEEN)
_SENT = PromptDelivery(PromptOutcome.SENT)


class _Terminal:
    """A pane whose paste answers a value no route answers, so a test sees which way was taken."""

    def __init__(self, *, live: bool = True, known: bool = True) -> None:
        self.live = live
        self.known = known
        self.pasted: list[tuple[SessionId, str]] = []
        self.inspected = 0

    async def inspect(self, session_id: SessionId) -> TerminalObservation | None:
        self.inspected += 1
        if not self.known:
            return None
        return TerminalObservation(session_id, self.live, False, profile_id=_ROUTED)

    async def send_prompt(self, session_id: SessionId, text: str) -> PromptDelivery:
        self.pasted.append((session_id, text))
        return _PASTED


class _Route:
    words = "through its test door"

    def __init__(
        self,
        state: RouteState | Exception | None = None,
        answer: Callable[[], Awaitable[PromptDelivery]] | PromptDelivery = _SENT,
        *,
        steers: bool = True,
    ) -> None:
        self.steers = steers
        self.steered: list[tuple[SessionId, str, str]] = []
        self.state = state or RouteState.ready()
        self.answer = answer
        self.sent: list[tuple[SessionId, str, str]] = []

    async def ready(self, session_id: SessionId) -> RouteState:
        del session_id
        if isinstance(self.state, Exception):
            raise self.state
        return self.state

    async def send(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        self.sent.append((session_id, text, token))
        return self.answer if isinstance(self.answer, PromptDelivery) else await self.answer()

    async def steer(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        self.steered.append((session_id, text, token))
        return self.answer if isinstance(self.answer, PromptDelivery) else await self.answer()


@pytest.fixture
def session() -> SessionId:
    return SessionId.new()


def _delivery(terminal: _Terminal, route: _Route | None, **options) -> MessageDelivery:
    routes = {} if route is None else {_ROUTED: route}
    return MessageDelivery(terminal, routes, **options)  # type: ignore[arg-type]


async def test_an_agent_with_no_route_gets_the_paste_s_own_result(session: SessionId) -> None:
    terminal = _Terminal()

    assert await _delivery(terminal, None).send(session, "hello") is _PASTED
    assert terminal.pasted == [(session, "hello")]
    assert terminal.inspected == 0


async def test_another_agent_s_route_is_not_taken(session: SessionId) -> None:
    terminal, route = _Terminal(), _Route()
    delivery = MessageDelivery(terminal, {ProfileId("claude"): route})  # type: ignore[arg-type]

    assert await delivery.send(session, "hello") is _PASTED
    assert route.sent == []


@pytest.mark.parametrize(
    "answer",
    [
        _SENT,
        PromptDelivery(PromptOutcome.REFUSED, PromptReason.DIALOG),
        PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED),
    ],
)
async def test_a_ready_route_carries_the_message_and_nothing_is_pasted(
    session: SessionId, answer: PromptDelivery
) -> None:
    terminal, route = _Terminal(), _Route(answer=answer)

    assert await _delivery(terminal, route).send(session, "hello") == answer
    assert [(at, text) for at, text, _token in route.sent] == [(session, "hello")]
    assert terminal.pasted == []


async def test_a_route_that_closed_before_the_message_left_is_pasted_after(
    session: SessionId,
) -> None:
    async def closed() -> PromptDelivery:
        raise RouteUnusable("another_conversation")

    terminal = _Terminal()
    delivery = await _delivery(terminal, _Route(answer=closed)).send(session, "hello")

    assert delivery is _PASTED and [text for _at, text in terminal.pasted] == ["hello"]


async def test_a_route_s_busy_is_the_agent_s_own_word_that_a_turn_runs(session: SessionId) -> None:
    """Told apart from a busy screen, which a booting agent draws too: the restart nudge waits a
    boot out, and must never wait out a turn that survived the restart (BL-137)."""
    route = _Route(answer=PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY))

    delivery = await _delivery(_Terminal(), route).send(session, "hello")

    assert delivery == PromptDelivery(PromptOutcome.REFUSED, PromptReason.TURN_RUNNING)


async def test_every_message_has_a_token_of_its_own(session: SessionId) -> None:
    route = _Route()
    delivery = _delivery(_Terminal(), route)

    await delivery.send(session, "same words")
    await delivery.send(session, "same words")

    first, second = (token for _at, _text, token in route.sent)
    assert first and second and first != second


async def test_an_unavailable_route_falls_back_to_the_paste(session: SessionId) -> None:
    terminal, route = _Terminal(), _Route(RouteState.unavailable("no_server"))

    assert await _delivery(terminal, route).send(session, "hello") is _PASTED
    assert terminal.pasted == [(session, "hello")]
    assert route.sent == []


async def test_a_route_that_cannot_say_whether_it_is_ready_is_not_used(session: SessionId) -> None:
    terminal, route = _Terminal(), _Route(OSError("unreadable"))

    assert await _delivery(terminal, route).send(session, "hello") is _PASTED
    assert route.sent == []


async def test_a_route_slow_to_say_whether_it_is_ready_is_not_used(session: SessionId) -> None:
    class _Slow(_Route):
        async def ready(self, session_id: SessionId) -> RouteState:
            await asyncio.sleep(60)
            return await super().ready(session_id)

    terminal, route = _Terminal(), _Slow()

    assert await _delivery(terminal, route, ready_bound=0.01).send(session, "hello") is _PASTED
    assert route.sent == []


async def test_a_send_that_raises_is_unconfirmed_and_never_pasted(session: SessionId) -> None:
    async def broken() -> PromptDelivery:
        raise ConnectionResetError("after the request left")

    terminal, route = _Terminal(), _Route(answer=broken)

    delivery = await _delivery(terminal, route).send(session, "hello")

    assert delivery == PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
    assert len(route.sent) == 1
    assert terminal.pasted == []


async def test_a_send_that_times_out_is_unconfirmed_and_never_pasted(session: SessionId) -> None:
    async def silent() -> PromptDelivery:
        await asyncio.sleep(60)
        return _SENT

    terminal, route = _Terminal(), _Route(answer=silent)

    delivery = await _delivery(terminal, route, send_bound=0.01).send(session, "hello")

    assert delivery == PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
    assert terminal.pasted == []


@pytest.mark.parametrize("text", ["!ls", "  !ls", "\u200b!ls"])
async def test_a_shell_line_is_refused_before_any_route(session: SessionId, text: str) -> None:
    terminal, route = _Terminal(), _Route()

    delivery = await _delivery(terminal, route).send(session, text)

    assert delivery == PromptDelivery(PromptOutcome.REFUSED, PromptReason.SHELL)
    assert route.sent == [] and terminal.pasted == []


async def test_an_empty_message_is_refused_before_any_route(session: SessionId) -> None:
    route = _Route()

    delivery = await _delivery(_Terminal(), route).send(session, " \n ")

    assert delivery == PromptDelivery(PromptOutcome.REFUSED, PromptReason.EMPTY)
    assert route.sent == []


@pytest.mark.parametrize("text", ["/compact", "  /compact", "\u200b/compact"])
async def test_a_command_goes_to_the_paste_whatever_the_route_says(
    session: SessionId, text: str
) -> None:
    """Over a route it would be plain words, and only the pane reads a `/` as a command."""
    terminal, route = _Terminal(), _Route()

    assert await _delivery(terminal, route).send(session, text) is _PASTED
    assert terminal.pasted == [(session, text)]
    assert route.sent == []


async def test_the_route_is_given_the_text_the_paste_would_type(session: SessionId) -> None:
    route = _Route()

    await _delivery(_Terminal(), route).send(session, "one\r\ntwo\tthree\x1b[201~\n")

    assert [text for _at, text, _token in route.sent] == ["one\ntwo    three[201~"]


@pytest.mark.parametrize("terminal", [_Terminal(live=False), _Terminal(known=False)])
async def test_a_session_with_no_live_pane_is_left_to_the_paste_s_refusal(
    session: SessionId, terminal: _Terminal
) -> None:
    """A shared server outlives the pane; a turn started there would run where nobody sees it."""
    route = _Route()

    assert await _delivery(terminal, route).send(session, "hello") is _PASTED
    assert route.sent == []


async def test_a_message_waits_while_the_permission_mode_is_being_changed(
    session: SessionId,
) -> None:
    """DEC-208, as the paste does it: the change's end delivers a waiting message."""
    terminal, route = _Terminal(), _Route()

    delivery = await _delivery(terminal, route, mode_changing=lambda at: at == session).send(
        session, "hello"
    )

    assert delivery == PromptDelivery(PromptOutcome.REFUSED, PromptReason.MODE_CHANGING)
    assert route.sent == [] and terminal.pasted == []


async def test_a_second_sender_waits_and_then_asks_the_route(session: SessionId) -> None:
    """As the pane's key lock makes a second paste wait. Refused at once instead, a queued message
    being retried would be dropped; let through at once, both would find the session idle."""
    started, release = asyncio.Event(), asyncio.Event()

    async def held() -> PromptDelivery:
        started.set()
        await release.wait()
        return _SENT

    terminal, route = _Terminal(), _Route(answer=held)
    delivery = _delivery(terminal, route)
    first = asyncio.create_task(delivery.send(session, "first"))
    await started.wait()
    second = asyncio.create_task(delivery.send(session, "second"))
    elsewhere = asyncio.create_task(delivery.send(SessionId.new(), "another session"))
    while len(route.sent) < 2:
        await asyncio.sleep(0)

    assert [text for _at, text, _token in route.sent] == ["first", "another session"]
    route.answer = PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)
    release.set()

    assert await first == _SENT and await elsewhere == _SENT
    assert await second == PromptDelivery(PromptOutcome.REFUSED, PromptReason.TURN_RUNNING)
    assert terminal.pasted == []


async def test_a_command_waits_for_a_message_on_its_way(session: SessionId) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def held() -> PromptDelivery:
        started.set()
        await release.wait()
        return _SENT

    terminal, route = _Terminal(), _Route(answer=held)
    delivery = _delivery(terminal, route)
    first = asyncio.create_task(delivery.send(session, "first"))
    await started.wait()
    command = asyncio.create_task(delivery.send(session, "/compact"))
    for _ in range(20):
        await asyncio.sleep(0)

    assert terminal.pasted == []
    release.set()
    assert await first == _SENT and await command is _PASTED


async def test_a_sender_that_waited_too_long_sends_nothing(session: SessionId) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def held() -> PromptDelivery:
        started.set()
        await release.wait()
        return _SENT

    terminal, route = _Terminal(), _Route(answer=held)
    delivery = _delivery(terminal, route, turn_bound=0.01)
    first = asyncio.create_task(delivery.send(session, "first"))
    await started.wait()

    second = await delivery.send(session, "second")

    release.set()
    assert second == PromptDelivery(PromptOutcome.REFUSED, PromptReason.KEYS_BUSY)
    assert await first == _SENT and len(route.sent) == 1 and terminal.pasted == []


async def test_a_cancelled_send_frees_the_session_and_pastes_nothing(session: SessionId) -> None:
    async def silent() -> PromptDelivery:
        await asyncio.sleep(60)
        return _SENT

    terminal, route = _Terminal(), _Route(answer=silent)
    delivery = _delivery(terminal, route)
    sending = asyncio.create_task(delivery.send(session, "hello"))
    while not route.sent:
        await asyncio.sleep(0)
    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sending

    route.answer = _SENT
    assert terminal.pasted == []
    assert await delivery.send(session, "again") == _SENT


# --- a message for the turn that runs -----------------------------------------------------------

_CANNOT_STEER = PromptDelivery(PromptOutcome.REFUSED, PromptReason.CANNOT_STEER)


@pytest.mark.parametrize(
    "answer",
    [
        _SENT,
        PromptDelivery(PromptOutcome.REFUSED, PromptReason.NO_TURN),
        PromptDelivery(PromptOutcome.REFUSED, PromptReason.DIALOG),
        PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED),
    ],
)
async def test_a_steer_is_the_route_s_alone(session: SessionId, answer: PromptDelivery) -> None:
    terminal, route = _Terminal(), _Route(answer=answer)

    assert await _delivery(terminal, route).steer(session, "one\r\ntwo") == answer
    assert [(at, text) for at, text, _token in route.steered] == [(session, "one\ntwo")]
    assert route.sent == [] and terminal.pasted == []


async def _closes() -> PromptDelivery:
    raise RouteUnusable("another_conversation")


@pytest.mark.parametrize(
    ("terminal", "route"),
    [
        (_Terminal(), None),
        (_Terminal(), _Route(steers=False)),
        (_Terminal(), _Route(RouteState.unavailable("no_server"))),
        (_Terminal(), _Route(OSError("unreadable"))),
        (_Terminal(), _Route(answer=_closes)),
        (_Terminal(live=False), _Route()),
        (_Terminal(known=False), _Route()),
    ],
    ids=["no route", "declares none", "not ready", "unreadable", "closed", "ended", "unknown"],
)
async def test_what_cannot_be_steered_is_refused_and_never_pasted(
    session: SessionId, terminal: _Terminal, route: _Route | None
) -> None:
    """A paste would meet the busy screen, or start a turn nobody asked for once it is idle."""
    assert await _delivery(terminal, route).steer(session, "hello") == _CANNOT_STEER
    assert terminal.pasted == [] and (route is None or route.sent == [])


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ("/compact", PromptReason.CANNOT_STEER),
        ("\u200b/compact", PromptReason.CANNOT_STEER),
        ("!ls", PromptReason.SHELL),
        ("  ", PromptReason.EMPTY),
    ],
)
async def test_a_command_is_never_steered(
    session: SessionId, text: str, refused: PromptReason
) -> None:
    """The model would read `/compact` as a word."""
    terminal, route = _Terminal(), _Route()

    delivery = await _delivery(terminal, route).steer(session, text)

    assert delivery == PromptDelivery(PromptOutcome.REFUSED, refused)
    assert route.steered == [] and terminal.pasted == []


@pytest.mark.parametrize("how", ["raises", "times out"])
async def test_a_steer_whose_fate_is_unknown_is_unconfirmed(session: SessionId, how: str) -> None:
    async def lost() -> PromptDelivery:
        if how == "raises":
            raise ConnectionResetError("after the request left")
        await asyncio.sleep(60)
        return _SENT

    terminal, route = _Terminal(), _Route(answer=lost)

    delivery = await _delivery(terminal, route, send_bound=0.01).steer(session, "hello")

    assert delivery == PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
    assert len(route.steered) == 1 and terminal.pasted == []


async def test_nothing_is_steered_while_the_permission_mode_is_being_changed(
    session: SessionId,
) -> None:
    route = _Route()

    delivery = await _delivery(_Terminal(), route, mode_changing=lambda _at: True).steer(
        session, "hello"
    )

    assert delivery == PromptDelivery(PromptOutcome.REFUSED, PromptReason.MODE_CHANGING)
    assert route.steered == []


async def test_a_steer_waits_for_a_message_on_its_way(session: SessionId) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def held() -> PromptDelivery:
        started.set()
        await release.wait()
        return _SENT

    route = _Route(answer=held)
    delivery = _delivery(_Terminal(), route)
    first = asyncio.create_task(delivery.send(session, "first"))
    await started.wait()
    second = asyncio.create_task(delivery.steer(session, "second"))
    for _ in range(20):
        await asyncio.sleep(0)

    assert route.steered == []
    release.set()
    assert await first == _SENT and await second == _SENT
    (_first, one), (_second, two) = (
        (text, token) for _at, text, token in route.sent + route.steered
    )
    assert one != two


# --- A message waits for the session's preset (BL-222) ------------------------------------------


class _PresetRig:
    """Codex sessions over the real store, a daemon that can restart, and a clock a wait moves.

    `steps` runs once per look the wait takes, as `serve`'s own pass would meanwhile."""

    def __init__(self, folder) -> None:
        from remote_agents.adapters.sqlite.database import open_database
        from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
        from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
        from remote_agents.application.permission_apply import PresetInPlace

        self.connection = open_database(folder / "sessions.sqlite3")
        self.store = SQLiteSessionStore(self.connection)
        self.bindings = SQLitePermissionBindings(self.connection)
        self.daemon: str | None = "daemon-1"
        self.clock = 0.0
        self.steps: list[Callable[[], Awaitable[None]]] = []
        self.terminal = _Terminal()
        self.route = _Route()
        self.gate = PresetInPlace(
            self.bindings,
            {"codex": self},  # type: ignore[dict-item]
            record_of=self.store.get,
            sleep=self._sleep,
            clock=lambda: self.clock,
        )
        self.delivery = MessageDelivery(
            self.terminal,  # type: ignore[arg-type]
            {_ROUTED: self.route},  # type: ignore[dict-item]
            preset_missing=self.gate,
        )

    async def server_identity(self) -> str | None:
        return self.daemon

    async def _sleep(self, seconds: float) -> None:
        self.clock += seconds
        await asyncio.sleep(0)
        if self.steps:
            await self.steps.pop(0)()

    async def session(self, *, profile: str = "codex", preset="ask", applied: bool = True):
        from datetime import UTC, datetime

        from remote_agents.domain.models import (
            ProjectId,
            SessionDisplayIdentity,
            SessionRecord,
            SessionState,
        )
        from remote_agents.domain.profiles import PermissionPreset

        record = SessionRecord(
            SessionId.new(),
            ProjectId("p"),
            ProfileId(profile),
            SessionDisplayIdentity("p", profile, "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )
        chosen = None if preset is None else PermissionPreset(preset)
        await self.store.save(record, permissions=chosen)
        if applied and chosen is not None:
            await self.bindings.mark_applied(record.session_id, chosen, self.daemon or "")
        return record.session_id

    def applies(self, session_id: SessionId):
        async def step() -> None:
            state = await self.bindings.state(session_id)
            await self.bindings.mark_applied(session_id, state.requested, self.daemon or "")

        return step

    def fails(self, session_id: SessionId):
        async def step() -> None:
            state = await self.bindings.state(session_id)
            await self.bindings.mark_failed(
                session_id, "refused", requested=state.requested, daemon=self.daemon
            )

        return step

    @property
    def taken(self) -> list[str]:
        """Every message that reached the agent, by either way."""
        return [text for _session, text, _token in self.route.sent] + [
            text for _session, text in self.terminal.pasted
        ]


async def _nothing_yet() -> None:
    return None


@pytest.fixture
def presets(tmp_path):
    rig = _PresetRig(tmp_path)
    yield rig
    rig.connection.close()


@pytest.mark.parametrize("text", ["hello", "/status"], ids=["a message", "a command"])
async def test_a_message_after_a_daemon_restart_waits_for_the_preset(presets, text) -> None:
    session = await presets.session()
    presets.daemon = "daemon-2"
    early: list[list[str]] = []

    async def look() -> None:
        early.append(presets.taken)

    presets.steps = [look, look, presets.applies(session)]
    await presets.delivery.send(session, text)
    assert early == [[], []], "it was sent before the preset was back"
    assert presets.taken == [text]


async def test_a_message_is_not_sent_when_the_preset_does_not_come_back(presets) -> None:
    session = await presets.session()
    presets.daemon = "daemon-2"
    delivery = await presets.delivery.send(session, "hello")
    assert delivery == PromptDelivery(PromptOutcome.REFUSED, PromptReason.PRESET_PENDING)
    assert presets.taken == []
    assert presets.clock == 15.0


async def test_a_daemon_that_is_gone_is_not_the_one_the_preset_is_on(presets) -> None:
    """Typed now, the text would run on whichever daemon the pane reaches next."""
    session = await presets.session()
    presets.daemon = None
    delivery = await presets.delivery.send(session, "hello")
    assert delivery.reason is PromptReason.PRESET_PENDING and presets.taken == []


async def test_a_preset_that_failed_to_come_back_is_said_at_once(presets) -> None:
    """Waiting changes nothing then: the pass tries again only when the owner picks a mode."""
    session = await presets.session()
    presets.daemon = "daemon-2"
    presets.steps = [_nothing_yet, presets.fails(session)]
    delivery = await presets.delivery.send(session, "hello")
    assert delivery == PromptDelivery(PromptOutcome.REFUSED, PromptReason.PRESET_FAILED)
    assert presets.taken == [] and presets.clock < 2.0


async def test_an_old_daemon_s_failure_is_waited_out(presets) -> None:
    """The pass applies again under a new daemon, so an earlier failure is not the last word."""
    session = await presets.session()
    await presets.fails(session)()
    presets.daemon = "daemon-2"
    presets.steps = [_nothing_yet, presets.applies(session)]
    await presets.delivery.send(session, "hello")
    assert presets.taken == ["hello"]


@pytest.mark.parametrize(
    "made",
    [
        {},
        {"applied": False},
        {"preset": "provider_default"},
        {"preset": None},
        {"profile": "claude"},
    ],
    ids=["in place", "just launched", "the agent's own", "no record", "another agent"],
)
async def test_a_session_owed_nothing_is_sent_to_at_once(presets, made) -> None:
    session = await presets.session(**made)
    await presets.delivery.send(session, "hello")
    assert presets.taken == ["hello"] and presets.clock == 0.0


async def test_an_unproven_conversation_does_not_shut_the_owner_out(presets) -> None:
    """No pick can clear it, so a message held for it could never be sent from a phone."""
    from remote_agents.ports.turn_interrupt import UNPROVEN_CONVERSATION_PREFIX

    session = await presets.session()
    state = await presets.bindings.state(session)
    await presets.bindings.mark_failed(
        session, UNPROVEN_CONVERSATION_PREFIX, requested=state.requested, daemon="daemon-1"
    )
    await presets.delivery.send(session, "hello")
    assert presets.taken == ["hello"] and presets.clock == 0.0


async def test_a_waiting_message_holds_up_no_other_session(presets) -> None:
    waiting = await presets.session()
    presets.daemon = "daemon-2"
    ready = await presets.session()

    async def other() -> None:
        await asyncio.wait_for(presets.delivery.send(ready, "to the other"), 5)

    presets.steps = [other, presets.applies(waiting)]
    await presets.delivery.send(waiting, "held")
    assert presets.taken == ["to the other", "held"]


async def test_a_session_that_ends_meanwhile_gets_the_pane_s_own_refusal(presets) -> None:
    session = await presets.session()
    presets.daemon = "daemon-2"

    async def ends() -> None:
        with presets.connection:
            presets.connection.execute("UPDATE sessions SET state = 'ended'")

    presets.steps = [ends]
    presets.route.state = RouteState.unavailable("no_server")
    assert await presets.delivery.send(session, "hello") is _PASTED
    assert presets.clock < 2.0


async def test_a_record_that_cannot_be_read_sends_nothing(presets) -> None:
    session = await presets.session()

    async def broken(_session_id):
        raise OSError("the store is locked")

    presets.bindings.state = broken
    delivery = await presets.delivery.send(session, "hello")
    assert delivery.reason is PromptReason.PRESET_PENDING and presets.taken == []


async def test_a_message_refused_for_its_text_does_not_wait(presets) -> None:
    session = await presets.session()
    presets.daemon = "daemon-2"
    delivery = await presets.delivery.send(session, "!ls")
    assert delivery.reason is PromptReason.SHELL and presets.clock == 0.0


async def test_an_agent_with_no_route_waits_at_the_same_door(presets) -> None:
    session = await presets.session()
    presets.daemon = "daemon-2"
    pasting = MessageDelivery(presets.terminal, preset_missing=presets.gate)  # type: ignore[arg-type]
    assert (await pasting.send(session, "hello")).reason is PromptReason.PRESET_PENDING
    assert presets.taken == []


def _relay(presets, tmp_path):
    from remote_agents.adapters.sqlite.database import open_ui_database
    from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
    from remote_agents.application.prompt_relay import PromptRelay

    queue = SQLiteQueuedPromptStore(open_ui_database(tmp_path / "ui.sqlite3"))
    relay = PromptRelay(
        presets.terminal,
        queue,
        presets.store,
        queues_for=lambda profile: True,
        delivery=presets.delivery,
    )
    return relay, queue


async def test_a_queued_message_outlives_a_preset_that_is_late(presets, tmp_path) -> None:
    """The pass may take a minute, and the message was promised. The retry does not wait here:
    it runs inside the service's passes, and it is tried again."""
    from remote_agents.ports.message_relay import RelayOutcome, RelayResult

    session = await presets.session()
    relay, queue = _relay(presets, tmp_path)
    queue.queue(str(session), "hello")
    presets.daemon = "daemon-2"

    for _ in range(3):
        late = await relay.retry(session)
        assert late == RelayResult(RelayOutcome.QUEUED, PromptReason.PRESET_PENDING)
    assert relay.pending(session).text == "hello"
    assert presets.taken == [] and presets.clock == 0.0

    await presets.applies(session)()
    assert (await relay.retry(session)).outcome is RelayOutcome.SENT
    assert presets.taken == ["hello"] and relay.pending(session) is None


async def test_a_queued_message_lost_to_its_preset_only_at_the_send_is_kept(
    presets, tmp_path
) -> None:
    """The daemon restarts between the retry's look and its send."""
    from remote_agents.ports.message_relay import RelayOutcome

    session = await presets.session()
    relay, queue = _relay(presets, tmp_path)
    queue.queue(str(session), "hello")
    look = presets.gate.now

    async def then_restarts(session_id):
        found = await look(session_id)
        presets.daemon = "daemon-2"
        return found

    presets.gate.now = then_restarts
    assert (await relay.retry(session)).outcome is RelayOutcome.QUEUED
    assert relay.pending(session).text == "hello" and presets.taken == []


async def test_a_preset_that_failed_with_no_daemon_is_waited_for_on_the_next_one(presets) -> None:
    """Said at once while there is none, as any failure. The pass tries again on the next."""
    from remote_agents.domain.profiles import PermissionPreset

    session = await presets.session()
    assert await presets.bindings.mark_failed(
        session, "no Codex daemon", requested=PermissionPreset.ASK, daemon=""
    )
    presets.daemon = None
    delivery = await presets.delivery.send(session, "hello")
    assert delivery.reason is PromptReason.PRESET_FAILED
    presets.daemon = "daemon-2"
    delivery = await presets.delivery.send(session, "hello")
    assert delivery.reason is PromptReason.PRESET_PENDING and presets.taken == []


async def test_a_queued_message_whose_preset_failed_is_given_back(presets, tmp_path) -> None:
    from remote_agents.ports.message_relay import RelayOutcome, RelayResult

    session = await presets.session()
    relay, queue = _relay(presets, tmp_path)
    queue.queue(str(session), "hello")
    presets.daemon = "daemon-2"
    await presets.fails(session)()

    failed = await relay.retry(session)
    assert failed == RelayResult(RelayOutcome.REFUSED, PromptReason.PRESET_FAILED)
    assert relay.pending(session) is None and presets.taken == []
