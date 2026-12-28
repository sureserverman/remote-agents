"""Which managed pane roots the terminal exposes to the containment pass."""

from __future__ import annotations

from remote_agents.adapters.tmux.codec import ManagedPane
from remote_agents.adapters.tmux.gateway import TmuxInventory
from remote_agents.adapters.tmux.runtime import TmuxTerminal
from remote_agents.domain.models import ProfileId, ProjectId, SessionId

_OPENCODE = ProfileId("opencode")
_CODEX = ProfileId("codex")


def _pane(profile: ProfileId, process_id: int, *, live: bool = True, preserved: bool = False):
    return ManagedPane(
        f"ra-{process_id}",
        f"%{process_id}",
        True,
        SessionId.new(),
        ProjectId("p" * 24),
        profile,
        process_id,
        live,
        preserved,
    )


class _Gateway:
    def __init__(self, panes: tuple[ManagedPane, ...]) -> None:
        self._panes = panes

    async def inventory(self) -> TmuxInventory:
        return TmuxInventory(self._panes, ())


async def test_only_live_panes_of_the_asked_profile_are_exposed() -> None:
    terminal = TmuxTerminal(
        _Gateway(
            (
                _pane(_OPENCODE, 100),
                _pane(_OPENCODE, 101, live=False),
                _pane(_OPENCODE, 102, preserved=True),
                _pane(_CODEX, 200),
            )
        ),
        {},
        {},
        startup_timeout=1.0,
    )

    assert await terminal.managed_process_roots(_OPENCODE) == (100,)
    assert await terminal.managed_process_roots() == (100, 200)
    assert await terminal.managed_process_roots(_CODEX) == (200,)
