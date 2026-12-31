"""What a session's own server tells of its turns and waits, as the activity a hook would write.

For an agent that declares a `thread_watch` (Codex). One listener stands for each of its running
sessions. A second source of the same facts must not tell them twice (DEC-031):

- **A finished turn** has one id, in the hook's payload and on the server. Whoever takes it first
  in `finished_first` tells it. The hook comes first where it runs, and has the agent's last words.
- **A wait the hook reports** (a command, an edit) is on disk before the server sends the request,
  so a request with such a report shortly before it is that one.
- **A wait that stood when a listener began** was there for the hook or the title to tell.
- **The title** says a wait too, a moment later: `CodexApprovalWatcher` is told of each one here.

**A turn that ends while work of its session runs is a pause**, whichever source told of the end:
the hook does not know what runs, and the server does. Such an agent starts no turn when the work
ends, so the end of the work is told here (`AgentActivity.ends_pause`). It is read from what stands
and not from the moment it came: it is told in a later look than the pause, never in the same one,
and as long as a pause may stand. The service drops it where none does.

**What the agent does now** is put where a page reads it (`CurrentSteps`), and told to nobody. No
listener, no step.

A connection that is lost says nothing about the turn, and nothing is made of it: the hooks and the
title report as they do without a listener. Nothing here ends a turn's marker (DEC-104).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from types import MappingProxyType

from remote_agents.domain.models import ProfileId, SessionId, SessionState
from remote_agents.ports.agent_activity import ActivityKind, AgentActivity, BackgroundWork
from remote_agents.ports.current_step import CurrentSteps
from remote_agents.ports.session_store import SessionStore
from remote_agents.ports.thread_watch import (
    Doing,
    ThreadEvent,
    ThreadWatch,
    TurnEnded,
    Waiting,
    WaitKind,
    Working,
)

_LOG = logging.getLogger(__name__)

type Heard = Sequence[tuple[str, TurnEnded | Waiting | Working]]
"""What was heard, each with the session it is about. A `Working` is of a session where nothing runs
any more and a pause may stand."""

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
_END_ARRIVES_SECONDS = 1.0
"""How long a turn's end may take to be heard here after its hook has written it, and what runs
after a listener was begun."""


@dataclass(slots=True)
class _Session:
    now: Working | None = None
    """What its server said last; None before a listener has begun."""
    paused: bool | None = None
    """Whether the last end told of it was a pause, or None while that is not known: a pause may
    stand from before the service began."""
    cut_short: bool = False
    """Whether a turn was interrupted or failed since that pause. The turn's marker may still stand
    then, and hides the pause and the end of its work, until a look at the screen removes it. So the
    end is told at each look, until a turn is answered."""

    @property
    def work(self) -> BackgroundWork:
        return BackgroundWork() if self.now is None else self.now.work

    @property
    def over(self) -> bool:
        idle = self.now is not None and not self.now.in_turn and not self.now.work.total
        return idle and self.paused is not False


class CodexWatchPass:
    def __init__(
        self,
        store: SessionStore,
        watches: Mapping[ProfileId, ThreadWatch],
        finished_first: Callable[[str, str], bool],
        wake: Callable[[], None],
        steps: CurrentSteps,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._watches = dict(watches)
        self._finished_first = finished_first
        self._wake = wake
        self._steps = steps
        self._sleep = sleep
        self._listening: dict[SessionId, asyncio.Task[None]] = {}
        self._heard: list[tuple[str, TurnEnded | Waiting | Working]] = []
        self._known: dict[str, _Session] = {}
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

    def follows(self, session_id: str) -> bool:
        """Whether this session is listened to. The reports of one are read in the look that finds
        them, and never left for a later one (`take`)."""
        return any(str(each) == session_id for each in self._listening)

    def take(self) -> Heard:
        """What was heard since the last look. Taken **before** the hooks' records are read, so
        that the report of each request in it is among them or was read before. So is the report of
        a turn that ended before the session's work did."""
        heard, self._heard = self._heard, []
        over = [(each, known.now) for each, known in self._known.items() if known.over]
        return [*heard, *((each, now) for each, now in over if now is not None)]

    async def told_once(
        self, heard: Heard, reported: Sequence[AgentActivity]
    ) -> list[AgentActivity]:
        """What the hooks `reported`, and what of `heard` they did not, oldest first."""
        if any(_ends_a_turn(each) and self._may_say_more(each.session_id) for each in reported):
            # The hook is ahead of what its server says, and that may still say what runs.
            await self._sleep(_END_ARRIVES_SECONDS)
        for activity in reported:
            if activity.kind is ActivityKind.NEEDS_ANSWER:
                self._reported.setdefault(activity.session_id, []).append(activity.observed_at)
        told = [self._end(each) if _ends_a_turn(each) else each for each in reported]
        for session_id, event in heard:
            if isinstance(event, Working):
                continue
            if isinstance(event, TurnEnded):
                told.append(self._end(_activity(session_id, event, ActivityKind.COMPLETED)))
            elif event.kind not in _HOOKED or not self._was_reported(session_id, event.at):
                ask = _ASKS[event.kind]
                told.append(_activity(session_id, event, ActivityKind.NEEDS_ANSWER, ask))
        for session_id, event in heard:
            known = self._known.get(session_id)
            # Not one that has gone on since, nor one whose turn was told of in this look.
            if isinstance(event, Working) and known and known.over and known.now is event:
                known.paused = known.cut_short
                over = _activity(session_id, event, ActivityKind.COMPLETED)
                told.append(replace(over, ends_pause=True))
        self._forget_old_reports()
        return sorted(told, key=lambda activity: activity.observed_at)

    def _may_say_more(self, session_id: str) -> bool:
        """Whether its server has not said yet what runs, or still calls the turn unfinished."""
        known = self._known.get(session_id)
        return known is not None and (known.now is None or known.now.in_turn)

    def _end(self, activity: AgentActivity) -> AgentActivity:
        """A turn's end as it is told: a pause while the session's own work runs."""
        known = self._known.get(activity.session_id)
        if known is None:
            return activity
        known.paused, known.cut_short = known.work.total > 0, False
        if not known.paused:
            return activity
        return replace(activity, kind=ActivityKind.PAUSED, background=known.work)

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
        known = self._known.setdefault(str(session_id), _Session())
        # One from before is of a listener that never heard its end.
        self._steps.clear(str(session_id))
        shown: Doing | None = None

        async def tell(event: ThreadEvent) -> None:
            nonlocal shown
            if isinstance(event, Doing):
                before, shown = shown, event
                await asyncio.to_thread(self._show, str(session_id), event, before)
                return
            if isinstance(event, Working):
                known.now = event
                if known.over:
                    self._wake()
                return
            if isinstance(event, TurnEnded):
                if not event.answered:
                    known.cut_short = known.cut_short or known.paused is True
                    return
                if not await asyncio.to_thread(self._finished_first, str(session_id), event.turn):
                    return
            elif not isinstance(event, Waiting) or event.stood:
                return
            self._heard.append((str(session_id), event))
            self._wake()

        await watch.listen(session_id, tell)

    def _show(self, session_id: str, now: Doing, before: Doing | None) -> None:
        emptied = now.plan is None and before is not None and before.plan is not None
        if emptied or (now.step is None and now.plan is None):
            self._steps.clear(session_id)
        if now.plan is not None:
            self._steps.put(session_id, now.plan)
        if now.step is not None:
            self._steps.put(session_id, now.step)
        elif before is not None and before.step is not None:
            self._steps.clear(session_id, call=before.step.call)

    async def _leave(self, sessions: Sequence[SessionId]) -> None:
        tasks = [self._listening.pop(each) for each in sessions]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for each in sessions:
            self._known.pop(str(each), None)
            await asyncio.to_thread(self._steps.clear, str(each))


def _ends_a_turn(activity: AgentActivity) -> bool:
    return activity.kind is ActivityKind.COMPLETED and not activity.ends_pause


def _activity(
    session_id: str,
    event: TurnEnded | Waiting | Working,
    kind: ActivityKind,
    ask: str | None = None,
) -> AgentActivity:
    # `exact`: a listener hears only the conversation the session's pane has proven.
    return AgentActivity(session_id, kind, None, event.at, ask=ask, exact=True)
