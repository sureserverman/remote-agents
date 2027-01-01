"""Ask a pane which conversation it shows, once one appears that no pane has proven.

A launch's binding (`thread_binding`) says which thread a pane started on. The owner can open
another with `/new` or go back with `/resume`, and can start the same agent by hand in the same
folder. Folder and time cannot tell those apart, and neither can the provider's server
(`docs/acceptance-codex-rebinding.md`). So both are read here only as signs that something is
unproven, and the pane's own `!` line is the one answer.

**The signs.** A thread on the server's list, in the session's folder, made since its pane was
last asked: seen at once, before a turn. And a hook naming another thread since then: the only
sign of a conversation reopened, at its first turn. A hook places it by folder and time, so it is
a sign to every pane there, and is kept until each has answered.

**The question.** One line in each managed pane of that folder, whatever the number of threads,
because the answer is which one the pane shows now. It is owed from the moment the sign is read,
and nothing is addressed meanwhile. The line waits for an empty, idle pane however long that takes
(DEC-099). What it asks about is written before it is typed, so no pane is asked twice about one
thread, a restart included. A line nobody answered gives up and is told, like a launch's.

**What no pane claims** is foreign: nobody's to change, interrupt or answer. That is for good, so
two answers do not say it. A pane that showed the thread and left it may go back, and a pane whose
question waited long may have shown it meanwhile: each is asked once more when it has a turn. So
is every other pane that had answered by then, because that turn may be its own by now.

Only `serve` runs this (DEC-115).
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from remote_agents.application.thread_binding import SEEN_PATIENCE_SECONDS
from remote_agents.domain.models import SessionId, SessionRecord, SessionState
from remote_agents.ports.loaded_threads import LoadedThread, LoadedThreads
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome
from remote_agents.ports.thread_binding import (
    LATE,
    TWICE,
    PendingBinding,
    ProvenThread,
    ThreadBindings,
)

_LOG = logging.getLogger(__name__)

#: How long a new thread beside a launch is taken for that launch's own, not yet named by its line.
LAUNCH_PATIENCE_SECONDS = 30.0
#: How long a question may wait before its pane may have shown a thread and left it again.
LATE_SECONDS = 10.0


@dataclass(slots=True)
class _Pane:
    """One managed session as this pass read it."""

    record: SessionRecord
    state: PendingBinding
    proven: ProvenThread | None
    asked: frozenset[str]
    since: datetime
    """When it was last asked or bound: a thread made before then is no news to it."""

    @property
    def key(self) -> str:
        return str(self.record.session_id)

    @property
    def thread(self) -> str | None:
        return self.record.resume_source_id if self.proven is None else self.proven.thread

    @property
    def starting(self) -> bool:
        """Its launch is still being bound, which is the binder's work."""
        return self.thread is None and self.state.owed

    def says_no(self, thread: str, news: datetime | None) -> bool:
        """Whether its pane has answered that `thread` is not its own.

        `news` is when the thread was last a question; None for one that only an answer about
        that very thread settles."""
        return self.state is PendingBinding.NONE and (
            thread in self.asked
            or (news is not None and news <= self.since and thread + LATE not in self.asked)
        )


class ConversationProver:
    """One pass over the live sessions of each agent whose panes can say their thread."""

    def __init__(
        self,
        bindings: ThreadBindings,
        *,
        sessions: Callable[[], Awaitable[Sequence[SessionRecord]]],
        hooks: Mapping[str, str],
        servers: Mapping[str, LoadedThreads],
        folder_of: Callable[[SessionRecord], Awaitable[Path | None]],
        created_at: Callable[[str], datetime | None],
        send_line: Callable[[SessionId, str], Awaitable[PromptDelivery]],
        line_for: Callable[[str, str], str],
        idle: Callable[[SessionId], Awaitable[bool]],
        reconsider: Callable[[str], None] = lambda key: None,
        notify: Callable[[SessionRecord], Awaitable[None]] | None = None,
        told_elsewhere: Callable[[SessionId], Awaitable[bool]] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """`reconsider` hands a launch that gave up back to the binder."""
        self._bindings = bindings
        self._sessions = sessions
        self._profiles = frozenset(hooks)
        self._servers = dict(servers)
        self._folder_of = folder_of
        self._created_at = created_at
        self._send_line = send_line
        self._line_for = line_for
        self._idle = idle
        self._reconsider = reconsider
        self._notify = notify
        self._told_elsewhere = told_elsewhere
        self._now = now
        self._sent_at: dict[str, datetime] = {}
        #: Since when a question waits for its pane. After a restart it is not known.
        self._owed_since: dict[str, datetime] = {}
        #: What the server said of a thread. Neither its folder nor its parent changes.
        self._about: dict[str, LoadedThread] = {}

    async def run_once(self) -> None:
        records = [
            record for record in await self._sessions() if str(record.profile_id) in self._profiles
        ]
        live = {str(record.session_id) for record in records}
        for kept in (self._sent_at, self._owed_since):
            for key in set(kept) - live:
                del kept[key]
        folders: dict[tuple[str, Path], list[SessionRecord]] = defaultdict(list)
        for record in records:
            try:
                folder = await self._folder_of(record)
            except Exception:
                _LOG.exception("the folder of %s could not be read", record.session_id)
                continue
            if folder is not None:
                folders[str(record.profile_id), folder].append(record)
        listed: dict[str, frozenset[str] | None] = {}
        for (profile, folder), group in folders.items():
            if profile not in listed:
                listed[profile] = await self._listed(profile)
            try:
                await self._look(profile, folder, group, listed[profile])
            except Exception:
                # One folder's store trouble must not leave the others unproven.
                _LOG.exception("the conversations in one folder could not be proven")
        self._about = {
            thread: about
            for thread, about in self._about.items()
            if any(threads is None or thread in threads for threads in listed.values())
        }

    async def _listed(self, profile: str) -> frozenset[str] | None:
        """None when the server could not be read, which takes no question back."""
        server = self._servers.get(profile)
        if server is None:
            return frozenset()
        try:
            return await server.loaded_threads()
        except Exception as error:
            # Ordinary while no pane has started the server; the marks are still read.
            _LOG.debug("the loaded threads of %s could not be read: %r", profile, error)
            return None

    async def _look(
        self, profile: str, folder: Path, group: list[SessionRecord], listed: frozenset[str] | None
    ) -> None:
        panes = [await asyncio.to_thread(self._pane, record) for record in group]
        if all(pane.starting for pane in panes):
            return
        oldest = min(pane.since for pane in panes)
        unproven = set()
        for thread in listed or ():
            made = self._created_at(thread)
            if (
                made is not None
                and made > oldest
                and await asyncio.to_thread(self._unclaimed, thread, panes)
                and self._bindings.left_by(thread) is None
                and await self._could_be_a_panes(profile, thread, folder)
            ):
                unproven.add(thread)
        starting = sum(pane.starting for pane in panes)
        if len(unproven) <= starting:
            # A launch opens its thread before its own line has named it. One that waits on a
            # dialog for long must not hide what another pane opened.
            patience = timedelta(seconds=LAUNCH_PATIENCE_SECONDS)
            unproven = {
                thread
                for thread in unproven
                if (made := self._created_at(thread)) is None or self._now() - made > patience
            }
        await self._sign(profile, panes)
        signs = await self._signs(profile, panes)
        await self._reopen(panes, signs)
        by_key = {pane.key: pane for pane in panes}
        for pane in panes:
            if pane.starting or pane.record.state is not SessionState.RUNNING:
                continue
            about = {
                thread
                for thread in unproven
                if (made := self._created_at(thread)) is not None and made > pane.since
            }
            about |= {thread for thread, at in signs.items() if at > pane.since}
            about -= pane.asked | {pane.thread}
            after = 0
            for thread in about & set(signs):
                # The pane that left it is the likeliest to have gone back, so it is asked first.
                left = by_key.get(self._bindings.left_by(thread) or "", pane)
                after += left is not pane and await self._can_answer(left, thread, signs[thread])
            await self._ask(pane, about, sure=listed is not None, after=after == len(about))
        if not starting:
            await self._settle(panes, unproven, set(signs))

    async def _sign(self, profile: str, panes: list[_Pane]) -> None:
        """Turn the marks a pane here has not answered for into signs newer than its last answer.

        Each pane is held against each mark: a hook files a turn by folder and time."""
        asked = [pane for pane in panes if not pane.starting]
        seen = await asyncio.to_thread(self._bindings.signs, [pane.key for pane in panes])
        for filed in asked:
            for pane in asked:
                thread = await asyncio.to_thread(
                    self._bindings.marked_elsewhere, pane.key, pane.thread, filed_under=filed.key
                )
                if (
                    thread is not None
                    and (thread not in seen or seen[thread] <= pane.since)
                    and await asyncio.to_thread(self._unclaimed, thread, panes)
                    and await self._could_be_a_panes(profile, thread, None)
                ):
                    await asyncio.to_thread(self._bindings.sign, thread, filed.key)
                    seen[thread] = datetime.max.replace(tzinfo=UTC)

    async def _reopen(self, panes: list[_Pane], signs: Mapping[str, datetime]) -> None:
        """Ask every pane once more about a thread used again after one answered late.

        Until then the turns may have been of the pane that had yet to answer, so the others were
        taken at their word. It has said no since, and any of them may have opened the thread."""
        for thread, at in signs.items():
            if not any(thread + LATE in pane.asked and at > pane.since for pane in panes):
                continue
            for pane in panes:
                if thread not in pane.asked or thread + TWICE in pane.asked or at <= pane.since:
                    continue
                earlier = await asyncio.to_thread(self._bindings.asked, pane.key)
                if earlier is not None:
                    pane.asked = earlier[0] - {thread} | {thread + LATE}
                    await asyncio.to_thread(
                        self._bindings.restore_asked, pane.key, (pane.asked, earlier[1])
                    )

    async def _can_answer(self, pane: _Pane, thread: str, at: datetime) -> bool:
        """Whether this pane is being asked about the sign of `at`, or is free to be."""
        if pane.state in (PendingBinding.TRIED, PendingBinding.RETRIED):
            return True
        return (
            pane.since < at
            and thread not in pane.asked
            and pane.state is not PendingBinding.UNTRUSTED
            and pane.record.state is SessionState.RUNNING
            and await self._is_idle(pane)
        )

    async def _signs(self, profile: str, panes: list[_Pane]) -> dict[str, datetime]:
        """The signs still open here. One whose thread has been claimed or set aside is not."""
        found = await asyncio.to_thread(self._bindings.signs, [pane.key for pane in panes])
        for thread in list(found):
            if not (
                await asyncio.to_thread(self._unclaimed, thread, panes)
                and await self._could_be_a_panes(profile, thread, None)
            ):
                del found[thread]
                await asyncio.to_thread(self._bindings.drop_sign, thread)
        return found

    def _pane(self, record: SessionRecord) -> _Pane:
        key = str(record.session_id)
        proven = self._bindings.proven(key)
        asked = self._bindings.asked(key)
        since = [record.created_at]
        if proven is not None:
            since.append(proven.since)
        if asked is not None:
            since.append(asked[1])
        return _Pane(
            record,
            self._bindings.state(key),
            proven,
            frozenset() if asked is None else asked[0],
            max(since),
        )

    def _unclaimed(self, thread: str, panes: list[_Pane]) -> bool:
        return (
            all(thread != pane.thread for pane in panes)
            and self._bindings.owner(thread) is None
            and self._bindings.aside(thread) is None
        )

    async def _could_be_a_panes(self, profile: str, thread: str, folder: Path | None) -> bool:
        """Whether a pane may show `thread`. With no `folder` a hook has already placed it.

        A sub-agent's thread is recorded as its parent's here, so it raises no question later."""
        about = self._about.get(thread)
        if about is None:
            server = self._servers.get(profile)
            try:
                if server is None:
                    return folder is None
                about = self._about[thread] = await server.thread_about(thread)
            except Exception as error:
                _LOG.debug("%s could not be read from its server: %r", thread, error)
                return folder is None
        if about.parent is not None:
            await asyncio.to_thread(self._bindings.set_aside, thread, about.parent)
            return False
        return folder is None or (about.in_a_terminal and about.folder == folder)

    async def _ask(self, pane: _Pane, about: set[str], *, sure: bool, after: bool) -> None:
        """Take this pane's question one step further.

        `sure`: `about` is all there is to ask. `after`: another pane may answer it first, so the
        line waits a moment, and only the line: this pane's conversation is in doubt already."""
        key = pane.key
        if pane.thread is None:
            # A launch that gave up. Its own line is the binder's to type, once there is room.
            if about and pane.state is PendingBinding.GAVE_UP and await self._is_idle(pane):
                await asyncio.to_thread(self._bindings.ask_again, key)
                self._reconsider(key)
            return
        if pane.state is PendingBinding.UNTRUSTED:
            return
        if pane.state in (PendingBinding.TRIED, PendingBinding.RETRIED):
            # After a restart nothing says whether the line was typed, so it counts as typed.
            sent_at = self._sent_at.setdefault(key, self._now())
            if (self._now() - sent_at).total_seconds() >= SEEN_PATIENCE_SECONDS:
                del self._sent_at[key]
                await asyncio.to_thread(self._bindings.give_up, key)
                await self._tell(pane.record)
            return
        self._sent_at.pop(key, None)
        if not about:
            if sure and pane.state is PendingBinding.WANTED:
                await asyncio.to_thread(self._bindings.withdraw, key)
            return
        if pane.state is PendingBinding.GAVE_UP and not await self._is_idle(pane):
            # Owed again, it could be taken back, and that would read as the answer it never gave.
            return
        if pane.state is not PendingBinding.WANTED:
            await asyncio.to_thread(self._bindings.ask_again, key)
            self._owed_since[key] = self._now()
        if after and pane.state is not PendingBinding.GAVE_UP and self._waited(key) <= LATE_SECONDS:
            return
        if await self._is_idle(pane):
            await self._type(pane, about)

    def _waited(self, key: str) -> float:
        owed = self._owed_since.get(key)
        return float("inf") if owed is None else (self._now() - owed).total_seconds()

    async def _type(self, pane: _Pane, about: set[str]) -> None:
        key = pane.key
        earlier = await asyncio.to_thread(self._bindings.asked, key)
        nonce = await asyncio.to_thread(self._bindings.mint, key)
        late = self._waited(key) > LATE_SECONDS
        await asyncio.to_thread(self._bindings.record_asked, key, about, late=late)
        try:
            delivery = await self._send_line(pane.record.session_id, self._line_for(key, nonce))
        except Exception:
            # Unknown whether it landed, so it is never sent again.
            _LOG.exception("asking %s for its conversation failed partway", key)
            delivery = None
        if delivery is None or delivery.outcome is not PromptOutcome.REFUSED:
            self._sent_at[key] = self._now()
            return
        # Nothing was typed: the question is still owed, and this look does not count.
        await asyncio.to_thread(self._bindings.release, key)
        await asyncio.to_thread(self._bindings.restore_asked, key, earlier)

    async def _settle(self, panes: list[_Pane], unproven: set[str], signed: set[str]) -> None:
        """Close what every pane has answered. A thread that is none of theirs is foreign."""
        panes = [await asyncio.to_thread(self._pane, pane.record) for pane in panes]
        keys = [pane.key for pane in panes]
        # Read again: a hook may have named one while the lines were typed.
        signs = {
            thread: at
            for thread, at in (await asyncio.to_thread(self._bindings.signs, keys)).items()
            if thread in signed
        }
        asked = {
            thread for pane in panes for thread in pane.asked if not thread.endswith((LATE, TWICE))
        }
        for thread in unproven | asked | set(signs):
            news = [at for at in (self._created_at(thread), signs.get(thread)) if at is not None]
            shown = self._bindings.left_by(thread) is not None
            if all(
                pane.says_no(thread, None if shown or not news else max(news)) for pane in panes
            ) and await asyncio.to_thread(self._unclaimed, thread, panes):
                await asyncio.to_thread(self._bindings.set_aside, thread, sessions=keys)
        for thread, at in signs.items():
            if all(
                pane.state is PendingBinding.NONE and (at <= pane.since or thread in pane.asked)
                for pane in panes
            ):
                await asyncio.to_thread(self._bindings.drop_sign, thread)

    async def _is_idle(self, pane: _Pane) -> bool:
        try:
            return await self._idle(pane.record.session_id)
        except Exception:
            _LOG.exception("could not read whether %s's screen is idle", pane.key)
            return False

    async def _tell(self, record: SessionRecord) -> None:
        if self._notify is None:
            return
        try:
            if self._told_elsewhere is None or not await self._told_elsewhere(record.session_id):
                await self._notify(record)
        except Exception:
            _LOG.exception("the unproven notice for %s could not be sent", record.session_id)
