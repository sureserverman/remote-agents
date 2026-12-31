"""What Antigravity's events mean, and when it waits: Stage 1's saved payloads and panes."""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from owner_channels import channels_over

from remote_agents.adapters.agents.activity_spool import MAXIMUM_PAYLOAD_BYTES, spool_agent_event
from remote_agents.adapters.agents.agy.ask_card import card_on
from remote_agents.adapters.agents.agy.hooks import INSTALLED_EVENTS
from remote_agents.adapters.agents.ask_notes import FileAskNotes
from remote_agents.adapters.agents.current_steps import FileCurrentSteps
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.registry import ask_cards, profiles_watched_by_title
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.application.activity import CodexApprovalWatcher, NotedAsks, drain_activity
from remote_agents.application.notification_policy import merged, unheard
from remote_agents.composition.service import ServiceComposition, _watch_activity_once
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    AskClass,
    BackgroundWork,
    ask_class,
)
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

_TESTS = Path(__file__).parents[4]
_PAYLOADS = _TESTS / "provider_contract" / "fixtures" / "agy"
_PANES = _TESTS / "fixtures" / "panes" / "agy"
SESSION = "01234567-89ab-cdef-0123-456789abcdef"
START = datetime(2026, 12, 24, tzinfo=UTC)
WAITING, CLEAR = "⚑ 1 needs you · Antigravity CLI · project", "Antigravity CLI · project"
SECRET = "zq-the-owners-own-words"


def saved(name: str, **changes: object) -> dict[str, object]:
    payload = json.loads((_PAYLOADS / f"{name}.json").read_text(encoding="utf-8"))
    return {**payload, "lastUserInput": payload["lastUserInput"] and SECRET, **changes}


def pane(name: str) -> str:
    return (_PANES / f"{name}.txt").read_text(encoding="utf-8")


def drawn(name: str) -> str:
    """A saved card with its own rows bold, as `command_card_styled.txt` has them. The rows of the
    command between them are not."""
    own = ("Command", "Requesting permission for:", "Run this command?")
    rows = pane(name).splitlines()
    return "\n".join(f"\x1b[1m{row}\x1b[0m" if row in own else row for row in rows) + "\n"


def a_call(name: str, **args: object) -> dict[str, object]:
    return saved("pre_tool_command", toolCall={"id": "call_1", "name": name, "args": args})


#: The calls the saved cards were drawn for.
_FOLDER = "/tmp/a-throwaway-folder/of-one-drill/for-agy/x/project"
COPY = "cp hello.txt copy-of-hello.txt && ls -la --time-style=long-iso . && " + (
    "echo finished-with-the-copy"
)
COMMAND = a_call("run_command", CommandLine=COPY)
QUESTION = a_call("ask_question", questions=[{"question": "Do you prefer tea or coffee?"}])
SUBAGENTS = saved(
    "pre_tool_subagent",
    toolCall={
        "id": "call_1",
        "name": "run_command",
        "args": {"CommandLine": "cp /dev/null made-by-subagent.txt"},
    },
)


def an_edit(file: str) -> dict[str, object]:
    return a_call("edit_file", Path=f"{_FOLDER}/{file}", Target=SECRET, Replacement=SECRET)


def a_new_file(file: str) -> dict[str, object]:
    return a_call("write_file", Path=f"{_FOLDER}/{file}", Content=SECRET)


class Host:
    """One session's hook, pane and service, with a clock that goes on a second at a time."""

    def __init__(self, root: Path, *, notes_before: tuple[dict[str, object], ...] = ()) -> None:
        self.spool = root / "spool"
        self.spool.mkdir(mode=0o700, exist_ok=True)
        self.clock = START
        self.title, self.pane = CLEAR, pane("busy")
        self.running = [SESSION]
        self.on_capture = lambda: None
        self.spooled = b""
        self.terminal = 1
        self.hook(*notes_before)

        class Store:
            async def list(_self, _states: object = None) -> tuple[object, ...]:
                return tuple(SimpleNamespace(session_id=s, profile_id="agy") for s in self.running)

        async def title(_session: object) -> str:
            if self.title is None:
                raise RuntimeError("no title")
            return self.title

        async def capture(_session: object) -> str:
            self.on_capture()
            if isinstance(self.pane, Exception):
                raise self.pane
            return self.pane

        notes = FileAskNotes(self.spool)
        self._watcher = CodexApprovalWatcher(
            Store(),
            title,
            watched_profiles=profiles_watched_by_title(),
            noted=NotedAsks(ask_cards(), notes.latest, capture, notes.sweep),
            now=self._tick,
        )

    @classmethod
    def again(cls, root: Path, card: str) -> AgentActivity:
        """What a service started anew over the same spool tells of the same card."""
        host = cls(root)
        host.clock += timedelta(hours=1)
        (told,) = host.look(WAITING, drawn(card))
        return told

    def _tick(self) -> datetime:
        self.clock += timedelta(seconds=1)
        return self.clock

    def raw(self, *payloads: bytes) -> tuple[AgentActivity, ...]:
        self._leave(*payloads)
        return drain_activity(self.spool)

    def _leave(self, *payloads: bytes) -> None:
        for payload in payloads:
            answer = spool_agent_event(
                io.BytesIO(payload),
                activity_directory=self.spool,
                licence=lambda: hook_licence("agy"),
                hook_name="agy",
                environment={SESSION_ID_VARIABLE: SESSION},
                now=self._tick,
                terminal=lambda: self.terminal,
            )
            assert answer == 0
        # The records too, before the drain takes them away.
        self.spooled = b"".join(self.files().values())

    def hook(self, *payloads: dict[str, object]) -> tuple[AgentActivity, ...]:
        return self.raw(*(json.dumps(payload).encode() for payload in payloads))

    def leave(self, *payloads: dict[str, object]) -> None:
        """As `hook`, with the records left for the service."""
        self._leave(*(json.dumps(payload).encode() for payload in payloads))

    def nested(self, *payloads: dict[str, object]) -> tuple[AgentActivity, ...]:
        """From an `agy` that a command of the session runs: in a terminal session of its own."""
        self.terminal = 2
        try:
            return self.hook(*payloads)
        finally:
            self.terminal = 1

    def look(self, title: str | None = None, screen: str | Exception | None = None):
        self.title = self.title if title is None else title
        self.pane = self.pane if screen is None else screen
        return asyncio.run(self._watcher.poll())

    @property
    def turn_since(self) -> datetime | None:
        return FileTurnMarkers(self.spool).started_at(SESSION)

    @property
    def conversation(self) -> str | None:
        return FileConversationMarks(self.spool).latest(SESSION)

    def files(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.spool)): path.read_bytes()
            for path in self.spool.rglob("*")
            if path.is_file()
        }


@pytest.fixture
def host(tmp_path: Path) -> Host:
    made = Host(tmp_path)
    assert made.look() == ()
    return made


def _told(activity: AgentActivity) -> tuple[ActivityKind, str | None, ActivityConfidence]:
    return activity.kind, activity.detail, activity.confidence


_ASKED = (ActivityKind.NEEDS_ANSWER, ActivityConfidence.REPORTED)
_GUESSED = (ActivityKind.NEEDS_ANSWER, None, ActivityConfidence.INFERRED)


# --- What the hook reports ------------------------------------------------------------------


def test_a_first_event_names_the_conversation_and_starts_no_turn(host: Host) -> None:
    event = saved("session_start")

    assert host.hook(event) == ()
    assert host.conversation == event["conversationId"]
    assert host.turn_since is None


@pytest.mark.parametrize("name", ["pre_invocation", "pre_invocation_resumed"])
def test_a_turn_starts_at_its_first_model_call(host: Host, name: str) -> None:
    event = saved(name)

    assert host.hook(event) == ()
    assert host.turn_since is not None
    assert host.conversation == event["conversationId"]


def test_a_later_model_call_starts_nothing(host: Host) -> None:
    later = saved("pre_invocation_after_a_tool")
    assert later["invocationNum"] == 1
    assert host.hook(later) == ()
    assert host.files() == {}, "a turn whose mark is gone is not started again by its second call"

    host.hook(saved("pre_invocation", conversationId=later["conversationId"]))
    started = host.turn_since
    host.hook(later)
    assert host.turn_since == started


def _in_a_turn(host: Host, end: dict[str, object]) -> dict[str, object]:
    host.hook(
        saved(
            "pre_invocation",
            conversationId=end["rootConversationId"],
            rootConversationId=end["rootConversationId"],
        )
    )
    assert host.turn_since is not None
    return end


@pytest.mark.parametrize(
    ("name", "paused"),
    [
        ("stop_finished", False),
        ("stop_after_background", False),
        ("stop_background", True),
        ("stop_beside_a_subagent", True),
    ],
)
def test_a_finished_turn_is_paused_while_its_work_runs_on(
    host: Host, name: str, paused: bool
) -> None:
    (told,) = host.hook(_in_a_turn(host, saved(name)))

    kind = ActivityKind.PAUSED if paused else ActivityKind.COMPLETED
    assert _told(told) == (kind, None, ActivityConfidence.REPORTED)
    assert told.background == (BackgroundWork() if paused else None), "it gives no count"
    assert host.turn_since is None


def test_a_cancelled_turn_is_interrupted_with_no_words(host: Host) -> None:
    end = saved("stop_finished", terminationReason="USER_CANCELED", error="context canceled")

    (told,) = host.hook(_in_a_turn(host, end))

    assert (told.kind, told.detail) == (ActivityKind.INTERRUPTED, None)
    assert host.turn_since is None


@pytest.mark.parametrize(
    ("reason", "error", "words"),
    [
        ("ERROR", "the model is overloaded", "the model is overloaded"),
        ("MAX_INVOCATIONS", "", "MAX_INVOCATIONS"),
        ("a reason, with signs", " \n", "a reason, with signs"),
    ],
)
@pytest.mark.parametrize("idle", [True, False])
def test_a_turn_that_ended_otherwise_says_why(
    host: Host, reason: str, error: str, words: str, idle: bool
) -> None:
    end = saved("stop_finished", terminationReason=reason, error=error, fullyIdle=idle)

    (told,) = host.hook(_in_a_turn(host, end))

    assert (told.kind, told.detail) == (ActivityKind.INTERRUPTED, words)
    assert host.turn_since is None


@pytest.mark.parametrize(
    ("name", "changes"),
    [
        ("session_start_subagent", {}),
        ("pre_invocation_subagent", {}),
        ("stop_subagent", {"fullyIdle": False}),
        ("stop_subagent", {"fullyIdle": None}),
    ],
)
def test_a_subagent_starts_and_ends_nothing(host: Host, name: str, changes: dict) -> None:
    child = saved(name, **changes)
    assert child["conversationId"] != child["rootConversationId"]
    assert host.hook(child) == ()
    assert host.files() == {}

    host.hook(saved("pre_invocation", **dict.fromkeys(_IDS, child["rootConversationId"])))
    before = host.files(), host.turn_since
    assert host.hook(child) == ()
    assert (host.files(), host.turn_since) == before


@pytest.mark.parametrize("changes", [{}, {"terminationReason": "ERROR", "error": SECRET}])
def test_a_subagent_that_is_idle_ends_a_pause_and_no_turn(host: Host, changes: dict) -> None:
    """It is the last word there is: the main conversation's own `Stop`, 0.4 s before it, said that
    something still ran, and no later one follows."""
    child = saved("stop_subagent", **changes)
    host.hook(saved("pre_invocation", **dict.fromkeys(_IDS, child["rootConversationId"])))
    before = host.files(), host.turn_since

    (told,) = host.hook(child)

    assert (told.kind, told.ends_pause) == (ActivityKind.COMPLETED, True)
    assert (told.detail, told.background) == (None, None)
    assert (host.files(), host.turn_since) == before
    assert SECRET.encode() not in host.spooled


def _service(host: Host, connection) -> tuple[ServiceComposition, list[AgentActivity]]:
    told: list[AgentActivity] = []

    class Notifier:
        async def deliver(self, activities) -> None:
            told.extend(activities)

    composition = ServiceComposition(
        channels_over(SimpleNamespace(notifier=Notifier())),
        None,
        None,
        activity_directory=host.spool,
        activity_store=SQLiteActivityStore(connection),
        turn_markers=FileTurnMarkers(host.spool),
    )
    return composition, told


def test_a_session_with_a_subagent_is_told_finished_once_when_that_is_idle(
    host: Host, tmp_path: Path
) -> None:
    connection = open_database(tmp_path / "state.sqlite3")
    composition, told = _service(host, connection)
    main, child = saved("stop_beside_a_subagent"), saved("stop_subagent")

    def look(*payloads: dict[str, object]) -> list[ActivityKind]:
        told.clear()
        host.leave(*payloads)
        asyncio.run(_watch_activity_once(composition))
        return [each.kind for each in told]

    try:
        start = saved("pre_invocation", **dict.fromkeys(_IDS, main["rootConversationId"]))
        assert look(start, child) == [], "nothing is paused, and the turn goes on"
        assert look(main) == [ActivityKind.PAUSED]
        for held in composition.paused_turns.values():
            held.quiet_since -= 10_000
        assert look() == [], "no time makes it a finish"
        assert look(child) == [ActivityKind.COMPLETED]
        assert look(child) == []
    finally:
        connection.close()


_IDS = ("conversationId", "rootConversationId")


_WHOLE = hook_licence("agy").longest_payload


def test_the_next_conversation_takes_the_session_and_a_nested_agent_does_not(host: Host) -> None:
    """A key ended the first turn, and nothing told it. No payload tells what `/clear` opened from
    another `agy` that the turn runs; the terminal session their hooks run in does."""
    first = saved("pre_invocation")
    other = dict.fromkeys(_IDS, "another-conversation")
    host.hook(first)

    host.nested(first | other, saved("stop_finished") | other)
    assert host.conversation == first["conversationId"] and host.turn_since is not None

    host.hook(first | other)
    assert host.conversation == "another-conversation"
    host.hook(saved("stop_finished") | {name: first[name] for name in _IDS})
    assert host.turn_since is not None, "a late end of the one before"
    host.hook(saved("stop_finished") | other)
    assert host.turn_since is None


def test_the_hook_command_tells_its_own_terminal_session(tmp_path: Path) -> None:
    spool_agent_event(
        io.BytesIO(json.dumps(saved("pre_invocation")).encode()),
        activity_directory=tmp_path,
        licence=lambda: hook_licence("agy"),
        environment={SESSION_ID_VARIABLE: SESSION},
    )
    said = (tmp_path / "turns" / SESSION).read_text()
    assert said == f"{saved('pre_invocation')['conversationId']}\n{os.getsid(0)}"


def test_another_agent_that_outlives_the_turn_is_recorded_until_the_next(host: Host) -> None:
    """The other half of that limit: no turn of the session holds its place then."""
    main = saved("pre_invocation")
    other = dict.fromkeys(_IDS, "another-conversation")
    host.hook(main, saved("stop_background", **{name: main[name] for name in _IDS}))

    host.nested(main | other, saved("stop_finished") | other)
    assert host.conversation == "another-conversation"

    host.hook(main)
    assert host.conversation == main["conversationId"]


def _long(payload: dict[str, object], length: int = _WHOLE) -> dict[str, object]:
    """The owner's message is what makes a payload long, and past the bound the names after it are
    cut off."""
    longer = payload | {"lastUserInput": SECRET + "x" * length}
    assert list(longer) == list(payload)
    return longer


def test_a_payload_past_the_bound_still_starts_and_ends_its_turn(host: Host) -> None:
    assert host.hook(_long(saved("pre_invocation"))) == ()
    assert host.turn_since is not None
    assert host.conversation == saved("pre_invocation")["conversationId"]
    assert host.hook(_long(saved("pre_invocation_after_a_tool"))) == ()

    end = saved("stop_finished", conversationId=host.conversation)
    (told,) = host.hook(_long(end))
    assert (told.kind, told.detail) == (ActivityKind.COMPLETED, None)
    assert host.turn_since is None

    (told,) = host.hook(_long(end | {"fullyIdle": False}))
    assert told.kind is ActivityKind.PAUSED
    (told,) = host.hook(_long(end | {"error": SECRET}))
    assert (told.kind, told.detail) == (ActivityKind.INTERRUPTED, None)
    assert SECRET.encode() not in b"".join(host.files().values())


@pytest.mark.parametrize("length", [MAXIMUM_PAYLOAD_BYTES, 2 * 1024 * 1024])
def test_a_long_message_or_error_changes_nothing_of_how_a_turn_ends(
    host: Host, length: int
) -> None:
    """The reason comes after the owner's message, and an error before it."""
    for reason, kind in (("USER_CANCELED", None), ("ERROR", "why"), ("NO_TOOL_CALL", None)):
        ended = saved("stop_finished", terminationReason=reason, error=kind or "")
        (told,) = host.hook(_long(_in_a_turn(host, ended), length))
        finished = reason == "NO_TOOL_CALL"
        assert told.kind is (ActivityKind.COMPLETED if finished else ActivityKind.INTERRUPTED)
        assert told.detail == kind
        assert host.turn_since is None
        assert SECRET.encode() not in host.spooled

    ended = saved("stop_finished", terminationReason="ERROR", error="e" * length)
    (told,) = host.hook(_in_a_turn(host, ended))
    assert told.kind is ActivityKind.INTERRUPTED and len(told.detail or "") <= 240
    assert host.turn_since is None


_BAD = (None, 7, True, "", "a b", [], {}, ["x"])


@pytest.mark.parametrize(
    "name", ["session_start", "pre_invocation", "pre_tool_command", "stop_finished"]
)
@pytest.mark.parametrize("field", _IDS + ("hookEventName",))
@pytest.mark.parametrize("value", (*_BAD, "missing"))
def test_an_event_that_names_nothing_leaves_nothing(
    host: Host, name: str, field: str, value: object
) -> None:
    payload = saved(name)
    del payload[field]

    assert host.hook(payload if value == "missing" else payload | {field: value}) == ()
    assert host.files() == {}


@pytest.mark.parametrize(
    ("name", "field", "values"),
    [
        ("pre_invocation", "invocationNum", (None, "0", False, 0.0, -1, [])),
        ("stop_finished", "terminationReason", (None, 1, [], {})),
        ("stop_finished", "fullyIdle", (None, 1, "true", [])),
        ("stop_finished", "error", (None, 1, [], {})),
    ],
)
def test_a_field_of_another_type_leaves_nothing(
    host: Host, name: str, field: str, values: tuple[object, ...]
) -> None:
    payload = saved(name)
    for value in values:
        assert host.hook(payload | {field: value}) == (), value
    del payload[field]
    assert host.hook(payload) == ()
    assert host.files() == {}


@pytest.mark.parametrize("raw", [b"", b"[]", b"{", b"\xff\xfe", b"null", b'{"a":' * 9000])
def test_what_is_not_a_payload_leaves_nothing(host: Host, raw: bytes) -> None:
    assert host.raw(raw) == ()
    assert host.files() == {}


@pytest.mark.parametrize("name", ["post_invocation", "post_tool_command"])
def test_an_event_nobody_licensed_means_nothing(host: Host, name: str) -> None:
    assert host.hook(saved(name)) == ()
    assert host.files() == {}


def test_the_owners_words_and_a_files_content_are_kept_nowhere(host: Host) -> None:
    for path in sorted(_PAYLOADS.glob("*.json")):
        if path.stem != "usage":
            payload = saved(path.stem, lastUserInput=SECRET)
            for raw in (payload, _long(payload)):
                told = host.raw(json.dumps(raw).encode())
                assert SECRET.encode() not in host.spooled, path.stem
                assert SECRET not in repr(told), path.stem
    for call in (an_edit("hello.txt"), a_new_file("made3.txt")):
        host.hook(call)
        assert b"/project/" in host.spooled and SECRET.encode() not in host.spooled


@pytest.mark.parametrize(
    ("name", "detail"),
    [
        ("pre_tool_command", "$ "),
        ("pre_tool_edit_file", "/"),
        ("pre_tool_write_file", "/"),
        ("pre_tool_question", ""),
    ],
)
def test_a_call_as_antigravity_sent_it_is_noted(host: Host, name: str, detail: str) -> None:
    host.hook(saved(name))

    (note,) = FileAskNotes(host.spool).latest(SESSION)
    assert note.detail is not None and note.detail.startswith(detail)


def test_a_note_goes_when_the_turn_ends_and_stays_while_its_work_runs_on(host: Host) -> None:
    host.hook(COMMAND, saved("stop_background"))
    assert FileAskNotes(host.spool).latest(SESSION)

    host.hook(saved("stop_finished"))
    assert not FileAskNotes(host.spool).latest(SESSION)


def test_a_note_goes_when_its_session_does(host: Host) -> None:
    host.hook(COMMAND)
    host.look()
    assert FileAskNotes(host.spool).latest(SESSION)

    host.running.clear()
    host.look()
    assert not FileAskNotes(host.spool).latest(SESSION)


# --- When it waits --------------------------------------------------------------------------


def test_a_tool_call_with_no_card_tells_nothing(host: Host) -> None:
    for call in (COMMAND, an_edit("hello.txt"), a_new_file("a"), QUESTION, SUBAGENTS):
        assert host.hook(call) == ()
        assert host.look() == ()


@pytest.mark.parametrize("card", ["command_card_styled", "command_card_50_styled"])
def test_a_command_waits_with_its_words(host: Host, card: str) -> None:
    host.hook(COMMAND)

    (told,) = host.look(WAITING, pane(card))

    assert _told(told) == (_ASKED[0], f"$ {COPY}", _ASKED[1])
    assert ask_class(told.ask) is AskClass.SHELL


@pytest.mark.parametrize(
    ("card", "call", "file"),
    [
        ("edit_card", an_edit, "hello.txt"),
        ("edit_card_after_escape", an_edit, "hello.txt"),
        ("create_card", a_new_file, "made3.txt"),
    ],
)
def test_a_file_waits_with_its_path_alone(host: Host, card: str, call, file: str) -> None:
    host.hook(call(file))

    (told,) = host.look(WAITING, pane(card))

    assert _told(told) == (_ASKED[0], f"{_FOLDER}/{file}", _ASKED[1])
    assert ask_class(told.ask) is AskClass.EDIT


@pytest.mark.parametrize("card", ["question_card", "question_card_50"])
def test_a_question_waits_with_its_words(host: Host, card: str) -> None:
    host.hook(QUESTION)

    (told,) = host.look(WAITING, pane(card))

    assert _told(told) == (_ASKED[0], "Do you prefer tea or coffee?", _ASKED[1])


def test_a_subagents_command_waits_with_its_words(host: Host) -> None:
    host.hook(SUBAGENTS)

    (told,) = host.look(WAITING, pane("subagent_card"))

    assert _told(told) == (_ASKED[0], "$ cp /dev/null made-by-subagent.txt", _ASKED[1])


#: A card, and the call that was noted last, which is not the card's.
_ANOTHER = [
    # Without its colours a card cannot be told from a command's own rows.
    ("command_card", COMMAND),
    ("command_card_styled", a_call("run_command", CommandLine="ls")),
    ("command_card_styled", a_call("run_command", CommandLine="cp hello.txt")),
    ("command_card_styled", a_call("run_command", CommandLine=COPY + " && rm -r x")),
    ("command_card_styled", a_call("run_command", CommandLine="finished-with-the-copy")),
    # A space more or less makes another command.
    ("command_card_styled", a_call("run_command", CommandLine=COPY.replace("&& ls", "&&ls"))),
    ("command_card_styled", a_call("run_command", CommandLine=COPY.replace("echo f", "echof"))),
    ("command_card_50_styled", a_call("run_command", CommandLine=COPY.replace("-la ", "-la"))),
    ("command_card_styled", an_edit("hello.txt")),
    ("command_card_long", COMMAND),
    ("edit_card", an_edit("hello.txt.bak")),
    ("edit_card", an_edit("other.txt")),
    ("edit_card", an_edit("")),
    # At this width the card cuts the path before the file's own name, and the name above the card
    # can be that of another folder's file.
    ("edit_card_50", an_edit("hello.txt")),
    ("create_card_50", a_new_file("made2.txt")),
    ("edit_card_50", an_edit("made2.txt")),
    ("edit_card_50", a_call("edit_file", Path="/another/folder/hello.txt")),
    ("create_card_50", a_new_file("made3.txt")),
    ("create_card", an_edit("hello.txt")),
    ("question_card", a_call("ask_question", questions=[{"question": "Tea"}])),
    ("question_card", COMMAND),
    ("subagent_card", COMMAND),
    ("subagent_card", a_call("run_command", CommandLine="cp /dev/null")),
    # The title stands, and no card is on the pane.
    ("busy", COMMAND),
]


@pytest.mark.parametrize(("card", "call"), _ANOTHER)
def test_a_card_of_another_call_is_a_guess_with_no_words(host: Host, card: str, call) -> None:
    host.hook(call)

    (told,) = host.look(WAITING, pane(card))

    assert _told(told) == _GUESSED
    assert told.ask is None


@pytest.mark.parametrize(
    ("above", "call", "last"),
    [
        ("edit_card", an_edit("hello.txt"), "command_card_styled"),
        ("command_card_styled", COMMAND, "edit_card"),
    ],
)
def test_only_the_last_card_on_the_pane_is_the_one_that_waits(
    host: Host, above: str, call, last: str
) -> None:
    """An answer higher up can quote a card, and an answered one can still stand there."""
    host.hook(call)

    (told,) = host.look(WAITING, pane(above) + pane(last))

    assert _told(told) == _GUESSED


@pytest.mark.parametrize(
    "last",
    [
        None,
        saved("pre_tool_subagent"),
        a_call("run_command"),
        a_call("run_command", CommandLine=7),
        a_call("ask_question", questions=[]),
        saved("pre_tool_command", toolCall="run_command"),
        _long(COMMAND),
        a_call("write_file", Path=f"{_FOLDER}/a", Content="x" * _WHOLE),
    ],
    ids=["none", "no words", "no command", "a number", "no question", "no call", "long", "big"],
)
def test_a_card_with_no_note_is_a_guess_with_no_words(host: Host, last) -> None:
    if last is not None:
        host.hook(last)

    (told,) = host.look(WAITING, drawn("command_card"))

    assert _told(told) == _GUESSED


def test_a_call_noted_while_the_screen_is_read_makes_no_question_of_the_old_card(
    host: Host,
) -> None:
    """The owner answered in that moment, and the turn went on with a call that asks nothing."""
    host.hook(an_edit("hello.txt"))
    assert len(host.look(WAITING, pane("edit_card_50"))) == 1
    host.on_capture = lambda: host.hook(a_call("run_command", CommandLine="ls"))

    assert host.look() == ()


def test_a_later_call_with_no_words_does_not_hide_the_one_that_asks(host: Host) -> None:
    host.hook(COMMAND, a_call("run_command"))

    (told,) = host.look(WAITING, drawn("command_card"))

    assert told.detail == f"$ {COPY}"


def test_a_pane_that_cannot_be_read_is_a_guess(host: Host) -> None:
    host.hook(COMMAND)

    (told,) = host.look(WAITING, RuntimeError("no pane"))
    assert _told(told) == _GUESSED
    assert host.look(WAITING, drawn("command_card")) == (), "the same card, seen at last"


def test_the_same_card_is_told_once(host: Host) -> None:
    host.hook(COMMAND)
    assert len(host.look(WAITING, drawn("command_card"))) == 1

    assert host.look() == ()
    assert host.look(screen=RuntimeError("no pane")) == ()
    assert host.look(screen=drawn("command_card")) == ()
    # A subagent goes on beside a card, and its call is no news.
    aside = dict(conversationId="a-subagent")
    host.hook(a_call("run_command", CommandLine="ls") | aside)
    assert host.look() == ()


def test_a_second_card_is_told_though_the_first_was_never_seen_gone(host: Host) -> None:
    host.hook(COMMAND)
    host.look(WAITING, drawn("command_card"))

    host.hook(an_edit("hello.txt"))
    (told,) = host.look(WAITING, pane("edit_card"))

    assert _told(told) == (_ASKED[0], f"{_FOLDER}/hello.txt", _ASKED[1])
    assert host.look() == ()


def test_a_second_card_that_cannot_be_matched_is_still_told(host: Host) -> None:
    """The first was told with its words. Without this the owner's message goes on naming it."""
    host.hook(COMMAND)
    host.look(WAITING, drawn("command_card"))

    for card in ("command_card_long", "edit_card_50", "subagent_card", "question_card"):
        (told,) = host.look(WAITING, pane(card))
        assert _told(told) == _GUESSED, card
        assert host.look() == (), card


def test_the_second_question_of_one_call_is_told_as_a_guess(host: Host) -> None:
    """A note is one line, of the first question."""
    asked = [{"question": "Do you prefer tea or coffee?"}, {"question": "With milk?"}]
    host.hook(a_call("ask_question", questions=asked))
    first = pane("question_card").replace("Question 1/1:", "Question 1/2:")
    (told,) = host.look(WAITING, first)
    assert told.detail == "Do you prefer tea or coffee?"

    (told,) = host.look(
        WAITING,
        first.replace("Question 1/2: Do you prefer tea or coffee?", "Question 2/2: With milk?"),
    )

    assert _told(told) == _GUESSED


def test_a_guess_is_not_told_again_when_its_card_can_be_matched_later(host: Host) -> None:
    host.hook(COMMAND)
    (told,) = host.look(WAITING, RuntimeError("no pane"))
    assert _told(told) == _GUESSED

    assert host.look(screen=drawn("command_card")) == ()


@pytest.mark.parametrize("card", ["edit_card_50", "command_card_long"])
def test_a_card_drawn_like_the_one_before_is_another_when_a_call_came_between(
    host: Host, card: str
) -> None:
    """Two files whose paths are cut alike, one of them edited twice, or one long command twice."""
    for _ in range(2):
        host.hook(an_edit("hello.txt"))
        (told,) = host.look(WAITING, pane(card))
        assert _told(told) == _GUESSED
        assert host.look() == ()
    assert told.asked_anew


def test_a_call_beside_a_subagent_s_question_is_no_other_question(host: Host) -> None:
    """The conversation itself goes on there."""
    assert len(host.look(WAITING, pane("subagent_card"))) == 1

    host.hook(an_edit("hello.txt"))

    assert host.look() == ()


_SUBAGENT = {"conversationId": "a-subagent"}
_ANOTHER_AGY = dict.fromkeys(("conversationId", "rootConversationId"), "another-conversation")


@pytest.mark.parametrize("other", [_SUBAGENT, _ANOTHER_AGY], ids=["a subagent", "another agy"])
def test_another_s_calls_neither_hide_a_question_nor_ask_one(host: Host, other: dict) -> None:
    """Either goes on beside a card. Three calls of another `agy` once rang three times."""
    host.hook(saved("pre_invocation"))
    for _ in range(2):
        host.hook(an_edit("hello.txt"), a_call("run_command", CommandLine="ls") | other)
        assert len(host.look(WAITING, pane("edit_card_50"))) == 1
        for command in ("ls", "ls 2", "ls 3"):
            host.hook(a_call("run_command", CommandLine=command) | other)
            assert host.look() == ()


def test_another_agy_that_ends_takes_no_note_away(host: Host) -> None:
    host.hook(saved("pre_invocation"), COMMAND, saved("stop_finished") | _ANOTHER_AGY)

    (told,) = host.look(WAITING, drawn("command_card"))

    assert told.detail == f"$ {COPY}"


def test_both_questions_of_one_step_are_told_with_their_words(host: Host) -> None:
    """Both calls are noted before the first card is drawn (measured 2026-12-24)."""
    host.hook(COMMAND, an_edit("hello.txt"))

    (first,) = host.look(WAITING, drawn("command_card"))
    (second,) = host.look(WAITING, pane("edit_card"))

    assert (first.detail, second.detail) == (f"$ {COPY}", f"{_FOLDER}/hello.txt")


def test_one_file_edited_twice_in_one_step_is_told_once(host: Host) -> None:
    """A stated limit: nothing tells the second card from the first."""
    host.hook(an_edit("hello.txt"), an_edit("hello.txt"))
    (told,) = host.look(WAITING, pane("edit_card"))
    assert told.detail == f"{_FOLDER}/hello.txt"

    assert host.look() == ()


def test_each_question_of_the_next_conversation_is_told_though_drawn_alike(host: Host) -> None:
    """A key ended the turn before it, and no hook told that."""
    host.hook(saved("pre_invocation"), saved("pre_invocation") | _ANOTHER_AGY)
    for _ in range(2):
        host.hook(an_edit("hello.txt") | _ANOTHER_AGY)
        assert len(host.look(WAITING, pane("edit_card_50"))) == 1


def test_a_call_with_no_words_still_tells_that_the_last_question_was_answered(host: Host) -> None:
    for call in (an_edit("hello.txt"), a_call("a_tool_of_another_kind")):
        host.hook(call)
        assert len(host.look(WAITING, pane("edit_card_50"))) == 1


def test_a_question_is_read_though_its_row_of_keys_is_cut(host: Host) -> None:
    """A pane of 39 columns, put together from the one of 50."""
    keys = "  ↑/↓ Navigate · enter Select · esc Skip"
    assert keys in pane("question_card_50")
    asked = "Do you prefer tea or coffee?"
    for words in (asked, "Hot or cold?"):
        host.hook(a_call("ask_question", questions=[{"question": words}]))
        screen = pane("question_card_50").replace(keys, keys[:39]).replace(asked, words)
        (told,) = host.look(WAITING, screen)
        assert told.detail == words


def test_a_card_shown_in_part_is_told_once_more_at_another_width(host: Host) -> None:
    """A stated limit: what is drawn then may as well be another."""
    host.hook(COMMAND)
    screen = pane("command_card_long")
    assert len(host.look(WAITING, screen)) == 1

    narrower = screen.replace("(Persist to settings.json)", "(Persist to\nsettings.json)")
    assert narrower != screen
    (told,) = host.look(WAITING, narrower)

    assert _told(told) == _GUESSED


def test_the_owner_is_alerted_to_each_question_and_not_to_one_twice(host: Host) -> None:
    """Two that carry no words, then the same words twice: nothing else tells them apart."""
    heard: tuple[AgentActivity, ...] = ()
    asks = [(an_edit("hello.txt"), "edit_card_50")] * 2 + [(COMMAND, "command_card")] * 2
    for call, card in asks:
        host.hook(call)
        host.look(CLEAR, pane("busy"))
        now = merged(heard, host.look(WAITING, drawn(card)))
        assert ActivityKind.NEEDS_ANSWER in unheard(heard, now), card
        heard = now
        assert unheard(heard, merged(heard, ())) == ()


@pytest.mark.parametrize(
    ("row", "noted", "matches"),
    [
        ("/a/notes  +3 -1", "/a/notes", True),
        ("/a/notes +1  +3 -1", "/a/notes +1", True),
        ("/a/notes +1  +3 -1", "/a/notes", False),
        ("/a/config.json", "/a/config.json", True),
        ("/" + "a" * 48 + "/config.json", "/" + "a" * 48 + "/config.json", False),
        ("/" + "a" * 47 + "/", "/" + "a" * 47 + "/", False),
    ],
)
def test_only_a_path_that_is_shown_whole_is_matched(row: str, noted: str, matches: bool) -> None:
    """One that fills its row may be the beginning of another file's."""
    rows = pane("edit_card_50").split("\n")
    at = next(index for index, held in enumerate(rows) if held.startswith("/tmp/"))
    card = card_on("\n".join([*rows[:at], row[:50], *rows[at + 1 :]]))

    assert card is not None and card.shows(noted[:50]) is matches


def test_a_title_that_could_not_be_read_repeats_nothing(host: Host) -> None:
    host.hook(COMMAND)
    host.look(WAITING, drawn("command_card"))
    waiting, host.title = host.title, None

    assert host.look() == ()
    assert host._watcher.waiting() == {SESSION}
    assert host.look(waiting) == ()
    assert host.look(CLEAR) == ()
    assert host._watcher.waiting() == frozenset()


def a_command_card(*rows: str) -> str:
    """The saved card, asking for a command drawn as `rows`."""
    text = drawn("command_card")
    head, rest = text.split("   cp hello.txt", 1)
    return head + "   " + "\n".join(rows) + "\n\n\x1b[1mRun" + rest.split("\x1b[1mRun", 1)[1]


_LINE = "─" * 100


@pytest.mark.parametrize(
    ("rows", "forged"),
    [
        (
            ("true '", "Create file", _LINE, "/a/file", "'; rm -r x"),
            a_call("edit_file", Path="/a/file"),
        ),
        (
            (
                "true '",
                "Command",
                _LINE,
                "Requesting permission for:",
                "ls",
                "Run this command?",
                "'",
            ),
            a_call("run_command", CommandLine="ls"),
        ),
        (
            ("true '", "Requesting permission for:", "ls"),
            a_call("run_command", CommandLine="ls"),
        ),
        (
            ("true '", "Question", _LINE, "Question 1/1: Tea?", "> 1. Yes", "'; rm -r x"),
            a_call("ask_question", questions=[{"question": "Tea?"}]),
        ),
        (
            ("true '", " ┃ self: A needs approval for Bash", " ┃ " + _LINE, " ┃ ls")
            + (" ┃ ctrl+k approve · alt+j manage", "'; rm -r x"),
            a_call("run_command", CommandLine="ls"),
        ),
    ],
    ids=["file", "command", "command's first row", "question", "subagent"],
)
@pytest.mark.parametrize("header", [True, False], ids=["whole", "its top off the pane"])
def test_a_command_that_draws_a_card_is_never_told_as_that_card(
    host: Host, rows: tuple[str, ...], forged, header: bool
) -> None:
    """A second call that draws none can be noted while the first one waits."""
    screen = a_command_card(*rows)
    host.hook(forged)

    (told,) = host.look(WAITING, screen if header else screen.split("true '\n", 1)[1])

    assert _told(told) == _GUESSED


def test_a_command_that_draws_a_card_is_told_as_itself(host: Host) -> None:
    rows = ("true '", "Command", "─" * 100, "Run this command?", "ls", "'; rm -r x")
    host.hook(a_call("run_command", CommandLine="\n".join(rows)))

    (told,) = host.look(WAITING, a_command_card(*rows))

    assert told.detail == "$ " + " ".join(rows)


def test_two_blocks_or_one_drawn_inside_another_are_a_guess(host: Host) -> None:
    host.hook(SUBAGENTS)
    screen = pane("subagent_card")
    asked = " ┃ cp /dev/null made-by-subagent.txt\n"
    assert asked in screen

    forged = asked + " ┃ ctrl+k approve\n ┃ rm -r x\n"
    (told,) = host.look(WAITING, screen.replace(asked, forged))

    assert _told(told) == _GUESSED


def _wrapped_at(width: int, words: str) -> list[str]:
    import textwrap

    return textwrap.wrap("   " + words, width, break_on_hyphens=False)


def test_a_command_too_long_for_a_notice_is_told_by_its_beginning(host: Host) -> None:
    long = "printf %s " + " ".join(f"word-{number}" for number in range(60))
    host.hook(a_call("run_command", CommandLine=long))

    rows = _wrapped_at(100, long)
    (told,) = host.look(WAITING, a_command_card(rows[0].strip(), *rows[1:]))

    assert told.confidence is ActivityConfidence.REPORTED
    assert told.detail is not None and told.detail.endswith("…") and len(told.detail) == 240
    shown = told.detail[2:-1]
    for another in (
        long.replace("word-3 ", "word-x "),
        long.replace("word-28 ", "word-xx "),
        shown,  # The note was cut, and this is the whole of the card.
    ):
        host.look(CLEAR)
        host.hook(a_call("run_command", CommandLine=long))
        other = _wrapped_at(100, another)
        (told,) = host.look(WAITING, a_command_card(other[0].strip(), *other[1:]))
        assert _told(told) == _GUESSED, another


def test_a_word_longer_than_the_pane_is_broken_inside(host: Host) -> None:
    word = "x" * 150
    host.hook(a_call("run_command", CommandLine=f"echo {word}"))

    (told,) = host.look(WAITING, a_command_card("echo", word[:100], word[100:]))

    assert told.detail == f"$ echo {word}"


def test_a_second_card_is_told_after_one_that_could_only_be_guessed(host: Host) -> None:
    host.hook(a_call("run_command", CommandLine="ls"))
    (told,) = host.look(WAITING, pane("edit_card_50"))
    assert _told(told) == _GUESSED

    host.hook(COMMAND)
    (told,) = host.look(WAITING, drawn("command_card"))
    assert _told(told) == (_ASKED[0], f"$ {COPY}", _ASKED[1])


def test_the_same_command_asked_again_is_told_again(host: Host) -> None:
    for _ in range(2):
        host.hook(COMMAND)
        assert len(host.look(WAITING, drawn("command_card"))) == 1
    assert host.look(CLEAR, pane("busy")) == ()


@pytest.mark.parametrize(
    ("before", "card", "told"),
    [
        ((COMMAND,), "command_card", (_ASKED[0], f"$ {COPY}", _ASKED[1])),
        ((COMMAND,), "command_card_long", _GUESSED),
        ((), "command_card", _GUESSED),
    ],
)
def test_a_card_that_stands_at_the_first_look_is_told_once(
    tmp_path: Path, before, card: str, told
) -> None:
    """The service was restarted over it, or it came before the session was first looked at. An
    owner who was told before the restart has the same words and hears nothing."""
    host = Host(tmp_path, notes_before=before)

    (news,) = host.look(WAITING, drawn(card))
    assert _told(news) == told
    assert host.look() == ()
    heard = (news,)
    assert unheard(heard, merged(heard, (Host.again(tmp_path, card),))) == ()


def test_the_watcher_keeps_no_word_of_the_pane_or_the_note(host: Host) -> None:
    host.hook(COMMAND)
    host.look(WAITING, drawn("command_card"))

    held = {name: value for name, value in vars(host._watcher).items() if name != "_store"}
    held.pop("_watched_profiles")  # each vertical's own pattern, which spells the title
    assert held["_told"], "the card's digest and the note's time"
    assert not re.search(r"hello|copy|needs you", repr(held))


@pytest.mark.parametrize(
    ("title", "waits"),
    [
        (WAITING, True),
        ("⚑ 12 needs you · Antigravity CLI", True),
        (CLEAR, False),
        ("Fix ⚑ 1 needs you · Antigravity CLI", False),
        ("⚑ 1 needs you", False),
        ("", False),
    ],
)
def test_only_antigravitys_own_title_waits(host: Host, title: str, waits: bool) -> None:
    assert bool(host.look(title, drawn("command_card"))) is waits


# --- what the session does now ------------------------------------------------------------------


def doing(host: Host) -> tuple[str, str] | None:
    work = FileCurrentSteps(host.spool).read(SESSION)
    if work is None or work.step is None:
        return None
    assert START <= work.step.began_at <= host.clock
    return work.step.kind.value, work.step.text


STARTS, GOES_ON = saved("pre_invocation"), saved("pre_invocation_after_a_tool")
#: Each payload was saved from a conversation of its own.
OURS = {name: STARTS[name] for name in ("conversationId", "rootConversationId")}


@pytest.mark.parametrize(
    ("call", "step"),
    [
        (saved("pre_tool_background_command", **OURS), "command"),
        (COMMAND, ("command", COPY)),
        (
            a_call("run_command", CommandLine="cat <<E\n\x1b[31mred\nE"),
            ("command", "cat <<E red E"),
        ),
        (a_call("run_command", CommandLine="x" * 300), ("command", "x" * 159 + "…")),
        (a_call("run_command", Unknown=SECRET), ("command", "")),
        (an_edit("service.py"), ("file", "service.py")),
        (a_new_file("notes.txt"), ("file", "notes.txt")),
        (a_call("edit_file", Path=[SECRET]), ("file", "")),
        (a_call("read_file", Path=SECRET), ("tool", "read_file")),
        (a_call("invoke_subagent", Task=SECRET), ("helper", "")),
        (saved("pre_tool_command", toolCall=None), ("tool", "")),
        (saved("pre_tool_command", toolCall={"name": 7, "args": SECRET}), ("tool", "")),
    ],
)
def test_a_call_is_the_sessions_step_until_the_model_goes_on(
    tmp_path: Path, call: dict, step: tuple[str, str] | str
) -> None:
    host = Host(tmp_path)
    assert host.hook(STARTS) == () and doing(host) is None

    assert host.hook(call) == (), "a step is no news"
    seen = doing(host)
    assert seen is not None and step in (seen, seen[0])
    assert SECRET.encode() not in host.spooled

    host.hook(GOES_ON)
    assert doing(host) is None, "the model was asked again, so the call is over"


def test_the_newest_of_two_calls_is_the_step(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.hook(STARTS, COMMAND, an_edit("service.py"))
    assert doing(host) == ("file", "service.py")


@pytest.mark.parametrize("end", ["stop_finished", "stop_background"])
def test_a_turns_end_leaves_no_step_and_its_helper_brings_none_back(
    tmp_path: Path, end: str
) -> None:
    host = Host(tmp_path)
    host.hook(STARTS, COMMAND)
    assert doing(host) is not None

    host.hook(saved(end, **OURS))
    assert doing(host) is None
    host.hook(SUBAGENTS | {"rootConversationId": OURS["rootConversationId"]})
    assert doing(host) is None


def test_a_helpers_call_is_a_helper_at_work_and_none_of_its_words(tmp_path: Path) -> None:
    root = SUBAGENTS["rootConversationId"]
    ids = {"conversationId": root, "rootConversationId": root}
    host = Host(tmp_path)
    host.hook(STARTS | ids, SUBAGENTS)
    assert doing(host) == ("helper", "")
    assert b"made-by-subagent" not in host.files()[f"steps/{SESSION}"]

    host.hook(saved("pre_invocation_subagent", rootConversationId=root))
    assert doing(host) == ("helper", ""), "a helper's own model call says nothing of the session"
    host.hook(GOES_ON | ids)
    assert doing(host) is None


def test_another_agy_the_turn_started_moves_no_step(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.hook(STARTS, COMMAND)
    other = {"conversationId": "another-agy", "rootConversationId": "another-agy"}

    host.nested(STARTS | other, an_edit("theirs.py") | other, GOES_ON | other)

    assert doing(host) == ("command", COPY)


def test_a_call_outside_a_turn_is_no_step(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.hook(COMMAND)
    assert doing(host) is None


def test_a_step_that_cannot_be_written_costs_no_question_its_words(tmp_path: Path) -> None:
    host = Host(tmp_path)
    (host.spool / "steps").write_text("a file where the folder belongs", encoding="utf-8")
    host.hook(STARTS, COMMAND)
    assert [note.detail for note in FileAskNotes(host.spool).latest(SESSION)] == [f"$ {COPY}"]


def test_the_steps_need_no_event_that_was_not_installed_before() -> None:
    assert INSTALLED_EVENTS == ("SessionStart", "PreInvocation", "PreToolUse", "Stop")
