"""Every agent that asks is heard on both surfaces, and an ask is one kind of news for all.

And a needs-input notice from the `claude agents` view says where it came from, on both surfaces.

The view fires `Notification` / `agent_needs_input` for a background agent it lists, and the
record lands on the session hosting the view, not on the agent that is blocked (BL-132). Its
detail is the agent's label, which for an unnamed background session is the opening words of
the owner's own prompt. So the line must say it came from the agents view, or it reads as the
hosting session asking. The owner chose to keep the label and say so (2026-11-18; DEC-037 and
DEC-098, as amended).

Driven from Claude's real hook through the spool and the drain, then into each surface's own
renderer, so a change anywhere on that path that drops the words turns this red. The hook puts
them on the detail since BL-131, from Claude's licence; the drain did until then.
"""

from __future__ import annotations

import asyncio
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from ask_phone import AskPhone, AskSessions
from codex_ask import (
    ADDED,
    ASK,
    EDIT_ASK,
    GRANT_ASK,
    QUESTION_ASK,
    WAITING,
    WAITING_FOR_WORDS,
    AskingDaemon,
    asking,
    codex_answers,
    editing,
)

from remote_agents.adapters.agents.activity_spool import MAXIMUM_PAYLOAD_BYTES, spool_agent_event
from remote_agents.adapters.agents.ask_notes import FileAskNotes
from remote_agents.adapters.agents.claude.hooks import HOOK_LICENCE
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.registry import (
    ask_cards,
    profiles_watched_by_title,
    provider_descriptors,
)
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.adapters.telegram.notifications import render_activity
from remote_agents.adapters.tui.screens.feed import feed_rows
from remote_agents.application.activity import CodexApprovalWatcher, NotedAsks, drain_activity
from remote_agents.application.notification_policy import SessionGroup, current, merged, unheard
from remote_agents.ports.agent_activity import (
    MAXIMUM_DETAIL_CHARACTERS,
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
)
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

_SESSION = "01234567-89ab-cdef-0123-456789abcdef"
_WORDS = "from the agents view"
_NEEDS = "fix the build needs your input: which branch?"


def _drained(directory: Path, **fields: object) -> AgentActivity:
    """What Claude's hook spools for this payload, as the drain reads it back."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = {
        "hook_event_name": "Notification",
        "notification_type": "agent_needs_input",
        "message": _NEEDS,
        **fields,
    }
    spool_agent_event(
        io.BytesIO(json.dumps(payload).encode("utf-8")),
        activity_directory=directory,
        licence=lambda: HOOK_LICENCE,
        hook_name="claude",
        environment={SESSION_ID_VARIABLE: _SESSION},
    )
    (activity,) = drain_activity(directory)
    return activity


def _bot(activity: AgentActivity) -> str:
    group = SessionGroup(activity.session_id, (activity,))
    return render_activity(
        group, display="atlas · claude · #4", open_session="c1_open_session_token"
    ).text


def _console(activity: AgentActivity, width: int = 200) -> str:
    ((_key, row, _disabled), *_rest) = feed_rows((activity,), width=width)
    return row.plain


def test_a_needs_input_notice_says_it_came_from_the_agents_view_on_both_surfaces(
    tmp_path: Path,
) -> None:
    activity = _drained(tmp_path)

    for surface, text in (("bot", _bot(activity)), ("console", _console(activity))):
        assert _WORDS in text, f"{surface}: {text!r}"
        assert _NEEDS in text, f"{surface}: {text!r}"


def test_a_long_label_still_says_where_it_came_from(tmp_path: Path) -> None:
    """The console cuts a detail at its own width, so the words lead the line."""
    long_label = "refactor " * 60 + "needs your input: which branch?"
    activity = _drained(tmp_path, message=long_label)

    assert activity.detail is not None
    assert len(activity.detail) <= MAXIMUM_DETAIL_CHARACTERS
    assert _WORDS in _bot(activity)
    assert _WORDS in _console(activity, width=80)


def test_a_permission_request_line_is_unchanged(tmp_path: Path) -> None:
    activity = _drained(
        tmp_path,
        hook_event_name="PermissionRequest",
        tool_name="Bash",
        tool_input={"command": "rm -rf build"},
    )

    assert activity.detail == "$ rm -rf build"
    assert "agents view" not in _bot(activity)
    assert "agents view" not in _console(activity)


#: Each hook's measured ask, in the event and the field names its own agent sends.
_TOOL = {"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}}
_ASKS: dict[str, dict[str, object]] = {
    "claude": {"hook_event_name": "PermissionRequest", "session_id": "c", **_TOOL},
    "codex": {"hook_event_name": "PermissionRequest", "session_id": "c", **_TOOL},
    "opencode": {"hook_event_name": "permission.asked", "permission": "shell"},
    "grok": {
        "hookEventName": "notification",
        "hook_event_name": "Notification",
        "sessionId": "c",
        "session_id": "c",
        "promptId": "p1",
        "notificationType": "permission_prompt",
        "notification_type": "permission_prompt",
    },
}
#: Measured to ask nothing its hook could tell of: Pi has no permission questions, and its one
#: question, about a folder's trust, is read off the pane (docs/acceptance-pi-events.md).
_ASKS_NOTHING = {"pi"}
#: Its hook tells of a call and never whether it is asked about, so the ask is heard off the pane:
#: the title, and the card that shows the noted call (docs/acceptance-agy-permissions.md).
_ASKS_ON_THE_PANE = {"agy"}
_AT = datetime(2026, 12, 22, tzinfo=UTC)


def _heard(
    directory: Path, hook: str, *payloads: dict[str, object], start: int = 0
) -> tuple[AgentActivity, ...]:
    """What this hook's payloads, a second apart from `start`, leave for the drain."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for second, payload in enumerate(payloads, start):
        spool_agent_event(
            io.BytesIO(json.dumps(payload).encode("utf-8")),
            activity_directory=directory,
            licence=lambda: hook_licence(hook),
            hook_name=hook,
            environment={SESSION_ID_VARIABLE: _SESSION},
            now=lambda second=second: _AT + timedelta(seconds=second),
        )
    return tuple(drain_activity(directory))


@pytest.mark.parametrize(
    "descriptor",
    [d for d in provider_descriptors() if d.hooks is not None],
    ids=lambda d: str(d.profile_id),
)
def test_every_agent_with_a_hook_has_its_ask_heard_on_both_surfaces(
    tmp_path: Path, descriptor
) -> None:
    """A later agent needs a measured ask here, or it fails instead of waiting in silence."""
    if descriptor.hooks in _ASKS_NOTHING:
        assert ActivityKind.NEEDS_ANSWER not in descriptor.activity.reports
        return
    if descriptor.hooks in _ASKS_ON_THE_PANE:
        ask = _seen_on_its_card(tmp_path)
        for surface in (_bot(ask), _console(ask)):
            assert "$ cp hello.txt copy-of-hello.txt" in surface
    else:
        assert descriptor.hooks in _ASKS, f"no measured ask for {descriptor.profile_id}"
        (ask,) = _heard(tmp_path, descriptor.hooks, _ASKS[descriptor.hooks])

    assert ask.kind is ActivityKind.NEEDS_ANSWER
    assert "Waiting for an answer" in _bot(ask)
    assert "needs answer" in _console(ask)


def _seen_on_its_card(directory: Path) -> AgentActivity:
    """Antigravity's saved command card, told by the watcher the service runs."""
    tests = Path(__file__).parents[1]
    payload = json.loads(
        (tests / "provider_contract/fixtures/agy/pre_tool_command.json").read_text("utf-8")
    )
    payload["toolCall"]["args"]["CommandLine"] = (
        "cp hello.txt copy-of-hello.txt && ls -la --time-style=long-iso . && "
        "echo finished-with-the-copy"
    )
    assert _heard(directory, "agy", payload) == (), "a call alone is no news"

    async def running(_states: object) -> tuple[object, ...]:
        return (SimpleNamespace(session_id=_SESSION, profile_id="agy"),)

    async def title(_session: object) -> str:
        return "⚑ 1 needs you · Antigravity CLI · atlas"

    async def screen(_session: object) -> str:
        return (tests / "fixtures/panes/agy/command_card_styled.txt").read_text("utf-8")

    notes = FileAskNotes(directory)
    watcher = CodexApprovalWatcher(
        SimpleNamespace(list=running),
        title,
        watched_profiles=profiles_watched_by_title(),
        noted=NotedAsks(ask_cards(), notes.latest, screen, notes.sweep),
        now=lambda: _AT - timedelta(seconds=1),
    )
    (ask,) = asyncio.run(watcher.poll())
    return ask


_GROK = {"hookEventName": "x", "sessionId": "c", "session_id": "c", "promptId": "p1"}
_GROK_TURN = (
    {**_GROK, "hook_event_name": "SessionStart"},
    {**_GROK, "hook_event_name": "UserPromptSubmit"},
    _ASKS["grok"],
)


def test_a_finished_grok_turn_retires_its_question(tmp_path: Path) -> None:
    heard = _heard(
        tmp_path, "grok", *_GROK_TURN, {**_GROK, "hook_event_name": "Stop", "reason": "end_turn"}
    )

    assert [item.kind for item in heard] == [ActivityKind.NEEDS_ANSWER, ActivityKind.COMPLETED]
    assert [item.kind for item in current(heard)] == [ActivityKind.COMPLETED]


def test_a_refused_grok_question_is_retired_by_the_turn_it_cancelled(tmp_path: Path) -> None:
    """ "No, reject" ends the turn with `StopCancelled`: nothing waits any more, and the message
    that already asked must stop asking."""
    asked = _heard(tmp_path, "grok", *_GROK_TURN)
    assert [item.kind for item in asked] == [ActivityKind.NEEDS_ANSWER]
    markers = FileTurnMarkers(tmp_path)
    assert markers.sessions() == (_SESSION,), "the question itself holds the turn open"

    refusal = {**_GROK, "hook_event_name": "StopCancelled", "reason": "permission_rejected"}
    ended = _heard(tmp_path, "grok", refusal, start=10)

    assert [item.kind for item in ended] == [ActivityKind.INTERRUPTED]
    assert [item.kind for item in merged(asked, ended)] == [ActivityKind.INTERRUPTED]
    assert markers.sessions() == ()
    assert _heard(tmp_path, "grok", {**_GROK, "hook_event_name": "UserPromptSubmit"}) == ()
    assert markers.sessions() == (_SESSION,), "the next prompt starts a turn and asks nothing"


def test_a_failed_grok_turn_ends_and_only_ends_a_pause(tmp_path: Path) -> None:
    """The service drops it unless the session is paused (`test_paused_turn_hold.py`)."""
    _heard(tmp_path, "grok", *_GROK_TURN[:2])

    failure = {**_GROK, "hook_event_name": "StopFailure", "error": "server_error"}

    (told,) = _heard(tmp_path, "grok", failure)
    assert (told.kind, told.detail, told.ends_pause) == (ActivityKind.INTERRUPTED, None, True)
    assert FileTurnMarkers(tmp_path).sessions() == ()


def test_each_grok_question_is_news_though_none_carries_words(tmp_path: Path) -> None:
    """Grok raises one notification per card, and its record holds nothing to compare."""
    first = _heard(tmp_path, "grok", *_GROK_TURN)
    second = _heard(tmp_path, "grok", _ASKS["grok"], start=30)

    assert unheard(first, merged(first, second)) == (ActivityKind.NEEDS_ANSWER,)
    assert unheard(second, merged(second, ())) == (), "the same card, drawn again, is not news"


def test_a_long_grok_question_is_still_heard(tmp_path: Path) -> None:
    # In Grok's own order: the message comes before every name the hook reads otherwise.
    camel = ("hookEventName", "sessionId", "promptId", "notificationType")
    long = {name: _ASKS["grok"][name] for name in camel}
    long |= {"message": "x" * (MAXIMUM_PAYLOAD_BYTES + 1), **_ASKS["grok"]}

    (ask,) = _heard(tmp_path, "grok", *_GROK_TURN[:2], long)

    assert ask.kind is ActivityKind.NEEDS_ANSWER


@pytest.mark.parametrize("kind", ["idle_prompt", "task_complete", "something_new", None])
def test_no_other_grok_notification_is_told(tmp_path: Path, kind: str | None) -> None:
    payload = {**_ASKS["grok"], "notificationType": kind, "notification_type": kind}

    assert _heard(tmp_path, "grok", *_GROK_TURN[:2], payload) == ()


@pytest.mark.parametrize(
    ("asks", "waits", "words"),
    (
        ((ASK,), WAITING, ("Permission request", "Command", "cp /etc/hostname made.txt")),
        ((editing(ADDED), EDIT_ASK), WAITING, ("Permission request", "File edit", "New file")),
        (
            (GRANT_ASK,),
            WAITING,
            ("Permission request", "Wider permissions", "until this turn ends"),
        ),
        ((QUESTION_ASK,), WAITING_FOR_WORDS, ("Waiting for an answer", "1 of 2", "Which colour?")),
    ),
    ids=("command", "file edit", "permissions", "question"),
)
@pytest.mark.parametrize("confidence", ActivityConfidence)
async def test_the_notice_of_a_waiting_codex_session_names_the_kind(
    asks, waits, words, confidence
) -> None:
    """Codex tells of a command and an edit by its hook, of the others by its title alone."""
    async with AskingDaemon(*asks, thread=waits) as daemon:
        phone = AskPhone(AskSessions("codex", codex_answers(daemon)))
        await phone.notice(confidence)

        assert all(word in phone.text for word in words), phone.text
        assert "guess" not in phone.text, "it was read, not guessed"
        assert ("✅ Allow once" in phone.buttons) is (waits is WAITING)

        daemon.thread = {"type": "idle"}
        await phone.later()
        assert "no longer waiting" in phone.text and "✅ Allow once" not in phone.buttons


async def test_a_kind_codex_asks_that_is_not_understood_is_left_to_the_pane() -> None:
    async with AskingDaemon(asking(EDIT_ASK, grantRoot="/")) as daemon:
        phone = AskPhone(AskSessions("codex", codex_answers(daemon)))
        await phone.notice(ActivityConfidence.INFERRED)
        assert "Permission request" not in phone.text and len(phone.buttons) == 1
