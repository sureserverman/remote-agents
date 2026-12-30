"""Compact a Codex session through the shared daemon.

Measured on 0.180.0 (`docs/acceptance-compact.md`). `thread/compact/start` answers `{}` at once and
compacts the thread it names, whatever the pane shows. **During a turn it ends that turn**, and a
`!` command or a compaction likewise, and answers the same. So the thread is looked at first, as
for a message (`message_route.look`): it must be the one the pane has proven and still shows, and
idle. A turn that starts in the milliseconds between is ended.
"""

from __future__ import annotations

from remote_agents.adapters.agents.codex.message_route import look
from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions
from remote_agents.domain.models import SessionId
from remote_agents.ports.message_route import PaneRead
from remote_agents.ports.session_compact import CompactOutcome, CompactResult
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.turn_interrupt import PresentConversation


class CodexCompact:
    """`SessionCompact` for Codex. The thread comes from `present_conversation`: the conversation
    the pane has proven, or none."""

    def __init__(
        self,
        daemon: CodexThreadPermissions,
        present_conversation: PresentConversation,
        pane_title: PaneRead,
    ) -> None:
        self._daemon = daemon
        self._present_conversation = present_conversation
        self._pane_title = pane_title

    async def compact(self, session_id: SessionId) -> CompactResult:
        try:
            thread = await self._present_conversation(session_id)
        except Exception:
            thread = None
        if thread is None:
            return CompactResult.unavailable("no_conversation")
        result = CompactResult.unavailable("no_daemon")
        try:
            async with self._daemon.connected(thread) as line:
                closed, busy = await look(line, session_id, thread, self._pane_title)
                if closed is not None:
                    return CompactResult.unavailable(closed)
                if busy is not None:
                    return CompactResult(CompactOutcome.BUSY)
                # From here on, only a reply says whether it was taken.
                result = CompactResult(CompactOutcome.UNCONFIRMED)
                try:
                    reply = await line.call("thread/compact/start", {"threadId": thread})
                except ThreadPermissionsError:
                    # The daemon's own answer that it did nothing.
                    result = CompactResult.unavailable("refused")
                else:
                    if isinstance(reply, dict):
                        result = CompactResult(CompactOutcome.STARTED)
        except ThreadPermissionsError:
            pass  # the connection ended: `result` says whether it had been asked
        return result
