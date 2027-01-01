"""Asking a pane again which conversation it shows, once one appears that nobody has proven.

The daemon's list and a hook's mark say that a conversation exists. Only the pane's own line says
it is that pane's (`docs/acceptance-codex-rebinding.md`). The real store, with a stand-in for the
terminal and the daemon: a pane shows a thread, and its line answers from it.
"""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.agents.hook_identity import (
    RosterEntry,
    note_unplaced,
    resolve,
    thread_created_at,
)
from remote_agents.adapters.agents.thread_binding import (
    FileThreadBindings,
    bound_session,
    consume_nonce,
    mint_nonce,
    request_binding,
    thread_of,
)
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers
from remote_agents.application.thread_binding import SEEN_PATIENCE_SECONDS, ThreadBinder
from remote_agents.application.thread_rebinding import ConversationProver
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.loaded_threads import LoadedThread
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason
from remote_agents.ports.thread_binding import PendingBinding

_SENT = PromptDelivery(PromptOutcome.SENT)
_FOLDER = Path("/work/orchard")
_count = iter(range(1, 1_000_000))


def _thread(at: float | None = None) -> str:
    """A version-7 id minted at `at`, by default now: after every file written before this call
    and before every one written after it, whatever the step of the file clock."""
    time.sleep(0.02)
    digits = f"{int((time.time() if at is None else at) * 1000):012x}"
    time.sleep(0.02)
    return f"{digits[:8]}-{digits[8:]}-7abc-8def-{next(_count):012x}"


class World:
    def __init__(self, spool: Path) -> None:
        self.spool = spool
        self.bindings = FileThreadBindings(spool)
        self.marks = FileConversationMarks(spool)
        self.clock = datetime(2026, 12, 29, tzinfo=UTC)
        self.records: list[SessionRecord] = []
        self.shows: dict[str, str] = {}
        self.folders: dict[str, Path] = {}
        self.loaded: dict[str, LoadedThread] = {}
        self.refuses: dict[str, PromptReason] = {}
        self.sent: list[str] = []
        self.told: list[str] = []
        self.shell_runs = True
        self.daemon_answers = True
        self.start()

    def start(self) -> None:
        """A service run: what it held in memory is gone."""

        async def sessions():
            return list(self.records)

        async def told(record):
            self.told.append(str(record.session_id))

        async def folder(record):
            return self.folders[str(record.session_id)]

        async def idle(session_id):
            return str(session_id) not in self.refuses

        common = {
            "sessions": sessions,
            "hooks": {"codex": "codex"},
            "send_line": self.send,
            "line_for": lambda session, nonce: f"!bind {session} {nonce}",
            "notify": told,
            "now": lambda: self.clock,
        }
        self.binder = ThreadBinder(self.bindings, **common)
        self.prover = ConversationProver(
            self.bindings,
            **common,
            servers={"codex": self},
            folder_of=folder,
            created_at=thread_created_at,
            idle=idle,
            reconsider=self.binder.reconsider,
        )

    async def loaded_threads(self) -> frozenset[str]:
        if not self.daemon_answers:
            raise RuntimeError("no daemon")
        return frozenset(self.loaded)

    async def thread_about(self, thread_id: str) -> LoadedThread:
        if not self.daemon_answers:
            raise RuntimeError("no daemon")
        return self.loaded[thread_id]

    async def send(self, session_id: SessionId, line: str) -> PromptDelivery:
        key = str(session_id)
        if key in self.refuses:
            return PromptDelivery(PromptOutcome.REFUSED, self.refuses[key])
        self.sent.append(key)
        if self.shell_runs:
            consume_nonce(self.spool, key, line.split()[-1], self.shows[key])
        return _SENT

    def opens(self, thread: str, folder: Path = _FOLDER, **about) -> str:
        self.loaded[thread] = LoadedThread(folder, **about)
        return thread

    def session(
        self, *, bound: bool = True, resumed: bool = False, folder: Path = _FOLDER
    ) -> tuple[str, str]:
        session_id = SessionId.new()
        thread = self.opens(_thread(time.time() - 60), folder)
        self.records.append(
            SessionRecord(
                session_id,
                ProjectId("p"),
                ProfileId("codex"),
                SessionDisplayIdentity("p", "codex", "regular", 1),
                SessionState.RUNNING,
                datetime.now(UTC) - timedelta(minutes=2),
                **(
                    {"resume_profile_id": ProfileId("codex"), "resume_source_id": thread}
                    if resumed
                    else {}
                ),
            )
        )
        key = str(session_id)
        self.shows[key], self.folders[key] = thread, folder
        if not resumed:
            request_binding(self.spool, key)
            if bound:
                nonce = mint_nonce(self.spool, key)
                assert consume_nonce(self.spool, key, nonce, thread) is None
        return key, thread

    def new(self, key: str) -> str:
        """`/new` in that pane."""
        thread = self.opens(_thread(), self.folders[key])
        self.shows[key] = thread
        return thread

    def turn(self, thread: str, folder: Path = _FOLDER) -> str | None:
        """A turn there, filed as the hook files it: by what the panes said, then by folder."""
        roster = tuple(
            RosterEntry(
                str(record.session_id),
                str(self.folders[str(record.session_id)]),
                record.created_at,
                record.resume_source_id,
            )
            for record in self.records
        )
        key = resolve(thread, str(folder), roster, activity_directory=self.spool)
        if key is None:
            note_unplaced(self.spool, thread, str(folder), roster)
        else:
            self.marks.record(key, thread)
        return key

    def resume(self, key: str, thread: str) -> None:
        """`/resume` in that pane, and a first turn there."""
        self.shows[key] = thread
        self.turn(thread, self.folders[key])

    def run(self, passes: int = 3) -> None:
        async def go() -> None:
            for _ in range(passes):
                await self.binder.run_once()
                await self.prover.run_once()

        asyncio.run(go())


@pytest.fixture
def world(tmp_path: Path) -> World:
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    return World(spool)


def test_a_pane_whose_conversation_is_proven_is_left_alone(world: World) -> None:
    world.session()
    world.session(folder=Path("/work/elsewhere"))
    world.run(5)
    assert world.sent == []


def test_a_new_conversation_is_proven_by_one_line_before_its_first_turn(world: World) -> None:
    key, old = world.session()
    thread = world.new(key)
    world.run(5)
    assert world.sent == [key]
    assert bound_session(world.spool, thread) == key
    assert bound_session(world.spool, old) is None
    world.start()
    world.run(5)
    assert world.sent == [key], "and not again after a restart"


def test_a_resumed_session_is_asked_too(world: World) -> None:
    key, _ = world.session(resumed=True)
    thread = world.new(key)
    world.run()
    assert world.sent == [key]
    assert thread_of(world.spool, key) == thread


def test_going_back_to_an_earlier_conversation_is_seen_by_its_mark(world: World) -> None:
    """The daemon's list does not change for a thread still loaded; its next turn's mark does."""
    key, old = world.session()
    world.marks.record(key, old)
    second = world.new(key)
    world.run()
    assert world.marks.latest(key) == second, "the mark follows the proof"
    for thread, lines in ((old, 2), (second, 3), (old, 4)):
        world.shows[key] = thread
        world.marks.record(key, thread)
        world.run()
        assert world.sent == [key] * lines
        assert thread_of(world.spool, key) == thread


def test_a_conversation_started_by_hand_is_foreign_and_bound_to_nobody(world: World) -> None:
    key, thread = world.session()
    by_hand = world.opens(_thread())
    world.marks.record(key, by_hand)
    FileTurnMarkers(world.spool).start(key, by_hand)
    world.run()
    assert world.sent == [key], "asked once, and it still shows its own"
    assert bound_session(world.spool, by_hand) is None
    assert thread_of(world.spool, key) == thread
    assert world.bindings.aside(by_hand) == "foreign"
    assert FileTurnMarkers(world.spool).owner(key) is None, "nor does its turn stay open here"
    world.start()
    world.run(5)
    assert world.sent == [key]


def test_every_pane_in_the_folder_is_asked_once_and_the_right_one_claims_it(world: World) -> None:
    older, old = world.session()
    newer, kept = world.session()
    world.session(folder=Path("/work/elsewhere"))
    thread = world.new(older)
    # Folder and time file the older pane's conversation under the newer session.
    world.marks.record(newer, thread)
    world.run(5)
    assert sorted(set(world.sent)) == sorted(world.sent), "one line a pane"
    assert older in world.sent
    assert bound_session(world.spool, thread) == older
    assert thread_of(world.spool, newer) == kept
    assert world.bindings.state(newer) is PendingBinding.NONE


@pytest.mark.parametrize("reason", [PromptReason.BUSY, PromptReason.DIALOG, PromptReason.COMPOSING])
def test_a_busy_pane_a_dialog_or_a_draft_is_waited_out(world: World, reason) -> None:
    key, old = world.session()
    thread = world.new(key)
    world.refuses[key] = reason
    for _ in range(20):
        world.run(1)
        world.clock += timedelta(minutes=30)
    assert world.sent == [] and world.told == []
    assert world.bindings.state(key) is PendingBinding.WANTED, "its proof is owed"
    assert thread_of(world.spool, key) == old
    del world.refuses[key]
    world.run()
    assert world.sent == [key]
    assert thread_of(world.spool, key) == thread


def test_a_refusal_at_the_send_itself_does_not_count_as_a_line(world: World) -> None:
    """The screen read idle and the composer took a key before the paste."""
    key, _ = world.session()
    thread = world.new(key)
    send, calls = world.prover._send_line, []

    async def refused_once(session_id, line):
        calls.append(line)
        if len(calls) == 1:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.COMPOSING)
        return await send(session_id, line)

    world.prover._send_line = refused_once
    world.run()
    assert len(calls) == 2 and world.sent == [key]
    assert thread_of(world.spool, key) == thread


@pytest.mark.parametrize("restart", [False, True])
def test_a_line_nobody_answered_is_not_typed_again(world: World, restart: bool) -> None:
    key, _ = world.session()
    world.new(key)
    world.shell_runs = False
    world.run()
    assert world.sent == [key]
    if restart:
        world.start()
    for _ in range(3):
        world.run()
        world.clock += timedelta(seconds=SEEN_PATIENCE_SECONDS)
    assert world.sent == [key]
    assert world.told == [key]
    assert world.bindings.state(key) is PendingBinding.GAVE_UP
    # Another conversation is another question.
    world.shell_runs = True
    third = world.new(key)
    world.run()
    assert world.sent == [key, key]
    assert thread_of(world.spool, key) == third


def test_a_sub_agents_thread_asks_nobody(world: World) -> None:
    key, thread = world.session()
    child = world.opens(_thread(), parent=thread)
    world.marks.record(key, child)
    world.run()
    assert world.sent == []
    assert world.bindings.aside(child) == thread


def test_a_conversation_started_outside_a_terminal_asks_nobody(world: World) -> None:
    world.session()
    world.opens(_thread(), in_a_terminal=False)
    world.opens(_thread(), Path("/work/elsewhere"))
    world.run()
    assert world.sent == []


def test_a_launch_beside_a_running_session_asks_only_the_new_pane(world: World) -> None:
    running, _ = world.session()
    starting, thread = world.session(bound=False)
    world.loaded[thread] = LoadedThread(_FOLDER)
    fresh = world.opens(_thread())
    del world.loaded[thread]
    world.shows[starting] = fresh
    world.refuses[starting] = PromptReason.DIALOG
    world.run(4)
    assert world.sent == [], "the new thread is most likely the one starting"
    del world.refuses[starting]
    world.run(4)
    assert world.sent == [starting]
    assert bound_session(world.spool, fresh) == starting


def test_a_launch_that_gave_up_over_a_draft_is_asked_once_its_pane_is_free(world: World) -> None:
    key, thread = world.session(bound=False)
    world.refuses[key] = PromptReason.COMPOSING
    for _ in range(3):
        world.run()
        world.clock += timedelta(minutes=2)
    assert world.told == [key]
    del world.refuses[key]
    world.run()
    assert world.sent == [key]
    assert bound_session(world.spool, thread) == key


def test_a_launch_line_nobody_answered_is_not_followed_by_another(world: World) -> None:
    key, _ = world.session(bound=False)
    world.shell_runs = False
    for _ in range(4):
        world.run()
        world.clock += timedelta(seconds=SEEN_PATIENCE_SECONDS)
    assert world.sent == [key]


def test_with_no_daemon_the_mark_alone_still_asks(world: World) -> None:
    key, _ = world.session()
    thread = world.new(key)
    world.daemon_answers = False
    world.run()
    assert world.sent == [], "the list cannot be read, and nothing else shows it yet"
    world.marks.record(key, thread)
    world.daemon_answers = True
    del world.loaded[thread]
    world.loaded = {thread: LoadedThread(_FOLDER, in_a_terminal=False)}
    world.run()
    assert world.sent == [key]


def test_the_binder_never_types_for_a_pane_that_is_asked_again(world: World) -> None:
    key, _ = world.session()
    world.new(key)
    world.shell_runs = False
    world.run(1)

    async def binder_alone() -> bool:
        await world.binder.run_once()
        return (await world.binder._step(SessionId(key), ProfileId("codex"))).name

    assert asyncio.run(binder_alone()) == "WAITING", "not bound while its proof is owed"
    assert world.sent == [key]


def test_what_was_asked_is_forgotten_with_its_session(world: World) -> None:
    key, _ = world.session()
    world.opens(_thread())
    world.run()
    asked = world.spool / "thread-binding" / "asked" / key
    assert asked.exists() and asked.stat().st_mode & 0o077 == 0
    os.utime(asked, (time.time() - 3600,) * 2)
    world.records.clear()
    world.run(1)
    assert not asked.exists()


def test_a_conversation_a_pane_left_is_still_its_own_to_go_back_to(world: World) -> None:
    """Beside a second session, which was asked about it and said no."""
    first, _ = world.session()
    second, kept = world.session()
    left = world.new(first)
    world.run()
    world.new(first)
    world.run()
    assert world.bindings.aside(left) is None, "a pane has shown it"
    lines = world.sent.count(second)
    world.resume(first, left)
    assert world.marks.latest(first) == left, "filed under the pane that left it"
    world.run()
    assert thread_of(world.spool, first) == left
    assert thread_of(world.spool, second) == kept
    assert world.sent.count(second) == lines, "and only that pane is asked"


def test_a_conversation_left_before_the_other_pane_answered_is_not_foreign(world: World) -> None:
    first, _ = world.session()
    second, _ = world.session()
    world.refuses[second] = PromptReason.BUSY
    left = world.new(first)
    world.run()
    world.new(first)
    world.run()
    del world.refuses[second]
    world.run()
    assert world.bindings.aside(left) is None
    world.resume(first, left)
    world.run()
    assert thread_of(world.spool, first) == left


def test_the_other_pane_can_open_what_a_pane_left(world: World) -> None:
    first, _ = world.session()
    second, _ = world.session()
    left = world.new(first)
    world.run()
    third = world.new(first)
    world.run()
    world.resume(second, left)
    world.run(5)
    assert thread_of(world.spool, second) == left
    assert thread_of(world.spool, first) == third


def test_a_left_conversation_continued_by_hand_becomes_foreign(world: World) -> None:
    first, _ = world.session()
    second, _ = world.session()
    left = world.new(first)
    world.run()
    world.new(first)
    world.run()
    world.turn(left)
    world.run(5)
    assert world.bindings.aside(left) == "foreign"
    lines = list(world.sent)
    world.turn(left)
    world.run(5)
    assert world.sent == lines


@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize("minutes", [1, 60], ids=["made-between", "older-than-both"])
def test_an_older_conversation_opened_beside_another_session_is_seen(
    world: World, minutes: int, busy: bool
) -> None:
    """Its first turn is filed under the wrong session, or under none."""
    first, _ = world.session()
    second, kept = world.session()
    thread = world.opens(_thread(time.time() - 60 * minutes))
    if busy:
        world.refuses[first] = PromptReason.BUSY
    world.resume(first, thread)
    assert world.marks.latest(second) == (thread if minutes == 1 else None)
    world.run()
    if busy:
        assert world.bindings.state(first) is PendingBinding.WANTED, "still owed"
        world.refuses.clear()
        world.run()
    assert thread_of(world.spool, first) == thread
    assert thread_of(world.spool, second) == kept
    assert world.bindings.state(second) is PendingBinding.NONE
    assert sorted(set(world.sent)) == sorted(world.sent), "one line a pane"


def test_a_conversation_left_before_its_question_was_typed_is_asked_about_again(
    world: World,
) -> None:
    key, old = world.session()
    world.refuses[key] = PromptReason.BUSY
    passed = world.new(key)
    world.turn(passed)
    world.run()
    world.clock += timedelta(minutes=1)
    world.shows[key] = old
    world.refuses.clear()
    world.run()
    assert thread_of(world.spool, key) == old
    world.resume(key, passed)
    world.run()
    assert thread_of(world.spool, key) == passed


def test_one_started_by_hand_beside_a_busy_pane_costs_it_two_lines_at_most(world: World) -> None:
    key, own = world.session()
    world.refuses[key] = PromptReason.BUSY
    by_hand = world.opens(_thread())
    for _ in range(4):
        world.turn(by_hand)
        world.run()
        world.clock += timedelta(minutes=1)
        world.refuses.clear()
        world.run()
        world.refuses[key] = PromptReason.BUSY
    assert world.sent == [key, key]
    assert world.bindings.aside(by_hand) == "foreign"
    assert thread_of(world.spool, key) == own


def test_a_launch_that_waits_long_does_not_hide_another_panes_conversation(world: World) -> None:
    running, _ = world.session()
    starting, unopened = world.session(bound=False)
    del world.loaded[unopened]
    world.refuses[starting] = PromptReason.DIALOG
    thread = world.new(running)
    world.clock = datetime.now(UTC)
    world.run()
    assert world.sent == [], "it may be the launch's own"
    world.clock += timedelta(seconds=40)
    world.run()
    assert world.bindings.state(starting).owed, "the launch still waits"
    assert world.sent == [running]
    assert thread_of(world.spool, running) == thread


def test_a_list_that_could_not_be_read_takes_no_question_back(world: World) -> None:
    key, _ = world.session()
    thread = world.new(key)
    world.refuses[key] = PromptReason.BUSY
    world.run()
    world.daemon_answers = False
    world.run()
    assert world.bindings.state(key) is PendingBinding.WANTED
    world.daemon_answers = True
    world.refuses.clear()
    world.run()
    assert thread_of(world.spool, key) == thread


def test_a_question_that_waited_a_moment_is_answered_for_good(world: World) -> None:
    key, _ = world.session()
    world.refuses[key] = PromptReason.BUSY
    by_hand = world.opens(_thread())
    world.run(1)
    world.clock += timedelta(seconds=2)
    world.refuses.clear()
    world.run()
    assert world.sent == [key]
    assert world.bindings.aside(by_hand) == "foreign"


def test_what_a_closed_session_left_can_be_opened_in_another_pane(world: World) -> None:
    """The other pane had said the conversation was not its own, while that was so."""
    first, _ = world.session()
    second, _ = world.session()
    thread = world.new(first)
    world.run()
    world.records = [record for record in world.records if str(record.session_id) != first]
    world.run(5)
    assert world.bindings.aside(thread) is None, "a pane has shown it"
    lines = world.sent.count(second)
    world.resume(second, thread)
    world.run()
    assert world.sent.count(second) == lines + 1
    assert thread_of(world.spool, second) == thread


def test_closing_a_session_asks_nobody_about_its_conversation(world: World) -> None:
    world.session()
    second, _ = world.session()
    world.new(second)
    world.run()
    world.sent.clear()
    world.records.pop()
    world.run(5)
    assert world.sent == []


@pytest.mark.parametrize("why", ["busy", "not-running", "gave-up"])
def test_a_pane_that_opens_what_another_left_does_not_wait_for_that_one(
    world: World, why: str
) -> None:
    first, _ = world.session()
    second, kept = world.session()
    left = world.new(first)
    world.run()
    world.new(first)
    world.run()
    if why == "busy":
        world.refuses[first] = PromptReason.BUSY
    elif why == "not-running":
        world.records[0] = replace(world.records[0], state=SessionState.STOP_REQUESTED)
    else:
        world.bindings.give_up(first)
        world.refuses[first] = PromptReason.DIALOG
    world.resume(second, left)
    world.run(1)
    assert world.sent[-1] == second or world.bindings.state(second).owed
    world.run(2)
    assert thread_of(world.spool, second) == left != kept


def test_the_other_pane_is_held_while_the_one_that_left_is_asked(world: World) -> None:
    """Which of the two shows it is unknown until then, so neither may be addressed."""
    first, _ = world.session()
    second, kept = world.session()
    left = world.new(first)
    world.run()
    world.new(first)
    world.run()
    lines = world.sent.count(second)
    world.shell_runs = False
    world.resume(first, left)
    world.run(1)
    assert world.sent[-1] == first
    assert world.bindings.state(second) is PendingBinding.WANTED
    assert world.sent.count(second) == lines
    world.clock += timedelta(seconds=11)
    world.shell_runs = True
    world.run()
    assert world.sent.count(second) == lines + 1, "it does not wait for a silent pane"
    assert thread_of(world.spool, second) == kept
    assert world.bindings.state(second) is PendingBinding.NONE


@pytest.mark.parametrize("minutes", [1, 60], ids=["made-between", "older-than-both"])
@pytest.mark.parametrize("sibling", ["busy", "gave-up", "not-running", "answers"])
def test_a_second_visit_is_seen_whatever_the_other_pane_does(
    world: World, minutes: int, sibling: str
) -> None:
    """Opened and left before its line was typed, then opened again."""
    first, own = world.session()
    second, kept = world.session()
    thread = world.opens(_thread(time.time() - 60 * minutes))
    world.refuses[first] = PromptReason.BUSY
    if sibling == "busy":
        world.refuses[second] = PromptReason.BUSY
    elif sibling == "gave-up":
        world.shell_runs = False
    elif sibling == "not-running":
        world.records[1] = replace(world.records[1], state=SessionState.STOP_REQUESTED)
    world.resume(first, thread)
    world.run()
    world.clock += timedelta(minutes=1)
    world.run()
    world.shell_runs = True
    world.shows[first] = own
    del world.refuses[first]
    world.run()
    assert thread_of(world.spool, first) == own
    world.resume(first, thread)
    world.run()
    assert thread_of(world.spool, first) == thread
    assert world.bindings.marked_elsewhere(first, thread) is None
    world.refuses.clear()
    world.records[1] = replace(world.records[1], state=SessionState.RUNNING)
    world.run()
    assert thread_of(world.spool, second) == kept
    assert max(world.sent.count(first), world.sent.count(second)) <= 2


def test_turns_of_one_started_by_hand_do_not_ask_the_free_pane_again(world: World) -> None:
    """Beside a busy one, which keeps the question open."""
    free, _ = world.session()
    busy, _ = world.session()
    world.refuses[busy] = PromptReason.BUSY
    by_hand = world.opens(_thread())
    for _ in range(5):
        world.turn(by_hand)
        world.run()
        world.clock += timedelta(minutes=1)
    assert world.sent == [free]
    del world.refuses[busy]
    for _ in range(3):
        world.turn(by_hand)
        world.run()
        world.clock += timedelta(minutes=1)
    # Once the busy pane has said no too, the next turn may be the free pane's own (BL-203).
    assert world.sent.count(free) <= 2 and world.sent.count(busy) <= 2
    assert world.bindings.aside(by_hand) == "foreign"


def test_a_question_taken_back_is_no_answer_from_a_pane_that_gave_none(world: World) -> None:
    """Its own new conversation is still unproven when the other pane's is claimed."""
    first, _ = world.session()
    second, _ = world.session()
    world.new(second)
    world.shell_runs = False
    world.run()
    for _ in range(2):
        world.clock += timedelta(seconds=SEEN_PATIENCE_SECONDS)
        world.run()
    assert world.bindings.state(second) is PendingBinding.GAVE_UP
    world.shell_runs = True
    world.refuses[second] = PromptReason.BUSY
    thread = world.new(first)
    world.run()
    assert thread_of(world.spool, first) == thread
    assert world.bindings.state(second) is PendingBinding.GAVE_UP
    assert world.bindings.aside(world.shows[second]) is None


def _left_while_its_question_was_owed(world: World, *, turns: int = 1) -> tuple[str, str, str]:
    """BL-203: the first pane works in an older conversation and leaves it before its own line
    can be typed, over ten seconds later. The second was asked at once and said no."""
    first, _ = world.session()
    second, _ = world.session()
    older = world.opens(_thread(time.time() - 3600))
    world.refuses[first] = PromptReason.BUSY
    world.resume(first, older)
    world.run()
    for _ in range(turns - 1):
        world.turn(older)
        world.run()
    assert world.sent == [second], "asked once, however many turns the other pane takes"
    world.clock += timedelta(minutes=1)
    world.new(first)
    del world.refuses[first]
    world.run()
    assert thread_of(world.spool, first) == world.shows[first] != older
    return first, second, older


@pytest.mark.parametrize("turns", [1, 3])
@pytest.mark.parametrize("busy", [False, True])
def test_a_conversation_left_unproven_is_asked_about_again_when_the_other_pane_opens_it(
    world: World, turns: int, busy: bool
) -> None:
    first, second, older = _left_while_its_question_was_owed(world, turns=turns)
    kept = world.shows[first]
    lines = world.sent.count(second)
    if busy:
        world.refuses[second] = PromptReason.BUSY
    world.resume(second, older)
    world.run()
    if busy:
        assert world.bindings.aside(older) is None, "the pane that shows it has yet to answer"
        del world.refuses[second]
        world.run()
    assert thread_of(world.spool, second) == older, "bound, not recorded as foreign"
    assert thread_of(world.spool, first) == kept
    assert world.sent.count(second) == lines + 1, "one more question"
    assert world.bindings.aside(older) is None


def test_a_conversation_left_unproven_and_continued_by_hand_becomes_foreign(world: World) -> None:
    first, second, older = _left_while_its_question_was_owed(world)
    shown = {first: world.shows[first], second: world.shows[second]}
    for _ in range(4):
        world.turn(older)
        world.run()
        world.clock += timedelta(minutes=1)
    assert world.bindings.aside(older) == "foreign"
    assert bound_session(world.spool, older) is None
    assert {key: thread_of(world.spool, key) for key in shown} == shown


def test_one_started_by_hand_beside_two_busy_panes_costs_each_two_lines_at_most(
    world: World,
) -> None:
    """Each late answer could otherwise open the free pane's question once more."""
    panes = [world.session()[0] for _ in range(3)]
    for key in panes[1:]:
        world.refuses[key] = PromptReason.BUSY
    by_hand = world.opens(_thread())
    for freed in (None, panes[1], None, panes[2], None, None):
        if freed is not None:
            del world.refuses[freed]
        for _ in range(2):
            world.turn(by_hand)
            world.run()
            world.clock += timedelta(minutes=1)
    assert max(world.sent.count(key) for key in panes) <= 2
    assert world.bindings.aside(by_hand) == "foreign"
    # 7.5.0 passes over an entry that ends in "?" and takes any other for a thread.
    asked = {name for key in panes for name in world.bindings.asked(key)[0]}
    assert {name for name in asked if not name.endswith("?")} == {by_hand}
