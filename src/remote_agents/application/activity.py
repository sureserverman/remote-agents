"""Read what the agent hooks spooled, and say what it means, once.

The spool is the boundary between a hook running inside somebody else's process and this
service. Everything on the far side is untrusted in the ordinary sense -- it may be absent,
truncated, or shaped differently by a newer agent release -- so every step here drops what it
cannot read rather than raising, and a record whose meaning this service does not know is
dropped rather than guessed at. What an event means is declared in its provider's licence and
written into the record by the hook as a `kind` token (BL-131, DEC-143); this module reads the
token and never an event name. Reporting the wrong reason an agent stopped is worse than
reporting nothing: the owner acts on these.

Two events are dropped for a second reason, which is not that they cannot be read but that the
owner has nothing to do about either. Both were mapped once, and they fail that bar
differently. `SessionEnd` reports an exit the owner usually caused -- pressing Stop types
`/exit` into the pane -- and it cannot say so: every `reason` it carries, `logout` and `clear`
and the rest, maps to one sentence, so at best it repeats an action they just took and at worst
it announces an ending it cannot characterise. The sixty-second idle notification fails it for
the opposite reason: it is unreliable in both directions, and on the occasions it is right,
`permission_prompt` or `agent_needs_input` has usually already said the same thing as a fact
rather than a guess. Everything built from these records arrives unprompted, so an observation
that is true and carries nothing to do is a cost with no return -- and the licence is the right
place to decide that, because a kind that is never produced cannot then be rendered,
rate-limited, or delivered by mistake somewhere further down.

Draining deletes. A record turned into activity is gone from disk before it is returned, so a
service that restarts halfway through a delivery cannot tell the owner the same thing twice.
The cost is the opposite failure -- a crash between the delete and the send loses one
notification -- and that is the right way round for a message that says an agent is waiting.

DEC-026 re-examined that cost at the magnitude an outage reaches, where a Telegram that is
refusing sends leaves a hundred undelivered notifications in the notifier's memory rather than
one, and left it as recorded: no durable queue and no schema change, because the session is the
authoritative record of what an agent did either way, so what a restart takes is the owner being
told rather than anything only the notification knew. It is a reaffirmation of DEC-013 at a size
DEC-013 did not consider, not a change to it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from re import Pattern
from types import MappingProxyType
from uuid import uuid4

from remote_agents.domain.models import SessionId, SessionState
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    background_work,
    bounded_detail_line,
)
from remote_agents.ports.ask_notes import AskCard, AskNote
from remote_agents.ports.session_identity import safe_session_id
from remote_agents.ports.session_store import SessionStore

_LOG = logging.getLogger(__name__)

#: The `%Y%m%dT%H%M%S%fZ` stamp `_write_privately` puts in every name it creates.
_STAMP = re.compile(r"\d{8}T\d{12}Z")

#: How many records one pass may take. The drain runs on the same event loop that long-polls
#: Telegram and reads pane titles, so "however many are there" is not a bound: a service that was
#: down for a day, or a hook that fired on every tool call, would stall every other thing the
#: loop owes the owner. What is left over is not lost -- the next pass takes it, seconds later.
MAXIMUM_DRAIN = 200

#: How long a `.pending-*.tmp` must sit untouched before it counts as abandoned rather
#: than in progress. Far longer than any write that is still going to finish.
_ABANDONED_TEMPORARY_SECONDS = 3600.0

#: The largest file this will read back as one record. The hook caps its *input* at 32 KiB
#: and writes a record far smaller than that, so this is generous by orders of magnitude; it
#: exists because the writer on the far side of the spool is not guaranteed to be that hook.
MAXIMUM_RECORD_BYTES = 65_536

#: How long one pane-title read may take before it counts as a failed read. Generous for a
#: local tmux, and finite so a wedged server costs one pass rather than the whole watch.
#: Named for a capture until 2026-08-30, when the digest watch that took one was retired --
#: nothing in this module reads pane content now, and a constant naming a read that no longer
#: happens is the kind of thing a reader trusts and a maintainer copies.
_TITLE_TIMEOUT_SECONDS = 15.0


_ASK_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,64}")
"""The same shape `activity_spool._plain_token` writes, asserted again on the way back in.

A deliberate second copy of one regex, not a lockstep site to be deduplicated: the two ends of
the spool are different processes, and a file written by an older build -- or by anything else
that can reach the directory -- is untrusted input here however careful the writer was. It is
the argument `MAXIMUM_DETAIL_CHARACTERS` is written down for, applied to the field beside it.
"""


WAKE_FOLLOWS_SECONDS = 2.0
"""How soon after a turn's end an agent has started the turn that its own ended work wakes. Claude
took 0.03 s and OpenCode at most 0.04 s (docs/acceptance-paused-turns-claude.md,
docs/acceptance-paused-turns-opencode.md)."""

_SETTLES_AT_MOST_SECONDS = 10.0
"""The oldest record that is left for its session's newest one, so that none waits for long."""


def settling(activity_directory: Path, now: datetime | None = None) -> tuple[str, ...]:
    """The sessions whose newest spooled record is so young that a wake may still follow it."""
    now = datetime.now(UTC) if now is None else now
    ages: dict[str, list[float]] = {}
    try:
        names = [path.name for path in activity_directory.glob("*.json")]
    except OSError:
        return ()
    for name in names:
        found = _STAMP.search(name)
        if found is None:
            continue
        try:
            written = datetime.strptime(found.group(0), "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC)
        except ValueError:
            continue
        age = (now - written).total_seconds()
        ages.setdefault(name[: found.start()].removesuffix("-"), []).append(age)
    return tuple(
        session
        for session, each in ages.items()
        if 0 <= min(each) < WAKE_FOLLOWS_SECONDS and max(each) < _SETTLES_AT_MOST_SECONDS
    )


class UnseenWakes:
    """Whether a session goes on by itself, for an agent whose wake no hook tells (Grok).

    Asked only of an end that is `WAKE_FOLLOWS_SECONDS` old, when the pane shows the next turn if
    there is one. Any doubt says no: a finish too early is better than none.
    """

    def __init__(
        self,
        store: SessionStore,
        profiles: Collection[str],
        busy: Callable[[SessionId], Awaitable[bool]],
        *,
        limit: float = 5.0,
    ) -> None:
        self._store = store
        self._profiles = profiles
        self._busy = busy
        self._limit = limit

    async def __call__(self, session: str) -> bool:
        try:
            session_id = SessionId.parse(session)
            record = await self._store.get(session_id)
            if record is None or str(record.profile_id) not in self._profiles:
                return False
            async with asyncio.timeout(self._limit):
                return await self._busy(session_id)
        except Exception:
            _LOG.warning("could not tell whether a session goes on; its turn's end is told")
            return False


def drain_activity(
    activity_directory: Path, leave: Collection[str] = ()
) -> tuple[AgentActivity, ...]:
    """Take up to `MAXIMUM_DRAIN` of the oldest spooled records and return what they mean.

    The records of the sessions in `leave` stay for a later pass.

    The rest stay on disk for the next pass, seconds later; this does not leave the spool
    empty when it is backlogged, and a caller that assumed it did would stop polling with
    records still waiting.

    *Oldest* is the load-bearing word. The stamp is in the filename so the drain can order
    what it finds, but the session id is in front of it, so sorting names sorts by session --
    and the bound would then truncate whole sessions rather than the newest records, letting
    a session whose id sorts late lose every pass while a busier one keeps winning. Ordering
    after the truncation cannot repair that: by then the records that should have been taken
    are the ones left behind.
    """
    _clear_abandoned_temporaries(activity_directory)
    try:
        kept = tuple(f"{session}-" for session in leave)
        paths = sorted(
            (path for path in activity_directory.glob("*.json") if not path.name.startswith(kept)),
            key=_written_at,
        )[:MAXIMUM_DRAIN]
    except OSError:
        # A spool that does not exist yet is the ordinary case before the first managed
        # launch, and one that cannot be listed is a problem for the operator, not for the
        # poll that found it. Either way there is nothing to deliver this pass.
        return ()
    meaningless: list[Path] = []
    drained = list(_drained(paths, meaningless))
    if meaningless:
        # Counted, not named: the hook writes a meaning for every record it keeps (BL-131), so a
        # record without one is from a foreign writer or a build that predates the token.
        _LOG.info("dropped %d activity record(s) with no kind this service knows", len(meaningless))
    try:
        return tuple(sorted(drained, key=lambda activity: activity.observed_at))
    except TypeError:
        # Sorting is the one step here that can still fail on data that individually parsed:
        # comparing a naive timestamp against an aware one raises. `_moment` rejects naive
        # values so this should be unreachable, but the records are already deleted by now,
        # and an ordering problem is not worth every pending activity in the batch. Unsorted
        # is a worse answer than sorted; it is a far better one than none.
        _LOG.warning("delivering %d activity records unsorted", len(drained))
        return tuple(drained)


def _clear_abandoned_temporaries(activity_directory: Path) -> None:
    """Collect the temporaries a killed hook left behind, and never one still being written.

    The spool writes each record to a `.pending-*.tmp` and links it into place, so a record is
    visible under its final name only once every byte is there. A hook killed between those
    two steps leaves the temporary, and nothing collected it: the drain globs `*.json`, and
    these are deliberately named to be invisible to that glob. One per killed hook, kept for
    the life of the machine, in the owner's own spool.

    Age is the only thing separating an abandoned temporary from one being written this
    instant -- there is nothing else to ask, and deleting the second would destroy exactly the
    record the link-into-place dance exists to protect. An hour is far longer than any write
    that is still going to finish.
    """
    horizon = time.time() - _ABANDONED_TEMPORARY_SECONDS
    try:
        pending = [
            *activity_directory.glob(".pending-*.tmp"),
            # A drain's claim, orphaned by a crash between the rename and the read — the
            # same age rule applies: at most one record lost, never one delivered twice.
            *activity_directory.glob(".claim-*.tmp"),
        ]
    except OSError:
        return
    for path in pending:
        with suppress(OSError):
            if path.stat().st_mtime < horizon:
                path.unlink(missing_ok=True)


def _written_at(path: Path) -> tuple[str, str]:
    """Order by the stamp the hook put in the name, falling back to the name itself.

    A name with no stamp is not one this spool wrote, and it sorts first so that foreign
    files clear out rather than accumulating in front of a bound they would otherwise sit
    behind forever. The name is the tiebreak, so the order is total and a pass is repeatable.

    The match is the leftmost one anywhere in the name, which assumes stamps appear only where
    the hook puts them. A session id is `[A-Za-z0-9_][A-Za-z0-9_-]{0,127}` and so *could* be
    shaped like a stamp and sort ahead of its own timestamp. Nothing is granted by that: writing
    into this directory already means running as the owner, and an owner who wants to disturb
    the order can simply write an old stamp. Ordering here is a fairness property, not a
    security one.
    """
    found = _STAMP.search(path.name)
    return (found.group(0) if found else "", path.name)


def _drained(paths: list[Path], meaningless: list[Path]) -> Iterator[AgentActivity]:
    for path in paths:
        activity = _read_one(path)
        if activity is _NO_MEANING:
            meaningless.append(path)
        elif isinstance(activity, AgentActivity):
            yield activity


class _NoMeaning:
    """A record that parsed and carried no kind this service knows (BL-131)."""


_NO_MEANING = _NoMeaning()


def _read_one(path: Path) -> AgentActivity | _NoMeaning | None:
    """Turn one file into activity, or into nothing, but never into an exception.

    Every step is guarded, deliberately. An earlier version wrapped only the read and the
    parse, which left the unlink and the mapping outside -- and both run once the pass has
    already deleted files, so anything raising there destroyed the batch exactly as a parse
    failure had. Narrowing a guard to the line that happened to fail is what turns one bug
    into two.

    The order is the invariant: *nothing is delivered that was not first removed*. Deleting
    before the record is used means a crash between here and the send loses one notification,
    which is the right way round for a message saying an agent is waiting -- and a record that
    could not be deleted is dropped rather than returned, because delivering it would repeat
    "your agent is waiting" on every pass for as long as the spool stays unwritable.

    **The claim comes before everything.** Rename is atomic within one filesystem, so of any
    number of drains racing over this record exactly one owns it; the losers meet an OSError
    and skip, which is how two passes -- a second service instance, an operator's manual run,
    any future second drainer -- can never turn one observation into two notifications or two
    feed rows. The claim's name is invisible to the drain glob, and one orphaned by a crash
    is swept by `_clear_abandoned_temporaries` on the same age rule as a pending temporary:
    at most one record lost, never one delivered twice.
    """
    claimed = path.with_name(f".claim-{uuid4().hex}.tmp")
    with suppress(OSError):
        # Before the rename, not after: the rename preserves the record's mtime, and the
        # abandoned-claim sweep judges claims by mtime — so claiming an hour-old record
        # (a backlog after an outage) would exist, for an instant, as a claim already
        # past the sweep's horizon, and a concurrent drainer's sweep in that instant
        # would eat a live claim. Freshened first, the claim is born its own age. A lost
        # utime race with another drainer's rename costs nothing: our rename then fails
        # and we skip, which is the ordinary losing-the-claim path.
        os.utime(path)
    try:
        path.rename(claimed)
    except OSError:
        return None
    path = claimed
    try:
        with path.open("rb") as handle:
            # One byte past the limit, so "too large" is decided without the file ever being
            # in memory. `read_bytes()` and a length check afterwards rejected the same
            # records, but only after allocating all of them: a 600 MB spool file took peak
            # memory from 16 MB to 631 MB before being judged. The `MemoryError` was caught
            # and the file unlinked, so it healed in one pass -- while there was headroom for
            # it. A file large enough to get the process killed mid-read survives the kill,
            # and `Restart=on-failure` brings the service back to read it again. Same shape
            # as `activity_spool`'s own read, on the other side of the same spool.
            raw = handle.read(MAXIMUM_RECORD_BYTES + 1)
    except Exception:
        _LOG.warning("discarding an unreadable activity record")
        raw = None

    try:
        path.unlink(missing_ok=True)
    except OSError:
        _LOG.warning("leaving an activity record that could not be deleted")
        return None

    if raw is None:
        return None
    try:
        if len(raw) > MAXIMUM_RECORD_BYTES:
            # Bounded here as well as at the hook, and not redundantly: a foreign writer is
            # tolerated by design, so the hook's cap on what it will read says nothing about
            # the size of a file found on this side. An unbounded detail reaches
            # `bounded_detail_line`'s `split()` as millions of objects before anything gets
            # to bound it.
            _LOG.warning("discarding an activity record larger than this service writes")
            return None
        record = json.loads(raw)
    except Exception:
        # Broad on purpose, and for the reason the hook's own boundary is. `json.loads`
        # answers deeply nested input with `RecursionError` and a huge one with `MemoryError`,
        # neither an `OSError` nor a `ValueError`, so both escaped a narrower guard and took
        # every already-unlinked record in the pass with them.
        _LOG.warning("discarding an unparseable activity record")
        return None
    try:
        return _activity(record) if isinstance(record, dict) else None
    except Exception:
        _LOG.warning("discarding an activity record that could not be interpreted")
        return None


def _activity(record: dict) -> AgentActivity | _NoMeaning | None:
    """Map one spooled record onto the vocabulary, or onto nothing.

    What the record means is the `kind` and `confidence` the hook wrote from its provider's
    licence (BL-131), re-narrowed against the closed enums on this side of the spool, as
    `detail` and `ask` are. The event's name is never read: shared code holds no provider's
    vocabulary (DEC-070).
    """
    session_id = safe_session_id(record.get("session_id"))
    observed_at = _moment(record.get("observed_at"))
    if session_id is None or observed_at is None:
        return None
    kind = _member(ActivityKind, record.get("kind"))
    confidence = _member(ActivityConfidence, record.get("confidence"))
    if kind is None or confidence is None:
        return _NO_MEANING
    detail = bounded_detail_line(record.get("detail"))
    # Only a finished turn can have paused, and only `True` itself counts: the far end bounds what
    # it finds, and a record from an older build carries no such key. The hook keeps writing the
    # turn's own kind beside the mark, so an older service still reads the record.
    paused = kind is ActivityKind.COMPLETED and record.get("paused") is True
    if paused:
        kind = ActivityKind.PAUSED
    return AgentActivity(
        session_id=session_id,
        kind=kind,
        detail=detail,
        observed_at=observed_at,
        confidence=confidence,
        # Re-narrowed on this side of the spool, as `detail` is: a different process wrote the
        # file, so the far end bounds again rather than trusting what it finds (the argument
        # `MAXIMUM_DETAIL_CHARACTERS` is written down for).
        ask=_ask_token(record.get("ask")),
        background=background_work(record.get("background")) if paused else None,
        ends_pause=kind in (ActivityKind.COMPLETED, ActivityKind.INTERRUPTED)
        and record.get("ends_pause") is True,
        # A thread-filed record's yes-or-no about its thread (BL-169); absent or any non-boolean
        # is no claim, and reads as not exact.
        exact=_exact_mark(record.get("exact")),
    )


def _exact_mark(value: object) -> bool | None:
    """Accept only the boolean a thread-filed hook wrote; anything else is no claim (not exact,
    and a finished turn that counts as before)."""
    return value if isinstance(value, bool) else None


def _ask_token(value: object) -> str | None:
    """Accept an ask token only in the shape the spool is allowed to have written."""
    return value if isinstance(value, str) and _ASK_TOKEN.fullmatch(value) else None


def _member[E: Enum](enum: type[E], value: object) -> E | None:
    """The member a token names, or None for anything else the far end of the spool wrote."""
    if not isinstance(value, str):
        return None
    try:
        return enum(value)
    except ValueError:
        return None


def _moment(value: object) -> datetime | None:
    """Accept an instant, which means one that knows its own offset.

    `fromisoformat` is happy to return a naive datetime, and a naive one cannot be compared
    with an aware one -- so a single record without an offset used to raise while the batch
    was being ordered, after every file in it had already been deleted. The spool this reads
    always writes an offset; a foreign writer, which this design explicitly tolerates, need
    not. Refusing the record costs that record alone.
    """
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return None if moment.tzinfo is None else moment


def observe_codex_action_required(
    was_action_required: bool,
    *,
    session_id: str,
    title: str,
    now: datetime,
    pattern: Pattern[str],
) -> tuple[bool, AgentActivity | None]:
    """Fold one content-free Codex pane-title observation into its edge state.

    `pattern` is the provider's own `action_required_title`, declared in its vertical and handed
    in by composition (BL-131): this module spells no provider's title.

    Since Codex 0.154 its ``PermissionRequest`` hook reports a native command escalation, and
    that report is the primary signal; this title is the fallback for an approval the hook does
    not reach.  The terminal title changes to the marker above -- either frame of its animated
    bracket -- which tmux exposes separately from pane capture.  Retaining the title would be
    terminal-content retention; retaining one boolean answers the whole question this
    observation can safely support.

    **It carries no `ask` either, and that is DEC-063 rather than an omission.** The hook path
    gained one on 2026-09-06 because a `PermissionRequest` payload *names* the tool being asked
    about. A title does not: the marker is a fixed string this watcher matched, and the tool
    class is not in it. Inventing one -- guessing `Bash` because most escalations are commands,
    or wording it "about something" -- would be the watcher making a claim about pane content
    it deliberately never read. The observation stays exactly as content-free as the boolean
    behind it, and the surfaces say the unqualified sentence they said before, under the hedge
    `ActivityConfidence.INFERRED` already earns it.
    """
    action_required = pattern.match(title) is not None
    if not action_required or was_action_required:
        return action_required, None
    return True, AgentActivity(
        session_id=session_id,
        kind=ActivityKind.NEEDS_ANSWER,
        detail=None,
        observed_at=now,
        confidence=ActivityConfidence.INFERRED,
    )


#: How long after a wait was told by another source its title may still be undrawn.
TITLE_DRAWN_SECONDS = 10.0

#: How old a report is before its pane is looked at: the hook runs beside the drawing of the card.
_CARD_DRAWN_SECONDS = 2.0

#: How long one pass may look at panes for such reports, all sessions together.
_LOOK_SECONDS = 10.0


class SelfAnsweredAsks:
    """Drops the reported asks that an agent answered itself, before they are recorded or told.

    For an agent whose hook reports those too, with nothing in the event to tell them by (Grok,
    DEC-213). The pane tells: a card that waits is on it. **Only a pane that was read and asks
    nothing drops one.** Any doubt, a failed look included, leaves the report to be told.

    An ask that is told is marked `still_asked` while the pane shows the card told before it, for an
    agent that can tell its cards apart (`cards`). A card seen gone is forgotten, and each pass
    looks, so that the same question asked again is a new one. Missed is one asked again, by the
    same helper in the same words, between two looks.

    A question that waits behind that card was reported then, and is not reported again when its
    own card comes (measured on Grok 2.0.31). So a look that finds another question in its place
    tells of it, until the pane is seen to ask nothing.
    """

    def __init__(
        self,
        store: SessionStore,
        profiles: Collection[str],
        asks_nothing: Callable[[SessionId], Awaitable[bool]],
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        limit: float = _LOOK_SECONDS,
        cards: Mapping[str, Callable[[str], str | None]] | None = None,
        screen: Callable[[SessionId], Awaitable[str | None]] | None = None,
    ) -> None:
        self._cards = cards or {}
        self._screen = screen
        #: The card each session was last told of, by its digest, until it is seen gone.
        self._told: dict[str, str] = {}
        #: The sessions that reported more than the card they show. For these `_told` holds "" while
        #: the pane shows a question that has no digest.
        self._behind: set[str] = set()
        self._store = store
        self._profiles = profiles
        self._asks_nothing = asks_nothing
        self._now = now
        self._sleep = sleep
        self._limit = limit

    async def apart(
        self, activities: Sequence[AgentActivity]
    ) -> tuple[list[AgentActivity], list[AgentActivity]]:
        """The activities that need no look, and those of the sessions `dropped` has to look at.

        A session goes whole, so its own order is kept and it gets one message a pass.
        """
        reported = dict.fromkeys(one.session_id for one in activities if _reported_ask(one))
        looked_at = {session for session in reported if await self._declares_it(session)}
        return (
            [one for one in activities if one.session_id not in looked_at],
            [one for one in activities if one.session_id in looked_at],
        )

    async def dropped(self, activities: Sequence[AgentActivity]) -> list[AgentActivity]:
        """What `apart` set aside, without those asks, in order. Each session is looked at once.

        All looks share one time limit. An ask not judged when it runs out is told.
        """
        asked: dict[str, datetime] = {}
        several: set[str] = set()
        for activity in activities:
            if _reported_ask(activity):
                if activity.session_id in asked:
                    several.add(activity.session_id)
                last = asked.get(activity.session_id, activity.observed_at)
                asked[activity.session_id] = max(last, activity.observed_at)
        over: set[str] = set()
        still: set[str] = set()
        come: list[AgentActivity] = []
        try:
            async with asyncio.timeout(self._limit):
                for session, last in asked.items():
                    if await self._over(session, last):
                        over.add(session)
                        self._forget(session)
                        continue
                    before, card = self._told.pop(session, None), await self._card(session)
                    if card is not None:
                        self._told[session] = card
                        if card == before:
                            still.add(session)
                        if card == before or session in several:
                            self._behind.add(session)
                    elif session in self._behind:
                        self._told[session] = ""
                for session in [one for one in self._told if one not in asked]:
                    if await self._has_come(session):
                        come.append(
                            AgentActivity(session, ActivityKind.NEEDS_ANSWER, None, self._now())
                        )
        except TimeoutError:
            _LOG.warning("looking for the questions sessions reported took too long; they are told")
        return [
            replace(activity, still_asked=True)
            if _reported_ask(activity) and activity.session_id in still
            else activity
            for activity in activities
            if not (_reported_ask(activity) and activity.session_id in over)
        ] + come

    async def _has_come(self, session: str) -> bool:
        """Whether a question that waited behind the told card is on the pane now.

        Nothing was reported in this pass. A card with nothing behind it is only forgotten when it
        is gone: another's report is still to come, and to be told.
        """
        card = await self._card(session) or ""
        if card and card == self._told[session]:
            return False
        if session in self._behind:
            try:
                nothing = await self._asks_nothing(SessionId.parse(session))
            except Exception:
                _LOG.warning("could not look for a question that waited; the next look does")
                return False
            if not nothing:
                new = card != self._told[session]
                self._told[session] = card
                return new
        self._forget(session)
        return False

    def _forget(self, session: str) -> None:
        self._told.pop(session, None)
        self._behind.discard(session)

    async def _card(self, session: str) -> str | None:
        """The card on this session's pane, by its digest. None for any doubt."""
        try:
            session_id = SessionId.parse(session)
            record = await self._store.get(session_id)
            read = None if record is None else self._cards.get(str(record.profile_id))
            if read is None or self._screen is None:
                return None
            screen = await self._screen(session_id)
            return None if screen is None else read(screen)
        except Exception:
            _LOG.warning("could not read the question on a pane; the next report of one is told")
            return None

    async def _declares_it(self, session: str) -> bool:
        try:
            record = await self._store.get(SessionId.parse(session))
        except Exception:
            _LOG.warning("could not tell which agent reported a question; it is told")
            return False
        return record is not None and str(record.profile_id) in self._profiles

    async def _over(self, session: str, last: datetime) -> bool:
        try:
            session_id = SessionId.parse(session)
            young = _CARD_DRAWN_SECONDS - (self._now() - last).total_seconds()
            if young > 0:
                await self._sleep(min(young, _CARD_DRAWN_SECONDS))
            return await self._asks_nothing(session_id)
        except Exception:
            _LOG.warning("could not look for the question a session reported; it is told")
            return False


def _reported_ask(activity: AgentActivity) -> bool:
    return (
        activity.kind is ActivityKind.NEEDS_ANSWER
        and activity.confidence is ActivityConfidence.REPORTED
    )


@dataclass(frozen=True, slots=True, eq=False)
class NotedAsks:
    """What turns a waiting title into the ask it is about, for an agent whose hook notes calls."""

    cards: Mapping[str, Callable[[str], AskCard | None]]
    """Each such profile, and the question it reads off a screen."""

    notes: Callable[[str], tuple[AskNote, ...]]
    """The calls of a session noted last, oldest first."""

    screen: Callable[[SessionId], Awaitable[str]]
    """The pane, styled: an agent's own rows are told from its command's by how they are drawn."""

    sweep: Callable[[Collection[str]], None]
    """Forget the notes of every session but these (`AskNotes.sweep`)."""


class CodexApprovalWatcher:
    """Watch the titles of the agents whose hook cannot say that they wait: Antigravity, and Codex
    before 0.154, whose own hook may miss an approval.

    Application-layer under DEC-001: the terminal is reached through a callable the caller
    supplies, so nothing here knows what tmux is, and the driver adapter never reaches a pane.

    Narrowed on 2026-08-30 from a class that did two jobs: it hashed a pane capture per poll to
    infer that an agent had stopped producing output, and it read a pane *title* to infer that
    Codex had opened a native approval. The first was retired along with the `quiet` activity
    kind -- it told the owner nothing they could act on, and it was the only thing here that
    ever touched pane content. The second is the whole of DEC-063 and is unchanged.

    So of Codex this reads titles and nothing else. It holds one
    boolean per session -- whether the anchored marker was present last pass -- and never a title,
    a capture, a command, a prompt, a path or a provider identifier.

    **Antigravity's sessions are read further, while their title says they wait** (`noted`). Its
    hook notes every tool call and cannot say which one is asked about, so the vertical reads the
    question off the screen once per pass, and says whether it is about the noted call. If it is,
    the note's words are the agent's own and the question is told with them. If not, it is told
    hedged and without words, as above. Each question is told once, and the next one is told though
    the title never went: it is drawn differently, or its call was noted after the last was told.
    Missed, when the title was not seen clear between the two, is a second question on a screen no
    question can be read off; and one drawn like the first that matches no note, when its call was
    noted before the first was told (two calls of one step) or counts as another's. So is the second
    of two calls of one step with the same words. A question of which the pane shows only a part is
    told once more when the pane's width changes. Of the screen a digest that names the question is
    kept, and of the look its time (DEC-194).
    """

    def __init__(
        self,
        store: SessionStore,
        title: Callable[[SessionId], Awaitable[str]],
        *,
        watched_profiles: Mapping[str, Pattern[str]],
        noted: NotedAsks | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._title = title
        self._noted = noted
        #: The question each session was last told of, until its title is seen clear: its card's
        #: mark, or None when none could be read off the screen, and since when it was known.
        self._told: dict[str, tuple[str | None, datetime]] = {}
        #: The sessions this service told of any question, so that a later one is known as another.
        self._asked: set[str] = set()
        # The `HYBRID` profiles and the approval title each declares, from each vertical through
        # composition: this module names no provider and spells no title (BL-050, BL-131).
        # Required, because an empty default would watch nothing and fail silent on exactly the
        # asks an older build's hook can miss.
        self._watched_profiles = MappingProxyType(dict(watched_profiles))
        self._title_timeout = _TITLE_TIMEOUT_SECONDS
        self._now = now
        # A title is never stored: only whether the anchored native Codex marker was present on
        # the last successful pass. A separate boolean presence set tells a first title read from
        # a known-title recovery without retaining title content.
        self._action_required: dict[str, bool] = {}
        self._title_observed: set[str] = set()
        self._reported_needs_answer_session_ids: frozenset[str] = frozenset()
        #: When another source told of a wait, until its title was seen: waiting, or clear once it
        #: must have been drawn.
        self._told_by_another: dict[str, datetime] = {}

    def mark_needs_answer_reported(self, session_ids: Collection[str]) -> None:
        """Let this pass prefer a same-pass provider permission over the title edge."""
        self._reported_needs_answer_session_ids = frozenset(session_ids)

    def mark_wait_told(self, session_ids: Collection[str]) -> None:
        """Take the title these sessions show, or are about to show, as one already told of.

        For a wait heard as it begins: the pane draws its title a moment later, and by the next
        pass that would read as a new wait. That ends when the title was seen waiting, or was seen
        clear after `TITLE_DRAWN_SECONDS`: the wait is over then, and the next one is told."""
        for key in session_ids:
            self._action_required[key] = True
            self._told_by_another[key] = self._now()

    def undecided(self) -> bool:
        """Whether a look soon would tell a wait told by another source from one still to come."""
        return bool(self._told_by_another)

    def waiting(self) -> frozenset[str]:
        """The sessions whose question still stood at the last look, or could not be looked at."""
        return frozenset({key for key, value in self._action_required.items() if value}).union(
            self._told
        )

    async def poll(self) -> tuple[AgentActivity, ...]:
        """Take one look at every running session whose provider can escalate past its hook."""
        reported_needs_answer_session_ids = self._reported_needs_answer_session_ids
        self._reported_needs_answer_session_ids = frozenset()
        records = await self._store.list((SessionState.RUNNING,))
        watched = [record for record in records if str(record.profile_id) in self._watched_profiles]
        # Only the profiles whose licence declares `HYBRID`, handed in by composition -- never
        # "every profile that is not hook-exclusive". That wider test was right while a pane
        # digest was the fallback for the unobserved profiles, and is wrong now that the only
        # thing read here is a Codex marker: an `opencode` session under it would cost a tmux
        # round trip per pass to read a title that can never carry it.
        # Sessions that have gone away keep no state. Without this the maps grow for the life
        # of the service, one entry per session ever launched.
        live = {str(record.session_id) for record in watched}
        self._action_required = {
            key: value for key, value in self._action_required.items() if key in live
        }
        self._title_observed.intersection_update(live)
        self._told = {key: value for key, value in self._told.items() if key in live}
        self._asked.intersection_update(live)
        self._told_by_another = {
            key: at for key, at in self._told_by_another.items() if key in live
        }
        if self._noted is not None:
            # What an agent was about to run is nobody's business once its session is over.
            await asyncio.to_thread(self._noted.sweep, live)

        activities = []
        for record in watched:
            key = str(record.session_id)
            try:
                # Bounded, because the failure it prevents is silent. Before v0.70.5 the tmux
                # runner had no timeout, so a wedged server hung this coroutine forever -- and
                # the guard below never fired, because nothing was ever raised. The loop simply
                # stopped, with every watched session frozen at whatever it last looked like.
                # The runner's own 30 s bound is still far longer than one pass should take.
                title = await asyncio.wait_for(
                    self._title(record.session_id), timeout=self._title_timeout
                )
            except Exception:
                # A stale positive marker must not indefinitely silence the only signal there
                # is. Re-arm the edge: title metadata cannot tell whether the old local prompt
                # cleared and a new one opened while it was unavailable. A generic recovery
                # notice can duplicate the old prompt, but silently missing the new one would
                # strand the owner with no actionable alert.
                self._action_required[key] = False
                self._told_by_another.pop(key, None)
                _LOG.warning("could not read a pane title while watching activity")
                continue
            had_successful_title = key in self._title_observed
            action_required, activity = observe_codex_action_required(
                self._action_required.get(key, False),
                session_id=key,
                title=title,
                now=self._now(),
                pattern=self._watched_profiles[str(record.profile_id)],
            )
            told_at = self._told_by_another.get(key)
            if told_at is not None and (
                action_required or (self._now() - told_at).total_seconds() >= TITLE_DRAWN_SECONDS
            ):
                del self._told_by_another[key]
            self._action_required[key] = action_required or key in self._told_by_another
            self._title_observed.add(key)
            card_on = None if self._noted is None else self._noted.cards.get(str(record.profile_id))
            if card_on is not None:
                if not action_required:
                    self._told.pop(key, None)
                    continue
                ask = await self._card_ask(record.session_id, card_on)
                if ask is not None:
                    activities.append(ask)
                continue
            # A provider-reported permission in the same pass is stronger evidence of the same
            # wait.  Remember the marker but do not make the owner hear it twice; a clear title
            # re-arms the next native prompt.
            if (
                activity is not None
                and had_successful_title
                and key not in reported_needs_answer_session_ids
            ):
                activities.append(activity)
        return tuple(activities)

    async def _card_ask(
        self, session_id: SessionId, card_on: Callable[[str], AskCard | None]
    ) -> AgentActivity | None:
        """The question on a waiting session's screen, or None when this service told it before.

        One that already stands at the first look is told too. It may have come since the session
        began, or while no service ran; and one told before a restart changes nothing for the
        owner, whose message already has the same words (`notification_policy.unheard`).
        """
        assert self._noted is not None
        key = str(session_id)
        told = self._told.get(key)
        looked = self._now()
        # The screen before the note: a card's own note is on disk before the card is drawn.
        try:
            screen = await asyncio.wait_for(
                self._noted.screen(session_id), timeout=self._title_timeout
            )
            card = card_on(screen)
        except Exception:
            _LOG.warning("could not read a waiting pane while watching activity")
            card = None
        if card is None:
            if told is not None:
                return None
            # Nobody could look, or nothing known is drawn. The title is all there is to tell.
            self._told[key] = (None, looked)
            return self._ask(key, None)
        notes: tuple[AskNote, ...] = ()
        try:
            notes = await asyncio.to_thread(self._noted.notes, key)
        except Exception:
            _LOG.warning("could not read the noted tool calls while watching activity")
        about = [note for note in notes if note.detail is not None and card.shows(note.detail)]
        shown = max(about, key=lambda note: note.at, default=None)
        if told is not None:
            mark, since = told
            # A card drawn alike is another question when it is about a call noted since. One that
            # matches no note is too, when the conversation itself has made a call since: it makes
            # none while its card stands. Another's call says nothing of that.
            if shown is not None:
                again = shown.at > since
            else:
                again = card.holds_up and any(
                    since < note.at <= looked for note in notes if not note.aside
                )
            if mark in (None, card.mark) and not again:
                self._told[key] = (card.mark, since)
                return None
        self._told[key] = (card.mark, looked if shown is None else max(looked, shown.at))
        return self._ask(key, shown)

    def _ask(self, key: str, note: AskNote | None) -> AgentActivity:
        anew = key in self._asked
        self._asked.add(key)
        return AgentActivity(
            session_id=key,
            kind=ActivityKind.NEEDS_ANSWER,
            detail=None if note is None else note.detail,
            observed_at=self._now(),
            confidence=(
                ActivityConfidence.INFERRED if note is None else ActivityConfidence.REPORTED
            ),
            ask=None if note is None else note.ask,
            asked_anew=anew,
        )
