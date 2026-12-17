"""A stuck pane: when it may be called one, and what Reconnect does about it.

Measured on OpenCode 2.5.1: interrupting a turn that waits on an approval leaves the approval
drawn in the pane, with nothing pending and nothing running. Typing there is never safe.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from itertools import product

import pytest

from remote_agents.application.pane_reconnect import (
    PaneReconnect,
    ReconnectOutcome,
    pane_is_stale,
    reconnect_sentence,
)
from remote_agents.application.reconcile import SessionLocks
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.terminal import (
    FOLDER_UNAVAILABLE,
    INVALID_INTENT,
    SERVER_UNAVAILABLE,
    WORKTREE_REMOVED,
    TerminalObservation,
)

PROFILE = ProfileId("opencode")
STUCK = (True, False, False)
"""The screen shows a dialog, the server has no request waiting, and no turn runs."""


class World:
    """One session, its screen and its server, with what each look at them answers."""

    def __init__(self, *looks: tuple[bool | None, bool | None, bool | None]) -> None:
        self.record = SessionRecord(
            SessionId.new(),
            ProjectId("project"),
            PROFILE,
            SessionDisplayIdentity("project", "opencode", "regular", 1, "my label"),
            SessionState.RUNNING,
            datetime.now(UTC),
        )
        self.looks = list(looks)
        self.slept: list[float] = []
        self.reopened: list[tuple[SessionId, ProjectId, ProfileId]] = []
        self.comes_up = TerminalObservation(self.record.session_id, live=True, preserved=False)
        self.pane_live = True
        self.raises: str | None = None
        self.locks = SessionLocks()
        self.held: list[bool] = []
        self.reconnect = PaneReconnect(
            self,
            self,
            self.locks,
            {PROFILE: self},  # type: ignore[arg-type]
            sleep=self._sleep,
        )

    def _answer(self, name: str, index: int) -> bool | None:
        if self.raises == name:
            raise RuntimeError(name)
        return self.looks[0][index]

    async def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        if len(self.looks) > 1:
            self.looks.pop(0)

    # the store, the terminal and the provider's control, in one
    async def get(self, session_id: SessionId) -> SessionRecord | None:
        return self.record if session_id == self.record.session_id else None

    async def shows_dialog(self, _session_id: SessionId) -> bool | None:
        return self._answer("screen", 0)

    async def asking(self, _session_id: SessionId) -> bool | None:
        return self._answer("server", 1)

    async def working(self, _session_id: SessionId) -> bool | None:
        return self._answer("turn", 2)

    async def reopen(self, session_id, project_id, profile_id) -> TerminalObservation:
        self.held.append(self.locks.session_is_busy(session_id))
        self.reopened.append((session_id, project_id, profile_id))
        if self.raises == "reopen":
            raise RuntimeError("tmux went away")
        return self.comes_up

    async def inspect(self, session_id: SessionId) -> TerminalObservation:
        return TerminalObservation(session_id, live=self.pane_live, preserved=not self.pane_live)

    async def stale(self) -> bool:
        return await self.reconnect.stale(self.record.session_id)

    async def press(self) -> ReconnectOutcome:
        return await self.reconnect.reconnect(self.record.session_id)


def test_only_a_dialog_with_nothing_behind_it_is_stale() -> None:
    for look in product((True, False, None), repeat=3):
        verdict = pane_is_stale(*look)
        assert (verdict is True) is (look == STUCK), look
        if None in look and look[0] is not False and look[1] is not True and look[2] is not True:
            assert verdict is None, look


async def test_a_pane_is_stale_after_two_looks_two_seconds_apart() -> None:
    world = World(STUCK, STUCK)

    assert await world.stale()
    assert world.slept == [2.0]


@pytest.mark.parametrize(
    "second", ((False, False, False), (True, True, False), (True, False, True), (None, None, None))
)
async def test_a_screen_that_catches_up_is_not_stale(second) -> None:
    """Just after an answer the pane still draws the dialog for a moment."""
    assert not await World(STUCK, second).stale()


async def test_a_real_pending_approval_is_never_called_stale() -> None:
    world = World((True, True, False))

    assert not await world.stale()
    assert await world.press() is ReconnectOutcome.NOT_STUCK
    assert world.slept == [], "the first look already settled it"
    assert world.reopened == []


@pytest.mark.parametrize("unread", ("screen", "server", "turn"))
async def test_an_answer_that_cannot_be_read_offers_nothing(unread) -> None:
    world = World(STUCK)
    world.raises = unread

    assert not await world.stale()
    assert await world.press() is ReconnectOutcome.UNKNOWN
    assert world.reopened == []


@pytest.mark.parametrize("state", [s for s in SessionState if s is not SessionState.RUNNING])
async def test_only_a_running_session_is_looked_at(state) -> None:
    world = World(STUCK)
    world.record = replace(world.record, state=state)

    assert not await world.stale()
    assert await world.press() is ReconnectOutcome.NOT_RUNNING
    assert world.reopened == []


async def test_an_agent_with_no_server_to_ask_is_never_stale() -> None:
    world = World(STUCK)
    world.record = replace(world.record, profile_id=ProfileId("claude"))

    assert not await world.stale()
    assert await world.press() is ReconnectOutcome.UNKNOWN


async def test_reconnect_reopens_this_session_and_changes_nothing_about_it() -> None:
    world = World(STUCK, STUCK)
    before = world.record

    assert await world.press() is ReconnectOutcome.RECONNECTED

    assert world.reopened == [(before.session_id, before.project_id, before.profile_id)]
    assert world.held == [True], "the pane was closed outside the session's lock"
    assert world.record == before


async def test_a_request_that_appears_between_the_press_and_the_act_cancels_it() -> None:
    world = World(STUCK, STUCK)
    assert await world.stale()
    world.looks = [STUCK, (True, True, True)]

    assert await world.press() is ReconnectOutcome.NOT_STUCK
    assert world.reopened == []


@pytest.mark.parametrize(
    "detail,live,outcome",
    (
        *(
            (detail, True, ReconnectOutcome.NOT_CLOSED)
            for detail in (
                FOLDER_UNAVAILABLE,
                INVALID_INTENT,
                SERVER_UNAVAILABLE,
                WORKTREE_REMOVED,
                "launch_failed",
            )
        ),
        ("launch_failed", False, ReconnectOutcome.FAILED),
        ("startup_timeout", True, ReconnectOutcome.FAILED),
        ("startup_timeout", False, ReconnectOutcome.FAILED),
    ),
)
async def test_a_pane_that_does_not_come_back_is_said_and_the_session_kept(
    detail, live, outcome
) -> None:
    world = World(STUCK, STUCK)
    before = world.record
    world.pane_live = live
    world.comes_up = TerminalObservation(
        before.session_id, live=False, preserved=False, detail=detail
    )

    assert await world.press() is outcome
    assert world.record == before


async def test_a_reopen_that_breaks_is_a_failure_and_never_escapes() -> None:
    """Whether the pane was already closed is unknown then, so nothing may say it was kept."""
    world = World(STUCK, STUCK)
    world.raises = "reopen"

    assert await world.press() is ReconnectOutcome.FAILED


def test_every_outcome_has_its_own_sentence() -> None:
    sentences = {reconnect_sentence(outcome) for outcome in ReconnectOutcome}
    assert len(sentences) == len(ReconnectOutcome)
    assert "resume" in reconnect_sentence(ReconnectOutcome.FAILED)
