"""Which usage window stopped a session, decided once for every place that records a stop.

A limit stop reaches this project three ways -- Claude's `StopFailure` hook, and the limit screen
Codex draws in its pane -- and each arrives knowing less than the owner wants
told: the hook says "rate limit", the screen says the agent is out of usage, and only
sometimes does the provider's own sentence name the window. So the window is decided here, from
two pieces of evidence the caller hands over, and never re-decided by a notifier or a feed row
(DEC-043).

**A window metered as separate pools is full when any pool is** (`is_full`). Cursor's month is
one: its own models and every other model each have a pool, and a session is stopped by the pool
it draws on whatever the total reads.

**The measured figure beats the sentence.** A live reading showing a window at 100% is the
provider's own accounting at the moment of the stop; a hint parsed out of a sentence is the
provider's wording, which has changed before (Claude names its 5-hour window "session").
When they disagree the reading names the window, and the hint only fills an instant the reading
did not publish for that same window.

**When two windows are full, the later reset is what keeps the agent stopped.** A week window at
100% with a 5-hour window also at 100% lifts only when the week does, and the reset instant is
what the lift and the nudge after it wait for.

**Unknown is an answer, not a guess.** A stale reading or an absence falls through to the hint,
and with no hint either the answer is `LimitHit(None, None)`: the stop is still a stop, and
every surface keeps its window-blind wording for it. A full window with no published instant is
treated as the last to lift, because resuming on the other window's reset would type into an
agent that is still stopped. The same direction `limit_resets` fails in, for the same reason --
a wrong "week" would send the owner to wait days for something that lifts in hours.

**An instant without a zone is not evidence.** It can be neither compared with `now` nor stored
without guessing the host's offset, so a reading stamped with one is not read, a window carrying
one is skipped, and a hint's naive instant is dropped while its window is kept. That is what makes
the function total: nothing here can raise on a reading it did not expect.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Protocol

from remote_agents.application.session_views import _STALE_READING_AGE
from remote_agents.domain.models import ProfileId, SessionId, SessionState
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    LimitHit,
    bounded_detail_line,
)
from remote_agents.ports.agent_usage import AgentLimits, UsageWindow
from remote_agents.ports.limit_screen import LimitScreen
from remote_agents.ports.limit_stop_outcomes import UndatedStop
from remote_agents.ports.session_store import SessionStore

_LOG = logging.getLogger(__name__)

#: The percentage at which a window counts as the one that stopped the agent: anything that rounds
#: to 100. Readers pass the provider's figure through unrounded, and nothing guarantees a blocked
#: window reads exactly 100, so a window the surfaces would draw as "100%" is a full one here too.
_SATURATED = 99.5


def is_full(window: UsageWindow) -> bool:
    """Whether a window is one that stops an agent: it, or any pool in it, rounds to 100.

    The one test of "full", asked by the rule that names a stop's window and by the rule that
    lifts it (`limit_lifts`), so the two cannot disagree about the same figure.
    """
    return window.used_percent >= _SATURATED or any(
        part.used_percent >= _SATURATED for part in window.parts
    )


def classify(
    reading: AgentLimits | None,
    hint: LimitHit | None,
    *,
    now: datetime,
) -> LimitHit:
    """The window that stopped a session, from its provider's reading and its own sentence.

    Total: no input raises. `reading` is the provider's current account reading (or `None` when
    none was available); `hint` is what the provider's vertical parsed out of its own limit text.
    """
    saturated = _saturated(reading, now=now)
    if hint is not None and not _aware(hint.resets_at):
        hint = LimitHit(hint.window, None)
    if saturated is not None:
        resets_at = saturated.resets_at
        if resets_at is None and hint is not None and hint.window == saturated.label:
            resets_at = hint.resets_at
        measured = LimitHit(saturated.label, resets_at)
        # A window the reading cannot publish (Claude's per-model weeks) is not contradicted by
        # a reading that is silent about it: the two compete, and the later lift is what keeps
        # the agent stopped.
        if hint is not None and hint.window is not None and hint.window not in _labels(reading):
            return max((measured, hint), key=_hit_lifts_last)
        return measured
    if hint is not None:
        return hint
    return LimitHit(None, None)


class _UnresolvedStops(Protocol):
    async def unresolved(self, session_ids: Sequence[str]) -> Sequence[object]: ...


def limit_reset_reader(
    limits: Callable[[], Awaitable[Sequence[AgentLimits]]] | None,
    stops: _UnresolvedStops | None,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Callable[[ProfileId, SessionId | None], Awaitable[datetime | UndatedStop | None]]:
    """When a spent usage limit lifts, for the rollover pass to wait on (R7).

    The profile's own reading first, by the same rule the stop classifier uses (`_saturated`):
    a full, fresh window, still ahead. Then, given a session, its recorded limit stop that
    is still undecided -- a successor that answered its adopt command with a limit names its
    reset there, and one that names none is answered as an `UndatedStop`: held, until when
    nobody knows. None when neither says anything is spent.

    The classifier's rule, kept with its limits: a reading older than its staleness bound,
    or a full window whose provider published no reset, names nothing. So None is no proof of
    a lift: the pass keeps an adoption's noted hold on it (`RolloverPass._limit_held`). Only a
    launch goes on, and its successor's own stop then holds the adoption."""

    async def reset(
        profile_id: ProfileId, session_id: SessionId | None
    ) -> datetime | UndatedStop | None:
        moment = now()
        if limits is not None:
            for reading in await limits():
                if reading.profile_id != profile_id:
                    continue
                window = _saturated(reading, now=moment)
                if window is not None and window.resets_at is not None:
                    return window.resets_at
        if stops is not None and session_id is not None:
            for stop in await stops.unresolved([str(session_id)]):
                lifts = stop.hit.resets_at  # type: ignore[attr-defined]
                if lifts is None:
                    return UndatedStop(stop.stopped_at)  # type: ignore[attr-defined]
                if lifts > moment:
                    return lifts
        return None

    return reset


def _datable(hit: LimitHit, reading: AgentLimits | None) -> bool:
    """Whether a stop nothing dated names a window a live reading publishes, and could date."""
    return (
        hit.resets_at is None
        and reading is not None
        and reading.live
        and hit.window in _labels(reading)
    )


def _labels(reading: AgentLimits | None) -> set[str]:
    return set() if reading is None else {window.label for window in reading.windows}


def _hit_lifts_last(hit: LimitHit) -> tuple[int, datetime | None]:
    return (1, None) if hit.resets_at is None else (0, hit.resets_at)


def _saturated(reading: AgentLimits | None, *, now: datetime) -> UsageWindow | None:
    """The full window that lifts last, or `None` when the reading cannot name one.

    Staleness is `session_views`' own rule, asked rather than restated (DEC-043): a reading the
    surfaces would date is a reading this rule will not trust to name a window. A full window
    whose own reset has already passed is not what stops the agent now, so it names nothing.
    """
    if reading is None or reading.absence is not None:
        return None
    if reading.observed_at is not None:
        if not _aware(reading.observed_at) or now - reading.observed_at > _STALE_READING_AGE:
            return None
    full = [
        window
        for window in reading.windows
        if is_full(window)
        and _aware(window.resets_at)
        and (window.resets_at is None or window.resets_at > now)
    ]
    if not full:
        return None
    return max(full, key=_lifts_last)


def _lifts_last(window: UsageWindow) -> tuple[int, datetime | None]:
    """Order full windows by when they lift; one with no published instant lifts last.

    Equal instants keep the reading's own order (`max` returns the first of equals).
    """
    if window.resets_at is None:
        return (1, None)
    return (0, window.resets_at)


def _aware(instant: datetime | None) -> bool:
    """Whether an instant is absent or carries a zone -- the two shapes this rule can use."""
    return instant is None or instant.tzinfo is not None


#: How many activity passes an inferred stop may wait for a reading that names its window: a
#: minute of the readers' memo, plus a pass either side.
_HOLD_PASSES = 3


class LimitStopClassifier:
    """Give each limit stop in a pass the window that stopped it, before it is recorded.

    The activity pass hands over what it gathered; every `LIMIT_REACHED` that arrived without a
    hit is classified with its provider's current reading and its provider's own sentence, and
    everything else passes through untouched. Application-layer under DEC-001: the provider
    readings, the session store and each vertical's `LimitScreen` are handed in, so nothing here
    knows which agent spells which sentence.

    **A failure costs the window, never the stop.** An unreadable reading, a session the store
    cannot find, or a hint that raised each leaves the activity as it arrived -- still a limit
    stop, still recorded and delivered, with the window-blind wording every surface already has.
    The pass that calls this runs beside the one that serves the owner and must not lose an
    observation to a classification it could do without.
    """

    def __init__(
        self,
        store: SessionStore,
        limits: Callable[[], Awaitable[Sequence[AgentLimits]]],
        screens: Mapping[str, LimitScreen],
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._limits = limits
        self._screens = screens
        self._now = now
        self._held: list[tuple[AgentActivity, int]] = []

    async def classified(self, activities: Sequence[AgentActivity]) -> list[AgentActivity]:
        """The activities to record and deliver this pass, each limit stop classified.

        In the order they arrived, after any held stop released this pass. **An inferred stop
        whose window no reading names yet is held**, for at most `_HOLD_PASSES` passes: the
        account reading is remembered for a minute, so the reading taken in the stop's own pass
        usually predates the stop and shows the window just short of full. The next pass's
        reading names it. **So is one its screen named and nothing dated**, while a live reading
        (`AgentLimits.live`) publishes that window: a screen may say "month" and never when
        the month ends, and recorded that way the stop has no instant to lift on. Only a live
        reading, because only its next answer is sure to have been asked after the stop. One no
        reading shows full within the hold is released as its screen named it, undated, and
        does not lift on its own. A stop drained from the spool is
        never held, because the drain has already deleted its file and memory is not a place to
        keep the only copy.
        """
        if not self._held and not any(_unclassified(activity) for activity in activities):
            return list(activities)
        now = self._now()
        readings = await self._readings()
        released: list[AgentActivity] = []
        held: list[tuple[AgentActivity, int]] = []
        for activity, passes in self._held:
            outcome, hold = await self._classify(activity, readings, now=now, passes=passes)
            if hold:
                held.append((activity, passes + 1))
            else:
                released.append(outcome)
        result: list[AgentActivity] = []
        for activity in activities:
            if _unclassified(activity):
                outcome, hold = await self._classify(activity, readings, now=now, passes=0)
                if hold:
                    held.append((activity, 1))
                    continue
                activity = outcome
            result.append(activity)
        self._held = held
        return [*released, *result]

    async def _classify(
        self,
        activity: AgentActivity,
        readings: Mapping[str, AgentLimits],
        *,
        now: datetime,
        passes: int,
    ) -> tuple[AgentActivity, bool]:
        """The classified stop, and whether to hold it for a fresher reading instead."""
        try:
            record = await self._store.get(SessionId.parse(activity.session_id))
        except Exception:
            _LOG.warning("could not look up the session a limit stop belongs to")
            return activity, False
        if record is None:
            return activity, False
        profile = str(record.profile_id)
        screen = self._screens.get(profile)
        hint = None
        if screen is not None and activity.detail:
            try:
                hint = screen.hint(activity.detail, now)
            except Exception:
                _LOG.warning("a provider's limit sentence could not be read")
        reading = readings.get(profile)
        hit = classify(reading, hint, now=now)
        hold = (
            (hit.window is None or _datable(hit, reading))
            and activity.confidence is ActivityConfidence.INFERRED
            and passes < _HOLD_PASSES
            and reading is not None
            and reading.absence is None
        )
        return replace(activity, limit=hit), hold

    async def _readings(self) -> dict[str, AgentLimits]:
        try:
            return {str(reading.profile_id): reading for reading in await self._limits()}
        except Exception:
            _LOG.warning("the limits read failed; limit stops this pass go by their own words")
            return {}


def _unclassified(activity: AgentActivity) -> bool:
    return activity.kind is ActivityKind.LIMIT_REACHED and activity.limit is None


#: How much of the bottom of a pane counts as "what the agent said last". Codex prints its limit
#: sentence just above its composer, so it lands within the last dozen written lines; an answer
#: that merely quotes the sentence scrolls it above this window as soon as the answer is longer
#: than a few lines.
_LAST_OUTPUT_LINES = 12

#: How many wrapped lines may continue a limit sentence. Codex's longest variant is about 150
#: characters, so three continuation lines cover it in a pane down to about 40 columns.
_CONTINUATION_LINES = 3

#: Bounds one pass: past this, the remaining sessions wait for the next pass rather than delay
#: the classification and delivery that run after this watch in the same activity pass.
_PASS_BUDGET_SECONDS = 15.0

#: Bounds one pane capture, for `CodexApprovalWatcher`'s reason: tmux's runner bounds each call
#: only at 30 s (since v0.70.5; unbounded before), far longer than this watch should stall.
_CAPTURE_TIMEOUT_SECONDS = 5.0


class StopHistory(Protocol):
    """What the record says of a session, for a stop the limit-screen watch sees at first sight."""

    async def newest_kind(self, session_id: str) -> ActivityKind | None: ...

    async def newest_stop_detail(self, session_id: str) -> str | None: ...


class LimitScreenWatcher:
    """Find the limit stop an agent draws on its pane when it reports no limit event of its own.

    Codex fires no hook on a failed turn, so the only place it says a usage limit stopped it is
    its screen.
    This watches exactly the running sessions whose provider declares a `limit_screen` and does
    **not** report `LIMIT_REACHED` itself -- Claude's `StopFailure` is the better evidence for
    Claude, and a second, inferred copy of it would be the redundancy DEC-066 retired `quiet` for.

    **What is read and what is kept.** Each pass captures the visible pane, matches the
    provider's markers against its last few written lines, and keeps one count per session: how
    many stop sentences were there. The capture itself is discarded. The emitted activity carries
    the matched line -- the agent's own words, bounded like any hook detail (DEC-037) -- because
    that line is what names the retry instant, and it is classified by the same pass that
    classifies every other stop.

    **Edge-triggered, seeded on first sight.** A session's first successful capture only records
    what it shows, so a restart over a limit screen that was already reported does not report it
    again. After that, one more stop sentence in the tail than last pass is one stop, the same
    count is nothing, and a count that falls re-arms. A capture that fails costs that session
    that pass and changes nothing.

    **Except a stop the record has not seen.** A stop printed between a restart and the first
    pass after it was lost to the seed: on 2026-10-17 Codex stopped 24 seconds after a restart,
    the stop was never recorded, and nothing resumed it after the reset. So a stop on screen at
    first sight is checked against the session's `history`, and reported when its newest recorded
    stop says something else -- or when it has none, for a session with news, or with no news but
    a conversation of its own. Only a session that resumed an older conversation can show a
    sentence from before it, so only there does "nothing recorded" leave the stop unproven. On
    2026-12-29 a rollover's successor stopped ten seconds after it started, ahead of its first
    look, and the seed lost that stop too.

    The words, not the kind of the newest row, because the kind cannot tell the two cases
    apart: a recorded stop that was nudged, answered in a few lines and finished leaves its
    sentence in the tail under a newer `completed`, exactly as a new stop does under a newer
    question. Codex names its retry time in the sentence, so a later stop reads differently; a
    sentence that matches is the recorded one, and reporting it again would be a second nudge
    (DEC-099). Compared without whitespace, because the wrap the capture keeps follows the pane's
    width, and as far as the shorter runs, because a recorded line may have been cut. A read
    that fails gives no ground to call a stop new, and the seed stands.
    """

    def __init__(
        self,
        store: SessionStore,
        capture: Callable[[SessionId], Awaitable[str]],
        screens: Mapping[str, LimitScreen],
        *,
        reported: Mapping[str, frozenset[ActivityKind]],
        history: StopHistory | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._capture = capture
        self._history = history
        # `reported` is each profile's hook licence (BL-050): a profile whose hook reports its
        # own limit stop is never read off its pane, and one absent from it reports nothing.
        self._watched = {
            profile: screen
            for profile, screen in screens.items()
            if ActivityKind.LIMIT_REACHED not in reported.get(profile, frozenset())
        }
        self._now = now
        #: How many stop sentences each session's tail showed last pass. A count rather than a
        #: flag, so a second stop printed while the first is still on screen is still news.
        self._showing: dict[str, int] = {}
        self._start = 0

    async def poll(self) -> tuple[AgentActivity, ...]:
        """Take one look at every running session whose stop only its screen can show."""
        records = await self._store.list((SessionState.RUNNING,))
        watched = [record for record in records if str(record.profile_id) in self._watched]
        live = {str(record.session_id) for record in watched}
        self._showing = {key: value for key, value in self._showing.items() if key in live}

        # Rotated a place each pass, so a wedged tmux that exhausts the budget cannot starve the
        # same sessions at the end of the list pass after pass.
        if watched:
            self._start = (self._start + 1) % len(watched)
            watched = watched[self._start :] + watched[: self._start]
        stops: list[AgentActivity] = []
        deadline = time.monotonic() + _PASS_BUDGET_SECONDS
        for record in watched:
            if time.monotonic() > deadline:
                _LOG.warning("the limit-screen watch ran out of time; the rest wait a pass")
                break
            key = str(record.session_id)
            try:
                screen = await asyncio.wait_for(
                    self._capture(record.session_id), timeout=_CAPTURE_TIMEOUT_SECONDS
                )
            except Exception:
                _LOG.warning("could not capture a pane while watching for a limit stop")
                continue
            count, line = _limit_lines(screen, self._watched[str(record.profile_id)])
            seen_before = key in self._showing
            if line is not None and (
                count > self._showing[key]
                if seen_before
                else await self._unrecorded(key, line, resumed=record.resume_source_id is not None)
            ):
                stops.append(
                    AgentActivity(
                        session_id=key,
                        kind=ActivityKind.LIMIT_REACHED,
                        detail=bounded_detail_line(line),
                        observed_at=self._now(),
                        confidence=ActivityConfidence.INFERRED,
                    )
                )
            # Recorded after the stop is built, so a failure building it re-offers the stop
            # next pass rather than losing it.
            self._showing[key] = count
        return tuple(stops)

    async def _unrecorded(self, session_id: str, line: str, *, resumed: bool) -> bool:
        """Whether a stop on screen at first sight is one the session's record has not seen.
        `resumed`: it continues an older conversation, whose words its screen can still show."""
        if self._history is None:
            return False
        try:
            if resumed and await self._history.newest_kind(session_id) is None:
                return False
            recorded = await self._history.newest_stop_detail(session_id)
        except Exception:
            _LOG.warning("could not read a session's recorded news; its stop on screen is seeded")
            return False
        return recorded is None or not _same_sentence(recorded, line)


def _limit_lines(screen: str, limit_screen: LimitScreen) -> tuple[int, str | None]:
    """How many stop sentences the agent's last output holds, and the newest of them.

    The newest is returned with the lines that continue it, joined: a long sentence wraps in an
    ordinary pane (`capture-pane` keeps the wrap), and the part that names the retry instant is
    the part that lands on the next line. A continuation is the line directly below, with no
    blank line between; a blank line, or a line that opens something of its own, ends the
    sentence. Not an indent: codex-cli 0.163.0 breaks its own sentence and starts the rest at
    column 0 (`AM.` alone, on 2026-10-17), and it leaves a blank line under the sentence.
    """
    lines = screen.splitlines()
    written = [index for index, line in enumerate(lines) if line.strip()][-_LAST_OUTPUT_LINES:]
    found = [
        index
        for index in written
        if any(re.search(marker, lines[index]) for marker in limit_screen.markers)
    ]
    if not found:
        return 0, None
    newest = found[-1]
    sentence = [lines[newest].strip()]
    for continuation in lines[newest + 1 : newest + 1 + _CONTINUATION_LINES]:
        if not continuation.strip() or _starts_a_line(continuation):
            break
        sentence.append(continuation.strip())
    return len(found), " ".join(sentence)


def _same_sentence(recorded: str, line: str) -> bool:
    """Whether a recorded stop's words are the sentence on screen, wrap and cut aside."""
    kept = "".join(recorded.split()).removesuffix("…")
    seen = "".join(line.split())
    shorter = min(len(kept), len(seen))
    return kept[:shorter] == seen[:shorter]


def _starts_a_line(line: str) -> bool:
    """Whether an indented line opens something of its own (a bullet, a prompt, a box)."""
    return line.lstrip()[:1] in {"›", "❯", "■", "•", "→", "│", "╭", "╰", "─"}
