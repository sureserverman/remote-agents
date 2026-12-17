"""One form, answered through both surfaces, sends the same keyed values.

An answer is only an answer if it names the provider's fields: the console and the bot each
render their own words around the choices (DEC-043), so the thing worth pinning across them is
the payload — the field keys, and the wire values the two labels belonged to. This file drives
the same two-field form through both frontends, one field by typed answer and one by its fifth
option, and requires the call each one makes to be identical.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from surfaces import surface_pairs
from textual.widgets import Input, OptionList

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_control import FormField, FormOption, PendingForm

PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")
OPENCODE = ProfileId("opencode")
OWNER, CHAT = 7, 11

#: The answer both journeys must arrive at. The keys are the provider's; the values are what
#: the labels pointed at, which is why neither `Five` nor `both hosts`'s surrounding words
#: appear in it.
EXPECTED = [("frm_parity", {"q0": "both hosts", "q1": "e"})]


def _form() -> PendingForm:
    return PendingForm(
        form_id="frm_parity",
        title="Questions",
        fields=(
            # Typed: the provider marked the field `custom`, so neither surface may settle it
            # by its options alone.
            FormField(
                key="q0",
                type="string",
                title="Target",
                description="Which target should the drill use?",
                options=(FormOption("local", "Local machine", "this host only"),),
                custom=True,
            ),
            # Five options, distinct labels and wire values: the last one is the choice made.
            FormField(
                key="q1",
                type="string",
                title="Mode",
                description="How carefully should it run?",
                options=(
                    FormOption("a", "One"),
                    FormOption("b", "Two"),
                    FormOption("c", "Three"),
                    FormOption("d", "Four"),
                    FormOption("e", "Five"),
                ),
            ),
        ),
    )


class Sessions(SessionUseCaseDouble):
    def __init__(self) -> None:
        self.form: PendingForm | None = _form()
        self.answers: list[tuple[str, dict[str, str]]] = []
        self.record = SessionRecord(
            SessionId.new(),
            ProjectId(PROJECT.opaque_id),
            OPENCODE,
            SessionDisplayIdentity("Demo", "OpenCode", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )

    async def list_sessions(self):
        return (self.record,)

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None

    async def pending_form(self, _session_id):
        return self.form

    async def answer_form(self, _session_id, form_id, answer, *, expected):
        self.answers.append((form_id, dict(answer)))
        self.form = None
        return True

    async def cancel_form(self, _session_id, _form_id, *, expected):
        self.form = None
        return True


def _backend(sessions: Sessions):
    return backend_for(
        sessions=sessions,  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        catalogue=(PROJECT,),
        refresh_catalogue=lambda: (PROJECT,),
    )


def _bot(sessions: Sessions):
    return build_private_bot(
        OWNER,
        CHAT,
        backend=_backend(sessions),
        profiles=(ProfileAvailability("opencode", True, None),),
    )


def _app(sessions: Sessions) -> RemoteAgentsTui:
    return RemoteAgentsTui(
        TuiContext(
            backend=_backend(sessions),
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("attach", f"={session_id}"),
        )
    )


def _button(message, label: str) -> str:
    for row in message.reply_markup.inline_keyboard:
        for item in row:
            if label in unpadded(item.text):
                return item.callback_data
    raise AssertionError(f"no {label!r} button on {message.text!r}")


async def _answer_through_bot(form: PendingForm) -> list[tuple[str, dict[str, str]]]:
    sessions = Sessions()
    sessions.form = form
    bot, chat = _bot(sessions), FakeChat(chat_id=CHAT, owner_id=OWNER)
    await bot.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id

    async def press(label: str) -> None:
        await bot.callback(chat.press(_button(chat.messages[anchor], label)), None)

    await press("existing")
    await press("Answer question")
    await press("Type your own answer")
    await bot.text(chat.message_update("both hosts"), None)
    await press("Five")
    await press("Submit answers")
    return sessions.answers


async def _answer_through_console(form: PendingForm) -> list[tuple[str, dict[str, str]]]:
    sessions = Sessions()
    sessions.form = form
    app = _app(sessions)
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        await app.screen.choose("form")
        await pilot.pause()
        await app.screen.choose("type")
        await pilot.pause()
        app.screen.query_one("#filter", Input).value = "both hosts"
        await pilot.press("enter")
        await pilot.pause()
        keys = [
            app.screen.query_one("#choices", OptionList).get_option_at_index(index).id
            for index in range(app.screen.query_one("#choices", OptionList).option_count)
        ]
        assert "pick.4" in keys, keys
        await app.screen.choose("pick.4")
        await pilot.pause()
        await app.screen.choose("submit")
        await pilot.pause()
    return sessions.answers


@pytest.mark.parametrize(
    "surface, journey",
    surface_pairs(telegram=_answer_through_bot, tui=_answer_through_console),
)
async def test_both_surfaces_send_the_same_keyed_answer(surface: str, journey) -> None:
    assert await journey(_form()) == EXPECTED, surface
