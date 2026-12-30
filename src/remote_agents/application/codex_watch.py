"""What a session's own server tells of its turns and waits, as the activity a hook would write.

For an agent that declares a `thread_watch` (Codex). One listener stands for each of its running
sessions. A second source of the same facts must not tell them twice (DEC-031):

- **A finished turn** has one id, in the hook's payload and on the server. Whoever takes it first
  in `finished_first` tells it. The hook comes first where it runs, and has the agent's last words.
- **A wait the hook reports** (a command, an edit) is on disk before the server sends the request,
  so a request with such a report shortly before it is that one.
- **A wait that stood when a listener began** was there for the hook or the title to tell.
- **The title** says a wait too, a moment later: `CodexApprovalWatcher` is told of each one here.

A connection that is lost says nothing about the turn, and nothing is made of it: the hooks and the
title report as they do without a listener. Nothing here ends a turn's marker (DEC-104).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timedelta
from types import MappingProxyType

from remote_agents.domain.models import ProfileId, SessionId, SessionState
from remote_agents.ports.agent_activity import ActivityKind, AgentActivity
from remote_agents.ports.session_store import SessionStore
from remote_agents.ports.thread_watch import (
    ThreadEvent,
    ThreadWatch,
    TurnEnded,
    Waiting,
    WaitKind,
)

_LOG = logging.getLogger(__name__)

type Heard = Sequence[tuple[str, TurnEnded | Waiting]]
"""What was heard, each with the session it is about."""

#: What a wait is about, as the token `ask_class` reads.
_ASKS: Mapping[WaitKind, str] = MappingProxyType(
    {
        WaitKind.COMMAND: "shell",
        WaitKind.EDIT: "Edit",
        WaitKind.ACCESS: "access",
        WaitKind.QUESTION: "question",
    }
)
_HOOKED = frozenset({WaitKind.COMMAND, WaitKind.EDIT})
"""The kinds the agent's hook reports too, before the server sends the request."""
_SAME_ASK = timedelta(seconds=60)
"""How long before the request its report may be: the agent runs every hook of the owner's first."""
_REQUEST_ARRIVES_SECONDS = 1.0
"""How long a request may take to be heard here after the pane has drawn it."""


class CodexWatchPass:
    def __init__(
        self,
        store: SessionStore,
        watches: Mapping[ProfileId, ThreadWatch],
        finished_first: Callable[[str, str], bool],
        wake: Callable[[], None],
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._watches = dict(watches)
        self._finished_first = finished_first
        self._wake = wake
        self._sleep = sleep
        self._listening: dict[SessionId, asyncio.Task[None]] = {}
        self._heard: list[tuple[str, TurnEnded | Waiting]] = []
        #: When the hook reported the asks no request has come for yet.
        self._reported: dict[str, list[datetime]] = {}

    async def run_once(self) -> None:
        """Listen to each running session of a declaring profile, and to no other."""
        records = await self._store.list((SessionState.RUNNING,))
        live = {
            record.session_id: self._watches[record.profile_id]
            for record in records
            if record.profile_id in self._watches
        }
        await self._leave([each for each in self._listening if each not in live])
        for session_id, watch in live.items():
            task = self._listening.get(session_id)
            if task is not None and not task.done():
                continue
            if task is not None and not task.cancelled() and task.exception() is not None:
                _LOG.error("listening to a session failed", exc_info=task.exception())
            self._listening[session_id] = asyncio.create_task(self._listen(session_id, watch))

    async def close(self) -> None:
        await self._leave(list(self._listening))

    def take(self) -> Heard:
        """What was heard since the last look. Taken **before** the hooks' records are read, so
        that the report of each request in it is among them or was read before."""
        heard, self._heard = self._heard, []
        return heard

    def told_once(self, heard: Heard, reported: Sequence[AgentActivity]) -> list[AgentActivity]:
        """What the hooks `reported`, and what of `heard` they did not, oldest first."""
        for activity in reported:
            if activity.kind is ActivityKind.NEEDS_ANSWER:
                self._reported.setdefault(activity.session_id, []).append(activity.observed_at)
        told = list(reported)
        for session_id, event in heard:
            if isinstance(event, TurnEnded):
                told.append(_activity(session_id, event, ActivityKind.COMPLETED))
            elif event.kind not in _HOOKED or not self._was_reported(session_id, event.at):
                ask = _ASKS[event.kind]
                told.append(_activity(session_id, event, ActivityKind.NEEDS_ANSWER, ask))
        self._forget_old_reports()
        return sorted(told, key=lambda activity: activity.observed_at)

    def asked(self, heard: Heard) -> frozenset[str]:
        """The sessions a request of which is in `heard`, whoever told of it."""
        return frozenset(session for session, event in heard if isinstance(event, Waiting))

    async def unexplained(self, titled: Sequence[AgentActivity]) -> list[AgentActivity]:
        """The waits a title told, without those whose request was heard since the last `take`: the
        next look tells those, with their kind."""
        listened = {str(each) for each in self._listening}
        if any(activity.session_id in listened for activity in titled):
            await self._sleep(_REQUEST_ARRIVES_SECONDS)
        asked = self.asked(self._heard)
        return [activity for activity in titled if activity.session_id not in asked]

    def _was_reported(self, session_id: str, at: datetime) -> bool:
        """Whether the hook reported this request. One report stands for one request."""
        reports = self._reported.get(session_id, [])
        same = next((each for each in reports if at - _SAME_ASK <= each <= at), None)
        if same is not None:
            reports.remove(same)
        return same is not None

    def _forget_old_reports(self) -> None:
        newest = max((at for each in self._reported.values() for at in each), default=None)
        self._reported = {
            key: kept
            for key, each in self._reported.items()
            if (kept := [at for at in each if newest is not None and newest - at <= _SAME_ASK])
        }

    async def _listen(self, session_id: SessionId, watch: ThreadWatch) -> None:
        async def tell(event: ThreadEvent) -> None:
            if isinstance(event, TurnEnded):
                if not event.answered or not await asyncio.to_thread(
                    self._finished_first, str(session_id), event.turn
                ):
                    return
            elif not isinstance(event, Waiting) or event.stood:
                return
            self._heard.append((str(session_id), event))
            self._wake()

        await watch.listen(session_id, tell)

    async def _leave(self, sessions: Sequence[SessionId]) -> None:
        tasks = [self._listening.pop(each) for each in sessions]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _activity(
    session_id: str, event: TurnEnded | Waiting, kind: ActivityKind, ask: str | None = None
) -> AgentActivity:
    # `exact`: a listener hears only the conversation the session's pane has proven.
    return AgentActivity(session_id, kind, None, event.at, ask=ask, exact=True)
