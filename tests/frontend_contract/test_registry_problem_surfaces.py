"""A registry that could not be read says so on both surfaces, not "no projects".

A failed read lists no project at all. Before this, the console drew "No project matches that
filter." with an empty filter and the bot drew an empty Launch page, so a registry entry with a
missing field looked exactly like a registry with nothing in it. Both now draw
`registry_problem`'s sentence in that place (DEC-091: one sentence, in `application/`).
"""

from __future__ import annotations

import pytest
from backends import SessionUseCaseDouble, backend_for, tui_context_for
from fake_telegram import FakeChat
from textual.widgets import OptionList

from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.screens.launch import ProjectsScreen
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import registry_problem

OWNER, CHAT = 7, 11


def _backend_fields(error: str | None) -> dict[str, object]:
    return {
        "catalogue": (),
        "refresh_catalogue": lambda: (),
        "registry_error": lambda: error,
        "profiles": (ProfileAvailability("claude", True),),
    }


class _Listing(SessionUseCaseDouble):
    async def refresh_readiness(self):
        return ()

    async def list_sessions(self):
        return ()


class _Creator:
    def available_areas(self) -> tuple[str, ...]:
        return ()


async def _console_rows(error: str | None) -> list[str]:
    app = RemoteAgentsTui(
        tui_context_for(
            **_backend_fields(error),
            sessions=_Listing(),
            projects=_Creator(),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        return [
            str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options
        ]


async def _bot_text(error: str | None) -> str:
    boundary = build_private_bot(OWNER, CHAT, backend=backend_for(**_backend_fields(error)))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await boundary.launch_command(chat.message_update("/launch"), None)
    return chat.content_messages[-1].text


@pytest.mark.parametrize("error", ["registry_invalid", "registry_unavailable", "anything-else"])
def test_each_failure_reads_as_a_failure(error: str) -> None:
    sentence = registry_problem(error)
    assert sentence is not None
    assert "remote-agents doctor" in sentence
    assert "no project is listed" in sentence


def test_a_read_registry_has_no_problem() -> None:
    assert registry_problem(None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["registry_invalid", "registry_unavailable"])
async def test_the_console_names_the_failure_in_place_of_an_empty_list(error: str) -> None:
    assert await _console_rows(error) == [registry_problem(error)]


@pytest.mark.asyncio
async def test_the_console_still_says_no_match_when_the_registry_was_read() -> None:
    assert await _console_rows(None) == [ProjectsScreen.empty_state]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["registry_invalid", "registry_unavailable"])
async def test_the_bot_names_the_failure_on_the_launch_page(error: str) -> None:
    text = await _bot_text(error)
    assert registry_problem(error) in text, text


@pytest.mark.asyncio
async def test_the_bot_keeps_its_instruction_when_the_registry_was_read() -> None:
    text = await _bot_text(None)
    assert "Open one to see its sessions." in text, text
    assert "registry" not in text, text
