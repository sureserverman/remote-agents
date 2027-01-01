"""How a message reaches a session's agent, said the same way on both surfaces.

Read off what each surface renders, over the real chooser: the line must name the way the next
message would go. A route that is declared but closed is a paste.
"""

from __future__ import annotations

import html
import json
import os
import re
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from backends import SessionUseCaseDouble, backend_for
from surfaces import surface_pairs
from textual.widgets import OptionList

from remote_agents.adapters.agents.pi.extension import EXTENSION_VERSION
from remote_agents.adapters.agents.pi.message_route import PiMessageRoute
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application.message_delivery import MessageDelivery
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.message_inbox import MessageInboxes
from remote_agents.ports.message_route import RouteState

AGENT = ProfileId("claude")
"""An agent that declares no route: a surface that asked the profile would say so here."""


class _Sessions(SessionUseCaseDouble):
    def __init__(self, record: SessionRecord) -> None:
        self.record = record

    async def list_sessions(self):
        return (self.record,)

    async def get(self, _session_id):
        return self.record

    async def inspect(self, _query):
        return None

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None


class _Terminal:
    """A live pane of this agent. Nothing may be sent for a page."""

    async def inspect(self, _session_id):
        return SimpleNamespace(live=True, profile_id=AGENT)


class _Route:
    words = "over its opaque wire"
    steers = False

    def __init__(self, state: RouteState | Exception) -> None:
        self._state = state

    async def ready(self, _session_id):
        if isinstance(self._state, Exception):
            raise self._state
        return self._state


def _chooser(state: RouteState | Exception | None) -> MessageDelivery:
    return MessageDelivery(_Terminal(), {} if state is None else {AGENT: _Route(state)})


def _record(state: SessionState = SessionState.RUNNING) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-editor"),
        AGENT,
        SessionDisplayIdentity("opaque-editor", "claude", "regular", 1),
        state,
        datetime.now(UTC),
    )


def _said(lines: list[str]) -> list[str]:
    return [line.removeprefix("messages").strip() for line in lines if line.startswith("messages ")]


async def _telegram(record: SessionRecord, delivery: MessageDelivery | None) -> list[str]:
    boundary = build_private_bot(
        7, 11, backend=backend_for(sessions=_Sessions(record), message_delivery=delivery)
    )
    detail = await boundary.sessions._detail_reply(str(record.session_id))
    return _said(html.unescape(re.sub(r"<[^>]+>", "", detail.text)).splitlines())


async def _tui(record: SessionRecord, delivery: MessageDelivery | None) -> list[str]:
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_Sessions(record),  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
                message_delivery=delivery,
            ),
            profiles=(ProfileAvailability(str(AGENT), True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        highlighted = choices.highlighted
        rows = [str(option.prompt) for option in choices.options]
    assert highlighted is not None and not rows[highlighted].startswith("messages ")
    return _said(rows)


@pytest.mark.parametrize("surface,detail", surface_pairs(telegram=_telegram, tui=_tui))
@pytest.mark.parametrize(
    ("state", "said"),
    [
        (RouteState.ready(), "over its opaque wire"),
        (RouteState.unavailable("no_server"), "typed into its pane"),
        (OSError("gone"), "typed into its pane"),
        (None, "typed into its pane"),
    ],
    ids=["ready", "closed", "unreadable", "no route"],
)
async def test_both_surfaces_say_which_way_a_message_goes(surface, detail, state, said) -> None:
    assert await detail(_record(), _chooser(state)) == [said], surface


@pytest.mark.parametrize("surface,detail", surface_pairs(telegram=_telegram, tui=_tui))
async def test_a_session_that_takes_no_message_says_nothing(surface, detail) -> None:
    preserved = _record(SessionState.PRESERVED)
    assert await detail(preserved, _chooser(RouteState.ready())) == [], surface


@pytest.mark.parametrize("surface,detail", surface_pairs(telegram=_telegram, tui=_tui))
async def test_a_host_that_sends_no_messages_says_nothing(surface, detail) -> None:
    assert await detail(_record(), None) == [], surface


@pytest.mark.parametrize("surface,detail", surface_pairs(telegram=_telegram, tui=_tui))
@pytest.mark.parametrize(
    ("version", "said"),
    [
        (EXTENSION_VERSION, "through this project's extension, also while it works"),
        ("an earlier release", "typed into its pane"),
        (None, "typed into its pane"),
    ],
    ids=["this release", "an earlier one", "no extension there"],
)
async def test_a_page_says_whether_the_extension_in_the_pane_takes_the_message(
    tmp_path, surface, detail, version, said
) -> None:
    """An upgrade writes a new extension, and a pane keeps the one it started with."""
    record = _record()
    inboxes = MessageInboxes(tmp_path / "inboxes")
    folder = inboxes.make(record.session_id)
    assert folder is not None
    if version is not None:
        mark = json.dumps({"pid": os.getpid(), "version": version})
        (folder / "ready").write_text(mark, encoding="utf-8")
    delivery = MessageDelivery(_Terminal(), {AGENT: PiMessageRoute(inboxes)})
    assert await detail(record, delivery) == [said], surface


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        ("preset_pending", "This session's permissions are not back yet. Send it again."),
        (
            "preset_failed",
            "This session's permissions could not be set again. Pick its mode on the session's "
            "page, then send the message again.",
        ),
    ],
)
async def test_the_owner_reads_why_a_message_did_not_wait_out_its_preset(reason, said) -> None:
    """BL-222. The bot is the one surface that sends an owner's message; the console's owner
    types in the pane (`test_the_console_sends_no_message_of_the_owner_s`)."""
    from remote_agents.ports.message_relay import RelayOutcome, RelayResult
    from remote_agents.ports.terminal import PromptReason

    record = _record()
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=_Sessions(record)))
    reply = await boundary.sessions._relay_reply(
        str(record.session_id), RelayResult(RelayOutcome.REFUSED, PromptReason(reason))
    )
    text = html.unescape(re.sub(r"<[^>]+>", "", reply.text))
    assert "Not sent" in text and said in text


def test_the_console_sends_no_message_of_the_owner_s() -> None:
    """A sender added there has to say the two sentences above too."""
    from pathlib import Path

    console = Path(__file__).resolve().parents[2] / "src/remote_agents/adapters/tui"
    senders = [
        path.name
        for path in console.rglob("*.py")
        if re.search(r"message_relay|message_delivery\.(send|steer)", path.read_text("utf-8"))
    ]
    assert senders == []
