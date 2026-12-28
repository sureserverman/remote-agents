import asyncio
import subprocess
from pathlib import Path

import pytest

from remote_agents.adapters.agents.cursor.grok_conversations import GrokConversations
from remote_agents.adapters.agents.cursor.sessions import CursorSessionCatalogue
from remote_agents.domain.models import ProfileId, ProjectId


async def test_grok_sessions_are_listed_without_running_its_interactive_picker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*arguments: object, **_: object) -> None:
        raise AssertionError(f"the catalogue ran a program: {arguments}")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)
    catalogue = CursorSessionCatalogue(
        GrokConversations(tmp_path, alias_is_grok=lambda: True), {ProjectId("one"): tmp_path}
    )

    page = await catalogue.list_conversations(
        profile_id=ProfileId("cursor-agent"), project_id=ProjectId("one"), page=1, page_size=20
    )

    assert (page.conversations, page.unavailable_reason) == ((), None)
