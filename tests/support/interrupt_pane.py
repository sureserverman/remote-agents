"""One managed pane that changes screen when it is sent a key, for the interrupt's tests."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from cursor_generation import runs_grok
from owned_sockets import owned_socket

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import TerminalWaits, TmuxTerminal
from remote_agents.domain.models import SessionId

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class InterruptPane:
    """Draws `before`, and `after` once it is sent a key. `on_key` is what the agent's own hook
    does to the turn marker then."""

    def __init__(
        self,
        tmp_path: Path,
        profile: str,
        before: str,
        after: str | None = None,
        *,
        verified: bool = True,
        marked: bool = True,
        on_key: Callable[[InterruptPane], None] | None = None,
        on_capture: Callable[[InterruptPane], None] | None = None,
    ) -> None:
        self.session_id = SessionId.new()
        self.profile = profile
        self.before, self.after = before, before if after is None else after
        self.keys: list[str] = []
        self._on_key, self._on_capture = on_key, on_capture
        self._home = tmp_path
        self.markers = FileTurnMarkers(tmp_path)
        if marked:
            self.markers.start(str(self.session_id), owner="the-agent")
        self.terminal = TmuxTerminal(
            TmuxGateway(owned_socket(), self),
            {},
            {},
            startup_timeout=1.0,
            composers={
                str(descriptor.profile_id): descriptor
                for descriptor in provider_descriptors()
                if descriptor.composer is not None
            },
            waits=TerminalWaits(interrupt=0.4, cut_off_settle=0.0),
            turn_markers=self.markers,
            generation_of=runs_grok if verified else None,
        )

    @property
    def started(self) -> datetime | None:
        return self.markers.started_at(str(self.session_id))

    def age_marker(self, seconds: float) -> datetime:
        """Its hook marked the turn that long ago, past the time a new marker is trusted."""
        past = time.time() - seconds
        os.utime(self._home / "turns" / str(self.session_id), (past, past))
        assert self.started is not None
        return self.started

    async def run(self, *argv: str) -> str:
        if "list-panes" in argv:
            session = str(self.session_id)
            return "|".join(
                (f"ra-{session}", "$1", "%1", "100", "0", "", "2", session, "p", self.profile)
            )
        if "capture-pane" in argv:
            if self._on_capture is not None:
                self._on_capture(self)
            return self.after if self.keys else self.before
        if "send-keys" in argv:
            self.keys.append(argv[-1])
            if self._on_key is not None:
                self._on_key(self)
        return ""

    async def feed(self, _data: str, *argv: str) -> str:
        return await self.run(*argv)
