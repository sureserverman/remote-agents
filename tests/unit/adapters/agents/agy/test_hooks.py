"""What Antigravity's events mean, and when it waits: Stage 1's saved payloads and panes."""

from __future__ import annotations

import asyncio
import io
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from remote_agents.adapters.agents.activity_spool import MAXIMUM_PAYLOAD_BYTES, spool_agent_event
from remote_agents.adapters.agents.ask_notes import FileAskNotes
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.registry import ask_cards, profiles_watched_by_title
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers
from remote_agents.application.activity import CodexApprovalWatcher, NotedAsks, drain_activity
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
    AskClass,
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
        self.spool.mkdir(mode=0o700)
        self.clock = START
        self.title, self.pane = CLEAR, pane("busy")
        self.hook(*notes_before)
        record = SimpleNamespace(session_id=SESSION, profile_id="agy")

        class Store:
            async def list(self, _states: object = None) -> tuple[object, ...]:
                return (record,)

        async def title(_session: object) -> str:
            return self.title

        async def capture(_session: object) -> str:
            if isinstance(self.pane, Exception):
                raise self.pane
            return self.pane

        self._watcher = CodexApprovalWatcher(
            Store(),
            title,
            watched_profiles=profiles_watched_by_title(),
            noted=NotedAsks(ask_cards(), FileAskNotes(self.spool).latest, capture),
            now=self._tick,
        )

    def _tick(self) -> datetime:
        self.clock += timedelta(seconds=1)
        return self.clock

    def raw(self, *payloads: bytes) -> tuple[AgentActivity, ...]:
        for payload in payloads:
            answer = spool_agent_event(
                io.BytesIO(payload),
                activity_directory=self.spool,
                licence=lambda: hook_licence("agy"),
                hook_name="agy",
                environment={SESSION_ID_VARIABLE: SESSION},
                now=self._tick,
            )
            assert answer == 0
        return drain_activity(self.spool)

    def hook(self, *payloads: dict[str, object]) -> tuple[AgentActivity, ...]:
        return self.raw(*(json.dumps(payload).encode() for payload in payloads))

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

    assert _told(told) == (ActivityKind.COMPLETED, None, ActivityConfidence.REPORTED)
    assert told.paused is paused
    assert host.turn_since is None


def test_a_cancelled_turn_is_interrupted_with_no_words(host: Host) -> None:
    end = saved("stop_finished", terminationReason="USER_CANCELED", error="context canceled")

    (told,) = host.hook(_in_a_turn(host, end))

    assert (told.kind, told.detail, told.paused) == (ActivityKind.INTERRUPTED, None, False)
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

    assert (told.kind, told.detail, told.paused) == (ActivityKind.INTERRUPTED, words, False)
    assert host.turn_since is None


@pytest.mark.parametrize(
    "name", ["session_start_subagent", "pre_invocation_subagent", "stop_subagent"]
)
def test_a_subagent_starts_and_ends_nothing(host: Host, name: str) -> None:
    child = saved(name)
    assert child["conversationId"] != child["rootConversationId"]
    assert host.hook(child) == ()
    assert host.files() == {}

    host.hook(saved("pre_invocation", **dict.fromkeys(_IDS, child["rootConversationId"])))
    before = host.files(), host.turn_since
    assert host.hook(child) == ()
    assert (host.files(), host.turn_since) == before


_IDS = ("conversationId", "rootConversationId")


def _long(payload: dict[str, object]) -> dict[str, object]:
    """The owner's message is what makes a payload long, and the names after it are cut off."""
    longer = payload | {"lastUserInput": SECRET + "x" * MAXIMUM_PAYLOAD_BYTES}
    assert list(longer) == list(payload)
    return longer


def test_a_payload_past_the_bound_still_starts_and_ends_its_turn(host: Host) -> None:
    assert host.hook(_long(saved("pre_invocation"))) == ()
    assert host.turn_since is not None
    assert host.conversation == saved("pre_invocation")["conversationId"]
    assert host.hook(_long(saved("pre_invocation_after_a_tool"))) == ()

    end = saved("stop_finished", conversationId=host.conversation)
    (told,) = host.hook(_long(end))
    assert (told.kind, told.detail, told.paused) == (ActivityKind.COMPLETED, None, False)
    assert host.turn_since is None

    (told,) = host.hook(_long(end | {"fullyIdle": False}))
    assert told.paused
    (told,) = host.hook(_long(end | {"error": SECRET}))
    assert (told.kind, told.detail) == (ActivityKind.INTERRUPTED, None)
    assert SECRET.encode() not in b"".join(host.files().values())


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
                host.raw(json.dumps(raw).encode())
                assert SECRET.encode() not in b"".join(host.files().values()), path.stem
    host.hook(an_edit("hello.txt"))
    host.hook(a_new_file("made3.txt"))
    assert SECRET.encode() not in b"".join(host.files().values())


# --- When it waits --------------------------------------------------------------------------


def test_a_tool_call_with_no_card_tells_nothing(host: Host) -> None:
    for call in (COMMAND, an_edit("hello.txt"), a_new_file("a"), QUESTION, SUBAGENTS):
        assert host.hook(call) == ()
        assert host.look() == ()


@pytest.mark.parametrize("card", ["command_card", "command_card_50"])
def test_a_command_waits_with_its_words(host: Host, card: str) -> None:
    host.hook(COMMAND)

    (told,) = host.look(WAITING, pane(card))

    assert _told(told) == (_ASKED[0], f"$ {COPY}", _ASKED[1])
    assert ask_class(told.ask) is AskClass.SHELL


@pytest.mark.parametrize(
    ("card", "call", "file"),
    [
        ("edit_card", an_edit, "hello.txt"),
        ("edit_card_50", an_edit, "hello.txt"),
        ("create_card", a_new_file, "made3.txt"),
        ("create_card_50", a_new_file, "made2.txt"),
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
    ("command_card", a_call("run_command", CommandLine="ls")),
    ("command_card", a_call("run_command", CommandLine="cp hello.txt")),
    ("command_card", a_call("run_command", CommandLine=COPY + " && rm -r x")),
    ("command_card", a_call("run_command", CommandLine="finished-with-the-copy")),
    ("command_card", an_edit("hello.txt")),
    ("command_card_long", COMMAND),
    ("edit_card", an_edit("hello.txt.bak")),
    ("edit_card", an_edit("other.txt")),
    ("edit_card", an_edit("")),
    # At this width the card cuts the path before the file's own name.
    ("edit_card_50", an_edit("other.txt")),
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
        ("edit_card", an_edit("hello.txt"), "command_card"),
        ("command_card", COMMAND, "edit_card"),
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
        a_call("write_file", Path=f"{_FOLDER}/a", Content="x" * MAXIMUM_PAYLOAD_BYTES),
    ],
    ids=["none", "no words", "no command", "a number", "no question", "no call", "long", "big"],
)
def test_a_card_with_no_note_is_a_guess_with_no_words(host: Host, last) -> None:
    """A call that cannot be read takes away the note before it: that one is not the card's."""
    if last is not None:
        host.hook(COMMAND)
        host.hook(last)

    (told,) = host.look(WAITING, pane("command_card"))

    assert _told(told) == _GUESSED


def test_a_pane_that_cannot_be_read_is_a_guess(host: Host) -> None:
    host.hook(COMMAND)

    (told,) = host.look(WAITING, RuntimeError("no pane"))
    assert _told(told) == _GUESSED
    assert host.look(WAITING, pane("command_card")) == (), "the same card, seen at last"


def test_the_same_card_is_told_once(host: Host) -> None:
    host.hook(COMMAND)
    assert len(host.look(WAITING, pane("command_card"))) == 1

    assert host.look() == ()
    # The main conversation goes on beside a card: a call that draws none is no news.
    host.hook(a_call("run_command", CommandLine="ls"))
    assert host.look() == ()


def test_a_second_card_is_told_though_the_first_was_never_seen_gone(host: Host) -> None:
    host.hook(COMMAND)
    host.look(WAITING, pane("command_card"))

    host.hook(an_edit("hello.txt"))
    (told,) = host.look(WAITING, pane("edit_card"))

    assert _told(told) == (_ASKED[0], f"{_FOLDER}/hello.txt", _ASKED[1])
    assert host.look() == ()


def test_a_second_card_is_told_after_one_that_could_only_be_guessed(host: Host) -> None:
    """Two calls noted at once: the first card is not the last note's, and the second is."""
    host.hook(an_edit("hello.txt"), COMMAND)
    (told,) = host.look(WAITING, pane("edit_card"))
    assert _told(told) == _GUESSED

    (told,) = host.look(WAITING, pane("command_card"))
    assert _told(told) == (_ASKED[0], f"$ {COPY}", _ASKED[1])


def test_the_same_command_asked_again_is_told_again(host: Host) -> None:
    for _ in range(2):
        host.hook(COMMAND)
        assert len(host.look(WAITING, pane("command_card"))) == 1
    assert host.look(CLEAR, pane("busy")) == ()


def test_a_card_older_than_the_service_is_not_news(tmp_path: Path) -> None:
    host = Host(tmp_path, notes_before=(COMMAND,))

    assert host.look(WAITING, pane("command_card")) == ()
    assert host.look() == ()


def test_a_card_newer_than_the_service_is_news_at_the_first_look(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.hook(COMMAND)

    assert len(host.look(WAITING, pane("command_card"))) == 1


def test_the_watcher_keeps_no_word_of_the_pane_or_the_note(host: Host) -> None:
    host.hook(COMMAND)
    host.look(WAITING, pane("command_card"))

    held = {name: value for name, value in vars(host._watcher).items() if name != "_store"}
    held.pop("_watched_profiles")  # each vertical's own pattern, which spells the title
    assert held["_told_of"], "the note's time, and nothing else of it"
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
    assert bool(host.look(title, pane("command_card"))) is waits
