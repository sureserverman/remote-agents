"""Compact an OpenCode session through the server it runs on.

Measured on 2.6.7 (`docs/acceptance-compact.md`). `POST /api/session/{id}/compact` answers with an
inbox item at once and compacts the conversation it names, whatever the pane shows. During a turn it
cuts in after the next step, and beside a question it waits for the answer. So both are asked
first, of the session's subagents too, which work on while their parent is idle. A state that cannot
be read compacts nothing. The agent and model picked in the pane
do not matter here, unlike for a message: a summary runs no tool.
"""

from __future__ import annotations

import asyncio

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.message_route import CHECK_BOUND, not_shown
from remote_agents.domain.models import SessionId
from remote_agents.ports.message_route import MessageRouteContext, PaneRead
from remote_agents.ports.session_compact import CompactOutcome, CompactResult


class OpenCodeCompact:
    """`SessionCompact` for OpenCode, through each session's own server."""

    def __init__(
        self,
        control: OpenCodeControl | None,
        pane_title: PaneRead,
        *,
        check_bound: float = CHECK_BOUND,
    ) -> None:
        self._control = control
        """None for a generation that runs no server."""
        self._pane_title = pane_title
        self._check_bound = check_bound

    async def compact(self, session_id: SessionId) -> CompactResult:
        try:
            async with asyncio.timeout(self._check_bound):
                checked = await self._checked(session_id)
        except Exception:
            return CompactResult.unavailable("no_answer")
        if isinstance(checked, CompactResult):
            return checked
        api, conversation = checked
        taken = await api.compact(conversation)
        if taken is None:
            return CompactResult(CompactOutcome.UNCONFIRMED)
        if not taken:
            return CompactResult.unavailable("refused")
        return CompactResult(CompactOutcome.STARTED)

    async def _checked(self, session_id: SessionId) -> CompactResult | tuple[OpenCodeApi, str]:
        """Which conversation to compact, or why none. The pane is compared last."""
        target = None if self._control is None else await self._control.target(session_id)
        if self._control is None or target is None:
            return CompactResult.unavailable("no_server")
        asking = await self._control.asking(session_id)
        working = await self._control.at_work(session_id)
        if asking or working:
            return CompactResult(CompactOutcome.BUSY)
        if asking is None or working is None:
            return CompactResult.unavailable("no_answer")
        api, conversation = target
        status, held = await api.session(conversation)
        if status != 200:
            return CompactResult.unavailable("no_conversation" if status == 404 else "no_answer")
        left = await not_shown(api, conversation, held, lambda: self._pane_title(session_id))
        return target if left is None else CompactResult.unavailable(left)


def session_compact(context: MessageRouteContext) -> OpenCodeCompact:
    servers = context.servers.get("opencode")
    control = None if servers is None else OpenCodeControl(servers, context.activity_directory)
    return OpenCodeCompact(control, context.pane_title)
