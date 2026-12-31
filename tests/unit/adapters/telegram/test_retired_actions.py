"""Buttons stored before 0.90.0 still answer: Launch and Resume became Projects.

A token lives in the bot's store and is good for its message, not for a clock (DEC-011), so a
message drawn by an earlier release still sends the old action names after the upgrade.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat

from remote_agents.adapters.agents.registry import profile_names
from remote_agents.adapters.telegram import service
from remote_agents.adapters.telegram.grammar import STALE
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.services import LaunchOutcome, ResumeOutcome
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
DEMO = CatalogProject("p-demo", "demo", "infra", "Registered")
CATALOGUE = (
    DEMO,
    *(CatalogProject(f"p-{n}", f"other-{n}", "infra", "Registered") for n in range(12)),
)
SUMMARY = ConversationSummary(
    ConversationReference("c-0123456789abcdef"),
    ProfileId("claude"),
    ProjectId("p-demo"),
    ConversationState.RESUMABLE,
    datetime(2026, 12, 1, tzinfo=UTC),
    "saved work",
)

PROJECTS = "📁 <b>Projects</b> · 13 · page 1/2"
SECOND_PAGE = "📁 <b>Projects</b> · 13 · page 2/2"
PROJECT = "📁 <b>demo</b> · infra"
SEARCH = "🔎 <b>Search projects</b>"

#: Every `launch.*` and `resume.*` name v0.89.0 stored, with an entity it stored under it.
RETIRED = [
    ("launch.open", "projects", PROJECTS),
    ("launch.page", "all|2", SECOND_PAGE),
    ("launch.page", "search|2", PROJECTS),
    ("launch.search", "search", SEARCH),
    ("launch.project", "p-demo", PROJECT),
    ("resume.open", "projects", PROJECTS),
    ("resume.projects", "all|2", SECOND_PAGE),
    ("resume.projects", "search|2", PROJECTS),
    ("resume.search", "search", SEARCH),
    ("resume.select", str(SUMMARY.reference), PROJECTS),
    ("resume.project", "p-demo", PROJECT),
    ("resume.profile", "p-demo|claude|1", PROJECT),
    ("resume.page", "p-demo|claude|2", PROJECT),
    ("resume.page", "pp1:ask:p-demo|claude|2", PROJECT),
    ("resume.permissions", "p-demo|claude|1", PROJECT),
    ("resume.permissions.set", "pp1:ask:p-demo|claude|1", PROJECT),
    ("resume.permissions.set", "pp1:gone:p-demo|claude|1", PROJECTS),
]
KEPT = {
    "launch.agents",
    "launch.mode",
    "launch.permissions",
    "launch.permissions.open",
    "launch.permissions.set",
    "launch.profile",
    "resume.confirm",
}


class _Sessions(SessionUseCaseDouble):
    def __init__(self) -> None:
        self.acts: list[str] = []
        self.record = SessionRecord(
            SessionId.new(),
            ProjectId("p-demo"),
            ProfileId("claude"),
            SessionDisplayIdentity("demo", "claude", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )

    async def list_sessions(self):
        return ()

    async def refresh_readiness(self):
        return ()

    async def launch(self, command):
        self.acts.append("launch")
        return LaunchOutcome(self.record, remote_control=False)

    async def resume(self, command):
        self.acts.append("resume")
        return ResumeOutcome(self.record, created=True)


class _Conversations:
    async def catalogue(self, query):
        return ConversationCataloguePage((SUMMARY,), 1, 1)

    async def resolve_for_resume(self, reference):
        return ResolvedConversation(SUMMARY, ProviderConversationId("private"))


def _bot(*, conversations=True) -> tuple[PrivateBotBoundary, _Sessions]:
    sessions = _Sessions()
    return build_private_bot(
        OWNER,
        CHAT,
        backend=backend_for(
            sessions=sessions,
            conversations=_Conversations() if conversations else None,
            catalogue=CATALOGUE,
        ),
        profiles=(ProfileAvailability("claude", True),),
        names=profile_names(),
    ), sessions


async def _press_stored(
    bot: PrivateBotBoundary, action: str, entity: str, *, mutation: bool = False
) -> tuple[FakeChat, int, str]:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await bot.sessions_command(chat.message_update("/sessions"), None)
    anchor = bot.view.anchor()
    token = bot.callbacks.create(action, entity, OWNER, CHAT, anchor, mutation=mutation)
    await bot.callback(chat.press(token, on=anchor), None)
    return chat, bot.view.anchor(), token


@pytest.mark.parametrize("conversations", [True, False], ids=["history", "no-history"])
@pytest.mark.parametrize("action,entity,opens", RETIRED)
async def test_a_stored_button_opens_projects_or_its_project(
    action: str, entity: str, opens: str, conversations: bool
) -> None:
    bot, sessions = _bot(conversations=conversations)

    chat, anchor, _ = await _press_stored(bot, action, entity)

    assert chat.messages[anchor].text.startswith(opens), chat.transcript()
    assert sessions.acts == []


@pytest.mark.parametrize("action", ["launch.search", "resume.search"])
async def test_a_stored_search_answers_with_projects(action: str) -> None:
    bot, _ = _bot()
    chat, anchor, _ = await _press_stored(bot, action, "search")

    await bot.text(chat.message_update("demo"), None)

    shown = chat.messages[bot.view.anchor()]
    assert shown.text.startswith("📁 <b>Projects</b> · 1\n")
    row = shown.reply_markup.inline_keyboard[0][0]
    assert unpadded(row.text) == "📁 demo"
    await bot.callback(chat.press(row.callback_data, on=bot.view.anchor()), None)
    assert chat.messages[bot.view.anchor()].text.startswith(PROJECT)


@pytest.mark.parametrize(
    "action,entity,act",
    [
        ("launch.profile", "p-demo|claude", "launch"),
        ("launch.mode", "p-demo|claude|r", "launch"),
        ("resume.confirm", str(SUMMARY.reference), "resume"),
    ],
)
async def test_a_kept_button_still_acts_once(action: str, entity: str, act: str) -> None:
    bot, sessions = _bot()
    chat, anchor, token = await _press_stored(bot, action, entity, mutation=True)
    assert sessions.acts == [act]
    await bot.callback(chat.press(token, on=anchor), None)
    assert sessions.acts == [act], "a second press of the same button is dropped"


async def test_an_old_row_for_a_conversation_nobody_lists_any_more_offers_projects() -> None:
    """A row stored before 0.90.0 names no project, so there is nothing to read again."""
    bot, sessions = _bot()

    async def forgotten(_reference):
        return None

    bot.backend.conversations.resolve_for_resume = forgotten
    chat, anchor, _ = await _press_stored(
        bot, "resume.confirm", str(SUMMARY.reference), mutation=True
    )

    shown = chat.messages[anchor]
    assert shown.text.startswith(f"{STALE}\n\n{PROJECTS}")
    assert unpadded(shown.reply_markup.inline_keyboard[0][0].text) == "📁 demo"
    assert sessions.acts == []


async def test_a_stored_way_to_projects_keeps_a_typed_step_open_as_projects_does() -> None:
    bot, _ = _bot()
    chat, anchor, _ = await _press_stored(bot, "launch.search", "search")
    token = bot.callbacks.create("launch.open", "projects", OWNER, CHAT, anchor)

    await bot.callback(chat.press(token, on=anchor), None)

    entry = bot._awaiting_text[(OWNER, CHAT)]
    assert entry.suspended


def test_every_name_in_the_source_is_kept_or_retired_and_no_retired_one_is_drawn() -> None:
    package = Path(service.__file__).parent
    source = "\n".join(path.read_text("utf-8") for path in sorted(package.glob("*.py")))
    retired = {action for action, _, _ in RETIRED}

    named = set(re.findall(r'"((?:launch|resume)\.[a-z_.]+)"', source))
    drawn = set(re.findall(r'_callback\(\s*"((?:launch|resume)\.[a-z_.]+)"', source))

    assert KEPT <= named, "the sweep no longer finds the names it is about"
    assert named == KEPT | retired
    assert drawn & retired == set()
