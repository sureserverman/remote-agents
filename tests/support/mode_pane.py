"""A Claude or Grok pane behind tmux's own argv, that cycles its mode on `Shift+Tab`.

It draws the measured screen of the mode it is in, takes a paste and an `Enter`, and keeps what
was submitted beside the mode it was submitted in. `ModeChangeRig` puts the service's own pass,
stores, terminal and stepper over it. Its `between_keys` runs while the stepper lets the screen
settle after a key, which is where a sender, a cancel or a crash comes between two keys.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cursor_generation import runs_grok
from owned_sockets import owned_socket

from remote_agents.adapters.agents.claude.mode_steps import ClaudeLivePermissions
from remote_agents.adapters.agents.cursor.mode_steps import GrokLivePermissions
from remote_agents.adapters.agents.mode_changes import FileModeChanges
from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import TerminalWaits, TmuxTerminal
from remote_agents.application.permission_apply import RETRY_SECONDS, PermissionApplyPass
from remote_agents.application.permission_presets import PermissionSettings, SessionPermissions
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.live_permissions import LivePermissionsContext

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

CLAUDE_CYCLE = ("manual_mode", "accept_edits", "plan_mode", "auto_mode")
CLAUDE_FULL_CYCLE = (
    "bypass_permissions",
    "auto_mode",
    "manual_mode",
    "accept_edits",
    "plan_mode",
)
GROK_CYCLE = ("agent", "plan", "ask", "auto_review", "always_approve")
_SCREENS = {"claude": "claude_modes", "cursor-agent": "grok_migration/modes"}


class ModePane:
    def __init__(self, profile: str, cycle: tuple[str, ...], mode: str) -> None:
        self.session_id = SessionId.new()
        self.profile = profile
        self.cycle = cycle
        self.mode = mode
        self.draft = ""
        self.unreadable = False
        self.presses = 0
        self.submitted: list[tuple[str, str]] = []
        """Every message sent, and the mode it was sent in."""
        self._loaded = ""

    def screen(self) -> str:
        if self.unreadable:
            return "\n"
        text = (_FIXTURES / _SCREENS[self.profile] / f"{self.mode}.txt").read_text(encoding="utf-8")
        if not self.draft:
            return text
        lines = text.splitlines()
        at = max(number for number, line in enumerate(lines) if "❯" in line)
        lines[at] = f"❯ {self.draft}" if self.profile == "claude" else f"  │ ❯ {self.draft:<90} │"
        return "\n".join(lines) + "\n"

    async def run(self, *argv: str) -> str:
        if "list-panes" in argv:
            fields = (f"ra-{self.session_id}", "$1", "%1", "100", "0", "", "2")
            return "|".join((*fields, str(self.session_id), "opaque-editor", self.profile))
        if "capture-pane" in argv:
            return self.screen()
        if "paste-buffer" in argv:
            self.draft += self._loaded
        elif "send-keys" in argv:
            await self._key(argv[-1])
        return ""

    async def _key(self, key: str) -> None:
        if key == "Enter":
            self.submitted.append((self.draft, self.mode))
            self.draft = ""
        elif key == "BTab":
            self.mode = self.cycle[(self.cycle.index(self.mode) + 1) % len(self.cycle)]
            self.presses += 1

    async def feed(self, data: str, *argv: str) -> str:
        self._loaded = data
        return await self.run(*argv)


def terminal_on(pane: ModePane, mode_changes, *, keys: Path | None = None) -> TmuxTerminal:
    """The production terminal over this pane, with the hold it reads before typing."""
    return TmuxTerminal(
        TmuxGateway(owned_socket("modes"), pane, key_lock_directory=keys),
        {},
        {},
        startup_timeout=1.0,
        composers={
            str(descriptor.profile_id): descriptor
            for descriptor in provider_descriptors()
            if descriptor.composer is not None
        },
        waits=TerminalWaits(prompt_settle=0.0, prompt_bound=2.0),
        generation_of=runs_grok,
        mode_changes=mode_changes,
    )


async def _no_conversation(_session_id: SessionId):
    raise AssertionError("a session-addressed change asks for no conversation")


class ModeChangeRig:
    """One running Claude or Grok session, and the service that changes its mode."""

    def __init__(self, folder: Path, profile: str, cycle: tuple[str, ...], mode: str) -> None:
        self.folder = folder
        self.pane = ModePane(profile, cycle, mode)
        self.session = self.pane.session_id
        self.connection = open_database(folder / "sessions.sqlite3")
        self.store = SQLiteSessionStore(self.connection)
        self.bindings = SQLitePermissionBindings(self.connection)
        self.now = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
        self.between_keys: Callable[[int], Awaitable[None]] | None = None
        self.told: list[str] = []
        self.released: list[SessionId] = []
        self.record = SessionRecord(
            self.session,
            ProjectId("fixture-project"),
            ProfileId(profile),
            SessionDisplayIdentity("fixture-project", profile, "regular", 1),
            SessionState.RUNNING,
            self.now,
        )
        self.start_service()

    def start_service(self) -> None:
        """A service as it comes up: everything it kept in memory is gone, the files are not."""
        self.changes = FileModeChanges(self.folder)
        self.terminal = terminal_on(self.pane, self.changes, keys=self.folder / "keys")
        applier = ClaudeLivePermissions if self.pane.profile == "claude" else GrokLivePermissions
        self.live = applier(
            LivePermissionsContext(
                activity_directory=self.folder / "activity",
                pane=self.terminal,
                present_conversation=_no_conversation,
                mode_changes=self.changes,
            ),
            sleep=self._settle,
        )
        self.apply_pass = PermissionApplyPass(
            self.bindings,
            sessions=self._sessions,
            appliers={},
            live_appliers={self.pane.profile: self.live},
            notify=self._notify,
            now=lambda: self.now,
            resolve_conversation=_no_conversation,
            mode_changes=self.changes,
            mode_change_over=self.released.append,
            record_of=self.store.get,
        )

    async def launch(self, preset: PermissionPreset) -> None:
        await self.store.save(self.record, permissions=preset)
        assert await self.bindings.mark_applied(self.session, preset, "")

    def permissions(self, serve: Callable[[float], Awaitable[None]] | None = None):
        """The use case both surfaces call, with the service's pass looking while it waits."""

        async def look(_seconds: float) -> None:
            await self.look()

        profile = self.record.profile_id
        settings = PermissionSettings(
            None,
            profiles={profile: tuple(PermissionPreset)},
            names={profile: self.record.display.agent_label},
            live_permissions={profile: self.live},
        )
        return SessionPermissions(settings, self.bindings, self.store, sleep=serve or look)

    async def look(self) -> None:
        """One pass of the service, and the time to the next one."""
        await self.apply_pass.run_once()
        self.now += timedelta(seconds=RETRY_SECONDS)

    async def _sessions(self):
        return await self.store.list((SessionState.RUNNING,))

    async def _notify(self, _record: SessionRecord, reason: str) -> None:
        self.told.append(reason)

    async def _settle(self, _seconds: float) -> None:
        if self.between_keys is not None:
            await self.between_keys(self.pane.presses)
