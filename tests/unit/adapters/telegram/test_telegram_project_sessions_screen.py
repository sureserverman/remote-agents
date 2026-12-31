"""A project's screen on the phone: its sessions, `New session`, and its history by the ten."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat

from remote_agents.adapters.agents.registry import profile_glyphs, profile_names
from remote_agents.adapters.telegram.grammar import STALE
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.application.conversations import ConversationService
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.services import ResumeOutcome
from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProviderConversationId,
    ResolvedConversation,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)

OWNER, CHAT = 7, 11
NOW = datetime.now(UTC)
DEMO = CatalogProject("p-demo", "demo", "infra", "Registered")
OTHERS = tuple(
    CatalogProject(f"p-other-{n}", f"other-{n}", "infra", "Registered") for n in range(12)
)


def _session(profile: str, sequence: int, project: str = "p-demo") -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId(project),
        ProfileId(profile),
        SessionDisplayIdentity("demo", profile, "regular", sequence),
        SessionState.RUNNING,
        NOW - timedelta(hours=3, minutes=1),
    )


def _past(profile: str, hours: int, description: str | None) -> ConversationSummary:
    return ConversationSummary(
        ConversationReference(f"c-{profile.replace('-', '')}{hours:016d}"),
        ProfileId(profile),
        ProjectId("p-demo"),
        ConversationState.RESUMABLE,
        NOW - timedelta(hours=hours, minutes=1),
        description,
    )


def _long(count: int = 25) -> tuple[ConversationSummary, ...]:
    return tuple(_past("claude", n, f"conversation {n}") for n in range(1, count + 1))


class _Sessions(SessionUseCaseDouble):
    def __init__(self, *records: SessionRecord) -> None:
        self.records = records

    async def list_sessions(self):
        return self.records

    async def refresh_readiness(self):
        return self.records

    async def get(self, session_id):
        return next((r for r in self.records if r.session_id == session_id), None)


class _Conversations:
    def __init__(self, *rows: ConversationSummary, unanswered: tuple[str, ...] = ()) -> None:
        self.rows, self.unanswered = rows, unanswered

    async def catalogue(self, query) -> ConversationCataloguePage:
        assert query.whole
        return ConversationCataloguePage(
            self.rows, 1, 1, unanswered=tuple(map(ProfileId, self.unanswered))
        )


def _bot(*records, conversations=None, catalogue=(DEMO,)) -> PrivateBotBoundary:
    return build_private_bot(
        OWNER,
        CHAT,
        backend=backend_for(
            sessions=_Sessions(*records),
            conversations=conversations or _Conversations(),
            catalogue=catalogue,
        ),
        profiles=(ProfileAvailability("claude", True),),
        names=profile_names(),
        glyphs=profile_glyphs(),
    )


def _labels(chat: FakeChat, bot: PrivateBotBoundary) -> list[list[str]]:
    keyboard = chat.messages[bot.view.anchor()].reply_markup.inline_keyboard
    return [[unpadded(button.text) for button in row] for row in keyboard]


def _history(chat: FakeChat, bot: PrivateBotBoundary) -> list[int]:
    return [
        int(row[0].split()[-1]) for row in _labels(chat, bot) if " conversation " in f" {row[0]}"
    ]


async def _press(chat: FakeChat, bot: PrivateBotBoundary, label: str) -> None:
    keyboard = chat.messages[bot.view.anchor()].reply_markup.inline_keyboard
    token = next(
        button.callback_data
        for row in keyboard
        for button in row
        if unpadded(button.text).endswith(label)
    )
    await bot.callback(chat.press(token, on=bot.view.anchor()), None)


async def _open(bot: PrivateBotBoundary, project: str = "p-demo") -> FakeChat:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await bot.sessions_command(chat.message_update("/sessions"), None)
    anchor = bot.view.anchor()
    token = bot.callbacks.create("projects.show", project, OWNER, CHAT, anchor)
    await bot.callback(chat.press(token, on=anchor), None)
    return chat


def _text(chat: FakeChat, bot: PrivateBotBoundary) -> str:
    return chat.messages[bot.view.anchor()].text


async def test_sessions_then_new_session_then_history() -> None:
    mine, other = _session("claude", 7), _session("claude", 8, "p-other-1")
    history = _Conversations(_past("cursor-agent", 2, "Fix it"), _past("opencode", 5, None))
    bot = _bot(mine, other, conversations=history)

    chat = await _open(bot)

    assert _labels(chat, bot) == [
        ["✳️ #7 · running · 3h"],
        ["➕ New session"],
        ["🔶 2h · Fix it"],
        ["🔺 5h · (no description)"],
        ["‹ Projects"],
    ]
    assert _text(chat, bot) == (
        "📁 <b>demo</b> · infra\n1 open · 2 earlier\n<i>An earlier session resumes on one tap.</i>"
    )


async def test_a_session_button_opens_that_session() -> None:
    bot = _bot(_session("claude", 7))
    chat = await _open(bot)

    await _press(chat, bot, "#7 · running · 3h")

    assert ["‹ Sessions"] in _labels(chat, bot)


async def test_a_long_history_turns_by_tens_to_its_last_row_and_back() -> None:
    bot = _bot(conversations=_Conversations(*_long()))
    chat = await _open(bot)
    assert _history(chat, bot) == list(range(1, 11))
    assert _labels(chat, bot)[-2:] == [["Older ›"], ["‹ Projects"]]
    assert "25 earlier" in _text(chat, bot)

    await _press(chat, bot, "Older ›")
    assert _history(chat, bot) == list(range(11, 21))
    assert _labels(chat, bot)[-2:] == [["‹ Newer", "Older ›"], ["‹ Projects"]]

    await _press(chat, bot, "Older ›")
    assert _history(chat, bot) == list(range(21, 26))
    assert _labels(chat, bot)[-2:] == [["‹ Newer"], ["‹ Projects"]]
    assert "25 earlier" in _text(chat, bot)

    await _press(chat, bot, "‹ Newer")
    await _press(chat, bot, "‹ Newer")
    assert _history(chat, bot) == list(range(1, 11))


async def test_an_agent_that_answers_one_page_only_hides_no_other_agent_s_row() -> None:
    claude = _long(20)
    codex = tuple(_past("codex", n, "codex work") for n in range(1, 21))
    both = sorted((*claude, *codex), key=lambda row: row.updated_at, reverse=True)
    history = _Conversations(*both)
    bot = _bot(conversations=history)
    chat = await _open(bot)
    seen = _history(chat, bot)

    history.rows, history.unanswered = claude, ("codex",)
    await _press(chat, bot, "Older ›")

    # Row 5 again: it shares its instant with the codex row the page turned from.
    assert seen + _history(chat, bot) == [1, 2, 3, 4, 5, *range(5, 15)]
    assert "codex did not answer" in _text(chat, bot)


async def test_a_long_description_is_cut_at_a_word() -> None:
    words = "Rewrite the parser so that nested lists survive a round trip through the store"
    history = _Conversations(_past("claude", 1, words), _past("claude", 2, "x" * 100))
    bot = _bot(conversations=history)
    chat = await _open(bot)

    cut, unbroken = (row[0] for row in _labels(chat, bot)[1:3])

    assert cut == "✳️ 1h · Rewrite the parser so that nested lists…"
    assert unbroken == f"✳️ 2h · {'x' * 47}…"


@pytest.mark.parametrize(
    ("history", "line"),
    [
        (_Conversations(), "No earlier sessions"),
        (_Conversations(unanswered=("cursor-agent",)), "grok did not answer"),
        (_Conversations(_past("claude", 1, "Fix"), unanswered=("codex",)), "codex did not answer"),
    ],
)
async def test_what_is_missing_is_one_line(history: _Conversations, line: str) -> None:
    bot = _bot(conversations=history)
    chat = await _open(bot)

    assert _text(chat, bot).splitlines()[-1] == line
    assert ["➕ New session"] in _labels(chat, bot)


async def test_a_project_that_is_gone_says_so_and_offers_back() -> None:
    bot = _bot()
    chat = await _open(bot, "p-gone")

    assert _text(chat, bot) == "The project is no longer available."
    assert _labels(chat, bot) == [["‹ Projects"]]


async def test_new_session_offers_the_agents_and_back_returns_the_way_it_came() -> None:
    bot = _bot(catalogue=(*OTHERS, DEMO))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await bot.projects_command(chat.message_update("/projects"), None)
    await _press(chat, bot, "Next ›")
    listed = _text(chat, bot)
    assert listed.startswith("📁 <b>Projects</b> · 13 · page 2/2\n")

    await _press(chat, bot, "demo")
    screen = _labels(chat, bot)
    await _press(chat, bot, "New session")
    assert _labels(chat, bot) == [["✳️ Claude"], ["‹ demo"]]

    await _press(chat, bot, "‹ demo")
    assert _labels(chat, bot) == screen
    await _press(chat, bot, "‹ Projects")
    assert _text(chat, bot) == listed


async def test_a_history_row_drawn_before_a_restart_still_resumes() -> None:
    """An agent resolves only what this process listed; the button outlives the process."""
    past = _past("claude", 3, "saved work")

    class Agent:
        """Resolves what it has listed since it started, as every agent's catalogue does."""

        listed = False

        async def list_conversations(self, **_query):
            self.listed = True
            return ConversationCataloguePage((past,), 1, 1)

        async def resolve_conversation(self, reference):
            if self.listed and reference == past.reference:
                return ResolvedConversation(past, ProviderConversationId("private"))
            return None

    class Sessions(_Sessions):
        resumed = ()

        async def resume(self, command):
            self.resumed += (command.conversation.summary.reference,)
            return ResumeOutcome(_session("claude", 9), created=True)

    agent, sessions = Agent(), Sessions()
    bot = _bot(conversations=ConversationService(agent))
    bot.backend = replace(bot.backend, sessions=sessions)
    chat = await _open(bot)
    agent.listed = False

    await _press(chat, bot, "saved work")

    assert sessions.resumed == (past.reference,)
    assert _text(chat, bot) == "✅ <b>Resumed</b> · ✳️ #9 demo"


@pytest.mark.parametrize(
    "unanswered,said,ways",
    [
        # A row that is gone is an old button: the project's screen, as it is now.
        (
            (),
            f"{STALE}\n\n📁 <b>demo</b> · infra\nNo earlier sessions",
            ["➕ New session", "‹ Projects"],
        ),
        (
            ("codex",),
            "That conversation could not be found: codex did not answer.",
            ["↻ Try again", "‹ Projects"],
        ),
    ],
)
async def test_a_row_nobody_resolves_names_the_agent_that_did_not_answer(
    unanswered: tuple[str, ...], said: str, ways: list[str]
) -> None:
    """After a restart the project is read again to find the row. An agent that is slow just then
    has not lost the conversation."""

    class _Restarted(_Conversations):
        async def resolve_for_resume(self, _reference):
            return None

    bot = _bot(conversations=_Restarted(unanswered=unanswered))
    row = _past("codex", 1, "Fix")
    reply = await bot.launch_resume._resume_reply(f"{row.reference}|p-demo", "token", 1)

    assert reply["text"] == said
    assert [unpadded(line[0].text) for line in reply["reply_markup"].inline_keyboard] == ways


@pytest.mark.parametrize("action", ["projects.show", "launch.project"])
async def test_a_project_that_cannot_be_read_says_so_and_offers_projects(action: str) -> None:
    bot = _bot()

    async def locked():
        raise OSError("the store is locked")

    chat = await _open(bot)
    bot.backend.sessions.list_sessions = locked
    anchor = bot.view.anchor()
    token = bot.callbacks.create(action, "p-demo", OWNER, CHAT, anchor)
    await bot.callback(chat.press(token, on=anchor), None)

    assert _text(chat, bot) == "⚠️ <b>That project could not be read</b>"
    assert _labels(chat, bot) == [["‹ Projects"]]
