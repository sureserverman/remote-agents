"""Truthful Cursor capability: its interactive picker is not a safe catalogue source.

After the channel switch the alias runs Grok Build, which reopens an exact session id
(`grok_conversations`). Grok still lists nothing in a structured form (`sessions list` has no
`--json`, 2.0.13), so there is never a catalogue; a known conversation can be reopened only
while the alias runs Grok, which is what `selected_resume_available` reports (Task 4.2). The
restart resume is the one caller that has such an id: the session's own conversation mark.
"""

from __future__ import annotations

import asyncio

from remote_agents.adapters.agents.cursor.grok_conversations import GrokConversations
from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ConversationReference,
    ProfileResumeCapability,
    ResolvedConversation,
)
from remote_agents.domain.models import ProfileId, ProjectId


class CursorSessionCatalogue:
    """Never scrape Cursor's interactive `ls` picker for Telegram-selected resume."""

    def __init__(self, conversations: GrokConversations | None = None) -> None:
        self._conversations = conversations

    async def list_conversations(
        self,
        *,
        profile_id: ProfileId | None,
        project_id: ProjectId | None,
        page: int,
        page_size: int,
    ) -> ConversationCataloguePage:
        del profile_id, project_id, page_size
        if page < 1:
            raise ValueError("catalogue page bounds are invalid")
        return ConversationCataloguePage((), page, 1, "structured_catalogue_unavailable")

    async def resolve_conversation(
        self, reference: ConversationReference
    ) -> ResolvedConversation | None:
        del reference
        return None

    async def resume_capabilities(self) -> tuple[ProfileResumeCapability, ...]:
        reopens = self._conversations is not None and await asyncio.to_thread(
            self._conversations.alias_is_grok
        )
        return (
            ProfileResumeCapability(
                ProfileId("cursor-agent"), False, reopens, "structured_catalogue_unavailable"
            ),
        )
