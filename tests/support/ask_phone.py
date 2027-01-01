"""A session that asks for permission, and the owner's phone it is answered from.

The bot boundary and the answering rule are the real ones; the agent's side of the ask is a double.
"""

from __future__ import annotations

import html
import re
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from backends import SessionUseCaseDouble, backend_for
from fake_telegram import OWNER_CHAT_ID, OWNER_USER_ID, FakeChat

from remote_agents.adapters.agents.registry import ask_answers, provider_descriptors
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application.ask_answers import AskAnswering, AskOutcome
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.reconcile import SessionLocks
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_activity import ActivityConfidence, ActivityKind, AgentActivity
from remote_agents.ports.agent_control import (
    FormField,
    FormOption,
    PendingForm,
    PendingPermission,
    PermissionAnswer,
    Touch,
    TouchKind,
)
from remote_agents.ports.ask_answer import AskAnswerContext, AskDelivery, AskUnreadable

ASK = PendingPermission("r1", "shell", ("in /work", "rm -rf build"), ("rm *",), "g1")
NEXT = replace(ASK, request_id="r2", generation="g2")
EDIT = PendingPermission(
    "r1",
    "File edit",
    ("Reason: tidy up",),
    (),
    "g1",
    touches=(
        Touch(TouchKind.CHANGE, "[red]a[/red]<b>.py", added=2, removed=1),
        Touch(TouchKind.DELETE, "/etc/hosts", outside=True, removed=4),
    ),
)
ACCESS = PendingPermission(
    "r1",
    "Wider permissions",
    (),
    (),
    "g1",
    touches=(Touch(TouchKind.NETWORK), Touch(TouchKind.WRITE, "/srv", outside=True)),
)
QUESTION = PendingForm(
    "f1",
    "Question",
    (
        FormField(
            "colour",
            "string",
            "Colour",
            "Which <colour>?",
            (FormOption("Red", "Red", "Warm & loud"), FormOption("Blue", "Blue", "Cold")),
            custom=True,
        ),
    ),
    generation="g1",
)

#: How each curated profile is answered from outside its pane: over its server, or on its own.
SERVED = [
    str(one.profile_id)
    for one in provider_descriptors()
    if one.runtime is not None and one.runtime.control is not None
]
IN_PANE = [str(one.profile_id) for one in provider_descriptors() if one.ask_answers is not None]
ANSWERED = [*SERVED, *IN_PANE]


async def _nobody(*_args):
    return None


_WAYS = ask_answers(
    AskAnswerContext(Path("/nowhere"), _nobody, object(), _nobody)  # type: ignore[arg-type]
)
#: Whose asks live at a server or a daemon and not in one pane: the console answers them too.
ON_THE_CONSOLE = [*SERVED, *(str(profile) for profile, way in _WAYS.items() if way.served)]


class AskingAgent:
    """The agent's side: one ask at a time, and what it was told."""

    def __init__(self) -> None:
        self.pending: PendingPermission | None = ASK
        self.form: PendingForm | None = None
        self.served = False
        self.reachable = True
        #: Whether it raises when it cannot be read. A server control says None instead.
        self.raises = True
        self.told: list[tuple[str, PermissionAnswer]] = []
        self.failure: Exception | None = None
        self.form_reads = 0
        self.lost_reads: set[int] = set()
        self.unread: Exception | None = None

    async def pending_permission(self, _session_id) -> PendingPermission | None:
        if not self.reachable:
            raise AskUnreadable("gone")
        if self.unread is not None:
            raise self.unread
        return self.pending

    async def asking(self, _session_id) -> bool | None:
        if not self.reachable or self.form_reads in self.lost_reads:
            return None
        return self.pending is not None or self.form is not None

    async def answer_permission(self, _session_id, request_id, answer, *, expected) -> AskDelivery:
        self.told.append((request_id, answer))
        if self.failure is not None:
            raise self.failure
        self.pending = None
        return AskDelivery.TAKEN

    async def pending_form(self, _session_id) -> PendingForm | None:
        self.form_reads += 1
        reachable = self.reachable and self.form_reads not in self.lost_reads
        if not reachable and self.raises:
            raise AskUnreadable("gone")
        return self.form if reachable else None

    async def answer_form(self, _session_id, form_id, answer, *, expected) -> AskDelivery:
        self.told.append((form_id, answer))
        self.form = None
        return AskDelivery.TAKEN

    async def cancel_form(self, session_id, form_id, *, expected) -> AskDelivery:
        return await self.answer_form(session_id, form_id, None, expected=expected)


class AskSessions(SessionUseCaseDouble):
    def __init__(self, profile: str, agent: AskingAgent, *, declared: bool = True) -> None:
        self.record = SessionRecord(
            SessionId.new(),
            ProjectId("opaque-editor"),
            ProfileId(profile),
            SessionDisplayIdentity("opaque-editor", profile, "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )
        self.agent = agent
        self.served = profile in SERVED
        if isinstance(agent, AskingAgent):
            agent.served = profile in ON_THE_CONSOLE
        claimed: set[str] = set()

        async def get(_session_id) -> SessionRecord:
            return self.record

        async def claim(key: str) -> bool:
            new = key not in claimed
            claimed.add(key)
            return new

        declares = {ProfileId(profile): agent} if declared else {}
        self.asking = AskAnswering(
            SimpleNamespace(get=get, claim_idempotency_key=claim),  # type: ignore[arg-type]
            SessionLocks(),
            declares if self.served else {},
            {} if self.served else declares,
        )

    async def list_sessions(self):
        return (self.record,)

    async def get(self, _session_id):
        return self.record

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None

    async def pending_permission(self, session_id):
        return (await self.served_ask(session_id)).pending

    async def served_ask(self, session_id):
        return await self.asking.read(session_id, served=True)

    async def answer_permission(self, session_id, _request_id, answer, *, expected=None):
        return await self.answer_ask(session_id, expected, answer) is AskOutcome.ANSWERED

    async def pending_form(self, session_id):
        return await self.asking.read_form(session_id)

    async def waiting_form(self, session_id):
        return await self.asking.look_for_form(session_id)

    async def settle_form(self, session_id, expected, answer):
        return await self.asking.answer_form(session_id, expected, answer)

    async def answer_form(self, session_id, _form_id, answer, *, expected=None):
        return await self.asking.answer_form(session_id, expected, answer) is AskOutcome.ANSWERED

    async def cancel_form(self, session_id, form_id, *, expected=None):
        return await self.answer_form(session_id, form_id, None, expected=expected)

    async def waiting_ask(self, session_id, *, shown=None):
        return await self.asking.look(session_id, shown=shown)

    async def answer_ask(self, session_id, expected, answer):
        return await self.asking.answer(session_id, expected, answer)


class AskPhone:
    def __init__(self, sessions: AskSessions) -> None:
        self.sessions = sessions
        self.chat = FakeChat(owner_id=OWNER_USER_ID, chat_id=OWNER_CHAT_ID)
        profile = str(sessions.record.profile_id)
        self.boundary = build_private_bot(
            OWNER_USER_ID,
            OWNER_CHAT_ID,
            backend=replace(backend_for(sessions=sessions), sessions=sessions),
            profiles=(ProfileAvailability(profile, True, None),),
        )
        self.boundary.notifier.attach(self.chat.bot)

    async def notice(self, confidence=ActivityConfidence.REPORTED) -> None:
        await self.boundary.notifier.deliver(
            [
                AgentActivity(
                    str(self.sessions.record.session_id),
                    ActivityKind.NEEDS_ANSWER,
                    None,
                    observed_at=datetime.now(UTC),
                    confidence=confidence,
                )
            ]
        )

    async def later(self) -> None:
        """The next look at the ask, as if its time had come."""
        held = self.boundary.notifier._asks._held  # noqa: SLF001
        for ask in held.values():
            ask.next_look = datetime.now(UTC)
        await self.boundary.notifier.refresh_asks()

    @property
    def message(self):
        (message,) = self.chat.content_messages
        return message

    @property
    def text(self) -> str:
        return html.unescape(re.sub(r"<[^>]+>", "", self.message.text))

    @property
    def buttons(self) -> dict[str, str]:
        rows = getattr(self.message.reply_markup, "inline_keyboard", ())
        return {unpadded(button.text): button.callback_data for row in rows for button in row}

    async def press(self, token: str) -> list[str | None]:
        update = self.chat.press(token, on=self.message.message_id)
        await self.boundary.callback(update, None)
        return update.callback_query.answers


async def asked_phone(profile: str, **how) -> AskPhone:
    phone = AskPhone(AskSessions(profile, AskingAgent(), **how))
    await phone.notice()
    return phone


@asynccontextmanager
async def console(sessions: AskSessions):
    """The session's page on the console: `rows()`, and `choose(key)`."""
    from textual.widgets import OptionList
    from tui_feedback import announcements

    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext

    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=sessions,  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
            ),
            profiles=(ProfileAvailability(str(sessions.record.profile_id), True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()

        def rows() -> dict[str | None, str]:
            options = app.screen.query_one("#choices", OptionList).options
            return {one.id: str(one.prompt) for one in options}

        async def choose(key: str) -> str:
            await app.screen.choose(key)
            await pilot.pause()
            return " ".join(announcements(app))

        yield SimpleNamespace(
            rows=rows, choose=choose, app=app, settle=pilot.pause, press=pilot.press
        )
