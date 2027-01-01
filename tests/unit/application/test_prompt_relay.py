"""`PromptRelay` decides send, queue or refuse, and delivers a queued message on "finished".

The owner's rulings (DEC-099): typed now if the agent is idle; otherwise queued -- one per session,
the newest replacing an older one -- and delivered after the session's next "finished" event, when
the idle check runs again. An agent with no "finished" event this project drains refuses rather
than queues; that is read off what the composition declares, never off a provider's name.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fake_tmux import FakeTerminal

from remote_agents.adapters.agents.registry import profiles_with_finished_events
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.adapters.sqlite.database import open_database, open_ui_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.application import prompt_relay
from remote_agents.application.message_delivery import MessageDelivery
from remote_agents.application.prompt_relay import WAITABLE, PromptRelay
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.message_relay import RelayOutcome, RelayResult
from remote_agents.ports.message_route import RouteState
from remote_agents.ports.terminal import (
    PromptDelivery,
    PromptOutcome,
    PromptReason,
    TerminalObservation,
)

_QUEUES = frozenset({"claude"})
"""The profiles this test's composition says have a drained "finished" event."""


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.domain = open_database(tmp_path / "sessions.sqlite3", migrations=MIGRATIONS)
        self.ui = open_ui_database(tmp_path / "ui.sqlite3")
        self.sessions = SQLiteSessionStore(self.domain)
        self.queue = SQLiteQueuedPromptStore(self.ui)
        self.terminal = FakeTerminal()
        self.relay = PromptRelay(
            self.terminal,
            self.queue,
            self.sessions,
            queues_for=lambda profile: str(profile) in _QUEUES,
            stuck=self._stuck,
        )
        self.stuck: set[SessionId] = set()
        self.unreadable = False

    async def _stuck(self, session_id: SessionId) -> bool:
        if self.unreadable:
            raise RuntimeError("the session could not be read")
        return session_id in self.stuck

    def session(self, profile: str = "claude", state: SessionState = SessionState.RUNNING):
        session_id = SessionId.new()
        record = SessionRecord(
            session_id,
            ProjectId("p"),
            ProfileId(profile),
            SessionDisplayIdentity("p", profile, "regular", 1),
            state,
            datetime.now(UTC),
        )
        asyncio.run(self.sessions.save(record))
        return session_id

    def arm(self, *deliveries: PromptDelivery) -> None:
        self.terminal.prompt_deliveries.extend(deliveries)

    def close(self) -> None:
        self.domain.close()
        self.ui.close()


@pytest.fixture
def world(tmp_path: Path):
    built = World(tmp_path)
    try:
        yield built
    finally:
        built.close()


_BUSY = PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)
_SENT = PromptDelivery(PromptOutcome.SENT)


def test_an_idle_session_is_sent_to_and_nothing_is_queued(world) -> None:
    session = world.session()
    world.arm(_SENT)

    result = asyncio.run(world.relay.submit(session, "hello"))

    assert result.outcome is RelayOutcome.SENT
    assert world.relay.pending(session) is None
    assert world.terminal.prompts == [(session, "hello")]


@pytest.mark.parametrize("reason", [PromptReason.BUSY, PromptReason.DIALOG])
def test_a_working_or_asking_session_queues_the_message(world, reason) -> None:
    session = world.session()
    world.arm(PromptDelivery(PromptOutcome.REFUSED, reason))

    result = asyncio.run(world.relay.submit(session, "hello"))

    assert (result.outcome, result.reason) == (RelayOutcome.QUEUED, reason)
    assert world.relay.pending(session).text == "hello"


def test_a_second_message_replaces_the_waiting_one_and_says_so(world) -> None:
    session = world.session()
    world.arm(_BUSY, _BUSY)

    first = asyncio.run(world.relay.submit(session, "first"))
    second = asyncio.run(world.relay.submit(session, "second"))

    assert (first.replaced, second.replaced) == (False, True)
    assert world.relay.pending(session).text == "second"


@pytest.mark.parametrize(
    "reason",
    [PromptReason.EMPTY, PromptReason.SHELL, PromptReason.MENU, PromptReason.NO_COMPOSER,
     PromptReason.TMUX_ERROR, PromptReason.COMPOSING, PromptReason.UNRECOGNISED,
     PromptReason.KEYS_BUSY],
)  # fmt: skip
def test_a_refusal_waiting_cannot_fix_is_refused_not_queued(world, reason) -> None:
    """COMPOSING, UNRECOGNISED and KEYS_BUSY included: they can sit on an idle agent that never
    finishes again, and a message queued behind one would fire hours later, out of context."""
    session = world.session()
    world.arm(PromptDelivery(PromptOutcome.REFUSED, reason))

    result = asyncio.run(world.relay.submit(session, "hello"))

    assert (result.outcome, result.reason) == (RelayOutcome.REFUSED, reason)
    assert world.relay.pending(session) is None


def test_a_provider_with_no_finished_event_refuses_instead_of_queueing(world) -> None:
    session = world.session(profile="some-custom-agent")
    world.arm(_BUSY)

    result = asyncio.run(world.relay.submit(session, "hello"))

    assert (result.outcome, result.reason) == (RelayOutcome.REFUSED, PromptReason.BUSY)
    assert world.relay.pending(session) is None


def test_a_session_that_is_not_running_is_refused_without_asking_the_terminal(world) -> None:
    session = world.session(state=SessionState.ENDED)

    result = asyncio.run(world.relay.submit(session, "hello"))

    assert (result.outcome, result.reason) == (RelayOutcome.REFUSED, PromptReason.NOT_RUNNING)
    assert world.terminal.prompts == []


def test_a_finished_event_delivers_the_waiting_message(world) -> None:
    session = world.session()
    world.arm(_BUSY, _SENT)
    asyncio.run(world.relay.submit(session, "hello"))

    result = asyncio.run(world.relay.retry(session))

    assert result.outcome is RelayOutcome.SENT
    assert world.relay.pending(session) is None
    assert world.terminal.prompts[-1] == (session, "hello")


def test_a_retry_that_is_refused_again_keeps_the_message_waiting(world) -> None:
    session = world.session()
    world.arm(_BUSY, _BUSY)
    asyncio.run(world.relay.submit(session, "hello"))

    result = asyncio.run(world.relay.retry(session))

    assert result.outcome is RelayOutcome.QUEUED
    assert world.relay.pending(session).text == "hello"


def test_an_unconfirmed_delivery_is_never_retried(world) -> None:
    session = world.session()
    world.arm(_BUSY, PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.SUBMIT_NOT_SEEN))
    asyncio.run(world.relay.submit(session, "hello"))

    result = asyncio.run(world.relay.retry(session))

    assert result.outcome is RelayOutcome.UNCONFIRMED
    assert world.relay.pending(session) is None


def test_waiting_sessions_lists_every_session_with_a_queued_message(world) -> None:
    assert world.relay.waiting_sessions() == ()
    first, second = world.session(), world.session()
    world.arm(_BUSY, _BUSY)
    asyncio.run(world.relay.submit(first, "one"))
    asyncio.run(world.relay.submit(second, "two"))

    assert set(world.relay.waiting_sessions()) == {first, second}


def test_waiting_sessions_skips_a_malformed_stored_row(world) -> None:
    first = world.session()
    world.arm(_BUSY)
    asyncio.run(world.relay.submit(first, "one"))
    world.ui.execute(
        "INSERT INTO queued_prompts(session_id, text, queued_at, claimed_at) "
        "VALUES ('not-a-uuid', 'bad', '2026-12-26T00:00:00+00:00', NULL)"
    )
    world.ui.execute(
        "INSERT INTO queued_prompts(session_id, text, queued_at, claimed_at) "
        "VALUES ('bad-stamp', 'bad', 'not-a-date', NULL)"
    )
    world.ui.commit()

    assert world.relay.waiting_sessions() == (first,)
    asyncio.run(world.relay.sweep())


def test_a_retry_with_nothing_waiting_asks_nothing(world) -> None:
    session = world.session()

    assert asyncio.run(world.relay.retry(session)) is None
    assert world.terminal.prompts == []


def test_cancel_removes_the_waiting_message(world) -> None:
    session = world.session()
    world.arm(_BUSY)
    asyncio.run(world.relay.submit(session, "hello"))

    assert world.relay.cancel(session) is True
    assert world.relay.pending(session) is None


def test_a_sent_message_drops_an_older_waiting_one(world) -> None:
    """Newest wins: an older message must not fire after a newer one was delivered."""
    session = world.session()
    world.arm(_BUSY, _SENT)
    asyncio.run(world.relay.submit(session, "older"))

    asyncio.run(world.relay.submit(session, "newer"))

    assert world.relay.pending(session) is None


@pytest.mark.parametrize("state", [SessionState.ENDED, SessionState.STOP_REQUESTED])
def test_the_sweep_drops_messages_for_sessions_that_stopped_or_ended(world, state) -> None:
    running = world.session()
    stopping = world.session()
    world.arm(_BUSY, _BUSY)
    asyncio.run(world.relay.submit(running, "stays"))
    asyncio.run(world.relay.submit(stopping, "goes"))
    from remote_agents.domain.state_machine import LifecycleEvent

    asyncio.run(world.sessions.record_event(stopping, LifecycleEvent.GRACEFUL_STOP_REQUESTED))
    if state is SessionState.ENDED:
        asyncio.run(world.sessions.record_event(stopping, LifecycleEvent.CLEANUP_CONFIRMED))
    assert asyncio.run(world.sessions.get(stopping)).state is state

    asyncio.run(world.relay.sweep())

    assert world.relay.pending(running).text == "stays"
    assert world.relay.pending(stopping) is None


class _TypingTerminal(FakeTerminal):
    """A terminal that runs `during` while it is typing -- the window a cancel can land in."""

    def __init__(self, during) -> None:
        super().__init__()
        self.during = during

    async def send_prompt(self, session_id, text):
        delivery = await super().send_prompt(session_id, text)
        if self.during is not None:
            self.during()
        return delivery


def _typing_world(world, during) -> PromptRelay:
    terminal = _TypingTerminal(during)
    terminal.prompt_deliveries = [_SENT]
    world.terminal = terminal
    return PromptRelay(
        terminal, world.queue, world.sessions, queues_for=lambda profile: str(profile) in _QUEUES
    )


def test_a_cancel_landing_while_the_retry_types_is_reported_as_overtaken(world) -> None:
    session = world.session()
    world.queue.queue(str(session), "hello")
    relay = _typing_world(world, lambda: world.queue.cancel(str(session)))

    result = asyncio.run(relay.retry(session))

    assert (result.outcome, result.overtaken) == (RelayOutcome.SENT, True)
    assert relay.pending(session) is None


def test_a_newer_message_landing_while_the_retry_types_is_overtaken_and_still_waits(world) -> None:
    session = world.session()
    world.queue.queue(str(session), "older")
    relay = _typing_world(world, lambda: world.queue.queue(str(session), "newer"))

    result = asyncio.run(relay.retry(session))

    assert (result.outcome, result.overtaken) == (RelayOutcome.SENT, True)
    assert relay.pending(session).text == "newer"


def test_a_retry_nobody_interrupted_is_not_overtaken(world) -> None:
    session = world.session()
    world.queue.queue(str(session), "hello")
    relay = _typing_world(world, None)

    assert asyncio.run(relay.retry(session)).overtaken is False


def test_a_retry_cancelled_mid_delivery_drops_the_message_rather_than_retype_it(world) -> None:
    """A deploy restart cancels the pass mid-paste; its claim must not be taken again later."""
    from datetime import timedelta

    session = world.session()
    world.queue.queue(str(session), "hello")

    def stop_the_service() -> None:
        raise asyncio.CancelledError

    relay = _typing_world(world, stop_the_service)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(relay.retry(session))

    later = datetime.now(UTC) + timedelta(minutes=5)
    assert world.queue.claim(str(session), now=later) is None, "it would be typed a second time"


# --- turn markers of sessions that are gone (BL-108) -----------------------------------------


class _Markers:
    def __init__(self, *sessions: str) -> None:
        self.present = set(sessions)
        self.ended: list[str] = []

    def start(self, session_id: str) -> None:
        self.present.add(session_id)

    def end(self, session_id: str) -> None:
        self.ended.append(session_id)
        self.present.discard(session_id)

    def started_at(self, session_id: str):
        return None

    def sessions(self) -> tuple[str, ...]:
        return tuple(sorted(self.present))


def test_the_sweep_ends_the_turn_markers_of_sessions_that_are_not_running(world) -> None:
    from remote_agents.domain.state_machine import LifecycleEvent

    running = world.session()
    stopping = world.session()
    asyncio.run(world.sessions.record_event(stopping, LifecycleEvent.GRACEFUL_STOP_REQUESTED))
    unknown = str(SessionId.new())
    markers = _Markers(str(running), str(stopping), unknown, "not-a-session-id")
    relay = PromptRelay(
        world.terminal,
        world.queue,
        world.sessions,
        queues_for=lambda profile: str(profile) in _QUEUES,
        turn_markers=markers,
    )

    asyncio.run(relay.sweep())

    assert markers.present == {str(running)}
    assert sorted(markers.ended) == sorted([str(stopping), unknown, "not-a-session-id"])


def test_the_sweep_without_markers_is_unchanged(world) -> None:
    asyncio.run(world.relay.sweep())


def test_every_curated_profile_now_has_a_finished_event_cursor_included() -> None:
    """Cursor's `stop` hook joined on 2026-10-09 (BL-106); an uncurated profile still has none."""
    finishing = profiles_with_finished_events()

    assert "cursor-agent" in finishing
    assert "some-custom-agent" not in finishing


def test_a_busy_cursor_session_queues_the_message(world) -> None:
    """With the registry's own answer, not this file's `_QUEUES`: Cursor queues like Claude."""
    finishing = profiles_with_finished_events()
    world.relay = PromptRelay(
        world.terminal,
        world.queue,
        world.sessions,
        queues_for=lambda profile: str(profile) in finishing,
    )
    session = world.session(profile="cursor-agent")
    world.arm(_BUSY)

    result = asyncio.run(world.relay.submit(session, "hello"))

    assert result.outcome is RelayOutcome.QUEUED
    assert world.relay.pending(session) is not None


_DIALOG = PromptDelivery(PromptOutcome.REFUSED, PromptReason.DIALOG)


def test_a_stuck_pane_refuses_the_message_instead_of_queueing_it(world) -> None:
    """No turn runs behind its dialog, so no "finished" event would ever deliver it."""
    session = world.session()
    world.stuck.add(session)
    world.arm(_DIALOG)

    result = asyncio.run(world.relay.submit(session, "hello"))

    assert (result.outcome, result.reason) == (RelayOutcome.REFUSED, PromptReason.STUCK_PANE)
    assert world.relay.pending(session) is None


def test_a_waiting_message_that_meets_a_stuck_pane_is_given_back_with_the_reason(world) -> None:
    session = world.session()
    world.arm(_DIALOG)
    assert asyncio.run(world.relay.submit(session, "hello")).outcome is RelayOutcome.QUEUED
    world.stuck.add(session)
    world.arm(_DIALOG)

    result = asyncio.run(world.relay.retry(session))

    assert (result.outcome, result.reason) == (RelayOutcome.REFUSED, PromptReason.STUCK_PANE)
    assert world.relay.pending(session) is None


def test_only_a_dialog_is_checked_for_a_stuck_pane(world) -> None:
    session = world.session()
    world.stuck.add(session)
    world.arm(_BUSY)

    assert asyncio.run(world.relay.submit(session, "hello")).outcome is RelayOutcome.QUEUED


@pytest.mark.parametrize("waiting", (False, True))
def test_a_pane_that_cannot_be_checked_keeps_the_message_waiting(world, waiting) -> None:
    """A failed read is not "stuck". The message waits as it does for any other dialog."""
    session = world.session()
    world.unreadable = True
    world.arm(_DIALOG)
    result = asyncio.run(world.relay.submit(session, "hello"))
    if waiting:
        world.arm(_DIALOG)
        result = asyncio.run(world.relay.retry(session))

    assert (result.outcome, result.reason) == (RelayOutcome.QUEUED, PromptReason.DIALOG)
    assert world.relay.pending(session) is not None


class _ScreenTerminal(FakeTerminal):
    """A terminal whose screen reads idle or not, as the test says."""

    def __init__(self, idle: bool) -> None:
        super().__init__()
        self.idle = idle

    async def pane_idle(self, session_id):
        return self.idle


def _server_world(world, answer, *, screen_idle: bool = True) -> PromptRelay:
    async def turn_running(session_id):
        if isinstance(answer, Exception):
            raise answer
        return answer

    world.terminal = _ScreenTerminal(screen_idle)
    return PromptRelay(
        world.terminal,
        world.queue,
        world.sessions,
        queues_for=lambda profile: str(profile) in _QUEUES,
        turn_running=turn_running,
    )


def test_a_message_is_not_typed_while_the_server_says_a_turn_runs(world) -> None:
    """BL-166 (1): the screen reads idle, the provider's control says a turn runs. Nothing is
    typed; the message is queued for the turn's "finished", as for a busy screen."""
    session = world.session()
    relay = _server_world(world, True)

    result = asyncio.run(relay.submit(session, "hello"))

    assert world.terminal.prompts == []
    assert (result.outcome, result.reason) == (RelayOutcome.QUEUED, PromptReason.BUSY)


def test_a_screen_that_does_not_read_idle_keeps_its_own_refusal(world) -> None:
    """A server says "running" while an answer is pending too: the screen's DIALOG is the more
    specific word, and it is the one the owner is told."""
    session = world.session()
    relay = _server_world(world, True, screen_idle=False)
    world.terminal.prompt_deliveries.append(
        PromptDelivery(PromptOutcome.REFUSED, PromptReason.DIALOG)
    )

    result = asyncio.run(relay.submit(session, "hello"))

    assert result.reason is PromptReason.DIALOG


def test_a_queued_message_is_not_released_while_the_server_says_a_turn_runs(world) -> None:
    session = world.session()
    world.queue.queue(str(session), "waiting")
    relay = _server_world(world, True)

    result = asyncio.run(relay.retry(session))

    assert world.terminal.prompts == []
    assert result.outcome is RelayOutcome.QUEUED
    assert world.relay.pending(session).text == "waiting"


@pytest.mark.parametrize("answer", [None, False, OSError("the server went away")])
def test_the_screen_decides_when_the_server_has_no_running_answer(world, answer) -> None:
    session = world.session()
    relay = _server_world(world, answer)
    world.terminal.prompt_deliveries.append(_SENT)

    result = asyncio.run(relay.submit(session, "hello"))

    assert world.terminal.prompts == [(session, "hello")]
    assert result.outcome is RelayOutcome.SENT


def _relay_only_in_a_turn(world: World, markers: FileTurnMarkers) -> PromptRelay:
    """An agent whose screen also reads busy over work that is no turn."""
    return PromptRelay(
        world.terminal,
        world.queue,
        world.sessions,
        queues_for=lambda _profile: True,
        turn_markers=markers,
        busy_outside_a_turn=lambda profile: str(profile) == "pi",
    )


@pytest.mark.parametrize("reason", [PromptReason.BUSY_ON_SCREEN, PromptReason.DIALOG])
def test_work_that_is_no_turn_refuses_since_nothing_would_send_the_message(
    tmp_path: Path, reason: PromptReason
) -> None:
    world = World(tmp_path)
    session_id = world.session("pi")
    relay = _relay_only_in_a_turn(world, FileTurnMarkers(tmp_path / "spool"))
    world.arm(PromptDelivery(PromptOutcome.REFUSED, reason))

    result = asyncio.run(relay.submit(session_id, "hello"))

    assert (result.outcome, result.reason) == (RelayOutcome.REFUSED, reason)
    assert relay.pending(session_id) is None


@pytest.mark.parametrize("profile, marked", [("pi", True), ("claude", False)])
def test_a_turn_on_record_or_an_agent_busy_only_in_its_turns_queues(
    tmp_path: Path, profile: str, marked: bool
) -> None:
    world = World(tmp_path)
    session_id = world.session(profile)
    markers = FileTurnMarkers(tmp_path / "spool")
    if marked:
        markers.start(str(session_id))
    relay = _relay_only_in_a_turn(world, markers)
    world.arm(PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY_ON_SCREEN))

    assert asyncio.run(relay.submit(session_id, "hello")).outcome is RelayOutcome.QUEUED


class _Route:
    words = "through its server"

    def __init__(self, *answers: PromptDelivery, steered: PromptDelivery | None = None) -> None:
        self.answers, self.sent = list(answers), []
        self.steers, self.steer_answer, self.steered = steered is not None, steered, []

    async def ready(self, session_id: SessionId) -> RouteState:
        return RouteState.ready()

    async def send(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        self.sent.append((text, token))
        return self.answers.pop(0)

    async def steer(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        self.steered.append((text, token))
        return self.steer_answer


def _routed(world: World, session: SessionId, route: _Route) -> PromptRelay:
    async def live(session_id: SessionId) -> TerminalObservation:
        assert session_id == session
        return TerminalObservation(session_id, True, False, profile_id=ProfileId("claude"))

    world.terminal.inspect = live
    return PromptRelay(
        world.terminal,
        world.queue,
        world.sessions,
        queues_for=lambda profile: True,
        delivery=MessageDelivery(world.terminal, {ProfileId("claude"): route}),
    )


def test_a_message_held_by_a_route_goes_by_it_once_the_turn_ends(world) -> None:
    session = world.session()
    route = _Route(_BUSY, _SENT)
    relay = _routed(world, session, route)

    held = asyncio.run(relay.submit(session, "hello"))
    sent = asyncio.run(relay.retry(session))

    assert held.outcome is RelayOutcome.QUEUED
    assert sent.outcome is RelayOutcome.SENT and not sent.overtaken
    assert [text for text, _token in route.sent] == ["hello", "hello"]
    assert route.sent[0][1] != route.sent[1][1], "a used token would answer with the first message"
    assert relay.pending(session) is None and asyncio.run(relay.retry(session)) is None
    assert world.terminal.prompts == []


def test_a_held_message_a_route_cannot_confirm_is_neither_kept_nor_typed(world) -> None:
    session = world.session()
    lost = PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
    relay = _routed(world, session, _Route(_BUSY, lost))
    asyncio.run(relay.submit(session, "hello"))

    result = asyncio.run(relay.retry(session))

    assert (result.outcome, result.reason) == (RelayOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
    assert relay.pending(session) is None and world.terminal.prompts == []


# --- a message for the turn that runs -----------------------------------------------------------


def _refused(reason: PromptReason) -> PromptDelivery:
    return PromptDelivery(PromptOutcome.REFUSED, reason)


_WORKING = (PromptReason.BUSY, PromptReason.BUSY_ON_SCREEN, PromptReason.TURN_RUNNING)
_LOST = PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)


@pytest.mark.parametrize("reason", _WORKING)
def test_a_message_to_a_working_agent_goes_into_its_turn(world, reason) -> None:
    session = world.session()
    route = _Route(_refused(reason), steered=_SENT)
    relay = _routed(world, session, route)

    result = asyncio.run(relay.submit(session, "hello"))

    assert result == RelayResult(RelayOutcome.STEERED)
    assert [text for text, _token in route.steered] == ["hello"]
    assert relay.pending(session) is None, "it would be delivered a second time"
    assert asyncio.run(relay.retry(session)) is None and world.terminal.prompts == []


@pytest.mark.parametrize("reason", sorted(set(PromptReason) - set(_WORKING)))
def test_no_other_refusal_is_steered(world, reason) -> None:
    session = world.session()
    route = _Route(_refused(reason), steered=_SENT)
    relay = _routed(world, session, route)

    result = asyncio.run(relay.submit(session, "hello"))

    assert route.steered == []
    held = reason in WAITABLE
    assert result.outcome is (RelayOutcome.QUEUED if held else RelayOutcome.REFUSED)
    assert (relay.pending(session) is not None) is held


@pytest.mark.parametrize("reason", sorted(set(PromptReason) - {PromptReason.NO_TURN}))
def test_a_message_the_turn_refused_is_held(world, reason) -> None:
    session = world.session()
    route = _Route(_BUSY, steered=_refused(reason))
    relay = _routed(world, session, route)

    result = asyncio.run(relay.submit(session, "hello"))

    assert result.outcome is RelayOutcome.QUEUED
    assert relay.pending(session).text == "hello"
    # A question that opened meanwhile, or a permission change, is what the owner now waits for.
    newer = {PromptReason.DIALOG, PromptReason.MODE_CHANGING}
    assert result.reason is (reason if reason in newer else PromptReason.TURN_RUNNING)
    assert len(route.steered) == len(route.sent) == 1


def test_an_agent_that_takes_none_while_it_works_holds_the_message(world) -> None:
    session = world.session()
    relay = _routed(world, session, _Route(_BUSY))

    result = asyncio.run(relay.submit(session, "hello"))

    assert result == RelayResult(RelayOutcome.QUEUED, PromptReason.TURN_RUNNING)


def test_a_question_nothing_is_behind_is_not_waited_for_after_a_steer(world) -> None:
    session = world.session()
    relay = _routed(world, session, _Route(_BUSY, steered=_refused(PromptReason.DIALOG)))
    relay._stuck = world._stuck
    world.stuck.add(session)

    result = asyncio.run(relay.submit(session, "hello"))

    assert result == RelayResult(RelayOutcome.REFUSED, PromptReason.STUCK_PANE)
    assert relay.pending(session) is None


def test_a_message_that_meets_the_end_of_the_turn_is_sent_as_a_new_one_once(world) -> None:
    session = world.session()
    route = _Route(_BUSY, _SENT, steered=_refused(PromptReason.NO_TURN))
    relay = _routed(world, session, route)

    result = asyncio.run(relay.submit(session, "hello"))

    assert result == RelayResult(RelayOutcome.SENT)
    assert [text for text, _token in route.sent] == ["hello", "hello"]
    assert len(route.steered) == 1 and relay.pending(session) is None


def test_a_message_that_meets_the_next_turn_too_is_held(world) -> None:
    """One more try and no loop: the agent may go from turn to turn."""
    session = world.session()
    route = _Route(_BUSY, _BUSY, steered=_refused(PromptReason.NO_TURN))
    relay = _routed(world, session, route)

    result = asyncio.run(relay.submit(session, "hello"))

    assert result == RelayResult(RelayOutcome.QUEUED, PromptReason.TURN_RUNNING)
    assert len(route.steered) == 1 and len(route.sent) == 2
    assert relay.pending(session) is not None


def test_a_steer_nobody_confirmed_is_neither_held_nor_sent_again(world) -> None:
    session = world.session()
    route = _Route(_BUSY, steered=_LOST)
    relay = _routed(world, session, route)

    result = asyncio.run(relay.submit(session, "hello"))

    assert result == RelayResult(RelayOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
    assert len(route.steered) == len(route.sent) == 1
    assert relay.pending(session) is None and asyncio.run(relay.retry(session)) is None


@pytest.mark.parametrize("steered", [_SENT, _LOST])
def test_a_steered_message_clears_the_held_one(world, steered) -> None:
    """Newest wins, as for one that was sent."""
    session = world.session()
    world.queue.queue(str(session), "an older one")
    relay = _routed(world, session, _Route(_BUSY, steered=steered))

    result = asyncio.run(relay.submit(session, "a newer one"))

    assert relay.pending(session) is None
    assert result.replaced, "the owner was told that the older one would be sent"
    assert not asyncio.run(_routed(world, session, _Route(_SENT)).submit(session, "next")).replaced


def test_a_message_that_is_sent_says_that_it_replaced_the_held_one(world) -> None:
    session = world.session()
    world.queue.queue(str(session), "an older one")

    result = asyncio.run(_routed(world, session, _Route(_SENT)).submit(session, "a newer one"))

    assert result == RelayResult(RelayOutcome.SENT, replaced=True)


def test_a_held_message_is_never_steered(world) -> None:
    """A "finished" event tries it, and what runs by then is another turn."""
    session = world.session()
    world.queue.queue(str(session), "held")
    route = _Route(_BUSY, steered=_SENT)
    relay = _routed(world, session, route)

    result = asyncio.run(relay.retry(session))

    assert result == RelayResult(RelayOutcome.QUEUED, PromptReason.TURN_RUNNING)
    assert route.steered == [] and relay.pending(session).text == "held"


def test_a_command_to_a_working_agent_is_held(world) -> None:
    session = world.session()
    route = _Route(steered=_SENT)
    relay = _routed(world, session, route)
    world.arm(_BUSY)

    result = asyncio.run(relay.submit(session, "/compact"))

    assert result == RelayResult(RelayOutcome.QUEUED, PromptReason.BUSY)
    assert route.steered == route.sent == []


def test_the_relay_alone_steers() -> None:
    """A schedule, a nudge and a rollover's first line wait for an idle session."""
    source = Path(prompt_relay.__file__).parents[1]
    callers = {
        path.relative_to(source).as_posix()
        for part in ("application", "composition", "adapters/telegram", "adapters/tui")
        for path in (source / part).rglob("*.py")
        if re.search(r"\.steer\b", path.read_text(encoding="utf-8"))
    }
    assert callers == {"application/message_delivery.py", "application/prompt_relay.py"}


@pytest.mark.parametrize("reason", [PromptReason.PRESET_PENDING, PromptReason.PRESET_FAILED])
def test_a_message_whose_preset_is_not_back_is_given_back_not_queued(world, reason) -> None:
    """BL-222: it already waited at the door, and no "finished" event would send it later."""
    session = world.session()
    world.arm(_refused(reason))
    result = asyncio.run(world.relay.submit(session, "hello"))
    assert result == RelayResult(RelayOutcome.REFUSED, reason)
    assert world.relay.pending(session) is None
